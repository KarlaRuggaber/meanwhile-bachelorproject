"""The laptop night rule (process/LaptopNightRule.md): for listed devices, a lone slot in use between
00:00 and 06:00 does not count. Open browser tabs on a laptop that did not sleep refresh about once an
hour and reach just enough organisations for one slot (seen on a real laptop)."""

from types import SimpleNamespace

import pandas as pd
import pytest

from cmn_frontend import api, daily
from cmn_frontend import inuse_eval as ev
from cmn_frontend import observed as ob
from cmn_frontend.profiles import Device, Profile, resolve_devices, validate, validate_in_use

BINS = ob.BINS_PER_DAY


def slot(hhmm: str) -> int:
    return (int(hhmm[:2]) * 60 + int(hhmm[3:])) // 5


def slots(*times: str) -> list[bool]:
    a = [False] * BINS
    for t in times:
        a[slot(t)] = True
    return a


def on(a: list[bool]) -> list[str]:
    return [f"{i * 5 // 60:02d}:{i * 5 % 60:02d}" for i, x in enumerate(a) if x]


def counts(**at: int) -> list[int]:
    """Organisations per slot, e.g. counts(h0100=7) puts 7 at 01:00."""
    c = [0] * BINS
    for k, v in at.items():
        c[slot(f"{k[1:3]}:{k[3:5]}")] = v
    return c


def activity(laptop: list[int], phone: list[int] | None = None, **extra) -> dict:
    phone = phone or [0] * BINS
    per = {"alex_laptop": laptop, "alex_phone": phone}
    return {"total": [1] * BINS, "orgs": [max(x, y) for x, y in zip(laptop, phone)], "orgs_devices": per,
            "orgs_version": "v", **extra}


# ── the helper ───────────────────────────────────────────────────────────────────────────────

def test_a_lone_night_slot_is_dropped_two_in_a_row_stay():
    a = slots("01:00", "02:05", "02:10", "03:45")
    assert on(ob.drop_isolated_night(a)) == ["02:05", "02:10"]


def test_daytime_is_unchanged():
    a = slots("06:00", "09:00", "13:30", "23:55")
    assert ob.drop_isolated_night(a) == a


def test_edges_of_the_window():
    # neighbours are looked up over the whole day: 05:55 stays when 06:00 is in use
    assert on(ob.drop_isolated_night(slots("05:55", "06:00"))) == ["05:55", "06:00"]
    assert on(ob.drop_isolated_night(slots("05:55"))) == []
    assert on(ob.drop_isolated_night(slots("00:00", "00:05"))) == ["00:00", "00:05"]
    # never looked up in the day before: a lone 00:00 goes even if 23:55 the day before was in use
    assert on(ob.drop_isolated_night(slots("00:00"))) == []


# ── the portal (observed) ────────────────────────────────────────────────────────────────────

def test_only_listed_devices_lose_their_lone_night_slots():
    a = activity(counts(h0100=7, h0205=7, h0345=9, h1400=8), counts(h0300=6))
    cut = {"alex_laptop": 7, "alex_phone": 6}
    before = ob._orgs_active(a, 7, device_cutoffs=cut)
    assert on(before) == ["01:00", "02:05", "03:00", "03:45", "14:00"]
    after = ob._orgs_active(a, 7, device_cutoffs=cut, night_isolated=["alex_laptop"])
    assert on(after) == ["03:00", "14:00"]            # the phone's check at 03:00 and the laptop by day stay


def test_a_device_that_is_not_there_changes_nothing():
    """With the list set, the slots are built per device (with each device's own hostless packets). For
    devices that are not listed this gives the same as the combined counts."""
    host = {"alex_laptop": counts(h0330=400), "alex_phone": counts(h0400=200), "10.42.9.9": counts(h0500=500)}
    a = activity(counts(h0100=7, h1000=12), counts(h0300=6), orgs_hostless=[max(v) for v in zip(*host.values())],
                 orgs_hostless_devices=host)
    for kw in ({}, {"device_cutoffs": {"alex_laptop": 7, "alex_phone": 6}}):
        assert ob._orgs_active(a, 6, 300, night_isolated=["nobody"], **kw) == ob._orgs_active(a, 6, 300, **kw)


def test_hostless_counts_before_the_rule():
    """A lone night slot that counts only through the laptop's packets without a hostname is dropped too,
    in the portal and in the export alike; a call over several slots stays."""
    host = {"alex_laptop": counts(h0200=500, h1500=500, h1505=500)}
    a = activity(counts(), orgs_hostless=host["alex_laptop"], orgs_hostless_devices=host)
    act = ob._orgs_active(a, 7, 300, night_isolated=["alex_laptop"])
    assert on(act) == ["15:00", "15:05"]
    opts = daily.InUseOptions.of({"rule": "orgs", "cutoff": 7, "hostless": 300,
                                  "night_isolated_devices": ["alex_laptop"]})
    exported = daily.active_slots(a, opts)
    assert on(exported["alex_laptop"].tolist()) == ["15:00", "15:05"]


def test_portal_and_export_give_the_same_slots():
    a = activity(counts(h0010=9, h0015=8, h0400=7, h0555=7, h0600=8, h1200=7), counts(h0130=6, h0300=9))
    in_use = {"rule": "orgs", "cutoff": 7, "device_cutoffs": {"alex_laptop": 7, "alex_phone": 6},
              "night_isolated_devices": ["alex_laptop"]}
    opts = daily.InUseOptions.of(in_use)
    per_device = daily.active_slots(a, opts)
    combined = [any(v[i] for v in per_device.values()) for i in range(BINS)]
    portal = ob._orgs_active(a, 7, device_cutoffs=in_use["device_cutoffs"], night_isolated=["alex_laptop"])
    assert combined == portal
    assert on(per_device["alex_laptop"].tolist()) == ["00:10", "00:15", "05:55", "06:00", "12:00"]
    assert on(per_device["alex_phone"].tolist()) == ["01:30", "03:00"]


def test_a_lone_laptop_slot_after_0500_no_longer_ends_the_quiet_window():
    """Before 05:00 a short use never ends the quiet window; between 05:00 and 06:00 it does, so there the
    rule moves "back online" to the next real use."""
    prev = activity(counts(h2200=9, h2205=9))
    today = activity(counts(h0530=7, h0700=9, h0705=9))
    cut = {"alex_laptop": 7}
    q = ob.quiet_window(ob._orgs_active(prev, 7, device_cutoffs=cut), ob._orgs_active(today, 7, device_cutoffs=cut))
    assert q["quiet_end"] == 5 * 60 + 30
    q = ob.quiet_window(ob._orgs_active(prev, 7, device_cutoffs=cut, night_isolated=["alex_laptop"]),
                        ob._orgs_active(today, 7, device_cutoffs=cut, night_isolated=["alex_laptop"]))
    assert q["quiet_end"] == 7 * 60


def test_status_needs_the_counts_per_device():
    a = activity(counts(h0100=7))
    plain = {k: v for k, v in a.items() if k != "orgs_devices"}
    assert ob.orgs_status([a], 7, "v", night_isolated=["alex_laptop"]) == "ok"
    assert ob.orgs_status([plain], 7, "v", night_isolated=["alex_laptop"]) == "missing"
    with_host = {**a, "orgs_hostless": [0] * BINS}
    assert ob.orgs_status([with_host], 7, "v", 300, night_isolated=["alex_laptop"]) == "missing"
    assert ob.orgs_status([with_host], 7, "v", 300) == "ok"                       # without the rule as before


def test_build_reports_the_rule_and_counts_fewer_night_minutes():
    days = [{"date": "2026-12-02", "phase": "baseline", "complete": True, "metrics": {}}]
    a = [activity(counts(h0100=7, h0205=7, h0345=9, h1400=8, h1405=8))]
    cut = {"alex_laptop": 7, "alex_phone": 6}
    before = ob.build([dict(d) for d in days], a, {}, active_orgs=7, orgs_version="v", device_cutoffs=cut)
    after_days = [dict(d) for d in days]
    after = ob.build(after_days, a, {}, active_orgs=7, orgs_version="v", device_cutoffs=cut,
                     night_isolated=["alex_laptop"])
    assert after["params"]["active_night_isolated"] == ["alex_laptop"]
    assert before["params"]["active_night_isolated"] is None
    assert after_days[0]["observed"]["night_minutes"] == 0.0
    assert after_days[0]["observed"]["online_hours"] == pytest.approx(10 / 60)


# ── profile, export options, person view ─────────────────────────────────────────────────────

def test_profile_setting_is_validated():
    validate_in_use({"rule": "orgs", "cutoff": 7, "night_isolated_devices": ["alex_laptop", "10.42.0.22"]})
    for bad in ({"night_isolated_devices": "alex_laptop"}, {"night_isolated_devices": [""]},
                {"night_isolated_devices": [3]}):
        with pytest.raises(ValueError):
            validate_in_use(bad)


def test_listed_devices_are_resolved_to_the_record_keys():
    """The day records name a device by the profile's name for it, any other device by its IP. An IP of a
    named device, stray spaces and doubles still reach the right device; an unknown name is rejected."""
    devs = [Device("10.42.0.21", "alex_phone"), Device("10.42.0.22", "alex_laptop")]
    as_dicts = [{"ip": d.ip, "label": d.label} for d in devs]
    entries = [" alex_laptop", "10.42.0.22", "10.42.0.23", "alex_tablet", ""]
    keys, unmatched = resolve_devices(entries, as_dicts, all_devices=False)
    assert keys == ["alex_laptop"] and unmatched == ["10.42.0.23", "alex_tablet"]   # .23: a typo for .22
    keys, unmatched = resolve_devices(entries, as_dicts, all_devices=True)            # .23 may be unlisted
    assert keys == ["alex_laptop", "10.42.0.23"] and unmatched == ["alex_tablet"]
    p = Profile("alex", "Alex", "gw_alex_a", devices=devs,
                in_use={"rule": "orgs", "cutoff": 7, "night_isolated_devices": ["10.42.0.22 "]})
    assert p.resolved_in_use["night_isolated_devices"] == ["alex_laptop"]
    assert api.in_use_rule(p)["night_isolated"] == ["alex_laptop"]
    validate(p, ["gw_alex_a"])
    bad = Profile("alex", "Alex", "gw_alex_a", devices=devs,
                  in_use={"rule": "orgs", "cutoff": 7, "night_isolated_devices": ["alex_mac"]})
    with pytest.raises(ValueError, match="alex_mac matches no device"):
        validate(bad, ["gw_alex_a"])
    assert bad.resolved_in_use["night_isolated_devices"] == []          # a hand-edited file: ignored


def test_the_export_gets_the_resolved_list(tmp_path, monkeypatch):
    from cmn_frontend import export
    from cmn_frontend.profiles import ProfileStore
    devs = [Device("10.42.0.22", "alex_laptop")]
    p = Profile("alex", "Alex", "gw_alex_a", devices=devs,
                in_use={"rule": "orgs", "cutoff": 7, "night_isolated_devices": ["10.42.0.22"]})
    monkeypatch.setattr(ProfileStore, "all", lambda self: [p])
    task = export.tasks(SimpleNamespace(processed_dir=tmp_path, home_dir=tmp_path), ["gw_alex_a"])[0]
    assert task[4]["night_isolated_devices"] == ["alex_laptop"]
    assert daily.InUseOptions.of(task[4]).night_isolated == ("alex_laptop",)


def test_switching_it_on_recomputes_only_that_person():
    base = {"rule": "orgs", "cutoff": 7, "device_cutoffs": {"alex_laptop": 7}}
    plain = daily.InUseOptions.of(base)
    listed = daily.InUseOptions.of({**base, "night_isolated_devices": ["alex_laptop"]})
    assert plain.night_isolated == () and listed.night_isolated == ("alex_laptop",)
    assert plain.signature() != listed.signature()
    # the signature without the setting is the one every existing day record carries
    assert plain.signature() == daily.InUseOptions(plain.exclude, False, 7, (("alex_laptop", 7),), 0, True).signature()
    # the packet rule has no in-use slots for the criteria, so the setting does nothing there
    assert daily.InUseOptions.of({"rule": "packets", "night_isolated_devices": ["alex_laptop"]}).night_isolated == ()


def test_in_use_rule_passes_the_list_on():
    p = Profile("alex", "Alex", "gw_alex_a", devices=[Device("10.42.0.22", "alex_laptop")],
                in_use={"rule": "orgs", "cutoff": 7, "night_isolated_devices": ["alex_laptop"]})
    assert api.in_use_rule(p)["night_isolated"] == ["alex_laptop"]
    assert api.in_use_rule(Profile("x", "X", "gw_x"))["night_isolated"] is None


def test_the_person_sees_device_numbers_not_names():
    devs = [{"ip": "10.42.0.21", "label": "alex_phone"}, {"ip": "10.42.0.22", "label": "alex_laptop"}]
    in_use = {"rule": "orgs", "cutoff": 7, "device_cutoffs": {"alex_phone": 6},
              "night_isolated_devices": ["alex_laptop"]}
    tl = {"persona": {"id": "alex", "name": "Alex"}, "profile": {"devices": devs, "in_use": in_use},
          "days": [], "observed": {"params": {"active_device_cutoffs": {"alex_phone": 6},
                                              "active_night_isolated": ["alex_laptop"]},
                                   "flags": [], "tracks": [], "reference": None}}
    out = api.for_person(tl)
    assert "alex_laptop" not in str(out)
    assert out["observed"]["params"]["active_night_isolated"] == ["Device 2"]
    assert out["observed"]["params"]["active_device_cutoffs"] == {"Device 1": 6}
    assert [d["label"] for d in out["profile"]["devices"]] == ["Device 1", "Device 2"]


def test_every_view_numbers_the_devices_the_same_way():
    """Overview, person list and day view take their numbers from one place (in_use_device_keys): an
    entry by IP is the named laptop, and an entry that matches nothing adds no extra device."""
    devs = [{"ip": "10.42.0.21", "label": "alex_phone"}, {"ip": "10.42.0.22", "label": "alex_laptop"}]
    for night in (["alex_laptop"], ["10.42.0.22"], [" alex_laptop ", "alex_mac"]):
        in_use = {"rule": "orgs", "cutoff": 7, "device_cutoffs": {"alex_phone": 6}, "night_isolated_devices": night}
        keys = api.in_use_device_keys(in_use, devs)
        assert keys == ["alex_laptop", "alex_phone"]
        names = api.person_device_names(devs, ["alex_laptop", "alex_phone"], cutoff_keys=keys)
        assert names == {"alex_phone": "Device 1", "alex_laptop": "Device 2"}
    # the day view no longer depends on whether the rule is active (packet fallback): same numbers
    packets = {"rule": "packets", "device_cutoffs": {"alex_phone": 6}, "night_isolated_devices": ["alex_laptop"]}
    assert api.in_use_device_keys(packets, devs) == ["alex_laptop", "alex_phone"]


# ── the evaluation (inuse_eval) ──────────────────────────────────────────────────────────────

def test_eval_looks_up_neighbours_by_slot_not_by_row():
    """One row per device and slot with traffic: the next row can be an hour later, a slot without a row
    had no traffic, and another device's slot is no neighbour."""
    feat = pd.DataFrame({
        "date": ["2026-12-02"] * 6,
        "device": ["laptop", "laptop", "laptop", "laptop", "phone", "laptop"],
        "slot": [slot("01:00"), slot("02:05"), slot("02:10"), slot("03:45"), slot("03:50"), slot("09:00")],
        "orgs": [7, 7, 8, 9, 9, 7]})
    hit = ev.drop_isolated_night_rows(feat, feat["orgs"] >= 7, {"laptop"})
    assert hit.tolist() == [False, True, True, False, True, True]    # the phone is not listed: its 03:50 stays


def test_eval_applies_the_rule_only_to_its_devices():
    """As in the portal: a phone's real check at 3 am is never dropped. With several devices in the
    features the rule needs to be told which ones it is for, otherwise it is not scored."""
    feat = pd.DataFrame({"date": ["2026-12-02"] * 2, "device": ["laptop", "phone"],
                         "slot": [slot("01:00"), slot("03:00")], "orgs": [7, 7],
                         **{f: [0, 0] for f in ev.FEATURES if f != "orgs"}})
    grid = ev.grid_of(["2026-12-02"])
    rule = next(r for r in ev.candidate_rules() if r.name == "orgs >= 7, lone night slots dropped")
    with pytest.raises(ValueError, match="--night-devices"):
        ev.predict(feat, rule, grid)
    pred = ev.predict(feat, rule, grid, ["laptop"])
    assert not pred[("2026-12-02", slot("01:00"))] and pred[("2026-12-02", slot("03:00"))]
    minutes = pd.Series([0, 0, 0, 5], index=pd.MultiIndex.from_tuples(
        [("2026-12-02", h) for h in (0, 1, 2, 3)], names=["date", "hour"]))
    plain = ev.score_hours(feat, minutes)
    assert not any(plain["rule"].str.contains("lone night"))         # skipped, not scored wrongly
    named = ev.score_hours(feat, minutes, night_devices=["laptop"]).set_index("rule")
    assert named.loc["orgs >= 7, lone night slots dropped", "false_alarm_hours"] == 0
    assert named.loc["orgs >= 7", "false_alarm_hours"] == 1


def test_eval_has_the_rule_as_a_candidate():
    rules = [r for r in ev.candidate_rules() if r.night_isolated]
    assert any(r.name == "orgs >= 7, lone night slots dropped" for r in rules)
    feat = pd.DataFrame({"date": ["2026-12-02"] * 3, "device": ["laptop"] * 3,
                         "slot": [slot("01:00"), slot("14:00"), slot("14:05")], "orgs": [7, 7, 7],
                         **{f: [0, 0, 0] for f in ev.FEATURES if f != "orgs"}})
    grid = ev.grid_of(["2026-12-02"])
    rule = next(r for r in rules if r.name == "orgs >= 7, lone night slots dropped")
    pred = ev.predict(feat, rule, grid)
    assert not pred[("2026-12-02", slot("01:00"))] and pred[("2026-12-02", slot("14:00"))]


# ── second review (05.12.): renaming in the form, strict IPs, profiles without a device list, warnings ──

def _client(tmp_path, devices, night):
    from fastapi.testclient import TestClient

    from cmn_frontend import auth
    from cmn_frontend.api import create_app
    from cmn_frontend.export import export_dataset
    from cmn_frontend.profiles import ProfileStore
    from fixtures import DS, make_run
    s = make_run(tmp_path)
    export_dataset(DS, s)
    ProfileStore(s).upsert(Profile("alex", "Alex", DS, devices=devices,
                                   in_use={"rule": "orgs", "cutoff": 7, "night_isolated_devices": night}))
    auth.UserStore(s.home_dir).add("doc", "pw-doc", "multi", ["*"])
    c = TestClient(create_app(s))
    assert c.post("/api/login", json={"username": "doc", "password": "pw-doc"}).status_code == 200
    return s, c, DS


def test_renaming_or_removing_the_laptop_in_the_form_still_saves(tmp_path):
    from cmn_frontend.profiles import ProfileStore
    devs = [Device("10.42.0.21", "alex_phone"), Device("10.42.0.22", "alex_laptop")]
    s, c, ds = _client(tmp_path, devs, ["alex_laptop"])
    renamed = [{"ip": "10.42.0.21", "label": "alex_phone"}, {"ip": "10.42.0.22", "label": "alex_macbook"}]
    r = c.put("/api/profiles/alex", json={"name": "Alex", "source": ds, "all_devices": True, "devices": renamed})
    assert r.status_code == 200, r.text
    assert ProfileStore(s).get("alex").in_use["night_isolated_devices"] == ["alex_macbook"]   # follows the IP
    r = c.put("/api/profiles/alex", json={"name": "Alex", "source": ds, "all_devices": True,
                                           "devices": renamed[:1]})
    assert r.status_code == 200, r.text
    assert ProfileStore(s).get("alex").in_use["night_isolated_devices"] == []                 # removed: left out
    assert r.json()["night_isolated_dropped"] == ["alex_macbook"]                             # and the form is told


def test_carry_over_follows_the_address():
    from cmn_frontend.profiles import carry_in_use
    old = [Device("10.42.0.22", "alex_laptop"), Device("10.42.0.30", "")]
    new = [Device("10.42.0.22", ""), Device("10.42.0.30", "desk")]
    out, dropped = carry_in_use({"rule": "orgs", "night_isolated_devices": ["alex_laptop", "10.42.0.30"]}, old, new)
    assert out["night_isolated_devices"] == ["10.42.0.22", "desk"] and dropped == []
    assert carry_in_use({"rule": "orgs"}, old, new) == ({"rule": "orgs"}, [])


def test_a_profile_without_a_device_list_takes_names_as_they_are():
    """All devices of a source, named by devices.csv in the export: the profile cannot check the names."""
    p = Profile("anna", "Anna", "gw_anna_a", in_use={"rule": "orgs", "cutoff": 7,
                                                      "night_isolated_devices": [" anna_laptop", "10.42.0.40"]})
    validate(p, ["gw_anna_a"])
    assert p.resolved_in_use["night_isolated_devices"] == ["anna_laptop", "10.42.0.40"]


def test_a_bad_hand_edited_entry_is_warned_about_once(caplog):
    p = Profile("alex2", "Alex", "gw_alex_a", devices=[Device("10.42.0.22", "alex_laptop")],
                in_use={"rule": "orgs", "cutoff": 7, "night_isolated_devices": ["alex_mac"]})
    with caplog.at_level("WARNING"):
        for _ in range(5):
            assert api.in_use_rule(p)["night_isolated"] is None
    assert sum("alex_mac" in r.getMessage() for r in caplog.records) == 1


def test_eval_stops_on_a_device_it_does_not_know():
    """Features name devices by IP: --night-devices alex_laptop would otherwise drop nothing."""
    feat = pd.DataFrame({"date": ["2026-12-02"] * 2, "device": ["10.42.0.22", "10.42.0.21"],
                         "slot": [slot("01:00"), slot("03:00")], "orgs": [7, 7],
                         **{f: [0, 0] for f in ev.FEATURES if f != "orgs"}})
    rule = next(r for r in ev.candidate_rules() if r.name == "orgs >= 7, lone night slots dropped")
    with pytest.raises(ValueError, match="alex_laptop not in the features"):
        ev.predict(feat, rule, ev.grid_of(["2026-12-02"]), ["alex_laptop"])
    assert not ev.predict(feat, rule, ev.grid_of(["2026-12-02"]), ["10.42.0.22"])[("2026-12-02", slot("01:00"))]


# ── fourth review (05.12.): first device list, two addresses, partial lists, reporting what was dropped ──

def test_a_profile_that_gets_its_first_device_list_still_saves():
    from cmn_frontend.profiles import carry_in_use
    in_use = {"rule": "orgs", "cutoff": 7, "night_isolated_devices": ["anna_laptop", "laptop"]}
    out, dropped = carry_in_use(in_use, [], [Device("10.42.0.40", "laptop")], True, "anna")
    assert out["night_isolated_devices"] == ["laptop"] and dropped == ["anna_laptop"]
    validate(Profile("anna", "Anna", "gw_anna_a", devices=[Device("10.42.0.40", "laptop")], in_use=out),
             ["gw_anna_a"])


def test_a_device_with_two_addresses_stays_when_one_goes():
    from cmn_frontend.profiles import carry_in_use
    old = [Device("10.42.0.21", "phone"), Device("10.8.0.2", "phone")]
    out, dropped = carry_in_use({"night_isolated_devices": ["phone"]}, old, [Device("10.42.0.21", "phone")])
    assert out["night_isolated_devices"] == ["phone"] and dropped == []


def test_bare_ips_are_strict_only_for_a_profile_that_picks_its_devices():
    """A profile that takes all devices of its source but lists only some keeps unlisted ones under their
    IP in the day records, so an unlisted IP is fine there; a profile that picks its devices knows all."""
    in_use = {"rule": "orgs", "cutoff": 7, "night_isolated_devices": ["10.42.0.22"]}
    whole = Profile("k", "K", "gw_k_a", all_devices=True, devices=[Device("10.42.0.21", "phone")], in_use=in_use)
    validate(whole, ["gw_k_a"])
    assert whole.resolved_in_use["night_isolated_devices"] == ["10.42.0.22"]
    picked = Profile("k", "K", "gw_k_a", all_devices=False, devices=[Device("10.42.0.21", "phone")], in_use=in_use)
    with pytest.raises(ValueError, match="picks its devices"):
        validate(picked, ["gw_k_a"])


def test_a_dropped_device_is_logged_with_its_profile(caplog):
    from cmn_frontend.profiles import carry_in_use
    with caplog.at_level("WARNING"):
        _, dropped = carry_in_use({"night_isolated_devices": ["alex_laptop"]}, [Device("10.42.0.22", "alex_laptop")],
                                  [Device("10.42.0.21", "alex_phone")], True, "alex")
    assert dropped == ["alex_laptop"]
    assert any("profile alex" in r.getMessage() and "alex_laptop" in r.getMessage() for r in caplog.records)


# ── fifth review (05.12.): a new address under the same name, the old profile's all_devices ──

def test_a_device_that_keeps_its_name_but_gets_a_new_address_keeps_the_rule():
    from cmn_frontend.profiles import carry_in_use
    out, dropped = carry_in_use({"rule": "orgs", "cutoff": 7, "night_isolated_devices": ["alex_laptop"]},
                                [Device("10.42.0.22", "alex_laptop")], [Device("10.42.0.25", "alex_laptop")],
                                True, "alex")
    assert out["night_isolated_devices"] == ["alex_laptop"] and dropped == []


def test_switching_to_picked_devices_reports_an_unlisted_ip_instead_of_losing_it():
    from cmn_frontend.profiles import carry_in_use
    in_use = {"rule": "orgs", "cutoff": 7, "night_isolated_devices": ["10.42.0.22"]}
    out, dropped = carry_in_use(in_use, [Device("10.42.0.21", "phone")], [Device("10.42.0.21", "phone")],
                                False, "k", old_all_devices=True)
    assert out["night_isolated_devices"] == [] and dropped == ["10.42.0.22"]
    # and when the new list picks that address, the entry follows it under its name
    out, dropped = carry_in_use(in_use, [Device("10.42.0.21", "phone")],
                                [Device("10.42.0.21", "phone"), Device("10.42.0.22", "alex_laptop")],
                                False, "k", old_all_devices=True)
    assert out["night_isolated_devices"] == ["alex_laptop"] and dropped == []


def test_the_form_passes_the_old_setting(tmp_path):
    """Through the API: a whole-source profile switched to picking its devices gets the dropped IP back."""
    s, c, ds = _client(tmp_path, [Device("10.42.0.21", "alex_phone")], ["10.42.0.22"])
    r = c.put("/api/profiles/alex", json={"name": "Alex", "source": ds, "all_devices": False,
                                           "devices": [{"ip": "10.42.0.21", "label": "alex_phone"}]})
    assert r.status_code == 200, r.text
    assert r.json()["night_isolated_dropped"] == ["10.42.0.22"]


# ── approval notes (05.12.): clearing the device list ──

def test_clearing_the_device_list_carries_the_rule_to_the_exports_keys():
    """Without a device list the export names devices from devices.csv for the source, else by IP."""
    from cmn_frontend.profiles import carry_in_use
    in_use = {"rule": "orgs", "cutoff": 7, "night_isolated_devices": ["alex_laptop"]}
    out, dropped = carry_in_use(in_use, [Device("10.42.0.22", "alex_laptop")], [], True, "alex", True)
    assert out["night_isolated_devices"] == ["10.42.0.22"] and dropped == []
    out, _ = carry_in_use(in_use, [Device("10.42.0.22", "alex_laptop")], [], True, "alex", True,
                          {"10.42.0.22": "anna_a_laptop"})
    assert out["night_isolated_devices"] == ["anna_a_laptop"]
    phone = {"night_isolated_devices": ["phone"]}
    out, _ = carry_in_use(phone, [Device("10.42.0.21", "phone"), Device("10.8.0.2", "phone")], [], True, "k", True)
    assert out["night_isolated_devices"] == ["10.42.0.21", "10.8.0.2"]


def test_clearing_the_device_list_in_the_form(tmp_path):
    from cmn_frontend.profiles import ProfileStore
    s, c, ds = _client(tmp_path, [Device("10.42.0.22", "alex_laptop")], ["alex_laptop"])
    r = c.put("/api/profiles/alex", json={"name": "Alex", "source": ds, "all_devices": True, "devices": []})
    assert r.status_code == 200, r.text
    assert r.json()["night_isolated_dropped"] == []
    assert ProfileStore(s).get("alex").in_use["night_isolated_devices"] == ["10.42.0.22"]
