"""Calibration night: a person's own background hosts and cutoff for "in use" (orgs.py).

The person leaves their devices untouched for a night (the phone charging on WiFi or on the VPN).
Everything the devices reach then is background:

- hosts a device reached in at least --regular of the slots (default 20 %) become the person's own
  excluded hosts, such as a university's sync service or a smart-home app polling. They are
  excluded as hosts, not as organisations: a chat app's keep-alive host is learned, the hosts its
  messages and media use when the person chats still count;
- each device gets its own cutoff: the most organisations it reached in one slot after that, plus
  --margin (default 1), at least 2 (a laptop left on at night has more background than a phone:
  a laptop reached 10, the phone of the same person at most 5 on two nights). The person's cutoff,
  for devices without their own, is the highest of them. A device without traffic in the night is
  named in the report: its background is unknown, so calibrate it on a night it is on (results are
  merged with the earlier calibration); so is a device with traffic but no counted organisation
  beyond its learned hosts (asleep: only DNS lookups, hostless packets or its own pollers): its
  background while awake is unknown, so it keeps the person's cutoff, not the minimum. Devices are
  counted by name, so a phone with a WiFi and a VPN address is one device. Nights with use cannot be told apart, so a second
  calibration night (several --night or --window) makes the cutoffs safer.

    python -m cmn_frontend.calibrate alex --night 2026-11-30                  # 01:00-05:00, report only
    python -m cmn_frontend.calibrate alex --window "2026-11-29 23:30" "2026-11-30 06:00" --save
    python -m cmn_frontend.calibrate alex --night 2026-12-01 --device alex_laptop --save   # only the laptop

--save writes Profile.in_use (rule "orgs", cutoff, exclude, calibration) to profiles.json; the other
settings of in_use (hostless, criteria_filter) stay. The next export recomputes the person's days
with the new hosts (in_use_signature), then the portal uses the rule (needs CMN_HOME writable).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta
from typing import Any, Iterable

import numpy as np
import pandas as pd

from . import daily, orgs
from .observed import BIN_MIN

DEFAULT_REGULAR = 0.2
DEFAULT_MARGIN = 1
MIN_CUTOFF = 2
MIN_COVERAGE = 0.5          # at least half the slots need traffic, else the devices were off or away


def night_window(day: date) -> tuple[datetime, datetime]:
    """01:00-05:00 of a day: after going to bed, before the alarm."""
    start = datetime.combine(day, datetime.min.time()) + timedelta(hours=1)
    return start, start + timedelta(hours=4)


def window_traffic(source: str, start: datetime, end: datetime, devices: list[str] | None,
                   code: daily.MetricCode | None = None) -> pd.DataFrame:
    """The prepared packets of the source's devices in [start, end) (thesis filter applied)."""
    from .partitions import partitions_by_day
    from .settings import load_settings
    settings = load_settings()
    code = code or daily.load_metric_code(settings.app_dir)
    by_day = partitions_by_day(settings.processed_dir, source)
    frames, day = [], start.date()
    while day <= (end - timedelta(microseconds=1)).date():
        if by_day.get(day):
            df = daily.prepare_day(daily.read_traffic(by_day[day]), day, code)
            df = daily.filter_devices(df, devices) if not df.empty else df
            if not df.empty:
                # CNAME targets back to the looked-up names with the whole day's DNS answers (as the
                # export does), before cutting the window: an answer before it still names its traffic
                df = df.assign(ResolvedHost=orgs.resolved_hosts(df))
                df = df[(df["Timestamp"] >= start) & (df["Timestamp"] < end)]
            frames.append(df)
        day += timedelta(days=1)
    frames = [f for f in frames if not f.empty]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def calibrate(windows: list[tuple[datetime, pd.DataFrame]], n_slots: int, known_ips: Iterable[str] = (),
              exclude: Iterable[str] = (), regular: float = DEFAULT_REGULAR,
              margin: int = DEFAULT_MARGIN, only: Iterable[str] | None = None) -> dict[str, Any]:
    """From the windows' packets (start of window, prepared packets): coverage, learned hosts, the
    background count per device and slot after them, and the proposed cutoffs. `known_ips` may map
    a device IP to its name (the profile's label): devices are counted by name, so a phone with a
    WiFi and a VPN address is one device with one count and one cutoff.

    A device with traffic but no counted organisation in the windows beyond its learned hosts
    (asleep: only DNS lookups, hostless packets or its own pollers) gets no cutoff of its own
    ("quiet_devices"): its background while awake is unknown (a sleeping MacBook with one poller
    would otherwise get 2, and its next update check with 3 organisations would count as use), so
    it keeps the person's cutoff instead of the minimum."""
    names = dict(known_ips) if isinstance(known_ips, dict) else {ip: ip for ip in known_ips}
    # device names or IPs: calibrate just these (the others were in use)
    only_names = {names.get(o, o) for o in (only or ())}
    expected = {n for n in names.values() if not only_names or n in only_names}
    nothing = {"slots": n_slots, "coverage": 0.0, "learned": {}, "background": {}, "cutoff": None,
               "device_cutoffs": {}, "silent_devices": sorted(expected), "quiet_devices": [], "top_slots": []}
    rows = []
    for w, (start, df) in enumerate(windows):
        if df.empty or "ResolvedHost" not in df.columns:
            continue
        slot = ((df["Timestamp"] - pd.Timestamp(start)).dt.total_seconds() // (BIN_MIN * 60)).astype(int)
        rows.append(pd.DataFrame({"slot": (w * 10_000 + slot).to_numpy(),
                                  "device": orgs.device_names(df, names).to_numpy(),
                                  "host": orgs.resolved_hosts(df).to_numpy(object),
                                  "org": orgs.row_orgs(df, exclude).to_numpy(object), "dns": orgs.is_dns(df)}))
    if not rows:
        return nothing
    f = pd.concat(rows, ignore_index=True)
    if only_names:
        f = f[f["device"].isin(only_names)]
        if f.empty:
            return nothing
    coverage = f["slot"].nunique() / n_slots if n_slots else 0.0
    traffic = f[~f["dns"] & f["org"].notna()]
    share = traffic.drop_duplicates(["slot", "host"]).groupby("host").size() / n_slots
    learned = {h: round(float(s), 2) for h, s in share.sort_values(ascending=False).items() if s >= regular}
    rest = traffic[~traffic["host"].isin(learned)]
    per_slot = rest.drop_duplicates(["device", "slot", "org"]).groupby(["device", "slot"])["org"]
    counts = per_slot.size()                                   # per device and slot
    busiest = counts.groupby(level="slot").max().to_numpy() if len(counts) else np.array([])
    all_counts = np.concatenate([busiest, np.zeros(max(0, n_slots - len(busiest)))]) if n_slots else busiest
    peak = int(counts.max()) if len(counts) else 0
    top = counts.sort_values(ascending=False).head(5)
    seen = set(f["device"].dropna())              # devices (by name) with any traffic in the windows
    per_device = counts.groupby(level="device").max() if len(counts) else pd.Series(dtype=int)
    # devices that reached a counted organisation beyond their learned hosts: only these show how
    # high their background goes. One with only DNS lookups, hostless packets or its own pollers
    # (asleep) does not, so it gets no cutoff of its own
    counted = set(rest["device"].dropna()) & seen
    device_cutoffs = {d: max(MIN_CUTOFF, int(per_device.get(d, 0)) + margin) for d in sorted(counted)}
    return {
        "slots": n_slots, "coverage": round(coverage, 2), "learned": learned,
        "background": {"max": peak, "p95": float(np.percentile(all_counts, 95)),
                       "p50": float(np.percentile(all_counts, 50))},
        "cutoff": max(MIN_CUTOFF, peak + margin),
        "device_cutoffs": device_cutoffs,
        # by name: a phone with a WiFi and a VPN address is silent only when both are
        "silent_devices": sorted(expected - seen),
        "quiet_devices": sorted(seen - counted),
        "top_slots": [{"device": d, "slot": int(s) % 10_000, "orgs": sorted(per_slot.get_group((d, s)).unique())}
                      for (d, s) in top.index],
    }


def proposed_in_use(old: dict[str, Any] | None, result: dict[str, Any], windows: list[tuple[datetime, datetime]],
                    regular: float, margin: int) -> dict[str, Any]:
    old = dict(old or {})
    exclude = sorted(set(old.get("exclude") or []) | set(result["learned"]))
    # devices calibrated before (e.g. the laptop on another night) keep their cutoff
    device_cutoffs = {**(old.get("device_cutoffs") or {}), **result["device_cutoffs"]}
    cutoff = max([result["cutoff"], *device_cutoffs.values()])
    return {**old, "rule": "orgs", "cutoff": cutoff, "device_cutoffs": device_cutoffs, "exclude": exclude,
            "calibration": {"windows": [[a.isoformat(timespec="minutes"), b.isoformat(timespec="minutes")]
                                        for a, b in windows],
                            "coverage": result["coverage"], "background": result["background"],
                            "regular": regular, "margin": margin, "learned": sorted(result["learned"]),
                            "silent_devices": result["silent_devices"],
                            "quiet_devices": result.get("quiet_devices", []),
                            "at": date.today().isoformat()}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m cmn_frontend.calibrate", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("profile")
    ap.add_argument("--night", type=date.fromisoformat, action="append", default=[],
                    help="a night the devices lay untouched: 01:00-05:00 of this day (repeatable)")
    ap.add_argument("--window", nargs=2, action="append", default=[], metavar=("FROM", "TO"),
                    help='an untouched stretch, e.g. "2026-11-29 23:30" "2026-11-30 06:00" (repeatable)')
    ap.add_argument("--regular", type=float, default=DEFAULT_REGULAR, help="share of slots that makes a host background")
    ap.add_argument("--margin", type=int, default=DEFAULT_MARGIN, help="added to the background's most organisations")
    ap.add_argument("--device", action="append", default=[],
                    help="calibrate only this device (name or IP, repeatable); the others keep their cutoffs")
    ap.add_argument("--force", action="store_true", help="also when the devices had traffic in under half the slots")
    ap.add_argument("--save", action="store_true", help="write the result to the profile (Profile.in_use)")
    args = ap.parse_args(argv)

    from dataclasses import replace

    from .profiles import Profile, ProfileStore
    from .settings import load_settings
    store = ProfileStore(load_settings())
    p = store.get(args.profile)
    if p is None:
        print(f"no profile {args.profile}", file=sys.stderr)
        return 1
    windows = [night_window(d) for d in args.night] + [(datetime.fromisoformat(a), datetime.fromisoformat(b))
                                                       for a, b in args.window]
    if not windows:
        print("give at least one --night or --window", file=sys.stderr)
        return 1
    devices = None if p.all_devices or not p.devices else p.device_ips
    known = {d.ip: d.label or d.ip for d in p.devices}
    old_exclude = (p.in_use or {}).get("exclude") or []
    data = [(a, window_traffic(p.source, a, b, devices)) for a, b in windows]
    n_slots = sum(int((b - a).total_seconds() // (BIN_MIN * 60)) for a, b in windows)
    result = calibrate(data, n_slots, known, old_exclude, args.regular, args.margin, args.device or None)
    print(json.dumps({k: v for k, v in result.items()}, indent=1, default=str))
    if result["cutoff"] is None or (result["coverage"] < MIN_COVERAGE and not args.force):
        print(f"only {result['coverage']:.0%} of the slots had traffic: the devices were probably off or away "
              "(--force to use it anyway)", file=sys.stderr)
        return 2
    if not result["device_cutoffs"] and not args.force:
        print("no device reached a counted organisation beyond its learned hosts in these windows: the "
              f"background is unknown, so there is no cutoff to learn (--force to use the minimum of {MIN_CUTOFF})",
              file=sys.stderr)
        return 2
    if result["silent_devices"]:
        print(f"no traffic from {', '.join(result['silent_devices'])} in these windows: their background is "
              "unknown; calibrate them on a night they are on", file=sys.stderr)
    if result["quiet_devices"]:
        print(f"{', '.join(result['quiet_devices'])} had traffic but reached no counted organisation beyond their "
              "learned hosts: no cutoff of their own (they keep the person's); calibrate them on a night they are "
              "awake", file=sys.stderr)
    proposal = proposed_in_use(p.in_use, result, windows, args.regular, args.margin)
    print("in_use for the profile:", json.dumps(proposal, indent=1), sep="\n")
    if args.save:
        def with_in_use(stored: Profile) -> Profile:
            """Only in_use changes, on the profile as stored now: the calibration reads traffic for a while, and a
            form saved meanwhile stays (ProfileStore.update)."""
            if stored.source != p.source:
                raise ValueError(f"{p.id}'s source changed to {stored.source or 'none'} during the calibration")
            return replace(stored, in_use=proposal)
        try:
            p = store.update(p.id, with_in_use)
        except (KeyError, ValueError) as e:
            print(f"not saved: {e}", file=sys.stderr)
            return 1
        print(f"saved to {store.path}; the next export recomputes {p.name}'s days", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
