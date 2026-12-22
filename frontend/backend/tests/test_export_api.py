"""End to end on synthetic partitions: export with the real metric code, then the API."""

import os
import time
from datetime import date

import pytest
from fastapi.testclient import TestClient

from cmn_frontend import partitions
from cmn_frontend.api import create_app
from cmn_frontend.export import export_dataset
from cmn_frontend.store import DayStore
from fixtures import DS, make_run


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    s = make_run(tmp_path_factory.mktemp("run"))
    stats = export_dataset(DS, s)
    assert stats == {"computed": 2, "imported": 0, "cached": 0, "skipped": 0}
    return s


def test_partitions_by_day(run):
    by_day = partitions.partitions_by_day(run.processed_dir, DS)
    assert list(by_day) == [date(2026, 11, 8), date(2026, 11, 9)]
    assert len(by_day[date(2026, 11, 8)]) == 3
    assert partitions.list_datasets(run.processed_dir) == [DS]


def test_cache_records(run):
    rec = DayStore(run.cache_dir).load(DS, date(2026, 11, 8))
    assert rec["n_partitions"] == 3 and rec["packets_kept"] > 0
    slots = rec["recorded_slots"]                                 # which 5-minute slots the gateway recorded
    assert len(slots) == 288 and slots.count("1") == 3 and slots[8 * 12] == "1"
    assert rec["metrics"]["Date"].startswith("2026-11-08")
    assert len(rec["metrics"]) > 20                               # base record + criterion metrics
    act = rec["activity"]
    assert act["bin_minutes"] == 5 and len(act["total"]) == 288
    assert sum(act["total"]) == rec["packets_kept"]
    assert act["total"][8 * 12] > 0 and act["total"][0] == 0      # 08:00 bin has packets, 00:00 none
    assert list(act["devices"]) == ["test_a_phone"]               # other datasets' devices ignored


def test_incremental_and_cascade(run):
    assert export_dataset(DS, run) == {"computed": 0, "imported": 0, "cached": 2, "skipped": 0}
    # rewriting a partition of the first day recomputes it and every later day
    p = sorted((run.processed_dir / DS).glob("*20261108_0800.parquet"))[0]
    t = time.time() + 5
    os.utime(p, (t, t))
    assert export_dataset(DS, run) == {"computed": 2, "imported": 0, "cached": 0, "skipped": 0}
    # a change on the last day only recomputes that day
    p = sorted((run.processed_dir / DS).glob("*20261109_2000.parquet"))[0]
    os.utime(p, (t + 5, t + 5))
    assert export_dataset(DS, run) == {"computed": 1, "imported": 0, "cached": 1, "skipped": 0}


def test_records_from_before_get_their_recorded_slots_without_a_recomputation(run):
    store = DayStore(run.cache_dir)
    rec = store.load(DS, date(2026, 11, 8))
    want = rec.pop("recorded_slots")
    store.save(DS, date(2026, 11, 8), rec)
    assert export_dataset(DS, run) == {"computed": 0, "imported": 0, "cached": 2, "skipped": 0}
    assert store.load(DS, date(2026, 11, 8))["recorded_slots"] == want


def test_recorded_slots_are_the_gateways_own_slots_the_persons(tmp_path):
    s = make_run(tmp_path)
    other = s.processed_dir / "gw_other"
    other.mkdir()
    (other / "gw_other__20261108_0300.parquet").write_bytes(b"")     # somebody else's traffic at 03:00
    export_dataset(DS, s)
    rec = DayStore(s.cache_dir).load(DS, date(2026, 11, 8))
    assert rec["own_slots"].count("1") == 3 and rec["own_slots"][36] == "0"
    assert rec["recorded_slots"].count("1") == 4 and rec["recorded_slots"][36] == "1"


def test_ip_cache_does_not_change_results(run):
    from cmn_frontend import daily
    from cmn_frontend.store import history_frame
    files = partitions.partitions_by_day(run.processed_dir, DS)[date(2026, 11, 8)]
    try:
        plain = daily.compute_day(files, date(2026, 11, 8), history_frame([]),
                                  daily.load_metric_code(run.app_dir, ip_cache=False), {})
        cached = daily.compute_day(files, date(2026, 11, 8), history_frame([]),
                                   daily.load_metric_code(run.app_dir, ip_cache=True), {})
    finally:
        daily.load_metric_code(run.app_dir)
    assert plain["metrics"] == cached["metrics"]


def test_daily_table_is_preferred(tmp_path):
    """Days in the evaluation's daily table are imported, the others computed; pre-run days skipped."""
    import pandas as pd
    s = make_run(tmp_path)
    s.daily_tables.mkdir()
    table = s.daily_tables / f"{DS}.daily.csv"
    pd.DataFrame([{"dataset": DS, "Date": "2026-11-08", "phase": "baseline", "profile": "student",
                   "F8_NightDayRatioPkts": 0.42, "C2_F1_UniqueSLD": 7}]).to_csv(table, index=False)
    t = time.time() + 60
    os.utime(table, (t, t))                       # newer than the partitions
    assert export_dataset(DS, s) == {"computed": 1, "imported": 1, "cached": 0, "skipped": 0}
    store = DayStore(s.cache_dir)
    rec8 = store.load(DS, date(2026, 11, 8))
    assert rec8["source"] == "table"
    assert rec8["metrics"]["F8_NightDayRatioPkts"] == 0.42 and "phase" not in rec8["metrics"]
    assert sum(rec8["activity"]["total"]) == rec8["packets_kept"] > 0   # traffic still summarised
    assert store.load(DS, date(2026, 11, 9))["source"] == "computed"
    assert export_dataset(DS, s)["cached"] == 2

    # a table that starts later: earlier (pre-run) days are dropped from the cache
    pd.DataFrame([{"Date": "2026-11-09", "C2_F1_UniqueSLD": 3}]).to_csv(table, index=False)
    os.utime(table, (t + 10, t + 10))
    assert export_dataset(DS, s) == {"computed": 0, "imported": 1, "cached": 0, "skipped": 1}
    assert store.load(DS, date(2026, 11, 8)) is None
    assert store.load(DS, date(2026, 11, 9))["metrics"]["C2_F1_UniqueSLD"] == 3

    # a partition rewritten after the table was written: that day is recomputed
    p = sorted((s.processed_dir / DS).glob("*20261109_2000.parquet"))[0]
    os.utime(p, (t + 20, t + 20))
    assert export_dataset(DS, s)["computed"] == 1


def test_the_next_day_gets_the_calls_of_the_day_befores_record(tmp_path, monkeypatch):
    """The evening's calls come from the day before's record, found with that whole day's DNS (review of PR 80)."""
    from cmn_frontend import daily
    s = make_run(tmp_path)
    real, seen = daily.compute_day, {}

    def spy(files, day, *args):
        rec = real(files, day, *args)
        seen[day] = args[-1]                        # prev_calls, the last argument export passes
        if day == date(2026, 11, 8):
            rec["activity"]["calls"] = [{"start": 1350, "end": 1399, "minutes": 50.0, "device": "test_a_phone",
                                         "service": "meta", "video": False}]
        return rec

    monkeypatch.setattr(daily, "compute_day", spy)
    export_dataset(DS, s)
    assert seen[date(2026, 11, 8)] is None
    assert [c["start"] for c in seen[date(2026, 11, 9)]] == [1350]
