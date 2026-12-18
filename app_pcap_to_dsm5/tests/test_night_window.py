"""C4 sleep onset and wake: the night runs from 22:00 the day before to 12:00 (thesis-alignment B3).

Run from app_pcap_to_dsm5/:  python -m pytest tests
"""

import math
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from metrics.common import FUNC_REGISTRY, find_night_idle_gap, prev_evening  # noqa: E402
from metrics.criterion4 import Criterion4  # noqa: E402

DAY = "2026-11-08"
PREV = "2026-11-07"


def _at(day: str, *spans: tuple[str, str], every_min: int = 10) -> pd.DataFrame:
    """One packet every `every_min` minutes in each span (HH:MM, end inclusive)."""
    ts = []
    for a, b in spans:
        ts += list(pd.date_range(f"{day} {a}", f"{day} {b}", freq=f"{every_min}min"))
    return pd.DataFrame({"Timestamp": ts})


def _c4(df: pd.DataFrame, prev: pd.DataFrame | None = None) -> dict:
    out = Criterion4().compute(df, {"Date": pd.Timestamp(DAY)}, {"prev_evening": prev}, pd.DataFrame())
    return {m["dist_col"]: m["value"] for m in out}


def test_background_all_night_no_longer_makes_the_evening_the_wake():
    # traffic every 10 minutes until 05:00 (a phone syncing), back at 08:45, evening use from 22:00:
    # the thesis took 04:59 -> 22:00 as the night and reported 1080 min
    df = _at(DAY, ("00:00", "04:50"), ("08:45", "09:30"), ("22:00", "23:00"))
    onset, wake, _ = find_night_idle_gap(df, 30, DAY)
    assert (onset, wake) == (pd.Timestamp(f"{DAY} 04:50"), pd.Timestamp(f"{DAY} 08:45"))
    v = _c4(df)
    assert v["C4_F2_WakeAfter0400Min"] == 285.0
    assert v["C4_F1_OnsetDelayFrom2200Min"] == 410.0


def test_the_evening_before_gives_the_onset():
    prev = _at(PREV, ("20:00", "23:30"))
    df = _at(DAY, ("07:30", "09:00"), ("22:00", "23:00"))
    v = _c4(df, prev)
    assert v["C4_F1_OnsetDelayFrom2200Min"] == 90.0          # 23:30
    assert v["C4_F2_WakeAfter0400Min"] == 210.0              # 07:30


def test_without_the_day_before_the_onset_is_unknown_but_the_wake_is_not():
    v = _c4(_at(DAY, ("07:30", "09:00"), ("22:00", "23:00")))
    assert math.isnan(v["C4_F1_OnsetDelayFrom2200Min"])
    assert v["C4_F2_WakeAfter0400Min"] == 210.0


def test_quiet_from_before_22_has_no_onset():
    prev = _at(PREV, ("18:00", "21:00"))
    v = _c4(_at(DAY, ("06:10", "08:00")), prev)
    assert math.isnan(v["C4_F1_OnsetDelayFrom2200Min"])
    assert v["C4_F2_WakeAfter0400Min"] == 130.0


def test_an_evening_break_is_not_the_night():
    # 22:10 -> 22:50 is the first pause of 30 minutes, the night is 00:40 -> 07:00
    prev = _at(PREV, ("21:00", "22:10"), ("22:50", "23:50"))
    df = _at(DAY, ("00:00", "00:40"), ("07:00", "08:00"))
    onset, wake, gap = find_night_idle_gap(df, 30, DAY, prev_evening(prev))
    assert (onset, wake) == (pd.Timestamp(f"{DAY} 00:40"), pd.Timestamp(f"{DAY} 07:00"))
    assert gap == 380.0


@pytest.mark.parametrize("unit", ["ns", "us", "ms"])
def test_the_night_does_not_depend_on_the_timestamp_unit(unit):
    # the ingest's Parquet files hold microseconds, pandas' date_range nanoseconds
    prev, df = _at(PREV, ("20:00", "23:30")), _at(DAY, ("07:30", "09:00"), ("22:00", "23:00"))
    prev, df = (d.astype({"Timestamp": f"datetime64[{unit}]"}) for d in (prev, df))
    assert df["Timestamp"].dtype == f"datetime64[{unit}]"
    v = _c4(df, prev)
    assert v["C4_F1_OnsetDelayFrom2200Min"] == 90.0
    assert v["C4_F2_WakeAfter0400Min"] == 210.0


def test_a_midday_pause_is_not_the_night():
    df = _at(DAY, ("00:00", "11:20"), ("12:40", "20:00"))
    assert find_night_idle_gap(df, 30, DAY) == (None, None, None)
    assert math.isnan(_c4(df)["C4_F2_WakeAfter0400Min"])


def test_waking_before_04_is_zero_and_after_12_is_counted():
    assert _c4(_at(DAY, ("00:00", "01:00"), ("03:30", "12:00")))["C4_F2_WakeAfter0400Min"] == 0.0
    late = _at(DAY, ("00:00", "03:00"), ("12:30", "14:00"))
    assert _c4(late)["C4_F2_WakeAfter0400Min"] == 510.0     # 12:30, the first packet after the window


def test_registry_functions_use_the_same_window():
    prev = _at(PREV, ("20:00", "23:30"))
    df = _at(DAY, ("07:30", "09:00"), ("22:00", "23:00"))
    today, aux = {"Date": pd.Timestamp(DAY)}, {"prev_evening": prev}
    assert FUNC_REGISTRY["WakeAfter0400Min"](df, today, aux, today)[0] == 210.0
    assert FUNC_REGISTRY["SleepOnsetDelayFrom2200Min"](df, today, aux, today)[0] == 90.0
