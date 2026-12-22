"""The comparison of a wearable's nights with the network's sleep proxy (wearable_compare.py)."""

from __future__ import annotations

import json
from datetime import date

import pytest

from cmn_frontend import wearable_compare as C
from cmn_frontend.care import CareStore
from cmn_frontend.profiles import Profile
from cmn_frontend.store import DayStore
from cmn_frontend.wearables import Wearables

from fixtures import make_run

BUSY = 100                           # packets in a 5-minute slot: in use (CMN_ACTIVE_PACKETS 50)


def day_bins(*use: tuple[str, str]) -> list[int]:
    """Packets per slot of one day: in use in the given "HH:MM"-"HH:MM" spans (end excluded)."""
    out = [0] * 288
    for a, b in use:
        i = int(a[:2]) * 12 + int(a[3:]) // 5
        j = int(b[:2]) * 12 + int(b[3:]) // 5
        for k in range(i, j):
            out[k] = BUSY
    return out


def fitbit(day: str, start: float, end: float, stages=None) -> dict:
    return {"date": day, "start_min": start, "end_min": end, "minutes_in_sleep_period": int(end - start),
            "minutes_asleep": None, "minutes_awake": None, "awake_count": None,
            "stages": stages if stages is not None else [[start, end, "LIGHT"]]}


def slots_of(prev_use, cur_use):
    def act(bins):
        return [v >= 50 for v in bins]
    return C.night_slots(act(day_bins(*prev_use)), act(day_bins(*cur_use)))


def test_asleep_slots_follow_the_stages():
    n = fitbit("2026-12-17", 0, 60, [[0, 20, "LIGHT"], [20, 32, "AWAKE"], [32, 60, "DEEP"]])
    a = C.asleep_slots(n)
    first = (0 - C.WIN_FROM) // 5                    # the slot of 00:00
    assert a[first - 1] is False                     # 23:55: before the sleep
    assert a[first:first + 4] == [True] * 4          # 00:00-00:20
    assert a[first + 4] is False and a[first + 5] is False   # 00:20-00:30 awake
    assert a[first + 6] is True                      # 00:30-00:35: 3 of 5 minutes asleep
    assert sum(a) == 10


def test_wakings_inside_the_period_only():
    n = fitbit("2026-12-17", 0, 400, [[0, 10, "AWAKE"], [10, 100, "LIGHT"], [100, 110, "AWAKE"], [110, 112, "AWAKE"],
                                      [112, 390, "DEEP"], [390, 400, "AWAKE"]])
    assert C.waking_episodes(n) == [(100, 112)]


def test_a_night_that_matches_and_one_with_the_phone_in_bed():
    # devices used until 23:30 and from 07:00; Fitbit asleep 23:40-06:50 (minutes from midnight -20..410)
    slots = slots_of([("20:00", "23:30")], [("07:00", "09:00")])
    row = C.compare_night(fitbit("2026-12-17", -20, 410), {"portal": slots}, None, False)
    assert row["portal_quiet_start_min"] == -30 and row["portal_quiet_end_min"] == 420
    assert row["portal_onset_diff_min"] == -10 and row["portal_wake_diff_min"] == 10
    assert row["portal_use_while_asleep_min"] == 0

    # phone use in bed 03:00-03:10 during an awake stage, and 04:00-04:05 while asleep
    stages = [[-20, 180, "LIGHT"], [180, 190, "AWAKE"], [190, 410, "DEEP"]]
    slots = slots_of([("20:00", "23:30")], [("03:00", "03:10"), ("04:00", "04:05"), ("07:00", "09:00")])
    row = C.compare_night(fitbit("2026-12-17", -20, 410, stages), {"portal": slots}, None, False)
    # brief uses before 05:00 do not end the quiet window (observed.BRIEF_USE_MIN)
    assert row["portal_quiet_start_min"] == -30 and row["portal_quiet_end_min"] == 420
    assert row["portal_waking_episodes"] == 1 and row["portal_waking_episodes_with_use"] == 1
    assert row["portal_use_while_asleep_min"] == 5
    assert row["portal_use_awake_in_period_min"] == 10
    # the last use before the long quiet: 23:30, the longest stretch is before the waking at 03:00 (option A)
    assert row["portal_last_use_min"] == -30 and row["portal_last_use_diff_min"] == -10


def test_no_network_data_gives_no_quiet_window():
    row = C.compare_night(fitbit("2026-12-17", -20, 410), {"portal": None}, None, False)
    assert row["portal_network"] is False and row["portal_onset_diff_min"] is None


def test_the_thesis_metrics_are_put_on_the_same_clock():
    rec = {"metrics": {"C4_F1_OnsetDelayFrom2200Min": 100.0, "C4_F2_WakeAfter0400Min": 180.0,
                       "C4_F5_NocturnalMicroSessionCount0106": 2.0}}
    row = C.compare_night(fitbit("2026-12-17", -30, 400), {}, rec, False)
    assert (row["c4_onset_min"], row["c4_wake_min"]) == (-20, 420)          # 23:40 and 07:00
    assert (row["c4_onset_diff_min"], row["c4_wake_diff_min"]) == (10, 20)
    clamped = C.compare_night(fitbit("2026-12-17", -30, 200), {}, {"metrics": {"C4_F2_WakeAfter0400Min": 0.0}}, False)
    assert clamped["c4_wake_clamped"] and clamped["c4_wake_diff_min"] is None


def test_agreement_and_kappa():
    a = C.agreement([10, -10, 30, None, 70])
    assert a["n"] == 4 and a["bias_min"] == 25.0 and a["within_15"] == 0.5 and a["within_60"] == 0.75
    assert C.agreement([None]) is None
    assert C._kappa(50, 0, 0, 50) == 1.0 and C._kappa(25, 25, 25, 25) == 0.0
    assert C._spearman([(1, 2), (2, 3), (3, 5)]) == 1.0


def test_is_night_needs_an_hour_between_midnight_and_six():
    assert C.is_night(fitbit("2026-12-17", -20, 410))
    assert not C.is_night(fitbit("2026-12-17", -330, -240))          # 18:30-20:00, a watch charging overnight
    assert not C.is_night(fitbit("2026-12-17", 330, 600))            # 05:30-10:00: only 30 min before 06:00


def test_a_night_is_judged_by_its_own_hours():
    from cmn_frontend.store import night_recorded

    def mask(*gaps):                                  # gaps as (from slot, to slot), end excluded
        m = ["1"] * 288
        for a, b in gaps:
            m[a:b] = ["0"] * (b - a)
        return "".join(m)
    whole = {"recorded_slots": mask()}
    assert night_recorded(whole, whole) == "ok"
    # the morning recorded until 13:35, nothing after: a gap in the window (judged by the comparison, below)
    assert night_recorded(whole, {"recorded_slots": mask((164, 288))}) == "partial"
    assert night_recorded({"recorded_slots": mask((0, 200))}, whole) == "ok"         # a gap the day before at noon
    assert night_recorded(whole, {"recorded_slots": mask((36, 48))}) == "partial"    # 03:00-04:00 missing
    assert night_recorded(whole, {"recorded_slots": mask((36, 39))}) == "ok"         # 15 min: lost partitions
    four = {"recorded_slots": mask((27, 28), (43, 44), (45, 46), (49, 50))}           # 4 lost partitions, 20 min
    assert night_recorded(whole, four) == "ok"
    seven = {"recorded_slots": mask(*[(i, i + 1) for i in range(20, 34, 2)])}          # 7 lost: 35 min in all
    assert night_recorded(whole, seven) == "partial"
    assert night_recorded(whole, {"recorded_slots": mask((36, 40))}) == "partial"    # one gap of 20 min
    assert night_recorded(whole, {"recorded_slots": mask((100, 168))}) == "partial"  # the day still running
    assert night_recorded(None, whole) == "missing"

    # the comparison: a gap after the devices came back (07:00) does not matter, one before it does
    records = {date(2026, 12, 16): whole, date(2026, 12, 17): {"recorded_slots": mask((164, 288))}}
    slots = slots_of([("20:00", "23:30")], [("07:00", "09:00")])
    status, rec_mask = C.network_data(records, date(2026, 12, 17), slots)
    assert status == "ok" and rec_mask.count(False) == 4
    row = C.compare_night(fitbit("2026-12-17", -20, 410), {"portal": slots}, None, False, status, rec_mask)
    assert row["portal_quiet_end_min"] == 420 and row["portal_tn"] + row["portal_fp"] == row["portal_awake_slots"]
    assert row["portal_awake_slots"] == C.N_BINS - 4 - row["portal_asleep_min"] // 5      # the 4 gap slots left out
    records[date(2026, 12, 17)] = {"recorded_slots": mask((48, 60))}                     # 04:00-05:00 missing
    assert C.network_data(records, date(2026, 12, 17), slots)[0] == "partial"
    # records from before the slots were stored: both days have to be recorded whole
    assert night_recorded({"n_partitions": 288}, {"n_partitions": 287}) == "ok"
    assert night_recorded({"n_partitions": 288}, {"n_partitions": 164}) == "partial"


def mask_of(*gaps):
    m = ["1"] * 288
    for a, b in gaps:
        m[a:b] = ["0"] * (b - a)
    return "".join(m)


def test_the_gap_is_checked_against_each_rules_own_morning():
    # Robin's example: light use from 07:00 counts under the person's rule but not under the packet rule, and the
    # recording stops at 07:30. The person's rule is fine (devices back at 07:00), the packet rule runs into the gap.
    whole = {"recorded_slots": mask_of()}
    records = {date(2026, 12, 16): whole, date(2026, 12, 17): {"recorded_slots": mask_of((90, 288))}}
    own = slots_of([("20:00", "23:30")], [("07:00", "09:00")])
    packets = slots_of([("20:00", "23:30")], [])
    status = {"portal": C.network_data(records, date(2026, 12, 17), own)[0],
              "packets": C.network_data(records, date(2026, 12, 17), packets)[0]}
    assert status == {"portal": "ok", "packets": "partial"}
    row = C.compare_night(fitbit("2026-12-17", -20, 410), {"portal": own, "packets": packets}, None, False, status,
                          C.network_data(records, date(2026, 12, 17))[1])
    assert row["portal_wake_diff_min"] == 10 and row["packets_network"] is False and row["packets_wake_diff_min"] is None
    assert row["network_data"] == "ok" and row["packets_network_data"] == "partial"


def test_a_silent_phone_is_no_gap_but_is_counted():
    from cmn_frontend.store import night_mask, night_recorded, recorded_all_day
    gateway = {"recorded_slots": mask_of(), "own_slots": mask_of()}
    silent = {"recorded_slots": mask_of(), "own_slots": mask_of((12, 72)), "n_partitions": 228}   # 01:00-06:00
    assert night_recorded(gateway, silent) == "ok" and recorded_all_day(silent)       # the gateway recorded
    assert not recorded_all_day({"n_partitions": 228})                                 # the old count: a gap
    # devices away from the network until 13:25 (or for most of the day): partial, though the gateway recorded
    assert not recorded_all_day({"recorded_slots": mask_of(), "own_slots": mask_of((0, 161))})
    assert recorded_all_day({"recorded_slots": mask_of(), "own_slots": mask_of((0, 96), (150, 170))})  # night, 1h40
    assert not recorded_all_day({"recorded_slots": mask_of((200, 288)), "own_slots": mask_of((200, 288))})  # today
    # only the night may be silent (review of PR 82): a day out, a recording that starts at 12:20, a phone off all night
    assert not recorded_all_day({"recorded_slots": mask_of(), "own_slots": mask_of((96, 240))})   # out 08:00-20:00
    assert not recorded_all_day({"recorded_slots": mask_of(), "own_slots": mask_of((0, 148))})    # from 12:20
    assert recorded_all_day({"recorded_slots": mask_of(), "own_slots": mask_of((0, 108), (252, 288))})  # 21:00-09:00
    assert recorded_all_day({"recorded_slots": mask_of(), "own_slots": mask_of((0, 108), (120, 148))})  # +2h20 by day
    slots = slots_of([("20:00", "23:30")], [("07:00", "09:00")])
    row = C.compare_night(fitbit("2026-12-17", -20, 410), {"portal": slots}, None, False, "ok",
                          night_mask(gateway, silent), night_mask(gateway, silent, key="own_slots"))
    assert row["devices_silent_max_min"] == 300 and row["portal_quiet_start_min"] == -30


def test_compare_leaves_out_away_periods_unrecorded_hours_and_sleeps_outside_the_night(tmp_path):
    s = make_run(tmp_path)
    p = Profile(id="robin", name="Robin", source="gw_robin_a")
    store = DayStore(s.cache_dir)
    evening, morning = [("20:00", "23:30")], [("07:00", "09:00")]
    for d in ("2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-19", "2026-12-20"):
        both = day_bins(*(morning + evening))
        store.save(p.cache_name, date.fromisoformat(d),
                   {"activity": {"total": both}, "metrics": {"C4_F1_OnsetDelayFrom2200Min": 90.0},
                    "n_partitions": 126 if d == "2026-12-18" else 288})       # the 18th: a gateway outage
    home = s.home_dir
    w = Wearables(home)
    nd = w.night_dir("robin")
    nd.mkdir(parents=True)
    for d in ("2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-19"):
        (nd / f"{d}.json").write_text(json.dumps(fitbit(d, -20, 410)))
    (nd / "2026-12-20.json").write_text(json.dumps(fitbit("2026-12-20", -330, -240)))     # an evening doze
    CareStore(home).set_away("robin", [{"from": "2026-12-17", "to": "2026-12-17", "reason": "trip"}], "robin")

    with pytest.raises(C.NotAgreed):                                  # not without the person's tick
        C.compare(p, s, wear=w)
    w._set_profile("robin", create=True, status="connected", share={"research": True})
    res = C.compare(p, s, wear=w)
    by = {r["date"]: r for r in res["nights"]}
    assert by["2026-12-14"]["network_data"] == "missing"            # no record of the 13th: no evening
    assert by["2026-12-18"]["network_data"] == "partial" and by["2026-12-19"]["network_data"] == "partial"
    assert by["2026-12-18"]["portal_network"] is False and by["2026-12-18"]["c4_onset_min"] is None
    assert by["2026-12-20"]["outside_night"] and by["2026-12-17"]["away"]
    sm = res["summary"]
    assert (sm["nights_away"], sm["sleeps_outside_night"], sm["nights_partial"], sm["nights_missing"]) == (1, 1, 2, 1)
    assert sm["portal"]["nights_with_network"] == 2 and sm["portal"]["onset"]["n"] == 2     # the 15th and 16th
    assert sm["portal"]["onset"]["bias_min"] == -10 and sm["portal"]["wake"]["bias_min"] == 10
    assert sm["c4"]["onset"]["n"] == 2 and sm["c4"]["onset"]["bias_min"] == -10   # 23:30 against 23:40
    assert res["rules"]["portal"]["applied"] == "packets"
    text = C.report(res)
    assert "went quiet vs fell asleep" in text and "recording gap" in text and "not a night" in text
    assert C.to_csv(res["nights"]).splitlines()[0].startswith("date,away,outside_night,network_data,")


def test_the_timeline_marks_nights_the_gateway_recorded_only_in_part():
    # the quiet-window chart draws those quiet bars lighter (process/FitbitQuietChart.md, review of PR 84)
    from datetime import datetime

    from cmn_frontend.api import _night_recorded
    from cmn_frontend.groundtruth import LOCAL_TZ
    day, now = date(2026, 12, 12), datetime(2026, 12, 15, 9, 30, tzinfo=LOCAL_TZ)
    whole = {"recorded_slots": mask_of()}
    assert _night_recorded(whole, whole, day, now) == "ok"
    assert _night_recorded(whole, {"recorded_slots": mask_of((36, 48))}, day, now) == "partial"      # 03:00-04:00
    assert _night_recorded(whole, {"recorded_slots": mask_of((200, 240))}, day, now) == "ok"         # the afternoon
    assert _night_recorded(None, whole, day, now) == "partial"                   # no record of the day before
    # the gateway stopped at 03:00 and nothing came after (12.12., a full disk): partial, also as the last record
    assert _night_recorded(whole, {"recorded_slots": mask_of((36, 288))}, day, now) == "partial"
    # only today is still running: checked up to an hour before now (09:30: to 08:00), not a gap until 14:00
    today = datetime(2026, 12, 12, 9, 30, tzinfo=LOCAL_TZ)
    assert _night_recorded(whole, {"recorded_slots": mask_of((96, 288))}, day, today) == "ok"
    assert _night_recorded(whole, {"recorded_slots": mask_of((36, 288))}, day, today) == "partial"
    assert _night_recorded(whole, {"recorded_slots": mask_of((24, 30), (96, 288))}, day, today) == "partial"
    # records from before the slots were stored: unknown, no mark
    assert _night_recorded({"n_partitions": 240}, {"n_partitions": 240}, day, now) is None
    assert _night_recorded({"n_partitions": 240}, whole, day, now) is None
