"""Registration, PR 2 (process/Registration.md, 3.1, 3.2, 3.7, 3.9): pseudonymous ids, people without a source,
the source and phone filled in with the first data, and who added a person and their assigned clinicians.

The locked saves of 3.8 are in test_locked_saves.py.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cmn_frontend import auth, notify, profiles as profiles_mod
from cmn_frontend.api import create_app
from cmn_frontend.assistant import AssistantConfig
from cmn_frontend.export import tasks
from cmn_frontend.jsonfile import UnreadableFile
from cmn_frontend.profiles import NEW_ID_RE, Device, Profile, ProfileStore, random_id, vpn_dataset

from fixtures import DS, make_run

BACKEND = Path(__file__).resolve().parents[1]
ID_FORMAT = re.compile(r"^p[23456789abcdefghjkmnpqrstuvwxyz]{5}$")
GATEWAY_DATASET = re.compile(r"^gw_[a-z0-9_]+$")      # gateway-vpn/add-phone.sh
GATEWAY_DEVICE = re.compile(r"^[a-z0-9_]+$")


@pytest.fixture
def portal(tmp_path):
    s = replace(make_run(tmp_path), devices_real=tmp_path / "devices.real.csv")
    ProfileStore(s).upsert(Profile("tester", "Tester", DS))
    users = auth.UserStore(s.home_dir)
    users.add("doc", "pw-doc", "multi", ["*"], professional=True)
    users.add("mum", "pw-mum", "multi", [])            # a parent, no person yet
    return s


def login(s, user, pw):
    c = TestClient(create_app(s))
    assert c.post("/api/login", json={"username": user, "password": pw}).status_code == 200
    return c


def first_data(s, pid: str, ip: str | None) -> str:
    """The phone of `pid` sent its first data: the ingest wrote a partition of gw_<id>_a, after add-phone.sh added
    the phone's line to devices.real.csv (`ip` None: no line)."""
    ds = vpn_dataset(pid)
    (s.processed_dir / ds).mkdir(parents=True, exist_ok=True)
    (s.processed_dir / ds / f"{ds}__20261221_1000.parquet").write_bytes(b"")
    lines = ["# real devices", "device,role,mac,ip,dataset", "alex_laptop,laptop,a2:00:00:00:00:09,10.42.0.31,gw_alex_a"]
    if ip:
        lines.append(f"{pid}_phone_vpn,phone,,{ip},{ds}")
    s.devices_real.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return ds


# ---- 3.1 ids ----

def test_random_ids_are_pseudonymous_and_fit_the_gateway():
    ids = {random_id() for _ in range(3000)}
    assert len(ids) >= 2995                                   # about 28 million possible ids
    for pid in ids:
        assert ID_FORMAT.match(pid)
        assert NEW_ID_RE.match(pid) and profiles_mod._ID_RE.match(pid)
        assert GATEWAY_DATASET.match(vpn_dataset(pid)) and GATEWAY_DEVICE.match(f"{pid}_phone_vpn")
    assert not set("01oli") & set("".join(i[1:] for i in ids))      # nothing that can be misread out loud


def test_a_taken_id_is_drawn_again(portal, monkeypatch):
    store = ProfileStore(portal)
    store.upsert(Profile("p22222", "Taken", ""))
    draws = iter(["p22222", "tester", "p33333"])
    monkeypatch.setattr(profiles_mod, "random_id", lambda: next(draws))
    assert store.create(Profile("", "Lea M.", ""), draw_id=True).id == "p33333"
    assert [(p.id, p.name) for p in store.all()] == [("tester", "Tester"), ("p22222", "Taken"), ("p33333", "Lea M.")]


def test_the_portal_draws_the_id_and_refuses_one_that_is_sent(portal):
    doc, mum = login(portal, "doc", "pw-doc"), login(portal, "mum", "pw-mum")
    for c in (doc, mum):                                      # whoever sends it
        for body in ({"id": "lea-mueller", "name": "Lea Müller"}, {"id": "p23456", "name": "Lea M."},
                     {"id": None, "name": "Lea M."}):
            r = c.post("/api/profiles", json=body)
            assert r.status_code == 422 and "id" in r.json()["detail"], r.text
    assert [p.id for p in ProfileStore(portal).all()] == ["tester"]
    r = doc.post("/api/profiles", json={"name": "Lea Müller"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert ID_FORMAT.match(out["id"]) and out["name"] == "Lea Müller"
    assert (out["source"], out["devices"], out["waiting"], out["pending"]) == ("", [], True, True)
    assert out["id"] != doc.post("/api/profiles", json={"name": "Lea Müller"}).json()["id"]   # same name, new id


def test_new_ids_follow_the_rule_and_existing_ones_keep_theirs(portal):
    store = ProfileStore(portal)
    with pytest.raises(ValueError, match="no -"):
        store.create(Profile("lab-phone", "Lab phone", ""))
    with pytest.raises(ValueError, match="no -"):
        store.create(Profile("Lab_phone", "Lab phone", ""))
    assert store.create(Profile("lab_phone", "Lab phone", "")).id == "lab_phone"
    with pytest.raises(ValueError, match="exists"):
        store.create(Profile("lab_phone", "Again", ""))
    store.upsert(Profile("old-id", "Old", DS))                # an existing id with "-" (ben, maria, ...): saves work
    c = login(portal, "doc", "pw-doc")
    r = c.put("/api/profiles/old-id", json={"name": "Old, renamed", "source": DS})
    assert r.status_code == 200, r.text
    assert store.get("old-id").name == "Old, renamed"


def cli_env(s) -> dict[str, str]:
    return {**os.environ, "PYTHONPATH": str(BACKEND), "CMN_DATA": str(s.data_dir),
            "CMN_PROCESSED": str(s.processed_dir), "CMN_RUN": str(s.run_dir), "CMN_CACHE": str(s.cache_dir),
            "CMN_HOME": str(s.home_dir), "CMN_DEVICES": str(s.devices_csv), "CMN_DEVICES_REAL": str(s.devices_real)}


def test_profiles_add_on_the_command_line(portal):
    def cli(*args):
        return subprocess.run([sys.executable, "-m", "cmn_frontend.profiles", *args], env=cli_env(portal),
                              cwd=BACKEND, capture_output=True, text=True, timeout=120)
    r = cli("add", "--id", "lab-phone", "--name", "Lab phone")
    assert r.returncode == 1 and "no -" in r.stderr
    r = cli("add", "--id", "lab_phone", "--name", "Lab phone")
    assert r.returncode == 0, r.stderr
    assert "waiting for gw_lab_phone_a (phone lab_phone_phone_vpn)" in r.stdout
    assert cli("add", "--id", "lab_phone", "--name", "Again").returncode == 1                  # taken
    assert cli("add", "--id", "anna", "--name", "Anna", "--source", "gw_nothing_a").returncode == 1   # no such source
    assert cli("add", "--id", "anna", "--name", "Anna", "--source", DS).returncode == 0
    store = ProfileStore(portal)
    assert [(p.id, p.source, p.created_by, p.clinicians) for p in store.all()] == [
        ("tester", DS, None, []), ("lab_phone", "", None, []), ("anna", DS, None, [])]
    first_data(portal, "lab_phone", "10.42.2.40")
    r = cli("fill-in")
    assert r.returncode == 0 and "lab_phone: source gw_lab_phone_a, devices 10.42.2.40" in r.stdout
    assert cli("fill-in").stdout.strip() == "nothing to fill in"


# ---- 3.9 who added a person, assigned clinicians ----

def test_who_added_a_person_and_the_assigned_clinicians(portal):
    doc, mum = login(portal, "doc", "pw-doc"), login(portal, "mum", "pw-mum")
    pid = doc.post("/api/profiles", json={"name": "Lea M."}).json()["id"]
    kid = mum.post("/api/profiles", json={"name": "Tim"}).json()["id"]
    store = ProfileStore(portal)
    assert (store.get(pid).created_by, store.get(pid).clinicians) == ("doc", ["doc"])     # a clinician: assigned
    assert (store.get(kid).created_by, store.get(kid).clinicians) == ("mum", [])          # a parent's: nobody yet
    assert (store.get("tester").created_by, store.get("tester").clinicians) == (None, [])  # the existing ones
    assert auth.UserStore(portal.home_dir).get("mum").profiles == [kid]       # as today: the parent sees them
    assert auth.UserStore(portal.home_dir).get("doc").profiles == ["*"]
    assert [p["id"] for p in mum.get("/api/profiles").json()] == [kid]
    raw = {p["id"]: p for p in json.loads(store.path.read_text())["profiles"]}
    assert raw[pid]["created_by"] == "doc" and raw[pid]["clinicians"] == ["doc"]
    # the form does not edit them: a save keeps both
    r = doc.put(f"/api/profiles/{pid}", json={"name": "Lea Meier", "source": "", "all_devices": True})
    assert r.status_code == 200, r.text
    assert (store.get(pid).name, store.get(pid).created_by, store.get(pid).clinicians) == ("Lea Meier", "doc", ["doc"])
    # the person does not get the clinicians' usernames
    auth.UserStore(portal.home_dir).add("lea", "pw-lea", "single", [pid])
    lea = login(portal, "lea", "pw-lea")
    [item] = lea.get("/api/profiles").json()
    assert (item["config"]["created_by"], item["config"]["clinicians"]) == (None, [])
    tl = lea.get(f"/api/profiles/{pid}").json()
    assert (tl["profile"]["created_by"], tl["profile"]["clinicians"]) == (None, [])
    assert "doc" not in json.dumps(tl["profile"])


# ---- 3.2 a profile without a source ----

def test_a_waiting_person_has_onboarding_and_my_week(portal):
    portal.cache_dir.mkdir(parents=True, exist_ok=True)
    (portal.cache_dir / "2026-11-08.json").write_text('{"metrics": {}}')     # a stray file in the cache's top folder
    doc = login(portal, "doc", "pw-doc")
    pid = doc.post("/api/profiles", json={"name": "Lea M."}).json()["id"]
    tl = doc.get(f"/api/profiles/{pid}").json()
    assert tl["status"] == "waiting" and tl["days"] == [] and tl["care"]["routine"] is None
    [item] = [p for p in doc.get("/api/profiles").json() if p["id"] == pid]
    assert (item["n_days"], item["first_day"], item["attention"]) == (0, None, {"flags": 0, "alert": False})
    auth.UserStore(portal.home_dir).add("lea", "pw-lea", "single", [pid])
    lea = login(portal, "lea", "pw-lea")
    tl = lea.get(f"/api/profiles/{pid}").json()
    assert tl["status"] == "waiting" and tl["days"] == [] and tl["care"]["routine"] is None
    routine = {"week": {}, "bedtime": "22:30", "wake": "07:00", "devices": [{"name": "iPhone", "kind": "phone"}]}
    r = lea.put(f"/api/profiles/{pid}/care/routine", json={"routine": routine})        # the onboarding saves
    assert r.status_code == 200, r.text
    r = lea.put(f"/api/profiles/{pid}/care/away",
                json={"away_periods": [{"from": "2026-12-24", "to": "2026-12-27", "reason": "holidays"}]})
    assert r.status_code == 200, r.text
    tl = lea.get(f"/api/profiles/{pid}").json()
    assert tl["status"] == "waiting" and tl["care"]["routine"]["bedtime"] == "22:30"
    assert tl["care"]["away_periods"][0]["reason"] == "holidays"
    assert lea.get(f"/api/profiles/{pid}/care/suggestions").status_code == 200          # My week
    assert lea.get(f"/api/profiles/{pid}/days/2026-11-08").status_code == 404
    assert doc.get(f"/api/profiles/{pid}").json()["care"]["routine"]["bedtime"] == "22:30"


def test_export_notify_and_the_assistant_leave_a_waiting_person_out(portal):
    store = ProfileStore(portal)
    store.create(Profile("lab_phone", "Lab phone", ""))
    store.upsert(Profile("p23456", "Lea M.", "", all_devices=False))       # picked devices, none yet: allowed
    # export: nothing to compute (section 9, point 3: it also skipped them before, as an unknown source)
    assert [t[2] for t in tasks(portal, None)] == [DS]
    # notify: not even asked for a timeline, so no "no timeline" every hour
    notify.PrefStore(portal.home_dir).save("doc", notify.Prefs(email="doc@example.org"))
    asked, logs = [], []

    class Outbox:
        def send(self, *a):
            raise AssertionError("nothing is sent on a first run")

    def timeline(p):
        asked.append(p.id)
        return {"days": [], "observed": {"flags": []}}
    notify.Notifier(portal, sender=Outbox(), timeline=timeline, log=logs.append).run()
    assert asked == ["tester"] and not any("no timeline" in line for line in logs)
    # the assistant: no context is built, nothing leaves the server
    AssistantConfig(portal.home_dir).save(True, "claude-test", "sk-test")
    c = login(portal, "doc", "pw-doc")
    r = c.post("/api/profiles/lab_phone/assistant", json={"messages": [{"role": "user", "content": "Sleep?"}]})
    assert r.status_code == 409 and "recording has not started" in r.json()["detail"]


def test_a_profile_without_a_source_is_validated_without_source_and_devices(portal):
    store = ProfileStore(portal)
    store.upsert(Profile("p23456", "Lea M.", ""))
    with pytest.raises(ValueError, match="name is required"):
        store.upsert(Profile("p23457", " ", ""))
    with pytest.raises(ValueError, match="not an IP"):
        store.upsert(Profile("p23458", "Tim", "", devices=[Device("phone")]))
    with pytest.raises(ValueError, match="unknown source"):
        store.upsert(Profile("p23459", "Tim", "gw_nothing_a"))
    with pytest.raises(ValueError, match="at least one device"):
        store.upsert(Profile("p23459", "Tim", DS, all_devices=False))
    c = login(portal, "doc", "pw-doc")
    r = c.post("/api/profiles", json={"name": "Tim", "source": "", "all_devices": False, "devices": []})
    assert r.status_code == 200, r.text
    r = c.post("/api/profiles", json={"name": "Tim", "source": "gw_nothing_a"})
    assert r.status_code == 422 and "unknown source" in r.json()["detail"]


# ---- 3.2 the first data ----

def test_the_first_data_fills_in_source_and_phone(portal):
    doc = login(portal, "doc", "pw-doc")
    pid = doc.post("/api/profiles", json={"name": "Lea M."}).json()["id"]
    first_data(portal, "nobody", "10.42.2.30")               # another dataset: nothing happens
    doc.get("/api/profiles")
    assert ProfileStore(portal).get(pid).source == ""
    ds = first_data(portal, pid, "10.42.2.23")
    [item] = [p for p in doc.get("/api/profiles").json() if p["id"] == pid]     # the person list fills it in
    assert item["source"] == ds
    p = ProfileStore(portal).get(pid)
    assert (p.source, p.all_devices, p.devices, p.persona) == (ds, True, [Device("10.42.2.23", "Phone")], None)
    assert (p.name, p.created_by, p.clinicians) == ("Lea M.", "doc", ["doc"])        # the rest is kept
    assert doc.get(f"/api/profiles/{pid}").json()["status"] == "pending"            # a source, no day computed yet
    # the export now computes it, with the phone's name
    [task] = [t for t in tasks(portal, None) if t[0] == ds]
    assert task == (ds, None, ds, {"10.42.2.23": "Phone"}, None)
    # filled in once: later reads write nothing
    mtime = ProfileStore(portal).path.stat().st_mtime_ns
    assert ProfileStore(portal).fill_in_sources() == []
    doc.get(f"/api/profiles/{pid}")
    assert ProfileStore(portal).path.stat().st_mtime_ns == mtime
    # a person whose source is set is never changed, even when gw_<id>_a exists
    first_data(portal, "tester", "10.42.2.24")
    assert ProfileStore(portal).fill_in_sources() == [] and ProfileStore(portal).get("tester").source == DS


def test_opening_the_person_fills_it_in_too(portal):
    doc = login(portal, "doc", "pw-doc")
    pid = doc.post("/api/profiles", json={"name": "Lea M."}).json()["id"]
    ds = first_data(portal, pid, "10.42.2.23")
    assert doc.get(f"/api/profiles/{pid}").json()["profile"]["source"] == ds


def test_without_a_line_in_devices_real_the_source_still_comes(portal, caplog):
    store = ProfileStore(portal)
    store.create(Profile("lab_phone", "Lab phone", ""))
    first_data(portal, "lab_phone", None)
    with caplog.at_level(logging.WARNING, logger="cmn_frontend.profiles"):
        [p] = store.fill_in_sources()
    assert (p.source, p.devices) == ("gw_lab_phone_a", [])
    assert "lists no device" in caplog.text
    store.create(Profile("lab_two", "Lab two", ""))
    first_data(portal, "lab_two", "10.42.2.41")
    no_file = ProfileStore(replace(portal, devices_real=None))     # CMN_DEVICES_REAL not set
    [p] = no_file.fill_in_sources()
    assert (p.source, p.devices) == ("gw_lab_two_a", [])


def test_the_fill_in_stops_at_an_unreadable_profiles_file(portal):
    store = ProfileStore(portal)
    store.create(Profile("lab_phone", "Lab phone", ""))
    first_data(portal, "lab_phone", "10.42.2.40")
    store.path.write_text(store.path.read_text().replace("]\n}", "],\n}"), encoding="utf-8")   # a trailing comma
    before = store.path.read_bytes()
    with pytest.raises(UnreadableFile, match="profiles.json"):
        store.fill_in_sources()
    with pytest.raises(UnreadableFile, match="profiles.json"):
        store.create(Profile("", "Lea M.", ""), draw_id=True)
    r = login(portal, "doc", "pw-doc").post("/api/profiles", json={"name": "Lea M."})
    assert r.status_code == 500 and r.json()["detail"].startswith("profiles.json cannot be read")
    assert store.path.read_bytes() == before


# ---- review of PR 94 ----

def test_a_save_without_a_source_keeps_the_stored_one(portal):
    """Alex's first point: a PUT without `source`, or "None yet" sent for a person who has a source, emptied it, and
    the fill-in never brought back an old source like `tester`'s. The stored source stays, with its devices,
    persona and in_use."""
    store = ProfileStore(portal)
    in_use = {"rule": "orgs", "cutoff": 3}
    store.upsert(replace(store.get("tester"), all_devices=False, devices=[Device("10.42.0.50", "phone")],
                         persona="ben", in_use=in_use))
    doc = login(portal, "doc", "pw-doc")
    for body in ({"name": "Tester T."}, {"name": "Tester T.", "source": ""},
                 {"name": "Tester T.", "source": "", "all_devices": True, "devices": []}):
        r = doc.put("/api/profiles/tester", json=body)
        assert r.status_code == 200 and r.json()["source"] == DS and not r.json()["waiting"]
        p = store.get("tester")
        assert (p.name, p.source, p.all_devices, p.devices, p.persona, p.in_use) == (
            "Tester T.", DS, False, [Device("10.42.0.50", "phone")], "ben", in_use)
        assert doc.get("/api/profiles/tester").json()["status"] != "waiting"
    # a person who is still waiting stays waiting, and an unknown person is a 404
    pid = doc.post("/api/profiles", json={"name": "Lea M."}).json()["id"]
    assert doc.put(f"/api/profiles/{pid}", json={"name": "Lea"}).json()["waiting"] is True
    assert doc.put("/api/profiles/nobody", json={"name": "X"}).status_code == 404


def test_a_form_opened_while_waiting_does_not_undo_the_fill_in(portal):
    """Alex's second point: the form was opened while the person waited (source ""), the first data arrived, then
    the form was saved. The filled-in source, the phone and what was saved in between (a calibration's in_use)
    stay; the form's own fields (the name) are saved."""
    doc = login(portal, "doc", "pw-doc")
    pid = doc.post("/api/profiles", json={"name": "Lea M."}).json()["id"]
    form = {"name": "Lea Meier", "source": "", "all_devices": True, "devices": []}    # as opened while waiting
    ds = first_data(portal, pid, "10.42.2.23")
    store = ProfileStore(portal)
    [filled] = store.fill_in_sources()
    in_use = {"rule": "orgs", "cutoff": 4}
    store.update(pid, lambda p: replace(p, in_use=in_use))                            # a calibration meanwhile
    r = doc.put(f"/api/profiles/{pid}", json=form)
    assert r.status_code == 200 and r.json()["source"] == ds
    p = store.get(pid)
    assert (p.name, p.source, p.devices, p.in_use) == ("Lea Meier", ds, [Device("10.42.2.23", "Phone")], in_use)
    assert (p.created_by, p.clinicians) == ("doc", ["doc"])


def test_the_store_changes_the_profile_as_stored_now(portal):
    store = ProfileStore(portal)
    old = store.get("tester")
    store.upsert(replace(old, name="Saved meanwhile"))
    p = store.update("tester", lambda cur: replace(cur, reference="all"))
    assert (p.name, p.reference) == ("Saved meanwhile", "all")                         # built on what is stored
    before = store.path.read_bytes()
    with pytest.raises(KeyError):
        store.update("nobody", lambda cur: cur)
    with pytest.raises(ValueError, match="unknown source"):
        store.update("tester", lambda cur: replace(cur, source="gw_none_a"))
    with pytest.raises(ValueError, match="keeps its id"):
        store.update("tester", lambda cur: replace(cur, id="other"))
    assert store.path.read_bytes() == before                                          # nothing saved


def test_a_dataset_that_is_already_someones_source_is_not_filled_in(portal, caplog):
    """Alex's third point: with a chosen id the dataset can be older than the profile (re-adding `robin` while an
    old profile has gw_robin_a). The fill-in leaves it alone and logs it once, not on every page load."""
    store = ProfileStore(portal)
    ds = first_data(portal, "robin", "10.42.2.50")
    store.upsert(Profile("robin_old", "Robin (2025)", ds))
    store.create(Profile("robin", "Robin", ""))
    doc = login(portal, "doc", "pw-doc")
    with caplog.at_level(logging.WARNING, logger="cmn_frontend.profiles"):
        assert store.fill_in_sources() == []
        doc.get("/api/profiles")
        doc.get("/api/profiles/robin")
    assert caplog.text.count("gw_robin_a is already the source of robin_old") == 1
    assert store.get("robin").source == "" and store.get("robin_old").source == ds
    # once the old profile gives it up, the fill-in goes ahead
    store.update("robin_old", lambda p: replace(p, source=DS))
    [p] = store.fill_in_sources()
    assert (p.id, p.source, p.devices) == ("robin", ds, [Device("10.42.2.50", "Phone")])
