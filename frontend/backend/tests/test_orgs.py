"""'In use' for real devices from the different organisations per 5-minute slot and device (orgs.py),
per profile or behind CMN_ACTIVE_ORGS for real people (process/BackgroundTraffic.md)."""

import shutil
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from cmn_frontend import api, auth, daily, orgs, store
from cmn_frontend import observed as ob
from cmn_frontend.api import create_app, in_use_rule, orgs_cutoff
from cmn_frontend.daily import activity_bins
from cmn_frontend.export import export_dataset
from cmn_frontend.profiles import Device, Profile, ProfileStore, validate_in_use
from fixtures import DS, PHONE_IP, make_run

BINS = ob.BINS_PER_DAY
DAY = date(2026, 11, 29)
PHONE, MAC, GW = "10.42.2.21", "10.42.2.22", "10.42.2.1"


def slot(hhmm: str) -> int:
    return (int(hhmm[:2]) * 60 + int(hhmm[3:5])) // 5


def test_sync_and_infrastructure_do_not_count():
    for host in ["atm2.outlook.mira.tm.svc.cloud.microsoft", "outlook.office365.com", "imap.gmail.com",
                 "pop.gmx.net", "caldav.gmx.net", "p185-caldav.icloud.com", "calendar.google.com",
                 "gsa.apple.com", "gateway.icloud.com", "edge-090.usbos2.icloud-content.com",
                 "mask.apple-dns.net", "init.push-apple.com.akadns.net", "a1845.dscg2.akamai.net",
                 "h3.apis.apple.map.fastly.net", "ses.node.mnc001.mcc228.pub.3gppnetwork.org",
                 "_dns.resolver.arpa", "token.safebrowsing.apple", "one.one.one.one", None, "", "localhost",
                 # deployment background and names that never leave the home network
                 "integration.unisg.ch", "auth.pwlan.ch", "home-gateway.duckdns.org", "cmn-gateway.example.ts.net",
                 "alexs-macbook.local", "wpad.home", "router.lan", "fritz.box.fritz.box", "1.2.3.4", "2001:db8::1"]:
        assert orgs.counted_organisation(host) is None, host


def test_sites_count_as_their_organisation():
    assert orgs.counted_organisation("static03.galaxus.com") == "galaxus.com"
    assert orgs.counted_organisation("Claude.AI.") == "claude.ai"
    assert orgs.counted_organisation("mail.google.com") == "google.com"      # Gmail on the web is use
    assert orgs.counted_organisation("www.bbc.co.uk") == "bbc.co.uk"
    assert orgs.counted_organisation("www.example.com.au") == "example.com.au"
    assert orgs.counted_organisation("chat.cdn.whatsapp.net") == "whatsapp.net"
    assert orgs.counted_organisation("www.cafe.de") == "cafe.de"              # hex letters only: no address
    assert orgs.counted_organisation("studynet.unisg.ch") == "unisg.ch"       # only the sync host is out


def test_one_service_counts_once():
    """HP, 30.11.: Microsoft 365 apps syncing at night reached 12 Microsoft domains in one slot."""
    microsoft = ["roaming.officeapps.live.com", "x.sharepoint.com", "api.onedrive.com", "y.microsoftpersonalcontent.com",
                 "mobile.events.data.microsoft.com", "z.azurewebsites.net", "b.appcenter.ms", "substrate.office.com",
                 "edge.skype.com", "outlook.cloud.microsoft", "login.microsoftonline.com", "a.office.net"]
    assert {orgs.counted_organisation(h) for h in microsoft} == {"microsoft"}
    # other services stay apart (joining them cost too much recall, see the doc)
    assert orgs.counted_organisation("i.instagram.com") == "instagram.com"
    assert orgs.counted_organisation("www.gstatic.com") == "gstatic.com"
    assert orgs.counted_organisation("autodiscover-s.outlook.com") is None       # account discovery: sync
    # ad and analytics networks stay apart: they show content being loaded
    assert orgs.counted_organisation("securepubads.g.doubleclick.net") == "doubleclick.net"
    assert orgs.counted_organisation("www.google-analytics.com") == "google-analytics.com"
    assert orgs.counted_organisation("dns.quad9.net") is None and orgs.counted_organisation("dns.google") is None


def _packets(rows):
    ts = pd.to_datetime([f"2026-11-29 {t}" for t, _ in rows])
    return pd.DataFrame({"Timestamp": ts, "ResolvedHost": [h for _, h in rows],
                         "Source IP": "10.42.0.21", "Destination IP": "1.2.3.4"})


def test_per_slot_counts_different_organisations():
    df = _packets([
        ("05:30:01", "claude.ai"), ("05:30:02", "claude.ai"), ("05:31:00", "www.google.com"),
        ("05:31:10", "t1.gstatic.com"), ("05:32:00", "t2.gstatic.com"),      # same organisation
        ("05:33:00", "imap.gmail.com"), ("05:33:30", "gsa.apple.com"), ("05:34:00", None),
        ("05:35:00", "chat.cdn.whatsapp.net"),
    ])
    counts = orgs.per_slot(df, DAY, 5, BINS)
    s = slot("05:30")
    assert counts[s] == 3 and counts[s + 1] == 1 and sum(counts) == 4
    # the packet bins are unchanged, the counts come along
    bins = activity_bins(df, DAY, {})
    assert bins["total"][s] == 8 and bins["orgs"] == counts


def test_no_counts_without_hostnames():
    df = _packets([("05:30:01", "claude.ai")]).drop(columns=["ResolvedHost"])
    assert orgs.per_slot(df, DAY, 5, BINS) is None
    assert "orgs" not in activity_bins(df, DAY, {})


def _row(t, src, dst, host, dns=False, sport=50000, dport=443, ans_ips=None):
    return {"Timestamp": pd.Timestamp(f"2026-11-29 {t}"), "Source IP": src, "Destination IP": dst,
            "Source Port": sport, "Destination Port": dport, "IsDNS": dns, "ResolvedHost": host,
            "DNS_ANS_NAME": host if ans_ips else None, "DNS_ANS_IPS": ans_ips}


def test_dns_lookups_alone_do_not_count():
    lookups = [_row(f"03:00:0{i}", PHONE, GW, h, dns=True, dport=53) for i, h in enumerate(
        ["graph.instagram.com", "app-measurement.com", "api.segment.io", "sentry.io", "bugsnag.com",
         "settings.crashlytics.com", "api.mixpanel.com", "firebaseinstallations.googleapis.com"])]
    df = pd.DataFrame(lookups + [_row("03:01:00", PHONE, "31.13.1.1", "graph.instagram.com")])
    assert orgs.per_slot(df, DAY, 5, BINS)[slot("03:00")] == 1     # only Instagram exchanged traffic


def test_traffic_to_a_cname_target_counts_as_the_site():
    answer = _row("10:00:00", GW, PHONE, "www.galaxus.ch", dns=True, sport=53, dport=50000,
                  ans_ips="b'www.galaxus.ch.edgekey.net.',b'e1234.dscb.akamaiedge.net.',23.1.1.1")
    # the phone resolved the CNAME target itself, so its traffic carries the CDN's name
    data = [_row(f"10:05:{i:02d}", PHONE, "23.1.1.1", "e1234.dscb.akamaiedge.net") for i in range(50)]
    counts = orgs.per_slot(pd.DataFrame([answer] + data), DAY, 5, BINS)
    assert counts[slot("10:05")] == 1                                # galaxus.ch, not 0


def test_devices_are_counted_apart():
    rows = [_row("02:00:01", PHONE, "1.1.1.9", h) for h in
            ["a.whatsapp.net", "snapchat.com", "spotify.com", "googleapis.com"]]
    rows += [_row("02:00:02", MAC, "1.1.1.9", h) for h in ["dropbox.com", "adobe.io", "slack.com", "zoom.us"]]
    rows += [_row("02:00:03", GW, MAC, "zoom.us", dns=True, sport=53, dport=50000)]   # DNS answer to the Mac
    out = orgs.activity_orgs(pd.DataFrame(rows), DAY, 5, BINS, {PHONE: "phone", MAC: "mac"})
    s = slot("02:00")
    assert out["orgs"][s] == 4                                      # not 8: the background does not add up
    assert out["orgs_devices"]["phone"][s] == 4 and out["orgs_devices"]["mac"][s] == 4
    df = pd.DataFrame(rows)
    assert orgs.device_ips(df).iloc[-1] == MAC                       # the resolver is never the device


def test_empty_day_has_zero_counts_and_does_not_switch_the_rule():
    """Bug 3 of the review: one day without traffic switched the whole person back to packets."""
    bins = activity_bins(pd.DataFrame(columns=["Timestamp"]), DAY, {})
    assert bins["orgs"] == [0] * BINS
    days, acts = _night_of_syncing(n=14)
    acts[3] = {"total": [0] * BINS, "bin_minutes": 5, "devices": {}}   # an old empty record without counts
    days[3]["packets_kept"] = 0
    out = ob.build(days, acts, {}, active_orgs=8)
    assert out["params"]["active_rule"] == "orgs" and days[-1]["observed"]["online_hours"] == 4
    assert days[3]["observed"]["online_hours"] == 0 and not days[3]["observed"]["has_data"]


def _night_of_syncing(with_orgs=True, n=2, version=None):
    """Days with packets in every slot (background syncing), real use only 07:00-08:00 and
    19:00-22:00 (many organisations), 2 organisations otherwise."""
    days, acts = [], []
    for i in range(n):
        total = [300] * BINS
        org = [2] * BINS
        for b in list(range(7 * 12, 8 * 12)) + list(range(19 * 12, 22 * 12)):
            org[b] = 15
        days.append({"date": (date(2026, 11, 1) + pd.Timedelta(days=i)).isoformat(), "phase": "baseline",
                     "complete": True, "packets_kept": 1000, "metrics": {}})
        acts.append({"total": total, **({"orgs": org, "orgs_version": version} if with_orgs else {})})
    return days, acts


def test_packet_rule_by_default_sees_use_around_the_clock():
    days, acts = _night_of_syncing()
    out = ob.build(days, acts, {})
    assert out["params"]["active_rule"] == "packets" and out["params"]["active_orgs"] is None
    assert days[1]["observed"]["online_hours"] == 24 and days[1]["observed"]["quiet_start"] is None


def test_organisation_rule_finds_the_night():
    days, acts = _night_of_syncing()
    out = ob.build(days, acts, {}, active_orgs=8)
    assert out["params"]["active_rule"] == "orgs" and out["params"]["active_orgs"] == 8
    assert out["params"]["active_rule_reason"] == "ok"
    o = days[1]["observed"]
    assert o["online_hours"] == 4 and o["night_minutes"] == 0
    assert (o["quiet_start"], o["quiet_end"]) == (-120, 7 * 60)      # 22:00 the day before to 07:00


def test_never_two_rules_for_one_person():
    days, acts = _night_of_syncing()
    acts[0].pop("orgs")                                  # an old record without the counts
    out = ob.build(days, acts, {}, active_orgs=8)
    assert out["params"]["active_rule"] == "packets" and out["params"]["active_rule_reason"] == "missing"
    assert days[1]["observed"]["online_hours"] == 24


def test_counts_from_other_lists_are_not_mixed():
    """Bug 2: counts made with older lists must not be judged together with new ones."""
    days, acts = _night_of_syncing(version="new")
    acts[0]["orgs_version"] = "old"
    out = ob.build(days, acts, {}, active_orgs=8, orgs_version="new")
    assert out["params"]["active_rule"] == "packets" and out["params"]["active_rule_reason"] == "outdated"
    acts[0]["orgs_version"] = "new"
    assert ob.build(days, acts, {}, active_orgs=8, orgs_version="new")["params"]["active_rule"] == "orgs"


def test_changing_the_lists_recomputes_the_records(tmp_path, monkeypatch):
    app_dir = tmp_path / "app"
    (app_dir / "metrics").mkdir(parents=True)
    before = store.code_version(app_dir)
    copy = tmp_path / "orgs.py"
    shutil.copy(orgs.__file__, copy)
    copy.write_text(copy.read_text() + "\n# one more host\n")
    monkeypatch.setattr(orgs, "__file__", str(copy))
    assert store.code_version(app_dir) != before


def test_hostless_traffic_is_named_on_the_day():
    days, acts = _night_of_syncing()
    acts[1]["orgs_unknown_share"] = 0.8
    ob.build(days, acts, {}, active_orgs=8)
    assert "80 % of the traffic had no hostname" in days[1]["observed"]["in_use_note"]
    assert "in_use_note" not in days[0]["observed"]


def test_rule_per_profile(monkeypatch):
    real = Profile.from_json({"id": "alex", "name": "Alex", "source": "gw_alex_a"})
    scripted = Profile.from_json({"id": "maria", "name": "Maria", "source": "gw_insomnia_a", "persona": "insomnia"})
    monkeypatch.delenv("CMN_ACTIVE_ORGS", raising=False)
    assert orgs_cutoff(real) == 0 and orgs_cutoff(scripted) == 0
    monkeypatch.setenv("CMN_ACTIVE_ORGS", "8")
    assert orgs_cutoff(real) == 8 and orgs_cutoff(scripted) == 0
    monkeypatch.setenv("CMN_ACTIVE_ORGS", "nonsense")
    assert orgs_cutoff(real) == 0
    # the profile's own setting decides, also against the persona and the global setting
    calibrated = Profile.from_json({"id": "alex", "name": "Alex", "source": "gw_alex_a",
                                    "in_use": {"rule": "orgs", "cutoff": 5, "exclude": ["sync.example.org"]}})
    r = in_use_rule(calibrated)
    assert r["rule"] == "orgs" and r["cutoff"] == 5 and r["version"] == orgs.signature(["sync.example.org"])
    assert r["version"] != orgs.signature()
    monkeypatch.setenv("CMN_ACTIVE_ORGS", "8")
    assert in_use_rule(Profile.from_json({"id": "x", "name": "X", "source": "s", "in_use": {"rule": "packets"}}))["rule"] == "packets"
    scripted.in_use = {"rule": "orgs"}
    assert in_use_rule(scripted)["cutoff"] == 8


def test_in_use_setting_is_validated():
    validate_in_use({"rule": "orgs", "cutoff": 6, "exclude": ["integration.unisg.ch"], "criteria_filter": True})
    for bad in ({"rule": "bytes"}, {"cutoff": 0}, {"cutoff": True}, {"exclude": "a.b"}, {"exclude": ["not a host"]},
                {"criteria_filter": "yes"}):
        with pytest.raises(ValueError):
            validate_in_use(bad)


def test_reference_compares_use_only_under_the_same_rule(tmp_path, monkeypatch):
    s = make_run(tmp_path)
    ProfileStore(s).upsert(Profile("ref", "Ref", DS, reference="all"))
    vals = {"online_hours": [5.0 + i for i in range(8)], "chat_sessions": [3.0] * 8}
    monkeypatch.setattr(api, "_reference_values", lambda p, settings: (vals, "packets"))
    viewed = Profile("me", "Me", "gw_other_a")
    same = api.healthy_reference(s, viewed, with_values=True, rule="packets")
    other = api.healthy_reference(s, viewed, with_values=True, rule="orgs")
    assert "online_hours" in same["values"] and "online_hours" not in other["values"]
    assert other["values"]["chat_sessions"] == [3.0] * ob.MIN_REFERENCE_PERSON_DAYS


def test_editing_a_profile_keeps_its_calibration(tmp_path):
    s = make_run(tmp_path)
    export_dataset(DS, s)
    ProfileStore(s).upsert(Profile("alex", "Alex", DS, devices=[Device(PHONE_IP, "phone")],
                                   in_use={"rule": "orgs", "cutoff": 6}))
    auth.UserStore(s.home_dir).add("doc", "pw-doc", "multi", ["*"])
    c = TestClient(create_app(s))
    assert c.post("/api/login", json={"username": "doc", "password": "pw-doc"}).status_code == 200
    r = c.put("/api/profiles/alex", json={"name": "Alex R.", "source": DS, "all_devices": True,
                                           "devices": [{"ip": PHONE_IP, "label": "phone"}]})
    assert r.status_code == 200, r.text
    assert ProfileStore(s).get("alex").in_use == {"rule": "orgs", "cutoff": 6}


def test_person_settings_reach_the_day_records(tmp_path):
    """Own excluded hosts change the counts (and recompute the days); the criteria filter removes
    them from the metrics too."""
    s = make_run(tmp_path)
    export_dataset(DS, s)
    day = date(2026, 11, 8)
    plain = store.DayStore(s.cache_dir).load(DS, day)
    assert max(plain["activity"]["orgs"]) == 1 and plain["activity"]["orgs_version"] == orgs.signature()
    stats = export_dataset(DS, s, in_use={"exclude": ["www.nzz.ch"]})
    assert stats["cached"] == 0                                      # a new setting recomputes the days
    own = store.DayStore(s.cache_dir).load(DS, day)
    assert max(own["activity"]["orgs"]) == 0 and own["activity"]["orgs_version"] == orgs.signature(["www.nzz.ch"])
    assert own["packets_kept"] == plain["packets_kept"]              # the metrics still see the traffic
    assert export_dataset(DS, s, in_use={"exclude": ["www.nzz.ch"]})["computed"] == 0
    export_dataset(DS, s, in_use={"exclude": ["www.nzz.ch"], "criteria_filter": True})
    filtered = store.DayStore(s.cache_dir).load(DS, day)
    assert filtered["packets_kept"] == 0 and filtered["in_use_signature"].endswith("-cf")


def test_criteria_filter_keeps_content_and_cloud_uploads():
    hosts = ["imap.gmail.com", "gsa.apple.com", "a1845.dscg2.akamai.net", "srf-vod-amd.akamaized.net",
             "p01-content.icloud-content.com", "www.icloud.com", None, "www.nzz.ch", "integration.unisg.ch",
             "cmn-gateway.example.ts.net"]
    df = pd.DataFrame({"ResolvedHost": hosts})
    assert orgs.criteria_background_mask(df).tolist() == [True, True, False, False, False, False, False, False, True,
                                                          True]
    assert orgs.criteria_background_mask(df, ["www.nzz.ch"]).tolist()[7]
    assert daily.InUseOptions.of({"criteria_filter": True}).signature().endswith("-cf")


def test_calls_to_bare_addresses_count_when_switched_on():
    """Calls and games go to addresses without a hostname (scripted devices: 100 % of call slots)."""
    rows = [_row("23:00:00", PHONE, "157.240.1.1", None, dport=3478)] * 1200       # a call via a relay
    rows += [_row("23:00:01", PHONE, "1.1.1.9", "a.whatsapp.net")]
    out = orgs.activity_orgs(pd.DataFrame(rows), DAY, 5, BINS, {PHONE: "phone"})
    s = slot("23:00")
    assert out["orgs"][s] == 1 and out["orgs_hostless"][s] == 1200 and out["orgs_hostless_devices"]["phone"][s] == 1200
    days, acts = _night_of_syncing()
    acts[1]["orgs_hostless"] = [0] * BINS
    acts[1]["orgs_hostless"][s] = 1200
    acts[0]["orgs_hostless"] = [0] * BINS
    ob.build(days, acts, {}, active_orgs=8)
    assert days[1]["observed"]["online_hours"] == 4                  # off: the call is missed
    out = ob.build(days, acts, {}, active_orgs=8, active_hostless=1000)
    assert days[1]["observed"]["online_hours"] == 4 + 5 / 60 and out["params"]["active_hostless"] == 1000
    acts[0].pop("orgs_hostless")                                      # an older record without the counts
    assert ob.build(days, acts, {}, active_orgs=8, active_hostless=1000)["params"]["active_rule_reason"] == "missing"


def test_a_laptop_left_on_gets_its_own_cutoff():
    days, acts = _night_of_syncing()
    for a in acts:
        phone, laptop = list(a["orgs"]), [0] * BINS
        for s in range(0, 6 * 12):
            laptop[s] = 9                                          # the laptop's own background at night
        a["orgs_devices"] = {"phone": phone, "laptop": laptop}
        a["orgs"] = [max(x, y) for x, y in zip(phone, laptop)]
    ob.build(days, acts, {}, active_orgs=8)
    assert days[1]["observed"]["night_minutes"] == 360             # one cutoff: the laptop looks like use
    out = ob.build(days, acts, {}, active_orgs=8, device_cutoffs={"laptop": 11})
    assert days[1]["observed"]["night_minutes"] == 0 and days[1]["observed"]["online_hours"] == 4
    assert out["params"]["active_device_cutoffs"] == {"laptop": 11}
    acts[0].pop("orgs_devices")                                    # an older record without them
    assert ob.build(days, acts, {}, active_orgs=8, device_cutoffs={"laptop": 11})["params"]["active_rule_reason"] == "missing"
    validate_in_use({"device_cutoffs": {"alex_laptop": 11, "10.42.2.21": 6}})
    with pytest.raises(ValueError):
        validate_in_use({"device_cutoffs": {"laptop": 0}})


def test_real_devices_are_named_by_the_profile_and_renamed_for_the_person(tmp_path):
    from cmn_frontend.export import tasks
    s = make_run(tmp_path)
    ProfileStore(s).upsert(Profile("alex", "Alex", DS, all_devices=True, devices=[Device(PHONE_IP, "alex_phone")],
                                   in_use={"rule": "orgs", "cutoff": 6, "device_cutoffs": {"alex_phone": 6, "10.42.9.9": 11}}))
    t = tasks(s, [DS])[0]
    assert t[3] == {PHONE_IP: "alex_phone"} and t[4]["cutoff"] == 6     # the source task names her devices
    export_dataset(*t[:1], s, ips=t[1], cache_name=t[2], labels=t[3], in_use=t[4])
    rec = store.DayStore(s.cache_dir).load(DS, date(2026, 11, 8))
    assert list(rec["activity"]["orgs_devices"]) == ["alex_phone"]
    tl = {"persona": {"id": "x", "name": "x"}, "profile": {"devices": [{"ip": PHONE_IP, "label": "alex_phone"}]},
          "days": [], "observed": {"params": {"active_device_cutoffs": {"alex_phone": 6, "10.42.9.9": 11}},
                                   "flags": [], "tracks": [], "reference": None}}
    out = api.for_person(tl)
    assert out["observed"]["params"]["active_device_cutoffs"] == {"Device 1": 6, "Device 2": 11}


def test_one_phone_with_two_addresses_and_no_broadcast_device():
    rows = [_row("02:00:01", PHONE, "1.1.1.9", "a.example.org"), _row("02:00:02", PHONE, "1.1.1.9", "b.example.net"),
            _row("02:05:01", "10.42.0.21", "1.1.1.9", "c.example.com"),               # the same phone on WiFi
            _row("02:05:02", "10.42.0.21", "255.255.255.255", "d.example.ch")]        # a broadcast
    out = orgs.activity_orgs(pd.DataFrame(rows), DAY, 5, BINS, {PHONE: "phone", "10.42.0.21": "phone"})
    assert list(out["orgs_devices"]) == ["phone"]
    assert out["orgs_devices"]["phone"][slot("02:00")] == 2 and out["orgs_devices"]["phone"][slot("02:05")] == 2
    assert "255.255.255.255" not in orgs.device_ips(pd.DataFrame(rows)).tolist()
    dhcp = pd.DataFrame([_row("02:06:00", "0.0.0.0", "255.255.255.255", "e.example.de")])
    assert orgs.device_ips(dhcp).tolist() == [None]
    assert orgs.activity_orgs(dhcp, DAY, 5, BINS, {})["orgs_devices"] == {}


def test_a_phone_switching_networks_reaches_the_organisations_of_both_addresses():
    """Review of PR 47 (01.12.): WiFi and VPN in one slot were merged by the larger count (4), not 8."""
    wifi, vpn = "10.42.0.21", "10.42.2.21"
    rows = [_row(f"08:0{i}:00", wifi, "1.1.1.9", h) for i, h in enumerate(["a.one.ch", "b.two.ch", "c.three.ch", "d.four.ch"])]
    rows += [_row(f"08:0{i}:30", vpn, "1.1.1.9", h) for i, h in enumerate(["e.five.ch", "f.six.ch", "g.seven.ch", "a.one.ch"])]
    out = orgs.activity_orgs(pd.DataFrame(rows), DAY, 5, BINS, {wifi: "alex_phone", vpn: "alex_phone"})
    assert list(out["orgs_devices"]) == ["alex_phone"]
    assert out["orgs_devices"]["alex_phone"][slot("08:00")] == 7 and out["orgs"][slot("08:00")] == 7
    hostless = [_row("08:01:00", wifi, "1.1.1.9", None), _row("08:02:00", vpn, "1.1.1.9", None)]
    out = orgs.activity_orgs(pd.DataFrame(rows + hostless), DAY, 5, BINS, {wifi: "alex_phone", vpn: "alex_phone"})
    assert out["orgs_hostless_devices"]["alex_phone"][slot("08:00")] == 2


def test_packet_bins_of_two_addresses_with_one_name_add_up():
    """Review of PR 47 (01.12.): the second address used to replace the first one's bins."""
    wifi, vpn = "10.42.0.21", "10.42.2.21"
    df = pd.DataFrame([_row("08:00:00", wifi, "1.1.1.9", "a.one.ch")] * 30 + [_row("08:01:00", vpn, "1.1.1.9", "b.two.ch")] * 5)
    bins = activity_bins(df, DAY, {wifi: "alex_phone", vpn: "alex_phone"})
    assert list(bins["devices"]) == ["alex_phone"] and bins["devices"]["alex_phone"][slot("08:00")] == 35
    # the part over the VPN (mobile data, away from home) is kept apart for the weekly-plan suggestions
    assert list(bins["devices_vpn"]) == ["alex_phone"] and bins["devices_vpn"]["alex_phone"][slot("08:00")] == 5
    home_only = activity_bins(df, DAY, {wifi: "laptop"})
    assert "devices_vpn" not in home_only


def test_renaming_a_device_recomputes_the_days(tmp_path):
    """Review of PR 47 (01.12.): records kept the old device names, so a device cutoff by name never matched."""
    s = make_run(tmp_path)
    first = export_dataset(DS, s, labels={PHONE_IP: "phone"})
    assert first["computed"] + first["imported"] > 0
    again = export_dataset(DS, s, labels={PHONE_IP: "phone"})
    assert again["computed"] + again["imported"] == 0                 # nothing changed: all cached
    renamed = export_dataset(DS, s, labels={PHONE_IP: "alex_phone"})
    assert renamed["cached"] == 0
    rec = store.DayStore(s.cache_dir).load(DS, date(2026, 11, 8))
    assert "alex_phone" in rec["activity"]["devices"] and "phone" not in rec["activity"]["devices"]


def test_device_numbers_are_the_same_in_the_overview_and_the_day_view():
    """Review of PR 47 (01.12.): an unlabelled device with its own cutoff got another number per view."""
    profile = [{"ip": PHONE_IP, "label": "alex_phone"}]
    cutoffs = {"alex_phone": 6, "10.42.0.60": 9}
    overview = api.person_device_names(profile, (), cutoff_keys=cutoffs)
    day_view = api.person_device_names(profile, ["alex_phone", "10.42.0.50", "10.42.0.60"], cutoff_keys=cutoffs)
    assert overview["10.42.0.60"] == day_view["10.42.0.60"] == "Device 2"
    assert day_view["10.42.0.50"] == "Device 3"


def test_the_person_sees_no_device_names_or_learned_hosts():
    """In use settings name the devices and hold the calibration's learned hosts (Teams, SharePoint,
    LinkedIn): clinicians and parents only. A phone with two addresses is one device for the person."""
    devs = [{"ip": PHONE_IP, "label": "alex_phone"}, {"ip": "10.42.0.22", "label": "alex_laptop"},
            {"ip": "10.42.2.21", "label": "alex_phone"}]
    in_use = {"rule": "orgs", "cutoff": 8, "device_cutoffs": {"alex_phone": 6, "alex_laptop": 8},
              "exclude": ["universitaetstgallen-my.sharepoint.com"], "calibration": {"learned": ["www.linkedin.com"]}}
    tl = {"persona": {"id": "alex", "name": "Alex"}, "profile": {"devices": devs, "in_use": in_use},
          "days": [], "observed": {"params": {"active_device_cutoffs": in_use["device_cutoffs"]},
                                   "flags": [], "tracks": [], "reference": None}}
    out = api.for_person(tl)
    assert out["profile"]["in_use"] is None
    assert not any(w in str(out) for w in ("alex_laptop", "alex_phone", "sharepoint", "linkedin"))
    assert out["profile"]["devices"] == [{"ip": "", "label": "Device 1"}, {"ip": "", "label": "Device 2"}]
    assert out["observed"]["params"]["active_device_cutoffs"] == {"Device 1": 6, "Device 2": 8}


def test_the_person_list_hides_the_setting_too(tmp_path):
    s = make_run(tmp_path)
    export_dataset(DS, s)
    ProfileStore(s).upsert(Profile("alex", "Alex", DS, devices=[Device(PHONE_IP, "alex_phone"),
                                                                Device("10.42.2.21", "alex_phone")],
                                   in_use={"rule": "orgs", "cutoff": 6, "exclude": ["www.linkedin.com"]}))
    auth.UserStore(s.home_dir).add("alex", "pw-alex", "single", ["alex"])
    c = TestClient(create_app(s))
    assert c.post("/api/login", json={"username": "alex", "password": "pw-alex"}).status_code == 200
    cfg = c.get("/api/profiles").json()[0]["config"]
    assert cfg["in_use"] is None and cfg["devices"] == [{"ip": "", "label": "Device 1"}]
    assert "linkedin" not in str(c.get("/api/profiles/alex").json())
