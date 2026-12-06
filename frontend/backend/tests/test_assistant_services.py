"""Services (top organisations per slot) for professionals' assistant: stored with the day records,
per hour and per slot in the context, only for professionals (never parents or the person)."""

from datetime import date

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from cmn_frontend import assistant, auth, orgs
from cmn_frontend.api import create_app
from cmn_frontend.export import export_dataset
from cmn_frontend.profiles import Profile, ProfileStore
from cmn_frontend.store import DayStore
from fixtures import DS, make_run

DAY = date(2026, 11, 30)
PHONE, MAC = "10.42.2.22", "10.42.2.30"


def _row(t, src, host, n=1):
    return [{"Timestamp": pd.Timestamp(f"2026-11-30 {t}"), "Source IP": src, "Destination IP": "8.8.4.4",
             "Source Port": 50000, "Destination Port": 443, "IsDNS": False, "ResolvedHost": host}] * n


def test_top_organisations_per_slot_over_all_devices():
    rows = (_row("01:30:00", PHONE, "i.instagram.com", 40) + _row("01:31:00", MAC, "scontent.cdninstagram.com", 5)
            + _row("01:32:00", MAC, "i.instagram.com", 20) + _row("01:33:00", PHONE, "app.snapchat.com", 30)
            + [r for i, h in enumerate("abcdef") for r in _row("01:34:00", PHONE, f"x.{h}{h}.com", 1)]
            + _row("01:35:00", PHONE, "imap.gmail.com", 99))           # sync: never listed
    top = orgs.activity_orgs(pd.DataFrame(rows), DAY, 5, 288, {PHONE: "phone", MAC: "mac"})["orgs_top"]
    assert set(top) == {"01:30"}                                         # 01:35: only sync, not listed
    first = top["01:30"]
    assert first[:3] == [["instagram.com", 60], ["snapchat.com", 30], ["cdninstagram.com", 5]]
    assert len(first) == orgs.TOP_PER_SLOT and "gmail.com" not in str(top)
    assert orgs.activity_orgs(pd.DataFrame(columns=["Timestamp", "ResolvedHost"]), DAY, 5, 288, {})["orgs_top"] == {}


def _rec(top):
    return {"activity": {"orgs_top": top}}


def test_services_per_hour_and_per_slot_for_the_day_on_screen():
    records = [(date(2026, 11, 29), _rec({"23:00": [["youtube.com", 900], ["ytimg.com", 50]], "23:05": [["youtube.com", 800]]})),
               (date(2026, 11, 30), _rec({"01:30": [["instagram.com", 60], ["snapchat.com", 30]],
                                          "01:35": [["snapchat.com", 40]]})),
               (date(2026, 12, 1), {"activity": {}})]                  # an older record without lists
    ctx = assistant.services_context(records, "day 2026-11-29, C4 Insomnia")
    assert ctx["by_hour_last_days"]["2026-11-29"] == {"23": "youtube.com, ytimg.com"}
    assert ctx["by_hour_last_days"]["2026-11-30"] == {"01": "snapchat.com, instagram.com"}   # 70 vs 60 packets
    assert ctx["by_slot"] == {"date": "2026-11-29", "slots": {"23:00": "youtube.com 900, ytimg.com 50",
                                                             "23:05": "youtube.com 800"}}
    assert assistant.services_context(records, None)["by_slot"]["date"] == "2026-11-30"      # the last day with lists
    assert assistant.services_context([(date(2026, 12, 1), {"activity": {}})]) is None


@pytest.fixture
def portal(tmp_path, monkeypatch):
    s = make_run(tmp_path)
    export_dataset(DS, s)
    ProfileStore(s).upsert(Profile("tester", "Tester", DS, all_devices=True))
    users = auth.UserStore(s.home_dir)
    users.add("doc", "pw-doc", "multi", ["*"], professional=True)
    users.add("parent", "pw-parent", "multi", ["tester"])
    users.add("anna", "pw-anna", "single", ["tester"])
    monkeypatch.setenv("CMN_ASSISTANT", "1")
    return s


def test_only_professionals_get_the_services(portal):
    from test_assistant_rules import FakeClaude
    fake = FakeClaude(["Ok.", "Ok.", "Ok."])
    app = create_app(portal, llm_client=fake)
    for user in ("doc", "parent", "anna"):
        c = TestClient(app)
        c.post("/api/login", json={"username": user, "password": f"pw-{user}"})
        r = c.post("/api/profiles/tester/assistant", json={"messages": [{"role": "user", "content": "What ran at 08:00?"}],
                                                          "focus": "day 2026-11-08"})
        assert r.status_code == 200, r.text
    texts = ["".join(b["text"] for b in call["system"]) for call in fake.calls]
    assert '"services":{' in texts[0] and "nzz.ch" in texts[0] and '"date":"2026-11-08"' in texts[0]
    assert assistant.SYSTEM_SERVICES in texts[0]
    for t in texts[1:]:                                                       # a parent, the person
        assert '"services"' not in t and "nzz.ch" not in t and assistant.SYSTEM_SERVICES not in t


def test_the_day_view_never_names_the_services(portal):
    """orgs_top is in the day record: the day view must not hand it to a parent, the person or anyone."""
    users = auth.UserStore(portal.home_dir)
    users.add("clinician", "pw-clinician", "multi", ["*"])
    rec = DayStore(portal.cache_dir).load(DS, date(2026, 11, 8))
    assert "nzz.ch" in str(rec["activity"]["orgs_top"])                       # it is stored (for the assistant)
    for user in ("doc", "clinician", "parent", "anna"):
        c = TestClient(create_app(portal))
        c.post("/api/login", json={"username": user, "password": f"pw-{user}"})
        r = c.get("/api/profiles/tester/days/2026-11-08")
        assert r.status_code == 200 and "nzz" not in r.text and "orgs_top" not in r.text
        assert r.json()["activity"]["total"]                                   # the rest of the day is there
        assert "nzz" not in c.get("/api/profiles/tester").text


def test_professional_is_a_multi_user_switch(tmp_path):
    users = auth.UserStore(tmp_path)
    with pytest.raises(ValueError):
        users.add("anna", "pw", "single", ["tester"], professional=True)
    users.add("dr", "pw", "multi", ["*"])
    assert not users.get("dr").professional
    assert users.set_professional("dr", True).professional and users.get("dr").public()["professional"]
    users.add("anna", "pw", "single", ["tester"])
    with pytest.raises(ValueError):
        users.set_professional("anna", True)
    old = tmp_path / "old"
    old.mkdir()
    (old / "users.json").write_text('{"users": [{"username": "x", "role": "multi", "profiles": ["*"], "password_hash": ""}]}')
    assert auth.UserStore(old).get("x").professional is False                # files from before the switch


def test_the_day_view_never_gives_a_calls_service_or_device_name(portal):
    """activity.calls holds the relay's owner and the network name of the device: the portal shows calls from
    `observed` (minutes and times), so the day view hands the raw list to nobody (review of PR 80)."""
    store = DayStore(portal.cache_dir)
    rec = store.load(DS, date(2026, 11, 8))
    rec["activity"]["calls"] = [{"start": 1210, "end": 1222, "minutes": 12.5, "device": "karla_phone",
                                 "service": "meta", "video": False}]
    store.save(DS, date(2026, 11, 8), rec)
    for user in ("doc", "parent", "anna"):
        c = TestClient(create_app(portal))
        c.post("/api/login", json={"username": user, "password": f"pw-{user}"})
        r = c.get("/api/profiles/tester/days/2026-11-08")
        assert r.status_code == 200 and '"calls"' not in r.text and "meta" not in r.text and "karla_phone" not in r.text
