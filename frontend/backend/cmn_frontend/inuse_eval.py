"""Which rule for "in use" agrees best with known use? (process/BackgroundTraffic.md)

Step 1, where the captures are (the HP for real people): features per device and 5-minute slot.

    python -m cmn_frontend.inuse_eval features gw_alex_a --from 2026-11-24 --to 2026-11-30 \\
        [--devices 10.42.2.21,10.42.2.22] [--exclude host,...] --out alex-slots.csv

Step 2, anywhere: every candidate rule against what is known about the use.

    python -m cmn_frontend.inuse_eval score alex-slots.csv --screen-time alex-screentime.csv
    python -m cmn_frontend.inuse_eval score alex-slots.csv --intervals apptest.csv   # controlled test
    python -m cmn_frontend.inuse_eval score slots.csv --plan gw_insomnia_a              # scripted blocks

Screen Time: one row per hour, `date,hour,minutes` (iOS Settings > Screen Time > See All App &
Website Activity > Day, the bars per hour). Intervals: `start,end,label`, with label "idle" for
stretches where the phone lay untouched; slots outside every interval are not judged (with --plan,
all slots outside the scripted blocks count as idle: scripted devices are silent between them).

The thesis criteria of a real person with and without the phone's background (opt-in criteria filter):

    python -m cmn_frontend.inuse_eval criteria gw_alex_a --from 2026-11-29 --to 2026-11-30 [--devices ...]
"""

from __future__ import annotations

import argparse
import math
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable

import numpy as np
import pandas as pd

from . import daily, orgs
from .observed import BIN_MIN, BINS_PER_DAY

FEATURES = ["packets", "counted_packets", "unknown_packets", "orgs", "orgs_min3", "orgs_dns",
            "top_org_packets", "top_org_down"]
NIGHT_SLOTS = 6 * 60 // BIN_MIN          # 00:00-06:00
MIN_OVERLAP_S = 60                       # a labelled interval marks a slot it overlaps by >= 1 min


# ── Step 1: features ─────────────────────────────────────────────────────────────────────────

def slot_features(df_day: pd.DataFrame, day: date, known_ips: Iterable[str] = (),
                  exclude: Iterable[str] = ()) -> pd.DataFrame:
    """One row per device and slot with traffic.

    packets: all packets after the thesis filter (the packet rule sums them over devices);
    counted_packets: traffic packets to organisations that count (the packet rule with the new lists);
    unknown_packets: traffic packets without a hostname; orgs: different organisations (as the portal);
    orgs_min3: organisations with at least 3 packets; orgs_dns: with DNS lookups (the first version
    of PR 47); top_org_packets / top_org_down: packets and downstream bytes of the busiest one."""
    cols = ["device", "slot", *FEATURES]
    if df_day.empty or "ResolvedHost" not in df_day.columns:
        return pd.DataFrame(columns=cols)
    dev = orgs.device_ips(df_day, known_ips).to_numpy()
    length = pd.to_numeric(df_day["Length"], errors="coerce").fillna(0).to_numpy() \
        if "Length" in df_day.columns else np.zeros(len(df_day))
    inbound = (df_day["Destination IP"].astype(str).to_numpy() == dev) \
        if "Destination IP" in df_day.columns else np.zeros(len(df_day), dtype=bool)
    f = pd.DataFrame({"device": dev, "slot": orgs.slot_of(df_day["Timestamp"], day, BIN_MIN, BINS_PER_DAY),
                      "dns": orgs.is_dns(df_day), "org": orgs.row_orgs(df_day, exclude).to_numpy(object),
                      "host": df_day["ResolvedHost"].notna().to_numpy(), "down": length * inbound})
    key = ["device", "slot"]
    out = f.groupby(key).size().rename("packets").to_frame()
    traffic = f[~f["dns"]]
    counted = traffic[traffic["org"].notna()]
    per_org = counted.groupby(key + ["org"]).agg(n=("down", "size"), down=("down", "sum"))
    out["counted_packets"] = counted.groupby(key).size()
    out["unknown_packets"] = traffic[~traffic["host"]].groupby(key).size()
    out["orgs"] = per_org.groupby(level=[0, 1]).size()
    out["orgs_min3"] = (per_org["n"] >= 3).groupby(level=[0, 1]).sum()
    out["orgs_dns"] = f[f["org"].notna()].drop_duplicates(key + ["org"]).groupby(key).size()
    out["top_org_packets"] = per_org["n"].groupby(level=[0, 1]).max()
    out["top_org_down"] = per_org["down"].groupby(level=[0, 1]).max()
    return out.fillna(0).astype(int).reset_index()[cols]


def features(dataset: str, first: date, last: date, devices: list[str] | None = None,
             exclude: Iterable[str] = ()) -> pd.DataFrame:
    from .partitions import partitions_by_day
    from .settings import load_settings
    settings = load_settings()
    code = daily.load_metric_code(settings.app_dir)
    by_day = partitions_by_day(settings.processed_dir, dataset)
    frames = []
    day = first
    while day <= last:
        files = by_day.get(day, [])
        df = daily.prepare_day(daily.read_traffic(files), day, code) if files else pd.DataFrame()
        df = daily.filter_devices(df, devices) if not df.empty else df
        f = slot_features(df, day, devices or (), exclude)
        f.insert(0, "date", day.isoformat())
        frames.append(f)
        print(f"{day}: {len(df)} packets, {len(f)} device slots with traffic", file=sys.stderr)
        day += timedelta(days=1)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["date", "device", "slot", *FEATURES])


# ── Rules ────────────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Rule:
    name: str
    family: str
    test: Callable[[pd.DataFrame], pd.Series]   # per device-slot row -> in use
    summed: bool = False                         # the packet rule sums the devices (as the portal)
    night_isolated: bool = False                 # laptop night rule: lone hits between 00:00 and 06:00 dropped


def candidate_rules() -> list[Rule]:
    r: list[Rule] = []
    for p in (50, 100, 200, 500, 1000, 2000, 5000):
        r.append(Rule(f"packets >= {p}", "packets (status quo)", lambda f, p=p: f["packets"] >= p, summed=True))
    for p in (5, 10, 25, 50, 100, 250, 500):
        r.append(Rule(f"counted packets >= {p}", "packets after the new lists",
                      lambda f, p=p: f["counted_packets"] >= p))
    for k in range(1, 16):
        r.append(Rule(f"orgs with lookups >= {k}", "organisations with DNS lookups (PR 47)",
                      lambda f, k=k: f["orgs_dns"] >= k))
        r.append(Rule(f"orgs >= {k}", "organisations (portal)", lambda f, k=k: f["orgs"] >= k))
    for k in range(1, 16):
        # the laptop night rule (process/LaptopNightRule.md): only for the devices it is set for (--night-devices,
        # or the one device of the features), as in the portal
        r.append(Rule(f"orgs >= {k}, lone night slots dropped", "organisations, laptop night rule",
                      lambda f, k=k: f["orgs"] >= k, night_isolated=True))
    for k in range(1, 13):
        r.append(Rule(f"orgs with 3+ packets >= {k}", "organisations with 3+ packets",
                      lambda f, k=k: f["orgs_min3"] >= k))
    for k in range(2, 9):
        for p in (300, 1000, 3000):
            r.append(Rule(f"orgs >= {k} or one org >= {p} packets", "hybrid: organisations or one busy service",
                          lambda f, k=k, p=p: (f["orgs"] >= k) | (f["top_org_packets"] >= p)))
            r.append(Rule(f"orgs >= {k} or hostless >= {p} packets", "hybrid: organisations or hostless traffic",
                          lambda f, k=k, p=p: (f["orgs"] >= k) | (f["unknown_packets"] >= p)))
        # one service *sending to* the device (a call, a stream, a game); uploads such as a night
        # backup do not count, and app updates come from Apple, which never counts
        for mb in (1, 5, 20):
            r.append(Rule(f"orgs >= {k} or one org down >= {mb} MB", "hybrid: organisations or one service downloading",
                          lambda f, k=k, mb=mb: (f["orgs"] >= k) | (f["top_org_down"] >= mb * 1_000_000)))
    return r


def drop_isolated_night_rows(feat: pd.DataFrame, hit: pd.Series, devices: Iterable[str] | None = None) -> pd.Series:
    """The laptop night rule on per device-slot rows: for the `devices` it is set for (None: all), a hit
    between 00:00 and 06:00 stays only when the same device also hit in the slot right before or after it.
    Neighbours are looked up by (date, device, slot +- 1), not taken from the next row: a slot without a
    row had no traffic and counts as no hit, and nothing is looked up in the day before or after (as
    observed.drop_isolated_night). Other devices keep their lone night hits (a phone check at 3 am)."""
    hit = hit.astype(bool)
    listed = None if devices is None else {str(d) for d in devices}
    on = set(zip(feat.loc[hit, "date"], feat.loc[hit, "device"], feat.loc[hit, "slot"].astype(int)))
    keep = [not (h and s < NIGHT_SLOTS and (listed is None or str(dev) in listed)
                 and (d, dev, s - 1) not in on and (d, dev, s + 1) not in on)
            for h, d, dev, s in zip(hit, feat["date"], feat["device"], feat["slot"].astype(int))]
    return hit & pd.Series(keep, index=hit.index)


def night_devices_of(feat: pd.DataFrame, night_devices: Iterable[str] | None) -> set[str] | None:
    """The devices the laptop night rule applies to: the ones named, else the features' only device;
    None when the features hold several devices and none is named (the rule would then also drop a
    phone's real night checks, which the portal never does for an unlisted device)."""
    devices = set(feat["device"].astype(str)) if len(feat) else set()
    if night_devices is not None:
        named = {str(d) for d in night_devices}
        missing = sorted(named - devices) if devices else []
        if missing:      # a name the features do not use would quietly turn the rule into the plain cutoff
            raise ValueError(f"--night-devices {', '.join(missing)} not in the features (devices there: "
                             f"{', '.join(sorted(devices))}; features name devices by IP)")
        return named
    return devices if len(devices) <= 1 else None


def predict(feat: pd.DataFrame, rule: Rule, grid: pd.MultiIndex,
            night_devices: Iterable[str] | None = None) -> pd.Series:
    """In use per (date, slot): any device meets the rule (packets: the sum over devices). A laptop
    night rule applies to `night_devices` only (night_devices_of)."""
    if feat.empty:
        return pd.Series(False, index=grid)
    if rule.summed:
        per_slot = feat.groupby(["date", "slot"])[FEATURES].sum()
        hit = rule.test(per_slot)
    else:
        rows = rule.test(feat)
        if rule.night_isolated:
            devices = night_devices_of(feat, night_devices)
            if devices is None:
                raise ValueError(f"{rule.name}: several devices in the features; name the ones the rule is for "
                                 "(--night-devices)")
            rows = drop_isolated_night_rows(feat, rows, devices)
        hit = rows.groupby([feat["date"], feat["slot"]]).any()
    return hit.reindex(grid, fill_value=False).astype(bool)


def grid_of(dates: Iterable[str]) -> pd.MultiIndex:
    return pd.MultiIndex.from_product([sorted(set(dates)), range(BINS_PER_DAY)], names=["date", "slot"])


# ── Labels ───────────────────────────────────────────────────────────────────────────────────

def interval_labels(intervals: pd.DataFrame, grid: pd.MultiIndex, rest_idle: bool = False) -> pd.Series:
    """Label per (date, slot) from start/end/label rows ("idle": untouched; others: use)."""
    labels = pd.Series("idle" if rest_idle else None, index=grid, dtype=object)
    dates = set(grid.get_level_values(0))
    rows = sorted(intervals.itertuples(index=False), key=lambda r: str(r.label).lower() != "idle")
    for row in rows:                          # idle first, so use wins where both overlap a slot
        s, e = _naive(row.start), _naive(row.end)
        t = s.replace(minute=s.minute - s.minute % BIN_MIN, second=0, microsecond=0)
        while t < e:
            overlap = (min(e, t + timedelta(minutes=BIN_MIN)) - max(s, t)).total_seconds()
            key = (t.date().isoformat(), (t.hour * 60 + t.minute) // BIN_MIN)
            if overlap >= MIN_OVERLAP_S and key[0] in dates:
                labels[key] = str(row.label)
            t += timedelta(minutes=BIN_MIN)
    return labels.dropna()


def _naive(x) -> datetime:
    t = pd.Timestamp(x)
    if t.tzinfo is not None:
        from .groundtruth import LOCAL_TZ
        t = t.tz_convert(LOCAL_TZ).tz_localize(None)
    return t.to_pydatetime()


PLAN_NOT_USE = {"away"}       # scripted "away" blocks: the person is out, the devices stay silent


def plan_intervals(dataset: str) -> pd.DataFrame:
    from .groundtruth import load_plan
    from .settings import load_settings
    blocks = load_plan(load_settings().run_dir, dataset)
    return pd.DataFrame({"start": [b.start for b in blocks], "end": [b.end for b in blocks],
                         "label": ["idle" if b.activity in PLAN_NOT_USE else b.activity for b in blocks]})


def screen_time_hours(path: Path) -> pd.Series:
    st = pd.read_csv(path)
    st["date"] = pd.to_datetime(st["date"]).dt.date.astype(str)
    return st.set_index(["date", "hour"])["minutes"].astype(float)


# ── Scores ───────────────────────────────────────────────────────────────────────────────────

def _prf(truth: np.ndarray, pred: np.ndarray) -> tuple[float, float, float, int, int]:
    tp = int((truth & pred).sum())
    fp = int((~truth & pred).sum())
    fn = int((truth & ~pred).sum())
    prec = tp / (tp + fp) if tp + fp else float("nan")
    rec = tp / (tp + fn) if tp + fn else float("nan")
    f1 = 2 * prec * rec / (prec + rec) if tp else 0.0
    return prec, rec, f1, fp, fn


def _applicable(feat: pd.DataFrame, rules: list[Rule] | None, night_devices: Iterable[str] | None) -> list[Rule]:
    """The rules to score: the laptop night rule only when it is clear which devices it is for."""
    rules = rules or candidate_rules()
    if night_devices_of(feat, night_devices) is not None:
        return rules
    skipped = [r for r in rules if r.night_isolated]
    if skipped:
        print(f"laptop night rule not scored ({len(skipped)} rules): several devices, name them with "
              "--night-devices or score one device (--devices in features)", file=sys.stderr)
    return [r for r in rules if not r.night_isolated]


def score_slots(feat: pd.DataFrame, labels: pd.Series, rules: list[Rule] | None = None,
                night_devices: Iterable[str] | None = None) -> pd.DataFrame:
    """Per rule: precision, recall and F1 over the labelled slots, the same at night (00-06), and
    the recall per label (which kinds of use a rule misses)."""
    grid = grid_of(feat["date"]) if len(feat) else grid_of(labels.index.get_level_values(0))
    labels = labels[labels.index.isin(grid)]
    truth = (labels.str.lower() != "idle").to_numpy()
    night = (labels.index.get_level_values(1) < NIGHT_SLOTS)
    uses = sorted({x for x in labels if str(x).lower() != "idle"})
    out = []
    for rule in _applicable(feat, rules, night_devices):
        pred = predict(feat, rule, grid, night_devices).reindex(labels.index).to_numpy()
        prec, rec, f1, fp, fn = _prf(truth, pred)
        n_prec, n_rec, n_f1, _, _ = _prf(truth[night], pred[night])
        row = {"rule": rule.name, "family": rule.family, "precision": prec, "recall": rec, "f1": f1,
               "false_alarm_slots": fp, "missed_slots": fn, "night_precision": n_prec, "night_recall": n_rec,
               "night_f1": n_f1}
        for u in uses:
            m = (labels == u).to_numpy()
            row[f"recall {u}"] = pred[m].mean() if m.any() else float("nan")
        out.append(row)
    return pd.DataFrame(out)


def score_hours(feat: pd.DataFrame, minutes: pd.Series, rules: list[Rule] | None = None,
                min_minutes: float = 1.0, night_devices: Iterable[str] | None = None) -> pd.DataFrame:
    """Per rule against Screen Time: an hour with use (>= min_minutes) vs an hour with an in-use
    slot; and minutes in use per hour (mean absolute error, correlation)."""
    grid = grid_of(feat["date"]) if len(feat) else grid_of(minutes.index.get_level_values(0))
    minutes = minutes[minutes.index.get_level_values(0).isin(set(grid.get_level_values(0)))]
    truth = (minutes >= min_minutes).to_numpy()
    night = minutes.index.get_level_values(1) < 6
    out = []
    for rule in _applicable(feat, rules, night_devices):
        pred_slots = predict(feat, rule, grid, night_devices)
        per_hour = pred_slots.groupby([pred_slots.index.get_level_values(0),
                                       pred_slots.index.get_level_values(1) // (60 // BIN_MIN)]).sum() * BIN_MIN
        pm = per_hour.reindex(minutes.index, fill_value=0).to_numpy(float)
        pred = pm >= BIN_MIN
        prec, rec, f1, fp, fn = _prf(truth, pred)
        n_prec, n_rec, n_f1, _, _ = _prf(truth[night], pred[night])
        tm = minutes.to_numpy(float)
        r = float(np.corrcoef(tm, pm)[0, 1]) if tm.std() > 0 and pm.std() > 0 else float("nan")
        out.append({"rule": rule.name, "family": rule.family, "precision": prec, "recall": rec, "f1": f1,
                    "false_alarm_hours": fp, "missed_hours": fn, "night_precision": n_prec,
                    "night_recall": n_rec, "night_f1": n_f1, "minutes_mae": float(np.abs(tm - pm).mean()),
                    "minutes_r": r})
    return pd.DataFrame(out)


def best_per_family(scores: pd.DataFrame, by: str = "f1") -> pd.DataFrame:
    s = scores.sort_values([by, "precision"], ascending=False, na_position="last")
    return s.groupby("family", sort=False).head(1).reset_index(drop=True)


def _fmt(df: pd.DataFrame) -> str:
    def cell(v):
        if isinstance(v, float):
            return "–" if math.isnan(v) else f"{v:.2f}"
        return str(v)
    cols = list(df.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    lines += ["| " + " | ".join(cell(v) for v in row) + " |" for row in df.itertuples(index=False)]
    return "\n".join(lines)


def report(scores: pd.DataFrame, by: str = "f1") -> str:
    """Markdown: the best rule of each family, the status quo and PR 47 as first proposed."""
    keep = [c for c in scores.columns if not c.startswith("recall ")]
    best = best_per_family(scores, by)
    fixed = scores[scores["rule"].isin(["packets >= 50", "orgs with lookups >= 8", "orgs >= 8"])]
    parts = [f"Best rule per family (by {by}):", _fmt(best[keep]), "", "For comparison:", _fmt(fixed[keep])]
    per_label = [c for c in scores.columns if c.startswith("recall ")]
    if per_label:
        parts += ["", "Recall per kind of use (best rule per family):", _fmt(best[["rule", *per_label]])]
    return "\n".join(parts)


# ── Solution 4: the criteria with and without the phone's background ─────────────────────────

CRITERIA_KEYS = ["n_total_packets_today", "n_night_packets_today", "LateNightShare", "LongestInactivityHours",
                 "ActiveNightMinutes", "ActiveDayMinutes", "ND_Ratio", "C6_F8_FirstActivityMin",
                 "C6_F1_LongestMiddayIdleMin", "C2_F1_UniqueSLD", "C2_F6_ProductivityHits",
                 "C7_F8_CloudUploadBytesToday", "C8_F2_DNSBurstRatePerHour"]


def criteria_diff(df_raw: pd.DataFrame, day: date, code: daily.MetricCode, devices: list[str] | None = None,
                  exclude: Iterable[str] = ()) -> pd.DataFrame:
    from .store import history_frame
    rows = []
    for name, opts in (("without filter", daily.NO_OPTIONS),
                       ("with criteria filter", daily.InUseOptions(tuple(exclude), True))):
        df = daily.prepare_day(df_raw, day, code, opts)
        df = daily.filter_devices(df, devices) if not df.empty else df
        rec = daily.compute_metric_row(df, day, history_frame([]), code) if not df.empty else {}
        rows.append({"day": day.isoformat(), "version": name, **{k: rec.get(k) for k in CRITERIA_KEYS}})
    return pd.DataFrame(rows)


# ── CLI ──────────────────────────────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m cmn_frontend.inuse_eval", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("features", help="features per device and slot from the captures")
    c = sub.add_parser("criteria", help="thesis criteria with and without the criteria filter")
    for p in (f, c):
        p.add_argument("dataset")
        p.add_argument("--from", dest="first", type=date.fromisoformat, required=True)
        p.add_argument("--to", dest="last", type=date.fromisoformat, required=True)
        p.add_argument("--devices", help="comma-separated device IPs (default: all of the dataset)")
        p.add_argument("--exclude", default="", help="comma-separated own background hosts")
    f.add_argument("--out", type=Path, required=True)
    s = sub.add_parser("score", help="score the candidate rules against labels")
    s.add_argument("slots", type=Path)
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--screen-time", type=Path)
    g.add_argument("--intervals", type=Path)
    g.add_argument("--plan", help="dataset whose scripted blocks are the labels")
    s.add_argument("--by", default="f1", choices=["f1", "night_f1", "recall", "night_recall", "precision"])
    s.add_argument("--min-minutes", type=float, default=1.0, help="Screen Time: an hour counts as used from this")
    s.add_argument("--all", type=Path, help="write every rule's scores to this CSV")
    s.add_argument("--night-devices", help="comma-separated devices (as in the features) the laptop night rule "
                                           "is for; without it, only when the features hold one device")
    args = ap.parse_args(argv)

    if args.cmd == "features":
        devs = [d.strip() for d in args.devices.split(",")] if args.devices else None
        ex = [h for h in args.exclude.split(",") if h.strip()]
        features(args.dataset, args.first, args.last, devs, ex).to_csv(args.out, index=False)
        print(f"wrote {args.out}", file=sys.stderr)
        return 0
    if args.cmd == "criteria":
        from .partitions import partitions_by_day
        from .settings import load_settings
        settings = load_settings()
        code = daily.load_metric_code(settings.app_dir)
        by_day = partitions_by_day(settings.processed_dir, args.dataset)
        devs = [d.strip() for d in args.devices.split(",")] if args.devices else None
        ex = [h for h in args.exclude.split(",") if h.strip()]
        frames, day = [], args.first
        while day <= args.last:
            if by_day.get(day):
                frames.append(criteria_diff(daily.read_partitions(by_day[day]), day, code, devs, ex))
            day += timedelta(days=1)
        print(_fmt(pd.concat(frames, ignore_index=True)) if frames else "no data")
        return 0
    feat = pd.read_csv(args.slots, dtype={"date": str, "device": str})
    night = [d.strip() for d in args.night_devices.split(",") if d.strip()] if args.night_devices else None
    if args.screen_time:
        scores = score_hours(feat, screen_time_hours(args.screen_time), min_minutes=args.min_minutes,
                             night_devices=night)
    else:
        intervals = pd.read_csv(args.intervals) if args.intervals else plan_intervals(args.plan)
        scores = score_slots(feat, interval_labels(intervals, grid_of(feat["date"]), rest_idle=bool(args.plan)),
                             night_devices=night)
    if args.all:
        scores.to_csv(args.all, index=False)
    print(report(scores, args.by))
    return 0


if __name__ == "__main__":
    sys.exit(main())
