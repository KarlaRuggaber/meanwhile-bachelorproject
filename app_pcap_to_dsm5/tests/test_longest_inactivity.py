"""Longest inactivity (C1 LongestInactivityHours, the basis of C4_F4) across midnight (thesis-alignment B14),
and chat without port 443 (B13).

Run from app_pcap_to_dsm5/:  python -m pytest tests
"""

import math
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from metrics.common import MSG_PORTS, chat_mask, longest_inactivity_hours  # noqa: E402
from metrics.criterion1 import Criterion1  # noqa: E402
from metrics.criterion4 import Criterion4  # noqa: E402

DAY = "2026-11-08"
PREV = "2026-11-07"


def _at(day: str, *times: str) -> pd.DataFrame:
    return pd.DataFrame({"Timestamp": [pd.Timestamp(f"{day} {t}") for t in times]})


def test_without_the_day_it_is_the_thesis_value():
    df = _at(DAY, "07:00", "08:00", "20:00")
    assert longest_inactivity_hours(df) == 12.0


def test_without_the_day_before_it_counts_from_midnight():
    # a first day or a day after an outage: from 00:00, as the C4 night window, not the calendar-day value
    df = _at(DAY, "07:00", "08:00", "10:00")
    assert longest_inactivity_hours(df, DAY) == 7.0
    assert longest_inactivity_hours(df, DAY, None) == 7.0


def test_the_night_is_not_cut_at_midnight():
    # last use 23:00, first use 07:00: within the day the thesis saw only 07:00 -> 09:00
    prev = _at(PREV, "22:30", "23:00")
    df = _at(DAY, "07:00", "09:00")
    assert longest_inactivity_hours(df) == 2.0
    assert longest_inactivity_hours(df, DAY, prev) == 8.0


def test_quiet_from_before_22_counts_from_22():
    # the day before is known, but nothing after 22:00: the night counts from 22:00
    df = _at(DAY, "06:30", "07:00")
    assert longest_inactivity_hours(df, DAY, _at(PREV)) == 8.5
    # rows before 22:00 are not the night window's (prev_evening drops them; ignored here as well)
    assert longest_inactivity_hours(df, DAY, _at(PREV, "20:00")) == 8.5


def test_the_pause_after_the_last_packet_never_counts():
    df = _at(DAY, "07:00", "07:30")
    assert longest_inactivity_hours(df, DAY, _at(PREV, "23:30")) == 7.5


def test_one_packet():
    assert math.isnan(longest_inactivity_hours(_at(DAY, "07:00")))
    assert longest_inactivity_hours(_at(DAY, "07:00"), DAY) == 7.0
    assert longest_inactivity_hours(_at(DAY, "07:00"), DAY, _at(PREV, "23:00")) == 8.0


def test_criterion1_and_c4_f4_use_it():
    prev = _at(PREV, "23:00")
    df = _at(DAY, "07:00", "08:00")
    today = {"Date": pd.Timestamp(DAY), "LongestInactivityHours": 1.0}   # the base record: calendar day only
    out = Criterion1().compute(df, today, {"prev_evening": prev}, pd.DataFrame())
    value = next(m["value"] for m in out if m["dist_col"] == "LongestInactivityHours")
    assert value == 8.0
    # without the day before: from 00:00, not the base record's calendar-day value
    out = Criterion1().compute(df, today, {}, pd.DataFrame())
    assert next(m["value"] for m in out if m["dist_col"] == "LongestInactivityHours") == 7.0
    # C4_F4: |z| of today's value against the earlier days
    hist = pd.DataFrame({"LongestInactivityHours": [7.0, 8.0, 9.0, 7.0, 8.0, 9.0, 8.0]})
    out = Criterion4().compute(df, {"Date": pd.Timestamp(DAY), "LongestInactivityHours": value},
                               {"prev_evening": prev}, hist)
    assert next(m["value"] for m in out if m["dist_col"] == "C4_F4_SleepDurationZAbs30d") == 0.0


def test_https_is_not_chat():
    assert 443 not in MSG_PORTS
    df = pd.DataFrame({"SLD": ["example.org", "whatsapp.com", "example.net"],
                       "Destination Port": [443, 443, 5222]})
    assert chat_mask(df).tolist() == [False, True, True]


def test_site_kinds_count_for_networks_not_for_chat():
    from metrics.common import SITE_KIND_COL, productivity_mask, social_mask, social_site_mask
    df = pd.DataFrame({"SLD": ["example.org", "whatsapp.com", "example.net", "example.com"],
                       "Destination Port": [443, 443, 443, 443]})
    assert social_site_mask(df).tolist() == [False, True, False, False]            # without the column: the thesis
    df[SITE_KIND_COL] = ["social", None, "work_study", None]
    assert social_site_mask(df).tolist() == [True, True, False, False]             # F1, F2: networks in the wider sense
    assert social_mask(df).tolist() == [False, True, False, False]                 # chat stays on the thesis list
    assert chat_mask(df).tolist() == [False, True, False, False]
    assert productivity_mask(df).tolist() == [False, False, False, False]          # work_study: thesis list only
