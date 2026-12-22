"""Saves of the JSON stores are locked (process/Registration.md, 3.8; jsonfile.locked).

Every store loads the whole file, changes it and writes it back. Two saves at the same moment, from two API threads
or from the portal and a command line in its own process, must both end up in the file. A plain read takes no lock,
and no operation waits on a lock it holds itself (flock belongs to the open file, so a second open would wait
forever): each of them finishes within a time limit.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from cmn_frontend import auth, care, notify, sites
from cmn_frontend.assistant import AssistantConfig
from cmn_frontend.consent import CONSENT_VERSION, ConsentStore
from cmn_frontend.invites import InviteStore
from cmn_frontend.jsonfile import LockedTwice, lock_path, locked
from cmn_frontend.notes import NoteStore
from cmn_frontend.profiles import Profile, ProfileStore

from fixtures import DS, make_run

BACKEND = Path(__file__).resolve().parents[1]
LIMIT = 10.0          # seconds; an operation that waits on its own lock never finishes


def within_limit(fn, *args):
    """fn(*args) in a thread that must finish within LIMIT seconds; its result."""
    out: dict = {}

    def run():
        try:
            out["value"] = fn(*args)
        except BaseException as e:      # noqa: BLE001  raised again below
            out["error"] = e
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(LIMIT)
    assert not t.is_alive(), f"{getattr(fn, '__name__', fn)} did not finish within {LIMIT} s (waiting on its own lock?)"
    if "error" in out:
        raise out["error"]
    return out.get("value")


def with_personas(tmp_path):
    """A fresh portal: no profiles.json yet, and one scripted persona's dataset, so a missing file gets defaults."""
    s = make_run(tmp_path)
    (s.processed_dir / "gw_insomnia_a").mkdir()
    (s.processed_dir / "gw_insomnia_a" / "part.parquet").write_bytes(b"")
    return s


# ---- the lock ----

def test_the_lock_is_a_file_next_to_the_store(tmp_path):
    path = tmp_path / "home" / "profiles.json"
    with locked(path):
        assert lock_path(path) == tmp_path / "home" / "profiles.json.lock" and lock_path(path).exists()
    assert not path.exists()                                   # the lock alone writes nothing


def test_locking_a_file_twice_raises_instead_of_hanging(tmp_path):
    path = tmp_path / "x.json"

    def nested():                     # in one thread: a second flock on a new open would wait forever
        with locked(path):
            with pytest.raises(LockedTwice):
                with locked(path):
                    pass
            with locked(tmp_path / "y.json"):                 # another file: its own lock
                pass
    within_limit(nested)
    within_limit(nested)              # released after the block, also after the refused second lock
    with locked(path):
        pass


def test_a_save_waits_while_another_holds_the_lock_and_a_read_does_not(tmp_path):
    s = make_run(tmp_path)
    store = ProfileStore(s)
    store.upsert(Profile("tester", "Tester", DS))
    saved = threading.Event()

    def save():
        store.upsert(Profile("anna", "Anna", DS))
        saved.set()
    with locked(store.path):          # e.g. `profiles add` in another process
        t = threading.Thread(target=save, daemon=True)
        t.start()
        assert not saved.wait(0.4)                             # the save waits for the lock
        assert [p.id for p in within_limit(store.all)] == ["tester"]   # a plain read does not
    assert saved.wait(LIMIT)
    t.join(LIMIT)
    assert [p.id for p in store.all()] == ["tester", "anna"]


def test_the_lock_holds_across_processes(tmp_path):
    s = make_run(tmp_path)
    store = ProfileStore(s)
    store.upsert(Profile("tester", "Tester", DS))
    holder = subprocess.Popen(
        [sys.executable, "-c", "import sys; from cmn_frontend.jsonfile import locked\n"
                               "with locked(sys.argv[1]):\n    print('held', flush=True); sys.stdin.read()",
         str(store.path)], cwd=BACKEND, env={**os.environ, "PYTHONPATH": str(BACKEND)},
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        saved = threading.Event()
        t = threading.Thread(target=lambda: (store.upsert(Profile("anna", "Anna", DS)), saved.set()), daemon=True)
        t.start()
        assert not saved.wait(0.4)                             # waits for the other process
    finally:
        holder.stdin.close()                                   # the other process ends and releases the lock
        holder.wait(LIMIT)
    assert saved.wait(LIMIT)
    assert [p.id for p in store.all()] == ["tester", "anna"]


# ---- two saves at the same moment ----

WORKER = """
import os, sys, time
from cmn_frontend.profiles import Profile, ProfileStore
from cmn_frontend.settings import load_settings
store, tag, n, go = ProfileStore(load_settings()), sys.argv[1], int(sys.argv[2]), sys.argv[3]
open(go + "." + tag, "w").close()              # ready
while not os.path.exists(go):
    time.sleep(0.001)
for i in range(n):
    store.upsert(Profile(f"{tag}_{i}", f"{tag} {i}", ""))
"""


def test_processes_adding_people_at_the_same_moment_all_stay(tmp_path):
    s = make_run(tmp_path)
    ProfileStore(s).upsert(Profile("tester", "Tester", DS))
    env = {**os.environ, "PYTHONPATH": str(BACKEND), "CMN_DATA": str(s.data_dir), "CMN_HOME": str(s.home_dir),
           "CMN_PROCESSED": str(s.processed_dir), "CMN_DEVICES": str(s.devices_csv)}
    go, tags, n = tmp_path / "go", ("a", "b", "c"), 30
    procs = [subprocess.Popen([sys.executable, "-c", WORKER, tag, str(n), str(go)], cwd=BACKEND, env=env)
             for tag in tags]
    deadline = time.monotonic() + 60
    while not all(Path(f"{go}.{t}").exists() for t in tags):  # all three imported: start together
        assert time.monotonic() < deadline and all(p.poll() is None for p in procs)
        time.sleep(0.01)
    go.touch()
    for p in procs:
        assert p.wait(120) == 0
    ids = [p.id for p in ProfileStore(s).all()]
    assert sorted(ids) == sorted(["tester"] + [f"{t}_{i}" for t in tags for i in range(n)])


def together(fn, tags):
    """fn(tag) in one thread per tag, all started at the same moment."""
    start = threading.Barrier(len(tags))

    def run(tag):
        start.wait(LIMIT)
        fn(tag)
    with ThreadPoolExecutor(len(tags)) as ex:
        list(ex.map(run, tags))


def test_threads_adding_people_at_the_same_moment_all_stay(tmp_path):
    s = make_run(tmp_path)
    store = ProfileStore(s)
    store.upsert(Profile("tester", "Tester", DS))
    together(lambda tag: [store.upsert(Profile(f"{tag}_{i}", tag, "")) for i in range(25)], "abcd")
    together(lambda tag: [store.create(Profile("", tag, ""), draw_id=True) for i in range(10)], "efgh")
    together(lambda tag: [store.delete(f"{tag}_{i}") for i in range(0, 25, 5)], "abcd")
    ids = [p.id for p in store.all()]
    assert len(ids) == len(set(ids)) == 1 + 4 * 20 + 40


def test_threads_adding_logins_at_the_same_moment_all_stay(tmp_path):
    users = auth.UserStore(tmp_path)
    together(lambda tag: [users.add(f"{tag}{i}", "pw", "single", ["tester"]) for i in range(4)], "abcd")
    together(lambda tag: users.grant("a0", f"p_{tag}"), "wxyz")
    assert len(users.all()) == 16
    assert sorted(users.get("a0").profiles) == ["p_w", "p_x", "p_y", "p_z", "tester"]


def test_threads_writing_notes_and_care_plans_at_the_same_moment_all_stay(tmp_path):
    notes, plans = NoteStore(tmp_path), care.CareStore(tmp_path)
    together(lambda tag: [notes.add(tag, "2026-12-21", f"note {i}", "doc") for i in range(10)], "abcd")
    together(lambda tag: plans.set_away(tag, [{"from": "2026-12-24", "to": "2026-12-26"}], "doc"), "abcd")
    together(lambda tag: notes.mark_seen(tag, "night_use", "2026-12-21", "doc"), "abcd")
    assert [len(notes.notes(t)) for t in "abcd"] == [10, 10, 10, 10]
    assert all(plans.get(t)["away_periods"] and notes.seen(t) for t in "abcd")


def test_the_patient_keeps_the_clinicians_links_under_the_lock(tmp_path):
    plans = care.CareStore(tmp_path)
    plans.set_routine("p1", {"devices": [{"id": "d1", "name": "iPhone", "ip": "10.42.2.23"}]}, "doc", keep_links=False)
    out = plans.set_routine("p1", {"devices": [{"id": "d1", "name": "My iPhone", "ip": "10.0.0.1"},
                                               {"id": "d2", "name": "Laptop", "ip": "10.0.0.2"}]}, "p1", keep_links=True)
    assert [(d["name"], d["ip"]) for d in out["routine"]["devices"]] == [("My iPhone", "10.42.2.23"), ("Laptop", None)]


def test_a_fresh_portal_keeps_the_personas_and_the_new_person(tmp_path):
    """A read finds profiles.json missing while a save adds a person: the defaults are written once, under the lock,
    and the person stays (the read's unlocked write of the defaults used to land last and drop them)."""
    s = with_personas(tmp_path)
    store = ProfileStore(s)
    for round in range(15):
        store.path.unlink(missing_ok=True)
        start = threading.Barrier(3)
        reads: list = []

        def read():
            start.wait(LIMIT)
            reads.append(ProfileStore(s).all())

        def add():
            start.wait(LIMIT)
            ProfileStore(s).upsert(Profile(f"new{round}", "New", DS))
        threads = [threading.Thread(target=f, daemon=True) for f in (read, read, add)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(LIMIT)
            assert not t.is_alive()
        assert [p.id for p in store.all()] == ["ben", f"new{round}"]
        assert all([p.id for p in r][0] == "ben" for r in reads)


# ---- no operation waits on its own lock ----

def test_every_operation_finishes_within_the_time_limit(tmp_path):
    s = with_personas(tmp_path)
    store = ProfileStore(s)
    # profiles: each on a missing file too, where the defaults are written under the lock the operation holds
    assert [p.id for p in within_limit(store.all)] == ["ben"]
    store.path.unlink()
    within_limit(store.upsert, Profile("anna", "Anna", DS))
    store.path.unlink()
    assert within_limit(store.delete, "ben") is True
    store.path.unlink()
    within_limit(store.create, Profile("", "Lea M.", ""), True)
    within_limit(store.get, "anna")
    within_limit(store.fill_in_sources)
    assert sorted(p.id for p in store.all())[0] == "ben"
    # the other stores
    home = s.home_dir
    users = auth.UserStore(home)
    within_limit(users.add, "doc", "pw", "multi", ["*"], True)
    within_limit(users.set_password, "doc", "pw2")
    within_limit(users.set_professional, "doc", True)
    within_limit(users.grant, "doc", "anna")
    within_limit(users.remove, "doc")
    plans = care.CareStore(home)
    within_limit(plans.set_routine, "anna", {"devices": [{"name": "iPhone"}]}, "anna", True)
    within_limit(plans.set_away, "anna", [], "doc")
    notes = NoteStore(home)
    note = within_limit(notes.add, "anna", "2026-12-21", "exam week", "doc")
    within_limit(notes.delete, "anna", note["id"])
    within_limit(notes.mark_seen, "anna", "night_use", "2026-12-21", "doc")
    within_limit(notes.unmark_seen, "anna", "night_use")
    within_limit(notify.PrefStore(home).save, "doc", notify.Prefs(email="doc@example.org"))
    n = notify.Notifier(s, sender=None, timeline=lambda p: {"days": [], "observed": {"flags": []}}, log=lambda _: None)
    within_limit(n.seed)
    within_limit(n.run)
    within_limit(AssistantConfig(home).save, True, "claude-test", "sk-test")
    within_limit(sites.NotRelevantStore(home).add, "example.org", "doc")
    within_limit(sites.NotRelevantStore(home).remove, "example.org")
    within_limit(sites.SiteStore(home).add, {"example.org": {"category": "news"}})
    # registration PR 3: invites (an accept holds the invites lock and takes the users and consent locks inside it)
    invites = InviteStore(home)
    inv, token, _ = within_limit(invites.create, "patient", "anna", "doc")
    within_limit(invites.revoke, inv.id)
    _, token, _ = within_limit(invites.create, "patient", "anna", "doc")

    def act(_inv):
        users.create("lea", "a long password", "single", ["anna"])
        ConsentStore(home).participant("anna", "lea", "patient", 1)
        return "lea"
    assert within_limit(invites.use, token, act).used_by == "lea"
    within_limit(invites.create, "parent", "anna", "doc")
    assert len(within_limit(invites.revoke_open, "anna")) == 1
    within_limit(ConsentStore(home).guardian, "anna", "doc", "clinician")
    users.add("doc", "pw", "multi", ["*"], True)
    within_limit(users.set_access, "doc", "assigned")
    within_limit(users.create, "dad", "a long password", "multi", ["anna"])
    assert not list(home.glob(".tmp-*"))


# ---- registration PR 3: invites, consent and the logins they create ----

def test_threads_making_invites_and_consent_records_at_the_same_moment_all_stay(tmp_path):
    invites, consents = InviteStore(tmp_path), ConsentStore(tmp_path)
    together(lambda tag: [invites.create("parent", tag, "doc") for _ in range(10)], "abcd")
    together(lambda tag: [consents.guardian(tag, "doc", "clinician") for _ in range(10)], "abcd")
    assert len(invites.all()) == 40 and len({i.id for i in invites.all()}) == 40
    assert len(consents.all()) == 40


def _accepting_portal(tmp_path, n):
    """A portal with n people and an open patient invite each: (settings, tokens)."""
    from dataclasses import replace as dc_replace
    s = dc_replace(make_run(tmp_path), devices_real=tmp_path / "devices.real.csv")
    store, invites = ProfileStore(s), InviteStore(s.home_dir)
    tokens = []
    for i in range(n):
        store.upsert(Profile(f"p{i}", f"P{i}", ""))
        tokens.append(invites.create("patient", f"p{i}", "doc")[1])
    return s, tokens


def _accept(s, token, username):
    from fastapi.testclient import TestClient
    from cmn_frontend.api import create_app
    return TestClient(create_app(s)).post("/api/invite/accept", json={
        "token": token, "username": username, "password": "a long password", "consent": True,
        "consent_version": CONSENT_VERSION})


def test_invite_accepts_at_the_same_moment_all_end_up_in_users_json(tmp_path):
    s, tokens = _accepting_portal(tmp_path, 4)
    auth.UserStore(s.home_dir).add("doc", "pw", "multi", ["*"], True)
    codes: dict[str, int] = {}
    together(lambda tag: codes.__setitem__(tag, _accept(s, tokens["abcd".index(tag)], f"user-{tag}").status_code),
             "abcd")
    assert codes == {t: 200 for t in "abcd"}
    assert sorted(u.username for u in auth.UserStore(s.home_dir).all()) == ["doc", "user-a", "user-b", "user-c",
                                                                           "user-d"]
    assert len(ConsentStore(s.home_dir).all()) == 4


def test_one_link_accepted_twice_at_the_same_moment_makes_one_login(tmp_path):
    s, [token] = _accepting_portal(tmp_path, 1)
    codes: dict[str, int] = {}
    together(lambda tag: codes.__setitem__(tag, _accept(s, token, f"user-{tag}").status_code), "ab")
    assert sorted(codes.values()) == [200, 410]
    assert len(auth.UserStore(s.home_dir).all()) == 1 and len(ConsentStore(s.home_dir).all()) == 1
