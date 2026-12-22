"""Registration PR 5: where the display name leaves the server (process/Registration.md 3.6), and the command line.

- The assistant never gets a real person's display name as written: "the person" instead, in the free text of its
  context (who, notes, history, concerns, routine, away reasons, device names), in the questions, and in the text of a
  setup suggestion, also in lowercase ("lea"). Names that are also words ("will", "max") and month names ("since May")
  stay, and so does the portal's own text ("HBO Max"). The scripted personas keep their made-up names.
- `users add --profiles ''` makes a login without people, never one that sees everybody.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cmn_frontend import assistant, auth
from cmn_frontend.api import create_app
from cmn_frontend.export import export_dataset
from cmn_frontend.profiles import Profile, ProfileStore
from fixtures import DS, make_run
from test_registration_ids import cli_env

BACKEND = Path(__file__).resolve().parents[1]
NAME = "Lea M."


class _Stream:
    def __init__(self, calls, kw):
        calls.append(kw)
        self.text_stream = iter(["The person's devices went quiet late."])

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return type("M", (), {"stop_reason": "end_turn"})()


class _Msg:
    def __init__(self, text):
        self.content = [type("B", (), {"type": "text", "text": text})()]
        self.stop_reason = "end_turn"
        self.usage = type("U", (), {"input_tokens": 1, "output_tokens": 1})()


class FakeClaude:
    """Records every request: streamed answers (the assistant) and structured ones (setup suggestions)."""

    def __init__(self, payload=None):
        self.calls = []
        text = json.dumps(payload or {})
        msgs = type("Msgs", (), {"stream": lambda _s, **kw: _Stream(self.calls, kw),
                                 "create": lambda _s, **kw: (self.calls.append(kw), _Msg(text))[1]})()
        self.beta = type("Beta", (), {"messages": msgs})()


def named(text: str) -> bool:
    """Whether the display name, or the first name in any case, is in `text` ("Leave" is not)."""
    return re.search(r"(?<!\w)lea(?!\w)", text, re.IGNORECASE) is not None


def sent(fake) -> str:
    """Everything the last request gave the model: system blocks and messages."""
    kw = fake.calls[-1]
    system = kw.get("system")
    return json.dumps({"system": system, "messages": kw.get("messages")}, ensure_ascii=False)


@pytest.fixture()
def portal(tmp_path, monkeypatch):
    monkeypatch.setenv("CMN_ASSISTANT", "1")
    s = make_run(tmp_path)
    export_dataset(DS, s)
    store = ProfileStore(s)
    store.upsert(Profile("p7k3m2", NAME, DS, all_devices=True))
    store.upsert(Profile("ben2", "Ben", DS, all_devices=True, persona="gw_insomnia_a"))
    users = auth.UserStore(s.home_dir)
    users.add("doc", "pw-doc", "multi", ["*"], professional=True)
    users.add("dad", "pw-dad", "multi", ["p7k3m2"])
    users.add("lea", "pw-lea", "single", ["p7k3m2"])
    return s


def client(s, user, pw, fake):
    c = TestClient(create_app(s, llm_client=fake))
    assert c.post("/api/login", json={"username": user, "password": pw}).status_code == 200
    return c


def fill_in_the_name_everywhere(s, fake):
    """The display name in every free text a clinician, a parent or the person can write."""
    doc, lea = client(s, "doc", "pw-doc", fake), client(s, "lea", "pw-lea", fake)
    r = lea.put("/api/profiles/p7k3m2/care/routine", json={"routine": {
        "week": {"wed": "home"}, "bedtime": "23:00", "note": "Lea M. trains on Tuesdays.",
        "devices": [{"id": "d1", "name": "Lea's iPhone", "kind": "phone"}]}})
    assert r.status_code == 200, r.text
    r = lea.put("/api/profiles/p7k3m2/care/away",
                json={"away_periods": [{"from": "2026-11-09", "to": "2026-11-09", "reason": "lea at camp"}]})
    assert r.status_code == 200, r.text
    r = doc.put("/api/profiles/p7k3m2/care/clinical", json={"clinical": {
        "history": "LEA M. first came in October.", "concerns": "Lea sleeps late.", "treatment": "lea m. in therapy",
        "criteria": ["C4"]}})
    assert r.status_code == 200, r.text
    assert doc.post("/api/profiles/p7k3m2/notes",
                    json={"date": "2026-11-08", "text": "Talked with lea about exams."}).status_code == 200
    return doc, lea


def test_the_assistant_gets_no_display_name_for_a_real_person(portal):
    fake = FakeClaude()
    doc, lea = fill_in_the_name_everywhere(portal, fake)
    dad = client(portal, "dad", "pw-dad", fake)
    for c in (doc, dad, lea):
        r = c.post("/api/profiles/p7k3m2/assistant",
                   json={"messages": [{"role": "user", "content": "How did Lea sleep? lea m. seemed tired, lea too."}]})
        assert r.status_code == 200, r.text
        text = sent(fake)
        assert not named(text), text
        assert "the person" in text
        data = json.loads(fake.calls[-1]["system"][-1]["text"].split("\n", 1)[1].rsplit("\n", 1)[0])
        if c is not lea:
            assert data["who"] == "the person"
            assert data["notes_by_clinicians_and_parents"][0]["text"] == "Talked with the person about exams."
            assert data["care_plan_by_clinicians"]["concerns"] == "the person sleeps late."
        assert data["routine_stated_by_the_person"]["devices"] == ["the person's iPhone"]
        assert data["away_periods"][0]["reason"] == "the person at camp"
        assert fake.calls[-1]["messages"][-1]["content"].endswith(
            "How did the person sleep? the person seemed tired, the person too.")


def test_the_scripted_personas_keep_their_names(portal):
    fake = FakeClaude()
    doc = client(portal, "doc", "pw-doc", fake)
    assert doc.post("/api/profiles/ben2/notes", json={"date": "2026-11-08", "text": "Ben had exams."}).status_code == 200
    r = doc.post("/api/profiles/ben2/assistant", json={"messages": [{"role": "user", "content": "How did Ben sleep?"}]})
    assert r.status_code == 200, r.text
    data = fake.calls[-1]["system"][-1]["text"]
    assert '"who":"Ben"' in data and "Ben had exams." in data
    assert fake.calls[-1]["messages"][-1]["content"].endswith("How did Ben sleep?")


def test_setup_suggestions_get_no_display_name(portal):
    focus = {"criteria": [{"criterion": "C4", "priority": "high", "reason": "late nights"}], "risks": [], "caveats": []}
    fake = FakeClaude(focus)
    doc, _ = fill_in_the_name_everywhere(portal, fake)
    r = doc.post("/api/profiles/p7k3m2/setup-suggestion", json={"kind": "focus", "text": "Lea M. had a hard week."})
    assert r.status_code == 200, r.text
    text = sent(fake)
    assert not named(text), text
    assert "the person had a hard week." in text

    routine = {"week": {d: {"am": "away", "pm": "away"} for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")},
               "away_from": None, "away_to": None, "bedtime": None, "wake": None, "bedtime_free": None,
               "wake_free": None, "devices": [], "note": ""}
    fake = FakeClaude(routine)
    lea = client(portal, "lea", "pw-lea", fake)
    r = lea.post("/api/profiles/p7k3m2/setup-suggestion", json={"kind": "routine", "text": "I'm Lea, school Mon-Fri"})
    assert r.status_code == 200, r.text
    assert not named(sent(fake)) and "I'm the person, school Mon-Fri" in sent(fake)


def test_a_routine_note_that_names_the_person_so_is_kept(portal):
    """A parent describes the week with the name; the model writes the fact about "the person" (it never saw the
    name), and the note keeps it: only the model's reasoning is dropped (setup_assist.clean_note)."""
    routine = {"week": {d: {"am": "away", "pm": "away"} for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")},
               "away_from": None, "away_to": None, "bedtime": None, "wake": None, "bedtime_free": None,
               "wake_free": None, "devices": [],
               "note": "The person works night shifts on Fridays. The person did not say when they wake up."}
    fake = FakeClaude(routine)
    dad = client(portal, "dad", "pw-dad", fake)
    r = dad.post("/api/profiles/p7k3m2/setup-suggestion",
                 json={"kind": "routine", "text": "Lea works night shifts on Fridays."})
    assert r.status_code == 200, r.text
    assert not named(sent(fake)) and "the person works night shifts on Fridays." in sent(fake)
    assert r.json()["routine"]["note"] == "The person works night shifts on Fridays."


@pytest.mark.parametrize("name, text, expected", [
    ("Lea M.", "Lea M. was tired, lea m slept, Lea's phone, LEA", "the person was tired, the person slept, "
                                                                  "the person's phone, the person"),
    ("Lea M.", "Leandra and Lea Meier; please lean on it", "Leandra and the person Meier; please lean on it"),
    ("Anna-Lena B.", "Anna-Lena, Anna and Lena", "the person, the person and the person"),
    ("May K.", "In May, may we ask May K.? may k", "In May, may we ask the person? the person"),
    ("Lea M.", "lea slept late; lEA; lea's phone", "the person slept late; the person; the person's phone"),
    ("Anna-Lena B.", "anna-lena, anna and lena", "the person, the person and the person"),
    ("Will B.", "Will will come; WILL", "the person will come; the person"),
    ("Max B.", "max 2 hours; Max slept", "max 2 hours; the person slept"),
    ("Will", "will Will", "will the person"),
    ("May", "May came in may", "the person came in may"),
    ("April-Rose", "April-Rose came in April and rose early; Rose", "the person came in April and rose early; the person"),
    ("Élodie R.", "élodie and ÉLODIE", "the person and the person"),
    # short month and day names: the name, but not in a date or a range of days (Alex's approval of PR 98)
    ("Jan B.", "seit Jan 5, am 5. Jan, Jan. 2027, Jan-Mar, jan 3", "seit Jan 5, am 5. Jan, Jan. 2027, Jan-Mar, jan 3"),
    ("Jan B.", "Talked with Jan, jan slept late; JAN. Jan B. since Jan 5",
     "Talked with the person, the person slept late; the person. the person since Jan 5"),
    ("Jan", "Jan came on Jan 5", "the person came on Jan 5"),
    ("Jan-Erik B.", "Jan-Erik and Jan, since Jan 5", "the person and the person, since Jan 5"),
    ("Sam R.", "sam. 5 janv., Sam slept, sam too", "sam. 5 janv., the person slept, the person too"),
    ("Thu N.", "Thu slept; Thu 9:00", "the person slept; Thu 9:00"),
    ("Lan Do", "I do it, Do came, Do 5.1., Mo-Do", "I do it, the person came, Do 5.1., Mo-Do"),
    ("So Y.", "Sa/So frei, so what, So kam", "Sa/So frei, so what, the person kam"),
    ("Sun L.", "the sun; Sun came; Sat/Sun", "the sun; the person came; Sat/Sun"),
    ("M.", "M. was here", "the person was here"),
    ("", "Lea", "Lea"),
])
def test_without_name(name, text, expected):
    assert assistant.without_name(text, name) == expected


def test_without_name_keeps_keys_and_shapes():
    ctx = {"Lea": ["Lea", ("Lea", 1)], "n": 2, "x": None}
    assert assistant.without_name(ctx, "Lea M.") == {"Lea": ["the person", ("the person", 1)], "n": 2, "x": None}


def test_only_the_free_text_of_the_context_loses_the_name():
    """The portal's own text stays: "HBO Max" in the services, "May" in a generated note (review of PR 98)."""
    ctx = {"who": "the person", "services": {"top": ["HBO Max"]}, "today": "2026-05-04",
           "unscored_criteria": {"note": "Max of 3 since May"},
           "routine_stated_by_the_person": {"week": {"mon": "away"}, "devices": ["Max's iPhone"], "note": "max 2 h; Max"},
           "away_periods": [{"from": "2026-05-01", "to": "2026-05-02", "reason": "Max at camp in May"}],
           "care_plan_by_clinicians": {"purpose": "assessment", "history": "Max B. since May", "concerns": "max",
                                       "treatment": None, "criteria_in_focus": ["C4"]},
           "notes_by_clinicians_and_parents": [{"date": "2026-05-03", "text": "MAX watched HBO"}]}
    out = assistant.context_without_name(ctx, "Max B.")
    assert out == {**ctx,
                   "routine_stated_by_the_person": {"week": {"mon": "away"}, "devices": ["the person's iPhone"],
                                                    "note": "max 2 h; the person"},
                   "away_periods": [{"from": "2026-05-01", "to": "2026-05-02", "reason": "the person at camp in May"}],
                   "care_plan_by_clinicians": {**ctx["care_plan_by_clinicians"], "history": "the person since May"},
                   "notes_by_clinicians_and_parents": [{"date": "2026-05-03", "text": "the person watched HBO"}]}
    assert assistant.context_without_name(ctx, "") is ctx


def test_the_name_goes_from_the_questions_and_the_routine_only():
    msgs = [{"role": "user", "content": "Did Max sleep?"}, {"role": "assistant", "content": "HBO Max until 2am."},
            {"role": "user", "content": "And max?"}]
    assert assistant.questions_without_name(msgs, "Max B.") == [
        {"role": "user", "content": "Did the person sleep?"}, msgs[1], {"role": "user", "content": "And max?"}]
    routine = {"week": {"mon": {"am": "away"}}, "bedtime": "23:00", "note": "Lea trains",
               "devices": [{"id": "d1", "name": "lea's laptop", "kind": "laptop", "shared": False}]}
    assert assistant.routine_without_name(routine, "Lea M.") == {
        **routine, "note": "the person trains",
        "devices": [{"id": "d1", "name": "the person's laptop", "kind": "laptop", "shared": False}]}
    assert assistant.routine_without_name(None, "Lea M.") is None


def test_a_note_about_jan_keeps_the_dates(portal):
    """Jan is the name where it stands as one and a month in a date: "seit Jan 5" stays (Alex's approval of PR 98)."""
    ProfileStore(portal).upsert(Profile("pjan01", "Jan B.", DS, all_devices=True))
    fake = FakeClaude()
    doc = client(portal, "doc", "pw-doc", fake)
    r = doc.post("/api/profiles/pjan01/notes", json={"date": "2026-11-08", "text": "Jan schläft seit Jan 5 schlecht."})
    assert r.status_code == 200, r.text
    r = doc.post("/api/profiles/pjan01/assistant",
                 json={"messages": [{"role": "user", "content": "How did jan sleep since 5. Jan?"}]})
    assert r.status_code == 200, r.text
    data = json.loads(fake.calls[-1]["system"][-1]["text"].split("\n", 1)[1].rsplit("\n", 1)[0])
    assert data["notes_by_clinicians_and_parents"][0]["text"] == "the person schläft seit Jan 5 schlecht."
    assert fake.calls[-1]["messages"][-1]["content"].endswith("How did the person sleep since 5. Jan?")


def test_every_free_text_field_is_in_the_context(portal):
    """FREE_TEXT_FIELDS names keys build_context really writes: a renamed key would let the name through."""
    fake = FakeClaude()
    doc, _ = fill_in_the_name_everywhere(portal, fake)
    r = doc.post("/api/profiles/p7k3m2/assistant", json={"messages": [{"role": "user", "content": "Hi"}]})
    assert r.status_code == 200, r.text
    data = json.loads(fake.calls[-1]["system"][-1]["text"].split("\n", 1)[1].rsplit("\n", 1)[0])
    for key, fields in assistant.FREE_TEXT_FIELDS.items():
        v = data[key]
        for item in (v if isinstance(v, list) else [v]):
            assert set(fields) <= set(item), (key, fields)


# ---- users add --profiles ----

def cli(s, *args, stdin="a long password\n"):
    return subprocess.run([sys.executable, "-m", "cmn_frontend.users", "add", *args, "--password-stdin"],
                          env=cli_env(s), cwd=BACKEND, input=stdin, capture_output=True, text=True, timeout=120)


def test_an_empty_profile_list_stays_empty(portal):
    users = auth.UserStore(portal.home_dir)
    r = cli(portal, "nobody", "--role", "multi", "--profiles", "")
    assert r.returncode == 0 and "no profiles" in r.stdout, r.stderr
    assert users.get("nobody").profiles == []
    r = cli(portal, "comma", "--role", "multi", "--profiles", " , ")
    assert r.returncode == 0 and users.get("comma").profiles == []
    assert [p["id"] for p in client(portal, "nobody", "a long password", None).get("/api/profiles").json()] == []


def test_only_an_explicit_all_gives_everybody(portal):
    users = auth.UserStore(portal.home_dir)
    r = cli(portal, "missing", "--role", "multi")
    assert r.returncode != 0 and "--profiles is needed" in r.stderr and users.get("missing") is None
    for name, value in (("every", "all"), ("star", "*"), ("spaced", " all ")):
        r = cli(portal, name, "--role", "multi", "--profiles", value)
        assert r.returncode == 0, r.stderr
        assert users.get(name).profiles == ["*"]
    r = cli(portal, "some", "--role", "multi", "--profiles", "p7k3m2, ben2")
    assert r.returncode == 0 and users.get("some").profiles == ["p7k3m2", "ben2"]
