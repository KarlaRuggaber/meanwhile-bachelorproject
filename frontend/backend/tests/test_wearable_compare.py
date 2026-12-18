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


def test_compare_reads_the_day_records_the_nights_and_leaves_out_away_periods(tmp_path):
    s = make_run(tmp_path)
    p = Profile(id="thierry", name="Thierry", source="gw_thierry_a")
    store = DayStore(s.cache_dir)
    evening, morning = [("20:00", "23:30")], [("07:00", "09:00")]
    for d in ("2026-12-15", "2026-12-16", "2026-12-17"):
        both = day_bins(*(morning + evening))
        store.save(p.cache_name, date.fromisoformat(d),
                   {"activity": {"total": both}, "metrics": {"C4_F1_OnsetDelayFrom2200Min": 90.0}})
    home = s.home_dir
    w = Wearables(home)
    nd = w.night_dir("thierry")
    nd.mkdir(parents=True)
    for d in ("2026-12-15", "2026-12-16", "2026-12-17"):
        (nd / f"{d}.json").write_text(json.dumps(fitbit(d, -20, 410)))
    CareStore(home).set_away("thierry", [{"from": "2026-12-17", "to": "2026-12-17", "reason": "trip"}], "thierry")
    res = C.compare(p, s, wear=w)
    assert [r["date"] for r in res["nights"]] == ["2026-12-15", "2026-12-16", "2026-12-17"]
    assert res["nights"][0]["portal_network"] is False             # no record of the 14th: no evening
    sm = res["summary"]
    assert res["nights"][2]["away"] and sm["nights_away"] == 1
    assert sm["portal"]["nights_with_network"] == 1 and sm["portal"]["onset"]["n"] == 1     # only the 16th
    assert sm["portal"]["onset"]["bias_min"] == -10 and sm["portal"]["wake"]["bias_min"] == 10
    assert sm["c4"]["onset"]["bias_min"] == -10                    # 23:30 against 23:40
    assert res["rules"]["portal"]["applied"] == "packets"
    text = C.report(res)
    assert "went quiet vs fell asleep" in text and "2026-12-16" in text
    assert C.to_csv(res["nights"]).splitlines()[0].startswith("date,away,")
