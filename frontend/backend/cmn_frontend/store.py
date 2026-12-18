"""On-disk cache of per-day results: <cache_dir>/<dataset>/<YYYY-MM-DD>.json.

A day is recomputed when its partition files change (signature), when the metric code changes
(code version), or when an earlier day was recomputed (history-dependent metrics such as the
30-day sleep z-score read the previous rows).
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Iterator

import pandas as pd

from . import calls, daily, orgs, sites


def code_version(app_dir: Path) -> str:
    """Hash of the metric code (thesis app) and of this package's day computation (daily.py, the
    organisation lists in orgs.py, the sites of a day in sites.py and its calls in calls.py: a changed list recomputes every day, so days never mix lists)."""
    h = hashlib.md5()
    files = sorted((Path(app_dir) / "metrics").glob("*.py")) + [Path(daily.__file__), Path(orgs.__file__),
                                                                  Path(sites.__file__), Path(calls.__file__)]
    for p in files:
        h.update(p.name.encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:12]


DAY_PARTITIONS = 24 * 12            # the gateway writes a partition every 5 minutes, also while a person's devices are quiet
RECORDED_SHARE = 0.9                # at most about 2.4 h of a day missing


def recorded_all_day(rec: dict[str, Any]) -> bool:
    """The gateway recorded (nearly) the whole day: by its partitions, not by the person's packets, so a phone in
    airplane mode at night does not make a day partial (review of PR 74)."""
    n = rec.get("n_partitions")
    return isinstance(n, int) and n >= RECORDED_SHARE * DAY_PARTITIONS



def recorded_slots(starts: Iterable[Any]) -> str:
    """Which 5-minute slots of a day the gateway recorded, from its partitions' start times: 288 characters,
    "1" recorded, "0" not (a gap: the gateway down, the VPN off, or the day still running)."""
    out = ["0"] * DAY_PARTITIONS
    for t in starts:
        if t is not None:
            out[(t.hour * 60 + t.minute) // 5] = "1"
    return "".join(out)


NIGHT_MAX_GAP_SLOTS = 3             # a night may have no gap in its recording over 15 minutes (an outage) ...
NIGHT_MAX_MISSING_SLOTS = 6         # ... and at most 30 minutes missing in all (single lost partitions)


def gaps_ok(recorded: Iterable[bool]) -> bool:
    """No gap over NIGHT_MAX_GAP_SLOTS and at most NIGHT_MAX_MISSING_SLOTS missing."""
    run = longest = missing = 0
    for r in recorded:
        run = 0 if r else run + 1
        longest = max(longest, run)
        missing += 0 if r else 1
    return longest <= NIGHT_MAX_GAP_SLOTS and missing <= NIGHT_MAX_MISSING_SLOTS


def night_recorded(prev: dict[str, Any] | None, cur: dict[str, Any] | None,
                   from_hour: int = 18, to_hour: int = 14) -> str:
    """Whether the gateway recorded the night from `from_hour` of the day before to `to_hour`: "ok", "partial"
    or "missing" (no record of one of the days). By the recorded slots of both days; records from before those
    were stored fall back to recorded_all_day of both days (stricter: a gap in the afternoon counts too)."""
    if prev is None or cur is None:
        return "missing"
    a, b = prev.get("recorded_slots"), cur.get("recorded_slots")
    if not (isinstance(a, str) and isinstance(b, str) and len(a) == len(b) == DAY_PARTITIONS):
        return "ok" if recorded_all_day(prev) and recorded_all_day(cur) else "partial"
    window = a[from_hour * 12:] + b[:to_hour * 12]
    return "ok" if gaps_ok(c == "1" for c in window) else "partial"


def night_mask(prev: dict[str, Any] | None, cur: dict[str, Any] | None,
               from_hour: int = 18, to_hour: int = 14) -> list[bool] | None:
    """Recorded per 5-minute slot of the night from `from_hour` to `to_hour`; None without the recorded slots."""
    a, b = (prev or {}).get("recorded_slots"), (cur or {}).get("recorded_slots")
    if not (isinstance(a, str) and isinstance(b, str) and len(a) == len(b) == DAY_PARTITIONS):
        return None
    return [c == "1" for c in a[from_hour * 12:] + b[:to_hour * 12]]


class DayStore:
    def __init__(self, cache_dir: Path):
        self.cache_dir = Path(cache_dir)

    def path(self, dataset: str, day: date) -> Path:
        return self.cache_dir / dataset / f"{day.isoformat()}.json"

    def load(self, dataset: str, day: date) -> dict[str, Any] | None:
        p = self.path(dataset, day)
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def save(self, dataset: str, day: date, record: dict[str, Any]) -> None:
        p = self.path(dataset, day)
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".tmp-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(record, f, separators=(",", ":"))
        os.replace(tmp, p)

    def remove(self, dataset: str, day: date) -> None:
        try:
            self.path(dataset, day).unlink()
        except FileNotFoundError:
            pass

    def datasets(self) -> list[str]:
        if not self.cache_dir.is_dir():
            return []
        return sorted(p.name for p in self.cache_dir.iterdir()
                      if p.is_dir() and not p.name.startswith("@") and any(p.glob("*.json")))

    def days(self, dataset: str, since: date | None = None) -> Iterator[tuple[date, dict[str, Any]]]:
        """The day records, oldest first; with `since` only from that day on, decided by the file name before a
        file is read."""
        d = self.cache_dir / dataset
        if not d.is_dir():
            return
        for p in sorted(d.glob("*.json")):
            try:
                day = date.fromisoformat(p.stem)
                if since is not None and day < since:
                    continue
                yield day, json.loads(p.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                continue


def history_frame(records: list[dict[str, Any]]) -> pd.DataFrame:
    """Previous metric rows as the ALL_DAILY history DataFrame the criteria expect."""
    if not records:
        return pd.DataFrame(columns=["Date"])
    df = pd.DataFrame([r["metrics"] for r in records])
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    return df.sort_values("Date").reset_index(drop=True)
