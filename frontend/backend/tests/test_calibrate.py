"""Calibration night (calibrate.py): a person's own background hosts and cutoff, saved to the profile
and used by the export and the portal (solution 3 of the review of PR 47)."""

import json
from datetime import date, datetime

import pandas as pd

from cmn_frontend import api, calibrate, orgs
from cmn_frontend import observed as ob
from cmn_frontend.export import export_dataset
from cmn_frontend.profiles import Device, Profile, ProfileStore
from cmn_frontend.store import DayStore
from fixtures import DS, PHONE_IP, make_run

PHONE, MAC = "10.42.2.21", "10.42.2.22"
START = datetime(2026, 11, 30, 1, 0)


def _night():
    """01:00-05:00: a university sync service every third slot, a chat app's keep-alive every second
    slot, the MacBook's cloud drive every fourth, and one housekeeping burst with 5 services at 01:25."""
    rows = []

    def add(minute, dev, host, n=3):
        t = pd.Timestamp(START) + pd.Timedelta(minutes=minute)
        rows.extend([{"Timestamp": t, "Source IP": dev, "Destination IP": "8.8.4.4", "Source Port": 50000,
                      "Destination Port": 443, "IsDNS": False, "ResolvedHost": host}] * n)

    for s in range(48):
        if s % 3 == 0:
            add(s * 5 + 1, PHONE, "integration.uni.example")
        if s % 2 == 0:
            add(s * 5 + 2, PHONE, "g.whatsapp.net")
        if s % 4 == 0:
            add(s * 5 + 3, MAC, "sync.drive.example")
        add(s * 5 + 4, PHONE, "imap.gmail.com")                     # on the generic list already
    for h in ["a.snapchat.com", "sessions.bugsnag.com", "o1.ingest.sentry.io", "app.stgallen.ch", "api.example.org"]:
        add(25 + 1, PHONE, h)
    return pd.DataFrame(rows)


def test_calibration_learns_the_pollers_and_sets_the_cutoff_above_the_rest():
    r = calibrate.calibrate([(START, _night())], 48, [PHONE, MAC])
    assert r["coverage"] == 1.0
    assert set(r["learned"]) == {"integration.uni.example", "g.whatsapp.net", "sync.drive.example"}
    assert r["background"]["max"] == 5 and r["cutoff"] == 6       # the burst, plus a margin of 1
    assert r["top_slots"][0]["slot"] == 5 and "snapchat.com" in r["top_slots"][0]["orgs"]
    # the keep-alive host is learned, not the organisation: chatting still counts
    assert orgs.counted_organisation("mmg.whatsapp.net", frozenset(r["learned"])) == "whatsapp.net"
    stricter = calibrate.calibrate([(START, _night())], 48, [PHONE, MAC], margin=3, regular=0.4)
    assert stricter["cutoff"] == 8 and set(stricter["learned"]) == {"g.whatsapp.net"}


def test_devices_that_were_off_are_not_a_calibration():
    df = _night()
    r = calibrate.calibrate([(START, df[df["Timestamp"] < pd.Timestamp(START) + pd.Timedelta(minutes=60)])], 48, [PHONE])
    assert r["coverage"] == 0.25 and r["coverage"] < calibrate.MIN_COVERAGE


def test_proposal_keeps_the_other_settings():
    r = calibrate.calibrate([(START, _night())], 48, [PHONE, MAC])
    prop = calibrate.proposed_in_use({"hostless": 1000, "exclude": ["old.example.org"]}, r,
                                     [(START, START.replace(hour=5))], 0.2, 1)
    assert prop["rule"] == "orgs" and prop["cutoff"] == 6 and prop["hostless"] == 1000
    assert prop["exclude"][0] == "g.whatsapp.net" and "old.example.org" in prop["exclude"]
    assert prop["calibration"]["windows"] == [["2026-11-30T01:00", "2026-11-30T05:00"]]


def test_calibration_end_to_end(tmp_path, monkeypatch, capsys):
    """CLI with --save on the synthetic run, then the export and the portal use the result."""
    s = make_run(tmp_path)
    for k, v in {"CMN_DATA": s.data_dir, "CMN_PROCESSED": s.processed_dir, "CMN_RUN": s.run_dir,
                 "CMN_CACHE": s.cache_dir, "CMN_HOME": s.home_dir, "CMN_DEVICES": s.devices_csv,
                 "CMN_DAILY_TABLES": s.daily_tables}.items():
        monkeypatch.setenv(k, str(v))
    ProfileStore(s).upsert(Profile("tester", "Tester", DS, all_devices=True, devices=[Device(PHONE_IP, "phone")]))
    # one slot: its only host is learned, so the phone reached nothing beyond it (quiet: nothing to learn)
    assert calibrate.main(["tester", "--window", "2026-11-09 01:00", "2026-11-09 01:05", "--save"]) == 2
    assert ProfileStore(s).get("tester").in_use is None
    capsys.readouterr()
    assert calibrate.main(["tester", "--window", "2026-11-09 01:00", "2026-11-09 01:05", "--regular", "1.01",
                           "--save"]) == 0
    in_use = ProfileStore(s).get("tester").in_use
    assert in_use["rule"] == "orgs" and in_use["exclude"] == [] and in_use["cutoff"] == 2
    assert json.loads(capsys.readouterr().out.split("in_use for the profile:")[0])["coverage"] == 1.0
    export_dataset(DS, s, in_use=in_use)
    rec = DayStore(s.cache_dir).load(DS, date(2026, 11, 9))
    rule = api.in_use_rule(ProfileStore(s).get("tester"))
    assert rec["activity"]["orgs_version"] == rule["version"] and max(rec["activity"]["orgs"]) == 1
    days = [{"date": d.isoformat(), "phase": "baseline", "complete": True, "packets_kept": r["packets_kept"],
             "metrics": {}} for d, r in DayStore(s.cache_dir).days(DS)]
    acts = [r["activity"] for _, r in DayStore(s.cache_dir).days(DS)]
    out = ob.build(days, acts, {}, active_orgs=rule["cutoff"], orgs_version=rule["version"])
    assert out["params"]["active_rule"] == "orgs"
    assert calibrate.main(["nobody", "--night", "2026-11-09"]) == 1


def test_each_device_gets_its_own_cutoff_and_silent_devices_are_named():
    """HP, 01.12.: a laptop, left on, reached 10 organisations at night; the phone at most 5."""
    names = {PHONE: "phone", MAC: "laptop", "10.42.2.99": "tablet"}
    r = calibrate.calibrate([(START, _night())], 48, names)
    # the laptop reached only its learned poller: asleep, so no cutoff of its own (quiet)
    assert r["device_cutoffs"] == {"phone": 6} and r["silent_devices"] == ["tablet"]
    assert r["quiet_devices"] == ["laptop"]
    # devices calibrated on another night keep their cutoff; the person's is the highest
    prop = calibrate.proposed_in_use({"device_cutoffs": {"laptop": 11, "tablet": 4}}, r,
                                     [(START, START.replace(hour=5))], 0.2, 1)
    assert prop["device_cutoffs"] == {"laptop": 11, "tablet": 4, "phone": 6} and prop["cutoff"] == 11
    prop = calibrate.proposed_in_use({"device_cutoffs": {"desktop": 11}}, r, [(START, START.replace(hour=5))], 0.2, 1)
    assert prop["cutoff"] == 11 and prop["calibration"]["silent_devices"] == ["tablet"]


def test_one_device_can_be_calibrated_on_its_own_night():
    names = {PHONE: "phone", MAC: "laptop"}
    r = calibrate.calibrate([(START, _night())], 48, names, only=["laptop"])
    assert r["device_cutoffs"] == {} and r["quiet_devices"] == ["laptop"]
    assert r["learned"] == {"sync.drive.example": 0.25}
    assert r["coverage"] == 0.25                                   # the laptop's own slots
    assert calibrate.calibrate([(START, _night())], 48, names, only=["10.42.2.21"])["device_cutoffs"] == {"phone": 6}


def test_a_device_with_a_quiet_second_address_is_not_silent():
    names = {PHONE: "phone", "10.42.0.21": "phone", MAC: "laptop"}       # the phone's WiFi address sent nothing
    r = calibrate.calibrate([(START, _night())], 48, names)
    assert r["silent_devices"] == [] and r["device_cutoffs"]["phone"] == 6


def _busy_wifi_and_one_vpn_packet():
    """The phone on WiFi reaches 5 organisations in every slot; the same phone on the VPN sends one packet."""
    rows = []
    for s in range(48):
        t = pd.Timestamp(START) + pd.Timedelta(minutes=5 * s + 1)
        for i, h in enumerate(["a.galaxus.com", "b.example.org", "c.foo.net", "d.bar.io", "e.baz.ch"]):
            rows.append({"Timestamp": t, "Source IP": "10.42.0.21", "Destination IP": f"8.8.4.{i}",
                         "Source Port": 50000, "Destination Port": 443, "IsDNS": False, "ResolvedHost": h})
    rows.append({"Timestamp": pd.Timestamp(START) + pd.Timedelta(minutes=3), "Source IP": PHONE,
                 "Destination IP": "8.8.4.9", "Source Port": 50000, "Destination Port": 443, "IsDNS": False,
                 "ResolvedHost": "x.qux.com"})
    return pd.DataFrame(rows)


def test_two_addresses_of_one_phone_get_one_cutoff_from_both():
    """Review of PR 47 (01.12.): the address that sorted last used to overwrite the other's cutoff (2, not 6)."""
    names = {"10.42.0.21": "alex_phone", PHONE: "alex_phone"}
    r = calibrate.calibrate([(START, _busy_wifi_and_one_vpn_packet())], 48, names, regular=1.1)
    # one device: the VPN packet's organisation joins the WiFi's five in the first slot (6, plus 1)
    assert r["device_cutoffs"] == {"alex_phone": 7} and r["cutoff"] == 7
    assert {t["device"] for t in r["top_slots"]} == {"alex_phone"}
    assert calibrate.calibrate([(START, _busy_wifi_and_one_vpn_packet())], 48, names, regular=1.1,
                               only=[PHONE])["device_cutoffs"] == {"alex_phone": 7}    # by IP, too


def test_a_device_with_only_dns_lookups_keeps_the_persons_cutoff():
    """A MacBook asleep all night only looks names up: its background is unknown, not 0 (cutoff 2)."""
    df = _night()
    dns = pd.DataFrame([{"Timestamp": pd.Timestamp(START) + pd.Timedelta(minutes=5 * s), "Source IP": "10.42.2.30",
                         "Destination IP": "10.42.2.1", "Source Port": 50000, "Destination Port": 53,
                         "IsDNS": True, "ResolvedHost": "swscan.apple.com"} for s in range(0, 48, 6)])
    names = {PHONE: "phone", MAC: "laptop", "10.42.2.30": "macbook"}
    r = calibrate.calibrate([(START, pd.concat([df, dns], ignore_index=True))], 48, names)
    assert "macbook" not in r["device_cutoffs"] and r["quiet_devices"] == ["laptop", "macbook"]
    # only its own poller is no known background either: asleep, so quiet as well
    assert r["device_cutoffs"] == {"phone": 6}
    prop = calibrate.proposed_in_use({}, r, [(START, START.replace(hour=5))], 0.2, 1)
    assert prop["calibration"]["quiet_devices"] == ["laptop", "macbook"] and "macbook" not in prop["device_cutoffs"]


def test_save_errors_are_reported_not_raised(tmp_path, monkeypatch, capsys):
    s = make_run(tmp_path)
    for k, v in {"CMN_DATA": s.data_dir, "CMN_PROCESSED": s.processed_dir, "CMN_RUN": s.run_dir,
                 "CMN_CACHE": s.cache_dir, "CMN_HOME": s.home_dir, "CMN_DEVICES": s.devices_csv,
                 "CMN_DAILY_TABLES": s.daily_tables}.items():
        monkeypatch.setenv(k, str(v))
    ProfileStore(s).upsert(Profile("tester", "Tester", DS, all_devices=True, devices=[Device(PHONE_IP, "phone")]))
    monkeypatch.setattr(calibrate, "MIN_CUTOFF", 99)                 # above the validator's 50
    assert calibrate.main(["tester", "--window", "2026-11-09 01:00", "2026-11-09 01:05", "--regular", "1.01",
                           "--save"]) == 1
    assert "not saved: in_use.cutoff" in capsys.readouterr().err
    assert ProfileStore(s).get("tester").in_use is None


def test_a_sleeping_laptop_with_one_poller_keeps_the_persons_cutoff():
    """Review of PR 47 (01.12.): with cutoff 2 from its poller alone, the next night's update
    check with 3 organisations would count as use."""
    names = {PHONE: "phone", MAC: "laptop"}
    r = calibrate.calibrate([(START, _night())], 48, names)
    assert "laptop" not in r["device_cutoffs"] and r["quiet_devices"] == ["laptop"] and r["cutoff"] == 6
    awake = _night()
    t = pd.Timestamp(START) + pd.Timedelta(minutes=101)
    awake = pd.concat([awake, pd.DataFrame([{"Timestamp": t, "Source IP": MAC, "Destination IP": "8.8.4.4",
                                             "Source Port": 50000, "Destination Port": 443, "IsDNS": False,
                                             "ResolvedHost": h} for h in ["swcdn.example.com", "updates.other.org"]])])
    r = calibrate.calibrate([(START, awake)], 48, names)
    assert r["device_cutoffs"] == {"phone": 6, "laptop": 3} and r["quiet_devices"] == []
