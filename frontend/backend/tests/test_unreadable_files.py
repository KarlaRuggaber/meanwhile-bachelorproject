"""A store file that exists but cannot be read is an error, never an empty store (jsonfile.py).

The stores read the whole file, change one entry and write it all back. Read as empty, one trailing comma after a
hand edit of profiles.json, then any save, and only the saved person was left (review of the registration proposal,
PR 88, section 3.8). For each store: with a broken file every read and every write fails with an error that names
the file, and the file stays byte for byte as it was. A missing file is the store's empty start, as before.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from cmn_frontend import auth, care, notify, sites
from cmn_frontend.assistant import AssistantConfig
from cmn_frontend.api import create_app
from cmn_frontend.consent import CONSENT_VERSION, ConsentStore
from cmn_frontend.invites import InviteStore
from cmn_frontend.jsonfile import UnreadableFile, read_json
from cmn_frontend.notes import NoteStore
from cmn_frontend.profiles import Profile, ProfileStore
from cmn_frontend.site_classifier import model_config

from fixtures import DS, make_run
from test_wearables import NOW, FakeGoogle, connect, point, service

# the case from the review: a person removed by hand, the comma before them left behind
PROFILES_COMMA = ('{"profiles": [\n'
                  ' {"id": "ben", "name": "Ben", "source": "gw_insomnia_a", "persona": "gw_insomnia_a"},\n'
                  ' {"id": "maria", "name": "Maria", "source": "gw_mdd_suicidality_a", "persona": "gw_mdd_suicidality_a"},\n'
                  ']}\n')


def broken(path, text: str) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path.read_bytes()


def fails(path, *calls) -> None:
    """Every call raises UnreadableFile for this file."""
    for call in calls:
        with pytest.raises(UnreadableFile, match=path.name) as e:
            call()
        assert e.value.path == path


def unchanged(path, before: bytes) -> None:
    assert path.read_bytes() == before
    assert not list(path.parent.glob(".tmp-*"))         # no half-written copy next to it either


# ---- the reader ----

@pytest.mark.parametrize("raw, reason", [
    (b'{"a": 1,}', "not valid JSON"),
    (b"", "not valid JSON"),
    (b"[1, 2]", "expected a JSON object at the top, found array"),
    (b"null", "found null"),
    (b"\xff\xfe{}", "not UTF-8"),
])
def test_reader_names_the_file_and_the_reason(tmp_path, raw, reason):
    p = tmp_path / "x.json"
    p.write_bytes(raw)
    with pytest.raises(UnreadableFile) as e:
        read_json(p, missing={})
    assert reason in str(e.value) and str(p) in str(e.value)
    assert e.value.public.startswith("x.json cannot be read") and str(tmp_path) not in e.value.public
    assert not isinstance(e.value, (ValueError, OSError))    # the API's 400s and "optional file" catches miss it


def test_reader_a_missing_file_is_the_default_and_a_folder_is_unreadable(tmp_path):
    assert read_json(tmp_path / "none.json", missing={"x": 1}) == {"x": 1}
    (tmp_path / "dir.json").mkdir()
    with pytest.raises(UnreadableFile, match="dir.json"):
        read_json(tmp_path / "dir.json")


def test_reader_names_a_file_with_its_folder_when_asked(tmp_path):
    (tmp_path / "state.json").write_text("{,}")
    with pytest.raises(UnreadableFile) as e:
        read_json(tmp_path / "state.json", name="wearables/state.json")
    assert e.value.public.startswith("wearables/state.json cannot be read") and e.value.path == tmp_path / "state.json"


# ---- profiles.json ----

@pytest.mark.parametrize("text", [
    PROFILES_COMMA,
    '{"profiles": [{"id": "ben", "name": "Ben"}]}',                      # a profile without its source
    '{"profiles": [{"id": "ben", "name": "Ben", "source": "x", "devices": [{"addr": "1"}]}]}',
    '{"profiles": ["ben"]}',
    '{"profile": []}',                                                   # misspelt: not an empty list
    '[{"id": "ben", "name": "Ben", "source": "gw_insomnia_a"}]',
    '',
])
def test_profiles_unreadable_file_is_never_written_over(tmp_path, text):
    store = ProfileStore(make_run(tmp_path))
    before = broken(store.path, text)
    fails(store.path,
          store.all, lambda: store.get("ben"),
          lambda: store.upsert(Profile("anna", "Anna", DS)), lambda: store.delete("ben"))
    unchanged(store.path, before)


def test_profiles_once_the_comma_is_fixed_a_save_keeps_everyone(tmp_path):
    store = ProfileStore(make_run(tmp_path))
    broken(store.path, PROFILES_COMMA)
    with pytest.raises(UnreadableFile):
        store.upsert(Profile("anna", "Anna", DS))
    store.path.write_text(PROFILES_COMMA.replace("},\n]", "}\n]"), encoding="utf-8")
    store.upsert(Profile("anna", "Anna", DS))
    assert [p.id for p in store.all()] == ["ben", "maria", "anna"]


def test_profiles_missing_file_starts_with_the_personas(tmp_path):
    s = make_run(tmp_path)
    (s.processed_dir / "gw_insomnia_a").mkdir()
    (s.processed_dir / "gw_insomnia_a" / "part.parquet").write_bytes(b"")
    store = ProfileStore(s)
    assert not store.path.exists()
    assert [(p.id, p.persona) for p in store.all()] == [("ben", "gw_insomnia_a")]
    assert json.loads(store.path.read_text())["profiles"][0]["id"] == "ben"      # written once, as before
    store.upsert(Profile("anna", "Anna", DS))
    assert [p.id for p in store.all()] == ["ben", "anna"]


# ---- users.json ----

@pytest.mark.parametrize("text", [
    '{"users": [\n {"username": "doc", "role": "multi", "profiles": ["*"], "password_hash": "x"},\n]}\n',
    '{"users": [{"username": "doc"}]}',                                  # a login without its role
    '{"users": [{"username": "doc", "role": "multi", "colour": "red"}]}',
    '{"users": {"doc": {}}}',
])
def test_users_unreadable_file_is_never_written_over(tmp_path, text):
    store = auth.UserStore(tmp_path)
    before = broken(store.path, text)
    fails(store.path,
          store.all, lambda: store.get("doc"), lambda: store.verify("doc", "pw"),
          lambda: store.add("anna", "pw", "single", ["ben"]), lambda: store.grant("doc", "ben"),
          lambda: store.set_password("doc", "pw2"), lambda: store.set_professional("doc", True),
          lambda: store.remove("doc"))
    unchanged(store.path, before)


def test_users_missing_file_has_no_logins(tmp_path):
    store = auth.UserStore(tmp_path)
    assert store.all() == [] and store.verify("doc", "pw") is None and not store.path.exists()
    store.add("doc", "pw", "multi", ["*"])
    assert [u.username for u in store.all()] == ["doc"]


# ---- care.json ----

@pytest.mark.parametrize("text", [
    '{"ben": {"away_periods": []},\n "maria": {"away_periods": []},\n}\n',
    '[]',
])
def test_care_unreadable_file_is_never_written_over(tmp_path, text):
    store = care.CareStore(tmp_path)
    before = broken(store.path, text)
    fails(store.path,
          lambda: store.get("ben"),
          lambda: store.set_routine("ben", {}, "doc", keep_links=False),
          lambda: store.set_routine("ben", {}, "ben", keep_links=True),
          lambda: store.set_away("ben", [], "doc"),
          lambda: store.set_clinical("ben", {}, "doc", [], []))
    unchanged(store.path, before)


def test_care_missing_file_is_empty(tmp_path):
    store = care.CareStore(tmp_path)
    got = store.get("ben")
    assert got["routine"] is None and got["away_periods"] == [] and not store.path.exists()
    store.set_away("ben", [{"from": "2026-12-01", "to": "2026-12-03"}], "doc")
    assert store.get("ben")["away_periods"][0]["to"] == "2026-12-03"


# ---- notes.json ----

def test_notes_unreadable_file_is_never_written_over(tmp_path):
    store = NoteStore(tmp_path)
    before = broken(store.path, '{"notes": {"ben": {}}, "seen": {},}')
    fails(store.path,
          lambda: store.notes("ben"), lambda: store.seen("ben"),
          lambda: store.add("ben", "2026-12-01", "exam week", "doc"), lambda: store.delete("ben", "abc"),
          lambda: store.mark_seen("ben", "later_nights", "2026-12-01", "doc"),
          lambda: store.unmark_seen("ben", "later_nights"))
    unchanged(store.path, before)


def test_notes_missing_file_is_empty(tmp_path):
    store = NoteStore(tmp_path)
    assert store.notes("ben") == [] and store.seen("ben") == {} and not store.path.exists()
    store.add("ben", "2026-12-01", "exam week", "doc")
    assert [n["text"] for n in store.notes("ben")] == ["exam week"]


# ---- notify.json and notify_state.json ----

class Outbox:
    configured = True

    def __init__(self):
        self.sent = []

    def send(self, to, subject, text):
        self.sent.append(to)


def _clinician(home):
    auth.UserStore(home).add("doc", "pw", "multi", ["*"], professional=True)


def test_notify_unreadable_settings_are_never_written_over(tmp_path):
    prefs = notify.PrefStore(tmp_path)
    before = broken(prefs.path, '{"users": {"doc": {"email": "doc@example.org"},}}')
    fails(prefs.path,
          lambda: prefs.get("doc"), lambda: prefs.save("anna", notify.Prefs(email="anna@example.org")))
    _clinician(tmp_path)
    fails(prefs.path, notify.Notifier(SimpleNamespace(home_dir=tmp_path), sender=Outbox(),
                                      timeline=lambda p: {}).run)
    unchanged(prefs.path, before)


def test_notify_unreadable_state_is_never_written_over(tmp_path):
    _clinician(tmp_path)
    notify.PrefStore(tmp_path).save("doc", notify.Prefs(email="doc@example.org"))
    path = tmp_path / notify.STATE_FILE
    before = broken(path, '{"users": {"doc": {"notified": {}, "last_digest": null}}, "sent": [],}')
    n = notify.Notifier(SimpleNamespace(home_dir=tmp_path), sender=Outbox(), timeline=lambda p: {})
    fails(path, lambda: notify.last_sent(tmp_path, "doc"), n.run, lambda: n.run(dry_run=True), n.seed)
    unchanged(path, before)


def test_notify_a_store_file_behind_the_timeline_stops_the_run(tmp_path):
    """A broken care.json is everyone's: the run stops and says so, instead of skipping every person quietly."""
    home = tmp_path
    ProfileStore(SimpleNamespace(home_dir=home))._save([Profile("maria", "Maria", "gw_real_a")])
    _clinician(home)
    notify.PrefStore(home).save("doc", notify.Prefs(email="doc@example.org"))
    state = home / notify.STATE_FILE
    before = {"users": {"doc": {"notified": {}, "last_digest": None}}, "sent": []}
    state.write_text(json.dumps(before))

    def timeline(p):
        raise UnreadableFile(home / "care.json", "not valid JSON")
    with pytest.raises(UnreadableFile, match="care.json"):
        notify.Notifier(SimpleNamespace(home_dir=home), sender=Outbox(), timeline=timeline).run()
    assert json.loads(state.read_text()) == before      # saved again on the way out, nothing changed in it


def test_notify_missing_files_start_empty(tmp_path):
    assert notify.PrefStore(tmp_path).get("doc") == notify.Prefs()
    assert notify.last_sent(tmp_path, "doc") is None
    assert notify.Notifier(SimpleNamespace(home_dir=tmp_path), sender=Outbox(), timeline=lambda p: {}).run() == []
    assert json.loads((tmp_path / notify.STATE_FILE).read_text()) == {"sent": [], "users": {}}


def _two_clinicians(home):
    """doc sees maria, dr-one sees tom; both known to the notify state, digest at 07:00."""
    ProfileStore(SimpleNamespace(home_dir=home))._save([Profile("maria", "Maria", "gw_real_a"),
                                                        Profile("tom", "Tom", "gw_real_b")])
    users = auth.UserStore(home)
    users.add("doc", "pw", "multi", ["maria"], professional=True)
    users.add("dr-one", "pw", "multi", ["tom"], professional=True)
    for u in ("doc", "dr-one"):
        notify.PrefStore(home).save(u, notify.Prefs(email=f"{u}@example.org"))


def test_notify_a_run_that_stops_keeps_the_record_of_what_it_sent(tmp_path):
    """Alex on PR 90: a later person's unreadable file must not lose the record of a digest already sent, or the
    same digest goes out every hour until the file is fixed."""
    from test_notify import at, flag, timeline as with_flags
    _two_clinicians(tmp_path)
    state = tmp_path / notify.STATE_FILE
    state.write_text(json.dumps({"users": {u: {"notified": {}, "last_digest": None} for u in ("doc", "dr-one")},
                                 "sent": []}))

    def timeline(p):
        if p.id == "tom":
            raise UnreadableFile(tmp_path / "care.json", "not valid JSON")
        return with_flags([flag("later_nights", ["2026-12-02"])])
    outbox = Outbox()
    for _ in range(2):                                  # two hourly runs while care.json stays broken
        with pytest.raises(UnreadableFile, match="care.json"):
            notify.Notifier(SimpleNamespace(home_dir=tmp_path), sender=outbox, now=at(9), timeline=timeline,
                            log=lambda _: None).run()
    assert outbox.sent == ["doc@example.org"]           # once, not every hour
    saved = json.loads(state.read_text())
    assert saved["users"]["doc"] == {"notified": {"maria": {"later_nights": "2026-12-02"}}, "last_digest": "2026-12-03"}
    assert saved["users"]["dr-one"] == {"notified": {}, "last_digest": None} and len(saved["sent"]) == 1


def test_notify_a_failing_save_does_not_hide_why_the_run_stopped(tmp_path, monkeypatch):
    """Alex on PR 90: a full disk while saving on the way out must not replace the error that names the file."""
    from test_notify import at
    _two_clinicians(tmp_path)

    def timeline(p):
        raise UnreadableFile(tmp_path / "care.json", "not valid JSON")

    def full(path, data):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(notify, "_write_json", full)
    logged: list[str] = []
    with pytest.raises(UnreadableFile, match="care.json"):
        notify.Notifier(SimpleNamespace(home_dir=tmp_path), sender=Outbox(), now=at(9), timeline=timeline,
                        log=logged.append).run()
    assert logged == ["notify state not saved (OSError: [Errno 28] No space left on device)"]


def test_notify_a_first_run_that_stops_leaves_no_empty_record(tmp_path):
    """An empty record would make the next run take the clinician as known with nothing notified yet, and send
    everything that is open."""
    from test_notify import at
    _two_clinicians(tmp_path)

    def timeline(p):
        raise UnreadableFile(tmp_path / "care.json", "not valid JSON")
    with pytest.raises(UnreadableFile):
        notify.Notifier(SimpleNamespace(home_dir=tmp_path), sender=Outbox(), now=at(9), timeline=timeline,
                        log=lambda _: None).run()
    assert json.loads((tmp_path / notify.STATE_FILE).read_text())["users"] == {}


# ---- wearables/state.json and tokens.json ----

def test_wearables_unreadable_state_is_never_written_over(tmp_path):
    g = FakeGoogle()
    w = service(tmp_path, g)
    connect(w)
    tokens = w.tokens_path.read_bytes()
    before = broken(w.state_path, '{"profiles": {"robin": {"status": "connected"},}}')
    fails(w.state_path,
          lambda: w.status("robin"), w.connected, lambda: w.agreed_to_research("robin"),
          lambda: w.start("anna", "anna", None, now=NOW), lambda: w.set_share("robin", {"assistant": True}),
          lambda: w.sync("robin", now=NOW), lambda: w.sync_all(now=NOW, out=lambda s: None),
          lambda: w.disconnect("robin"))
    unchanged(w.state_path, before)
    assert w.tokens_path.read_bytes() == tokens          # disconnect read both files before writing either
    assert g.revoked == [] and g.data_calls() == []      # and asked Google for nothing


def test_wearables_unreadable_tokens_are_never_written_over(tmp_path):
    g = FakeGoogle([point("2026-12-17", "2026-12-16T23:40:00Z", "2026-12-17T06:10:00Z")])
    w = service(tmp_path, g)
    connect(w)
    state = w.state_path.read_bytes()
    before = broken(w.tokens_path, '{"robin": {"refresh_token": "rt-1"},}')
    fails(w.tokens_path, lambda: w.sync("robin", now=NOW), lambda: w.disconnect("robin"))
    unchanged(w.tokens_path, before)
    assert w.state_path.read_bytes() == state and g.revoked == []


def test_wearables_a_broken_night_is_skipped_and_written_again_by_the_next_sync(tmp_path):
    """A night file holds only that night: reading it as missing loses nothing, and the sync repairs it."""
    g = FakeGoogle([point("2026-12-17", "2026-12-16T23:40:00Z", "2026-12-17T06:10:00Z")])
    w = service(tmp_path, g)
    connect(w)
    w.sync("robin", now=NOW)
    night = w.night_dir("robin") / "2026-12-17.json"
    night.write_text('{"date": "2026-12-17",}')
    assert w.nights("robin") == []
    w.sync("robin", since=date(2026, 12, 10), now=NOW)
    assert [n["date"] for n in w.nights("robin")] == ["2026-12-17"]


def test_wearables_missing_files_are_not_connected(tmp_path):
    w = service(tmp_path, FakeGoogle())
    assert w.status("robin")["status"] == "off" and w.connected() == []


# ---- assistant.json: every read fails too, so the provider never switches quietly ----

ASSISTANT_COMMA = ('{"enabled": true, "provider": "local", "models": {"local": "qwen3"},\n'
                   ' "api_keys": {"anthropic": "sk-ant-kept", "local": "lk"},\n}\n')


@pytest.mark.parametrize("text", [ASSISTANT_COMMA, '["local"]'])
def test_assistant_unreadable_file_is_never_written_over(tmp_path, monkeypatch, text):
    # the environment would switch the assistant on with Claude: a broken file must not fall back to it
    monkeypatch.setenv("CMN_ASSISTANT", "1")
    monkeypatch.setenv("CMN_ASSISTANT_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-env")
    cfg = AssistantConfig(tmp_path)
    before = broken(cfg.path, text)
    fails(cfg.path,
          cfg.load, cfg.public, lambda: cfg.local_key_for("http://localhost:11434/v1"),
          lambda: model_config(tmp_path, None, None), lambda: model_config(tmp_path, "local", None),
          lambda: cfg.save(True, "claude-sonnet-5-5", "sk-ant-new", provider="anthropic"),
          lambda: cfg.save(False, "qwen3", None))
    unchanged(cfg.path, before)


def test_assistant_missing_file_uses_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("CMN_ASSISTANT", "1")
    monkeypatch.setenv("CMN_ASSISTANT_PROVIDER", "local")
    cfg = AssistantConfig(tmp_path)
    assert cfg.load()["enabled"] and cfg.load()["provider"] == "local" and not cfg.path.exists()
    cfg.save(True, "qwen3", None)
    assert json.loads(cfg.path.read_text())["models"] == {"local": "qwen3"}


# ---- site_not_relevant.json: marking fails; the marks read on every page are left out with a warning ----

MARKS_COMMA = '{"hosts": {\n "psychologytoday.com": {"by": "doc", "at": "2026-12-03T10:00:00+00:00"},\n}}\n'


@pytest.mark.parametrize("text", [MARKS_COMMA, '{"hosts": ["psychologytoday.com"]}', '{"hosts": null}', "[]"])
def test_not_relevant_unreadable_file_is_never_written_over(tmp_path, text):
    store = sites.NotRelevantStore(tmp_path)
    before = broken(store.path, text)
    fails(store.path,
          store.load, lambda: store.add("example.org", "doc", frozenset()), lambda: store.remove("psychologytoday.com"))
    unchanged(store.path, before)


def _bump(path):
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))   # not_relevant() reads a changed file again


def test_not_relevant_uses_the_last_good_marks_while_the_file_is_broken(tmp_path, caplog):
    """Alex on PR 91: without the marks a dismissed crisis or self-harm site would count again, and the notify run
    (its own process, every hour) would mail the clinicians about it at once. The last good copy is on disk."""
    store = sites.NotRelevantStore(tmp_path)
    store.add("www.psychologytoday.com", "doc", frozenset())
    assert store.last_good() == store.load()                          # every save keeps the copy
    copy = store.copy_path.read_bytes()
    before = broken(store.path, MARKS_COMMA.replace("psychologytoday.com", "example.org"))
    with caplog.at_level(logging.WARNING, logger="cmn_frontend.sites"):
        assert sites.not_relevant(tmp_path) == frozenset({"psychologytoday.com"})
        assert sites.not_relevant(tmp_path) == frozenset({"psychologytoday.com"})   # the same file: warned once
    [warning] = [r.getMessage() for r in caplog.records]
    assert store.FILE in warning and f"the marks in {store.COPY} are used" in warning
    unchanged(store.path, before)
    assert store.copy_path.read_bytes() == copy                       # a broken file never becomes the copy
    store.path.write_text('{"hosts": {"example.org": {"by": "doc", "at": "2026-12-21T10:00:00+00:00"}}}', encoding="utf-8")
    _bump(store.path)
    assert sites.not_relevant(tmp_path) == frozenset({"example.org"})  # a fixed file is read again ...
    assert set(store.last_good()) == {"example.org"}                   # ... and is the copy from then on


def test_not_relevant_without_a_copy_counts_every_site_with_a_warning(tmp_path, caplog):
    path = tmp_path / sites.NotRelevantStore.FILE
    before = broken(path, MARKS_COMMA)
    with caplog.at_level(logging.WARNING, logger="cmn_frontend.sites"):
        assert sites.not_relevant(tmp_path) == frozenset()
    [warning] = [r.getMessage() for r in caplog.records]
    assert "There is no site_not_relevant.last-good.json either" in warning
    unchanged(path, before)
    assert not (tmp_path / sites.NotRelevantStore.COPY).exists()


def test_not_relevant_empty_object_clears_every_mark(tmp_path):
    """Alex on PR 91: {} is what someone writes by hand to clear every mark. It means no marks, as before, and the
    copy follows the hand edit, so a later broken file does not bring the old marks back."""
    store = sites.NotRelevantStore(tmp_path)
    store.add("www.psychologytoday.com", "doc", frozenset())
    assert sites.not_relevant(tmp_path) == frozenset({"psychologytoday.com"})
    store.path.write_text("{}", encoding="utf-8")
    _bump(store.path)
    assert store.load() == {} and sites.not_relevant(tmp_path) == frozenset()
    assert store.last_good() == {}
    store.add("example.org", "doc", frozenset())                       # marking works on it
    assert set(store.load()) == {"example.org"}


def test_not_relevant_reading_writes_no_copy_while_the_marks_stay_the_same(tmp_path, monkeypatch, caplog):
    store = sites.NotRelevantStore(tmp_path)
    store.add("www.psychologytoday.com", "doc", frozenset())
    sites.not_relevant(tmp_path)
    written: list = []
    monkeypatch.setattr(sites.NotRelevantStore, "_write", lambda self, path, hosts: written.append(path))
    _bump(store.path)
    assert sites.not_relevant(tmp_path) == frozenset({"psychologytoday.com"}) and written == []

    def full(self, path, hosts):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(sites.NotRelevantStore, "_write", full)
    store.copy_path.unlink()
    _bump(store.path)
    with caplog.at_level(logging.WARNING, logger="cmn_frontend.sites"):
        assert sites.not_relevant(tmp_path) == frozenset({"psychologytoday.com"})   # the pages still get the marks
    assert any("No space left on device" in m for m in caplog.messages)


def test_not_relevant_missing_file_has_no_marks(tmp_path):
    store = sites.NotRelevantStore(tmp_path)
    assert store.load() == {} and sites.not_relevant(tmp_path) == frozenset()
    store.add("www.psychologytoday.com", "doc", frozenset())
    assert set(store.load()) == {"psychologytoday.com"}


# ---- the API: a 500 that names the file, not an empty list ----

@pytest.fixture
def portal(tmp_path):
    s = make_run(tmp_path)
    ProfileStore(s).upsert(Profile("tester", "Tester", DS))
    auth.UserStore(s.home_dir).add("doc", "pw-doc", "multi", ["*"])
    return s


def _login(s):
    c = TestClient(create_app(s))
    assert c.post("/api/login", json={"username": "doc", "password": "pw-doc"}).status_code == 200
    return c


def _names(r, name, home):
    assert r.status_code == 500, r.text
    detail = r.json()["detail"]
    assert detail.startswith(f"{name} cannot be read") and str(home) not in detail
    return detail


def test_api_unreadable_profiles(portal):
    c = _login(portal)
    path = portal.home_dir / "profiles.json"
    before = broken(path, PROFILES_COMMA)
    _names(c.get("/api/profiles"), "profiles.json", portal.home_dir)
    _names(c.put("/api/profiles/anna", json={"name": "Anna", "source": DS}), "profiles.json", portal.home_dir)
    _names(c.delete("/api/profiles/ben"), "profiles.json", portal.home_dir)
    unchanged(path, before)


def test_api_unreadable_users(portal):
    c = _login(portal)
    path = portal.home_dir / "users.json"
    before = broken(path, '{"users": [],}')
    _names(c.get("/api/me"), "users.json", portal.home_dir)
    _names(TestClient(create_app(portal)).post("/api/login", json={"username": "doc", "password": "pw-doc"}),
           "users.json", portal.home_dir)
    unchanged(path, before)


def test_api_health_answers_and_names_a_broken_users_file(portal):
    """Alex on PR 90: a 500 here reads as a dead server in switch-gateway.sh ("does not answer")."""
    c = TestClient(create_app(portal))
    assert c.get("/api/health").json()["has_users"] is True
    path = portal.home_dir / "users.json"
    before = broken(path, '{"users": [],}')
    r = c.get("/api/health")
    assert r.status_code == 200 and r.json()["ok"] and r.json()["has_users"] is None
    [problem] = r.json()["problems"]
    assert problem.startswith("users.json cannot be read") and str(portal.home_dir) not in problem
    unchanged(path, before)


def test_api_health_lists_every_file_that_cannot_be_read(portal):
    """Alex on PR 90 (second round): with a broken profiles.json logging in works but every person page fails,
    so health names it too, and every other store file, not only users.json."""
    c = TestClient(create_app(portal))
    assert c.get("/api/health").json()["problems"] == []
    files = {"profiles.json": '{"profiles": [],}', "care.json": "[1, 2]", "notes.json": "",
             "notify.json": "{", "notify_state.json": "null", "wearables/state.json": '{"profiles": {},}',
             "wearables/tokens.json": "[]", "assistant.json": '{"enabled": true,}', "site_not_relevant.json": "[]"}
    before = {name: broken(portal.home_dir / name, text) for name, text in files.items()}
    r = c.get("/api/health")
    assert r.status_code == 200 and r.json()["has_users"] is True
    assert sorted(p.split(" cannot be read")[0] for p in r.json()["problems"]) == sorted(files)
    for name, data in before.items():
        unchanged(portal.home_dir / name, data)


def test_api_health_writes_no_persona_defaults(portal):
    """A missing profiles.json is filled with the personas on the first real read, not by a health check."""
    c = TestClient(create_app(portal))
    path = portal.home_dir / "profiles.json"
    path.unlink(missing_ok=True)
    assert c.get("/api/health").json()["problems"] == []
    assert not path.exists()


def test_api_assistant_answers_without_an_unreadable_wearables_file_and_logs_it(portal, monkeypatch, caplog):
    """Alex on PR 90: wear.status() is read for every person, so stopping here would turn the assistant off for
    everybody, also those without a wearable, and protect no data. It answers without the wearable instead, and
    the log names the file (before, it only said "wearable context for the assistant")."""
    from cmn_frontend.export import export_dataset
    from test_portal import FakeClaude
    export_dataset(DS, portal)                          # the assistant needs the person's days
    for v in ("CMN_ASSISTANT_PROVIDER", "CMN_ASSISTANT_MODEL"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("CMN_ASSISTANT", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    fake = FakeClaude()
    c = TestClient(create_app(portal, llm_client=fake))
    assert c.post("/api/login", json={"username": "doc", "password": "pw-doc"}).status_code == 200
    path = portal.home_dir / "wearables" / "state.json"
    before = broken(path, '{"profiles": {},}')
    with caplog.at_level("ERROR", logger="cmn_frontend.api"):
        r = c.post("/api/profiles/tester/assistant", json={"messages": [{"role": "user", "content": "How did I sleep?"}]})
    assert r.status_code == 200 and len(fake.calls) == 1
    assert any("wearables/state.json cannot be read" in m for m in caplog.messages)
    unchanged(path, before)


def test_api_unreadable_care_and_notes(portal):
    c = _login(portal)
    care_path, notes_path = portal.home_dir / "care.json", portal.home_dir / "notes.json"
    care_before = broken(care_path, '{"tester": {},}')
    _names(c.put("/api/profiles/tester/care/away", json={"away_periods": []}), "care.json", portal.home_dir)
    unchanged(care_path, care_before)
    care_path.unlink()
    notes_before = broken(notes_path, '{"notes": {},}')
    _names(c.post("/api/profiles/tester/notes", json={"date": "2026-11-08", "text": "exam week"}),
           "notes.json", portal.home_dir)
    # the person list: not "nothing open" for everybody while the seen marks cannot be read
    _names(c.get("/api/profiles"), "notes.json", portal.home_dir)
    unchanged(notes_path, notes_before)


def test_api_unreadable_assistant_settings(portal):
    c = _login(portal)
    path = portal.home_dir / "assistant.json"
    before = broken(path, ASSISTANT_COMMA)
    _names(c.get("/api/assistant"), "assistant.json", portal.home_dir)
    _names(c.put("/api/assistant", json={"enabled": True, "model": "claude-sonnet-5-5", "api_key": "sk-ant-new",
                                         "provider": "anthropic"}), "assistant.json", portal.home_dir)
    _names(c.post("/api/profiles/tester/assistant", json={"messages": [{"role": "user", "content": "How was the week?"}]}),
           "assistant.json", portal.home_dir)
    unchanged(path, before)


def test_api_unreadable_not_relevant_marks(portal):
    auth.UserStore(portal.home_dir).set_professional("doc", True)
    c = _login(portal)
    path = portal.home_dir / sites.NotRelevantStore.FILE
    before = broken(path, MARKS_COMMA)
    _names(c.get("/api/sites/not-relevant"), sites.NotRelevantStore.FILE, portal.home_dir)
    _names(c.post("/api/sites/not-relevant", json={"host": "example.org"}), sites.NotRelevantStore.FILE,
           portal.home_dir)
    _names(c.delete("/api/sites/not-relevant/psychologytoday.com"), sites.NotRelevantStore.FILE, portal.home_dir)
    assert c.get("/api/profiles").status_code == 200       # the pages still work, without the marks
    unchanged(path, before)


# ---- invites.json and consent.json (registration PR 3) ----

INVITES_COMMA = ('{"invites": [\n {"id": "inv_1", "token_sha256": "x", "kind": "patient", "profile": "ben", "username": null,'
                 ' "created_by": "doc", "created_at": "2026-12-21T10:00:00Z", "expires_at": "2026-12-28T10:00:00Z"},\n]}\n')


@pytest.mark.parametrize("text", [INVITES_COMMA, '{"invites": [{"id": "inv_1"}]}', '{"invites": {}}', "[]"])
def test_invites_unreadable_file_is_never_written_over(tmp_path, text):
    store = InviteStore(tmp_path)
    before = broken(store.path, text)
    fails(store.path,
          store.all, lambda: store.get("inv_1"), lambda: store.find("x" * 43), lambda: store.for_profile("ben"),
          lambda: store.create("patient", "ben", "doc"), lambda: store.create("clinician", None, "(command line)"),
          lambda: store.revoke("inv_1"), lambda: store.revoke_open("ben"),
          lambda: store.use("x" * 43, lambda inv: "lea"))
    unchanged(store.path, before)


def test_invites_missing_file_has_none(tmp_path):
    store = InviteStore(tmp_path)
    assert store.all() == [] and store.find("x" * 43) is None and store.revoke_open("ben") == []
    assert not store.path.exists()
    inv, token, _ = store.create("patient", "ben", "doc")
    assert store.find(token) == inv


@pytest.mark.parametrize("text", ['{"entries": [{"kind": "guardian"},]}', '{"entries": {}}', '{"entries": [1]}', "[]"])
def test_consent_unreadable_file_is_never_written_over(tmp_path, text):
    store = ConsentStore(tmp_path)
    before = broken(store.path, text)
    fails(store.path,
          store.all, lambda: store.for_profile("ben"), lambda: store.participant("ben", "lea", "patient", 1),
          lambda: store.guardian("ben", "doc", "clinician"))
    unchanged(store.path, before)


def test_consent_missing_file_is_empty(tmp_path):
    store = ConsentStore(tmp_path)
    assert store.all() == [] and not store.path.exists()
    store.guardian("ben", "doc", "clinician")
    assert [e["kind"] for e in store.all()] == ["guardian"]


@pytest.fixture
def registration(tmp_path):
    """A clinician who added a person and made a patient invite."""
    s = make_run(tmp_path)
    ProfileStore(s).upsert(Profile("tester", "Tester", DS))
    auth.UserStore(s.home_dir).add("doc", "pw-doc", "multi", ["*"], professional=True)
    c = _login(s)
    pid = c.post("/api/profiles", json={"name": "Lea M."}).json()["id"]
    link = c.post(f"/api/profiles/{pid}/invites", json={"kind": "patient"}).json()["link"]
    return s, c, pid, link.split("#invite=")[1]


def _accept(s, token):
    return TestClient(create_app(s)).post("/api/invite/accept", json={
        "token": token, "username": "lea", "password": "a long password", "consent": True,
        "consent_version": CONSENT_VERSION})


def test_api_unreadable_invites(registration):
    s, c, pid, token = registration
    inv_id = InviteStore(s.home_dir).all()[0].id
    path = s.home_dir / "invites.json"
    before = broken(path, INVITES_COMMA)
    phone = TestClient(create_app(s))
    _names(phone.post("/api/invite/check", json={"token": token}), "invites.json", s.home_dir)
    _names(_accept(s, token), "invites.json", s.home_dir)
    _names(c.post(f"/api/profiles/{pid}/invites", json={"kind": "patient"}), "invites.json", s.home_dir)
    _names(c.get(f"/api/profiles/{pid}/invites"), "invites.json", s.home_dir)
    _names(c.delete(f"/api/invites/{inv_id}"), "invites.json", s.home_dir)
    _names(c.delete(f"/api/profiles/{pid}"), "invites.json", s.home_dir)
    unchanged(path, before)
    assert auth.UserStore(s.home_dir).get("lea") is None
    assert ProfileStore(s).get(pid) is not None                         # the person is not deleted either
    assert any(p.startswith("invites.json cannot be read") for p in c.get("/api/health").json()["problems"])


def test_api_unreadable_consent(registration):
    s, c, pid, token = registration
    path = s.home_dir / "consent.json"
    before = broken(path, '{"entries": [{"kind": "guardian"},]}')
    profiles_before = [p.id for p in ProfileStore(s).all()]
    _names(_accept(s, token), "consent.json", s.home_dir)
    assert auth.UserStore(s.home_dir).get("lea") is None                # no login without its consent on record
    assert InviteStore(s.home_dir).all()[0].status() == "open"            # and the link still works afterwards
    _names(c.post("/api/profiles", json={"name": "Tim", "under_18": True, "guardian_agreed": True}),
           "consent.json", s.home_dir)
    assert [p.id for p in ProfileStore(s).all()] == profiles_before      # no person under 18 without the record
    assert c.post("/api/profiles", json={"name": "Adult"}).status_code == 200    # nothing to record
    unchanged(path, before)
    assert any(p.startswith("consent.json cannot be read") for p in c.get("/api/health").json()["problems"])
    path.unlink()
    assert _accept(s, token).status_code == 200
