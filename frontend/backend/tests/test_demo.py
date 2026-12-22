"""The demo portal's snapshot, its privacy check and the crisis patterns (process/DemoPortal.md, sections 3, 5, 7)."""

import importlib.util
import json
import os
import shutil
from pathlib import Path
from unittest import mock

import pytest

from cmn_frontend import assistant
from cmn_frontend.export import export_dataset
from cmn_frontend.settings import REPO_ROOT
from fixtures import DS, make_run

DEMO = REPO_ROOT / "frontend" / "demo"


def load(name):
    spec = importlib.util.spec_from_file_location(f"demo_{name}", DEMO / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


snapshot, check, crisis = load("snapshot"), load("check_snapshot"), load("crisis_export")


# ---- crisis help (section 5) ----

def test_crisis_patterns_file_is_up_to_date():
    """frontend/shared/crisis_patterns.json is what crisis_export.py makes from assistant.py today."""
    assert json.loads(crisis.OUT.read_text()) == crisis.build(), "run frontend/demo/crisis_export.py"


def test_crisis_cases_hold_in_python_and_cover_the_umlaut_gaps():
    data = crisis.build()
    for c in data["cases"]:
        assert bool(assistant.SELF_HARM_RE.search(c["q"])) == c["self_harm"]
    hits = {c["q"] for c in data["cases"] if c["self_harm"]}
    assert {"Ich will für immer sterben", "ich möchte schön sterben"} <= hits    # failed with the copied pattern
    assert "this is killing me" not in hits


def test_rewrite_for_javascript():
    assert crisis.to_js(r"\bend\b") == f"{crisis.BOUNDARY}end{crisis.BOUNDARY}"
    assert crisis.to_js(r"suicid\w*") == f"suicid{crisis.WORD}*"
    assert crisis.to_js(r"a\.b\\w") == r"a\.b\\w"                   # escaped backslash and dot stay
    for bad in (r"\Wx", r"\Bx", r"[\w-]", r"(?P<n>x)", r"(?i)x"):
        with pytest.raises(crisis.Unsupported):
            crisis.to_js(bad)


# ---- snapshot (section 3) ----

def test_blank_paths_and_persona_devices():
    body = {"fasl_config_path": "/Users/someone/OneDrive/x.json", "n": 3, "a": ["/opt/cmn/x", "ok", "/api/me"],
            "home": "see /data/me"}
    assert snapshot.blank_paths(body, "/data/me") == {"fasl_config_path": "", "n": 3, "a": ["", "ok", "/api/me"],
                                                     "home": ""}
    devices = [{"ip": "10.42.1.21"}, {"ip": "192.168.18.7"}, {"ip": "10.43.0.10"}]
    ips = {"gw_insomnia_a": {"10.42.1.21"}}
    assert snapshot.only_persona_devices("/api/sources/gw_insomnia_a/devices", devices, ips) == [{"ip": "10.42.1.21"}]
    assert snapshot.only_persona_devices("/api/profiles", devices, ips) == devices
    assert snapshot.file_for("/api/profiles/ben/days/2026-11-08") == "profiles/ben/days/2026-11-08.json"
    with pytest.raises(ValueError):
        snapshot.file_for("/api/../etc/passwd")


@pytest.fixture(scope="module")
def demo_data(tmp_path_factory):
    """The synthetic run of fixtures.py under the three persona datasets' names, exported. Returns the data folder
    and its last day."""
    tmp = tmp_path_factory.mktemp("demo")
    s = make_run(tmp / "src")
    data = tmp / "cmn-data"
    for ds in snapshot.DATASETS.values():
        (data / "processed_parquet" / ds).mkdir(parents=True)
        for p in (s.processed_dir / DS).glob("*.parquet"):
            shutil.copy2(p, data / "processed_parquet" / ds / p.name.replace(DS, ds))
        (data / "run").mkdir(exist_ok=True)
        shutil.copy2(s.run_dir / f"{DS}.csv", data / "run" / f"{ds}.csv")
    from dataclasses import replace
    es = replace(s, processed_dir=data / "processed_parquet", run_dir=data / "run", cache_dir=data / "frontend_cache",
                 devices_csv=REPO_ROOT / "traffic-runner" / "config" / "devices.csv")
    for ds in snapshot.DATASETS.values():
        export_dataset(ds, es)
    last = max(f.stem for f in (data / "frontend_cache").glob("*/*.json") if snapshot.DAY_FILE.match(f.name))
    return data, last


@pytest.fixture(scope="module")
def snap(demo_data, tmp_path_factory):
    data, last = demo_data
    tmp = tmp_path_factory.mktemp("snap")
    out = tmp / "out"
    with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-test", "CMN_ASSISTANT": "1"}):
        summary = snapshot.snapshot(data, out, log=lambda _: None, last_day=last, recordings=tmp / "none")
        assert "ANTHROPIC_API_KEY" not in os.environ          # left out while the API ran
    return out, summary


def test_snapshot_covers_every_login_with_the_expected_status(snap):
    out, summary = snap
    assert set(summary) == {"demo-clinician", "ben", "maria", "carl"}
    doc = json.loads((out / "demo-clinician" / "manifest.json").read_text())
    ben = json.loads((out / "ben" / "manifest.json").read_text())
    for path in ("/api/me", "/api/config", "/api/profiles", "/api/norms", "/api/notify", "/api/sources",
                 "/api/sites/help-review", "/api/profiles/maria", "/api/profiles/maria/care/suggestions",
                 "/api/profiles/maria/logins"):
        assert doc[f"GET {path}"]["status"] == 200, path
    for path in ("/api/norms", "/api/wearables", "/api/notify"):
        assert ben[f"GET {path}"]["status"] == 403, path
    assert not any("/maria" in k for k in ben)                 # Ben's login sees only Ben
    assert not any(k.endswith("/logins") for k in ben)          # the care plan's Login is for clinicians
    days = [k for k in doc if k.startswith("GET /api/profiles/ben/days/")]
    assert days and all((out / "demo-clinician" / doc[k]["file"]).exists() for k in days)
    assert json.loads((out / "logins.json").read_text())["demo-clinician"]["role"] == "multi"


def test_snapshot_has_the_seed_and_blanks_paths(snap):
    out, _ = snap
    tl = json.loads((out / "demo-clinician" / "profiles" / "maria.json").read_text())
    assert tl["care"]["clinical"]["purpose"] == "treatment"
    assert any("Safety plan" in n["text"] for n in tl["notes"])
    person = json.loads((out / "maria" / "profiles" / "maria.json").read_text())
    assert person["care"]["clinical"] is None and person["care"]["routine"]
    assert json.loads((out / "demo-clinician" / "config.json").read_text())["fasl_config_path"] == ""


def test_snapshot_passes_the_privacy_check(snap):
    out, _ = snap
    assert check.check(out) == []


def test_privacy_check_finds_leaks(snap, tmp_path):
    out = tmp_path / "data"
    shutil.copytree(snap[0], out)
    f = out / "maria" / "profiles" / "maria.json"
    body = json.loads(f.read_text())
    body["leak"] = ["100.64.0.1", "02:00:0a:2a:01:1f", "/Users/someone/x", "gw_real_person", "sk-ant-abc",
                    "cmn-gateway.tail1234.ts.net"]
    body["persona"]["condition"] = "Major depressive disorder"
    f.write_text(json.dumps(body))
    problems = "\n".join(check.check(out))
    for what in ("100.64.0.1", "MAC address", "file path", "gw_real_person", "key-like", "tailnet",
                 "'condition' filled", "Major depressive"):
        assert what in problems, what


def test_snapshot_ends_on_the_last_day_and_stops_when_the_data_ends_earlier(demo_data, tmp_path):
    data, last = demo_data
    days = sorted({f.stem for f in (data / "frontend_cache").glob("*/*.json")})
    cut = days[-2]
    s = snapshot.build_settings(data, tmp_path / "a", cut)
    assert max(f.stem for f in s.cache_dir.glob("*/*.json")) == cut
    with pytest.raises(SystemExit, match="end on " + last):
        snapshot.build_settings(data, tmp_path / "b", "2099-01-01")


def test_snapshot_stops_on_answers_recorded_on_other_data(demo_data, tmp_path):
    data, last = demo_data
    fp = snapshot.fingerprint_for(data, last)
    assert snapshot.fingerprint_for(data, last) == fp                       # the same on every run
    assert all(len(v["timeline"]) == 16 for v in fp.values())
    recs = tmp_path / "rec"
    recs.mkdir()
    (recs / "ben.json").write_text(json.dumps({"data": fp, "answers": [{"text": "ok"}]}))
    out = tmp_path / "out"
    snapshot.snapshot(data, out, log=lambda _: None, last_day=last, recordings=recs)
    assert json.loads((out / "ben" / "assistant.json").read_text()) == {"answers": [{"text": "ok"}]}   # no "data"
    assert set(fp) == {"ben", "maria", "carl"}
    earlier = sorted({f.stem for f in (data / "frontend_cache").glob("*/*.json")})[-2]
    with pytest.raises(SystemExit, match="recorded on other data"):    # one day less: other answers
        snapshot.snapshot(data, tmp_path / "out2", log=lambda _: None, last_day=earlier, recordings=recs)
    assert not (tmp_path / "out2").exists()
    (recs / "ben.json").write_text(json.dumps({"answers": [{"text": "old"}]}))     # made before the fingerprint
    with pytest.raises(SystemExit, match="no data noted"):
        snapshot.snapshot(data, tmp_path / "out3", log=lambda _: None, last_day=last, recordings=recs)


def test_fingerprint_ignores_a_recompute_but_not_a_changed_value(demo_data, tmp_path):
    """A recompute that only changes when and with which code a record was made keeps the fingerprint; a changed
    value does not, and the message names the persona and the day (review of PR 99)."""
    data, last = demo_data
    s = snapshot.build_settings(data, tmp_path / "w", last)
    before = snapshot.data_fingerprint(s)
    f = s.cache_dir / snapshot.DATASETS["maria"] / f"{last}.json"
    rec = json.loads(f.read_text())
    rec.update(computed_at="2099-01-01T00:00:00+00:00", code_version="new", seconds=1.0, recorded_slots=[1, 2],
               own_slots=[3])
    rec.setdefault("activity", {})["orgs_version"] = "new"
    f.write_text(json.dumps(rec, indent=2))                    # also another layout of the same JSON
    assert snapshot.data_fingerprint(s) == before
    rec["packets_kept"] = (rec.get("packets_kept") or 0) + 1
    f.write_text(json.dumps(rec))
    after = snapshot.data_fingerprint(s)
    assert after["ben"] == before["ben"] and after["maria"] != before["maria"]
    assert snapshot.fingerprint_differences(before, after) == [f"maria: changed on 1 day ({last})"]
    recs = tmp_path / "rec"
    recs.mkdir()
    (recs / "maria.json").write_text(json.dumps({"data": before, "answers": []}))
    with pytest.raises(SystemExit, match=f"maria: changed on 1 day \\({last}\\)"):
        snapshot.check_recording(recs / "maria.json", after)


def test_timeline_part_changes_with_a_complete_day_or_a_flag_but_not_with_timestamps():
    """The fingerprint's timeline part follows what the API derives from unchanged day records (review of PR 99)."""
    tl = {"days": [{"date": "2026-11-22", "phase": "current", "complete": False, "L": {"C1": 0.05},
                    "computed_at": "a", "night_recorded": "ok"}],
          "gate": {"phases": {}}, "observed": {"flags": [{"id": "x", "days": ["2026-11-21"]}]}, "criteria": {}}
    base = snapshot.timeline_part(tl)
    tl["days"][0].update(computed_at="b", night_recorded="partial")
    assert snapshot.timeline_part(tl) == base
    tl["days"][0]["complete"] = True
    assert snapshot.timeline_part(tl) != base
    tl["days"][0]["complete"] = False
    tl["observed"]["flags"][0]["days"].append("2026-11-22")
    assert snapshot.timeline_part(tl) != base


# ---- assistant recording (section 5) ----

def test_recorder_asks_what_the_panel_sends():
    """record_assistant.py copies the panel's questions; the replay only matches when they are the same."""
    rec = load("record_assistant")
    web = REPO_ROOT / "frontend" / "web" / "src" / "components"
    panel = (web / "Assistant.tsx").read_text()
    for q in rec.SUGGEST_CLINICIAN + rec.SUGGEST_PERSON:
        assert f'"{q}"' in panel, q
    for w in rec.FOLLOW_UPS:
        assert f'= "{w}"' in panel, w
    overview = (web / "Overview.tsx").read_text()
    asked = rec.explain_question({"title": "T", "basis": "usual"}) + rec.explain_question({"title": "T", "sensitive": True})
    for part in ("which days and values led to it, against which range, and what else could explain it",
                 "on which days, how many visits and at what times, which sites, and what else"):
        assert part in overview and part in asked, part
    assert rec.explain_question({"title": "Later nights", "basis": "reference"}).startswith(
        'Explain the flag "Later nights" (compared with the typical range): ')


class FakeAssistant:
    """The assistant endpoint as v3 answers it: 200, the text, RECORD_SEP, the sources record."""

    def __init__(self, texts):
        self.texts, self.sent = list(texts), []

    def post(self, url, json):
        self.sent.append(json)
        text = self.texts.pop(0)
        return mock.Mock(status_code=200, text=text + "\x1e" + '{"items": [], "sig": "s1"}')


def test_recorder_keeps_the_signature_for_follow_ups():
    """The saved copy drops the signature; the follow-up still sends the original with it (else v3 replaces the
    earlier answer with FORGED_ANSWER)."""
    rec = load("record_assistant")
    first = rec.ask_until_ok(FakeAssistant(["The answer."]), "ben", [], None)
    assert rec.saved_sources(first[1]) == {"items": []}
    assert first[1]["sig"] == "s1"
    msgs = rec.followup_messages("What drives the recent likelihoods?", first, "Shorter")
    assert msgs[1] == {"role": "assistant", "content": "The answer.", "sig": "s1"}
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"] and msgs[2]["content"] == "Shorter"


@pytest.mark.parametrize("error", ["(The assistant is busy. Please try again in a minute.)",
                                   "(The assistant failed: 529.)", "Part of it\n\n(The answer was cut off.)",
                                   "\n\n(The assistant could not answer this question.)",
                                   "(The assistant could not reach the Anthropic API.)"])
def test_recorder_retries_answers_with_v3_error_text(error):
    rec = load("record_assistant")
    waits = []
    fake = FakeAssistant([error, "Good answer."])
    assert rec.ask_until_ok(fake, "ben", [], None, sleep=waits.append, log=lambda _: None)[0] == "Good answer."
    assert len(fake.sent) == 2 and waits == [rec.RETRY_WAIT_S]
    assert rec.ask_until_ok(FakeAssistant([error] * 3), "ben", [], None, sleep=lambda _: None, log=lambda _: None) is None


def test_recorder_stops_without_credentials_and_keeps_older_answers():
    rec = load("record_assistant")
    with pytest.raises(SystemExit):
        rec.ask_until_ok(FakeAssistant(["(The assistant is not set up: no valid Anthropic credentials on the server.)"]),
                         "ben", [], None, sleep=lambda _: None, log=lambda _: None)
    old = [{"profile": "ben", "kind": "starter", "question": "A", "text": "old A"},
           {"profile": "ben", "kind": "starter", "question": "B", "text": "old B"}]
    new = [{"profile": "ben", "kind": "starter", "question": "B", "text": "new B"}]
    assert {a["question"]: a["text"] for a in rec.merge(old, new)} == {"A": "old A", "B": "new B"}
    out = [{"profile": "ben", "kind": "starter", "question": q, "why": "wrong day"} for q in ("B", "C")]
    assert [q["question"] for q in rec.still_left_out(out, new)] == ["C"]


def test_recorder_saves_after_each_answer_and_drops_answers_on_other_data(tmp_path):
    rec = load("record_assistant")
    path = tmp_path / "ben.json"
    a = {"profile": "ben", "kind": "starter", "question": "A", "text": "a"}
    b = {"profile": "ben", "kind": "starter", "question": "B", "text": "b"}
    path.write_text(json.dumps({"data": {"ben": 1}, "answers": [a], "left_out": [{**b, "why": "x"}]}))
    rec.save(path, [b], {"model": "m", "data": {"ben": 1}})
    saved = json.loads(path.read_text())
    assert [x["question"] for x in saved["answers"]] == ["A", "B"] and "left_out" not in saved
    rec.save(path, [b], {"model": "m", "data": {"ben": 2}})
    assert [x["question"] for x in json.loads(path.read_text())["answers"]] == ["B"]


def test_recorder_only_asks_the_named_questions_and_their_follow_ups():
    rec = load("record_assistant")
    first = rec.SUGGEST_PERSON[0]
    qs = [{"profile": "maria", **q} for q in rec.questions("maria", "single", "maria", {}, {})]
    assert [rec.selector("maria", q) for q in rec.chosen(["maria:maria:starter:Which days stood out?"], "maria", qs)] \
        == ["maria:maria:starter:Which days stood out?"]
    again = rec.chosen([f"maria:maria:starter:{first}"], "maria", qs)
    assert [(q["kind"], q["question"]) for q in again] == [("starter", first), ("followup", "Shorter"),
                                                          ("followup", "More detail")]
    with pytest.raises(SystemExit):
        rec.chosen(["maria:maria:followup:Shorter"], "maria", qs)
    assert rec.chosen([], "maria", qs) == qs
