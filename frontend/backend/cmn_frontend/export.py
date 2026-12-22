"""Compute (or update) the per-day cache for one or more datasets.

    python -m cmn_frontend.export                       # all sources + every person's device set
    python -m cmn_frontend.export gw_insomnia_a         # one dataset
    python -m cmn_frontend.export --watch 900           # repeat every 15 min (live run)

Metric rows are taken from the evaluation's daily tables (~/cmn-data/eval/<dataset>.daily.csv)
where they exist; only days missing there are computed here, with the same thesis code.

Runs on the laptop. Memory: about one day of packets per job (~1-2 GB); --jobs N processes
N datasets in parallel (days within a dataset stay sequential: some metrics read the history).
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import sys
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import daily, sites
from .groundtruth import load_devices
from .partitions import day_signature, list_datasets, partition_start, partitions_by_day
from .settings import Settings, load_settings
from .store import DayStore, code_version, history_frame, recorded_slots

log = logging.getLogger("cmn_frontend.export")


def gateway_slots(processed_dir: Path) -> dict[date, str]:
    """Per day, the 5-minute slots the gateway recorded: a partition of anybody (store.recorded_slots)."""
    starts: dict[date, list[datetime]] = defaultdict(list)
    for ds in list_datasets(processed_dir):
        for day, files in partitions_by_day(processed_dir, ds).items():
            starts[day] += [t for t in (partition_start(p) for p in files) if t is not None]
    return {day: recorded_slots(ts) for day, ts in starts.items()}


def names_signature(devices: dict[str, str]) -> str:
    """The device names a day record was computed with (activity.devices and orgs_devices are keyed
    by them, Profile.in_use device_cutoffs refers to them): renaming a device or adding an address
    to a profile recomputes the days, so old records never keep the old names."""
    return hashlib.md5(repr(sorted(devices.items())).encode()).hexdigest()[:10]


def export_dataset(dataset: str, settings: Settings, code: daily.MetricCode | None = None,
                   force: bool = False, until: date | None = None,
                   ips: list[str] | None = None, cache_name: str | None = None,
                   labels: dict[str, str] | None = None,
                   in_use: dict | None = None) -> dict[str, int]:
    """Update the per-day cache of one dataset.

    Metric rows come from the evaluation's daily table (<daily_tables>/<dataset>.daily.csv) when it
    has the day and is newer than the day's partitions; only the traffic summary is computed then.
    Other days (e.g. the current one) are computed with the thesis metric code, using the
    previous rows as history. Days before the table's first day (pre-run captures) are skipped,
    so the history matches the evaluation's.

    `in_use` is the person's Profile.in_use (own hosts left out of "in use", criteria filter); a
    change to it recomputes the days (in_use_signature). With the criteria filter the evaluation's
    table is not used: its rows were computed without the filter.
    """
    code = code or daily.load_metric_code(settings.app_dir)
    options = daily.InUseOptions.of(in_use)
    opt_sig = options.signature()
    store = DayStore(settings.cache_dir)
    version = code_version(settings.app_dir)
    name = cache_name or dataset
    if labels is not None:
        devices = dict(labels)
    else:
        devices = {ip: d["device"] for ip, d in load_devices(settings.devices_csv).items()
                   if d.get("dataset") == dataset}
    names_sig = names_signature(devices)
    # the variant with the site classification in the criteria (sites.criteria_kinds_on)
    kinds = _criteria_kinds(settings) if sites.criteria_kinds_on() else None
    table_path = settings.daily_tables / f"{dataset}.daily.csv"
    # the evaluation's tables hold whole-source metrics without site kinds: only usable without a device filter
    table = {} if ips or options.criteria_filter or kinds is not None else daily.load_daily_table(table_path)
    table_mtime = table_path.stat().st_mtime if table else 0.0
    table_sig = f"{table_mtime:.0f}" if table else ""
    first_table_day = min(table) if table else None

    by_day = partitions_by_day(settings.processed_dir, dataset)
    gateway = gateway_slots(settings.processed_dir)
    stats = {"computed": 0, "imported": 0, "cached": 0, "skipped": 0}
    history: list[dict] = []
    dirty = force
    for day in sorted(by_day):
        if until and day > until:
            break
        if first_table_day and day < first_table_day:
            store.remove(name, day)
            stats["skipped"] += 1
            continue
        files = by_day[day]
        # the night window of sleep onset and wake starts at 22:00 the day before (C4)
        prev_files = daily.prev_evening_files(by_day.get(day - timedelta(days=1), []))
        sig = day_signature(prev_files + files)
        newest = max((p.stat().st_mtime for p in files), default=0.0)
        use_table = day in table and table_mtime >= newest
        source = "table" if use_table else "computed"
        cached = store.load(name, day)
        same = (not dirty and cached and cached.get("signature") == sig
                and cached.get("code_version") == version and cached.get("source") == source
                and cached.get("in_use_signature") == opt_sig
                and cached.get("names_signature") == names_sig
                and (source == "computed" or cached.get("table_signature") == table_sig))
        same_kinds = bool(cached) and cached.get("site_kinds") == (None if kinds is None else sites.kinds_of(
            ((cached.get("activity") or {}).get("sites") or {}), kinds))
        slots = {"recorded_slots": gateway.get(day) or recorded_slots(partition_start(p) for p in files),
                 "own_slots": recorded_slots(partition_start(p) for p in files)}
        if same and same_kinds:
            stats["cached"] += 1
            # added to records from before, and updated when other people's partitions of the day came later:
            # nothing is recomputed
            if any(cached.get(k) != v for k, v in slots.items()):
                cached.update(slots)
                store.save(name, day, cached)
            history.append(cached)
            continue
        # Only the kinds changed (the hourly classifier answered): this day is computed again, the later ones stay.
        # The kinds count only in F1_DistinctSocial and F2_MeanSocialDurSec, which no later day reads from its
        # history (that holds onset, longest inactivity and first activity).
        kinds_only = bool(same) and not same_kinds
        t0 = time.monotonic()
        if use_table:
            rec = daily.activity_for_day(files, day, code, devices, options)
            rec["metrics"] = table[day]
            stats["imported"] += 1
        else:
            dirty = dirty or not kinds_only  # later computed days see a changed history
            # the day before's calls from its own record (found with that whole day's DNS), for the evening
            prev = history[-1] if history and history[-1].get("date") == (day - timedelta(days=1)).isoformat() else None
            prev_calls = ((prev or {}).get("activity") or {}).get("calls")
            rec = daily.compute_day(files, day, history_frame(history), code, devices, ips, options, prev_files,
                                    kinds, prev_calls)
            stats["computed"] += 1
        last_start = max((partition_start(p) for p in files), default=None)
        rec.update({
            "dataset": dataset,
            "devices": sorted(ips) if ips else None,
            "date": day.isoformat(),
            "source": source,
            "table_signature": table_sig if use_table else None,
            "signature": sig,
            "code_version": version,
            "in_use_signature": opt_sig,
            "names_signature": names_sig,
            "site_kinds": None if kinds is None else sites.kinds_of(((rec.get("activity") or {}).get("sites") or {}),
                                                                     kinds),
            "computed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "n_partitions": len(files),
            **slots,
            "last_partition_start": last_start.isoformat() if last_start else None,
            "seconds": round(time.monotonic() - t0, 1),
        })
        store.save(name, day, rec)
        history.append(rec)
        log.info("%s %s: %s, %d partitions, %d packets kept, %.0f s", name, day,
                 "metrics from daily table" if use_table else "metrics computed",
                 len(files), rec["packets_kept"], rec["seconds"])
    return stats


def _criteria_kinds(settings: Settings) -> Any:
    """The site classification for the criteria (sites.Categories): thesis lists, public lists, stored answers."""
    from .api import site_categories
    return site_categories(settings)


def _init_worker() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")


def _export_one(task: tuple, force: bool, until: date | None) -> dict[str, int]:
    dataset, ips, name, labels, in_use = task
    return export_dataset(dataset, load_settings(), force=force, until=until, ips=ips,
                          cache_name=name, labels=labels, in_use=in_use)


def tasks(settings: Settings, datasets: list[str] | None) -> list[tuple]:
    """Every source (all traffic) plus every person profile with its own device set.

    A source's records also serve the profiles that use all its devices, so they get the in_use
    settings of the first such profile (one person per source is the usual case)."""
    from .profiles import ProfileStore
    sources = datasets or list_datasets(settings.processed_dir)
    # a profile without a source (waiting for its phone's first data) has nothing to compute: left out on purpose
    profiles = [p for p in ProfileStore(settings).all() if p.source]
    whole: dict[str, Any] = {}
    for p in profiles:
        if p.view_key == "all" and p.source not in whole:
            whole[p.source] = p
    # a whole-source profile also names the devices (real people are not in the runner's devices.csv)
    out: list[tuple] = [(ds, None, ds,
                         ({d.ip: d.label or d.ip for d in whole[ds].devices} or None) if ds in whole else None,
                         whole[ds].resolved_in_use if ds in whole else None) for ds in sources]
    seen = set()
    for p in profiles:
        if p.view_key == "all" or p.source not in sources or p.cache_name in seen:
            continue
        seen.add(p.cache_name)
        out.append((p.source, p.device_ips, p.cache_name, {d.ip: d.label or d.ip for d in p.devices},
                    p.resolved_in_use))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m cmn_frontend.export", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("datasets", nargs="*", help="dataset names (default: all in processed_parquet)")
    ap.add_argument("--force", action="store_true", help="recompute every day")
    ap.add_argument("--until", type=date.fromisoformat, help="stop after this day (YYYY-MM-DD)")
    ap.add_argument("--watch", type=int, metavar="SECONDS", help="repeat every SECONDS")
    ap.add_argument("--jobs", type=int, default=1, help="datasets processed in parallel (default 1)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")

    settings = load_settings()
    code = daily.load_metric_code(settings.app_dir)
    while True:
        todo = tasks(settings, args.datasets)
        if not todo:
            log.error("no datasets in %s", settings.processed_dir)
            return 1
        if args.jobs > 1 and len(todo) > 1:
            with ProcessPoolExecutor(max_workers=min(args.jobs, len(todo)),
                                     initializer=_init_worker) as pool:
                results = pool.map(_export_one, todo, [args.force] * len(todo),
                                   [args.until] * len(todo))
                for t, stats in zip(todo, results):
                    log.info("%s: %s", t[2], stats)
        else:
            for t in todo:
                stats = export_dataset(t[0], settings, code, force=args.force, until=args.until,
                                       ips=t[1], cache_name=t[2], labels=t[3], in_use=t[4])
                log.info("%s: %s", t[2], stats)
        if not args.watch:
            return 0
        args.force = False
        time.sleep(args.watch)


if __name__ == "__main__":
    sys.exit(main())
