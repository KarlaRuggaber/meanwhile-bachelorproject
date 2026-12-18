"""How well the network's sleep proxy matches a wearable's sleep, night by night (process/Wearables.md, section 7).

For one person with a connected Fitbit (wearables.py), each night the Fitbit recorded is compared with what the
network saw in the same night, on three levels:

1. **The quiet window** (observed.quiet_window), as the portal shows it: when the devices went quiet against when
   the Fitbit says the person fell asleep, and when they came back against waking up. Positive differences: the
   devices went quiet (came back) *later* than the sleep began (ended).
   Also the last use before the long quiet (observed.quiet_window's `last_use`) against falling asleep.
2. **5-minute slots** between 18:00 and 14:00, the quiet window's night: "in use" (observed.day_actives, the
   person's own rule) against "awake" from the Fitbit's stages (a slot is asleep when at least half of it lies in a
   sleep stage). Reported: use while asleep, the waking episodes during the night with device use, and, over the
   whole window, how often a quiet slot is a sleeping one. Awake without a device (reading, brushing teeth) is
   common, so "in use" is expected to miss much of the time awake: the network can only see waking *with* devices.
3. **The thesis's own sleep metrics** of the day record: C4_F1 (onset, from 22:00 of the evening before), C4_F2
   (wake after 04:00; 0 means at or before 04:00) and C4_F5 (micro-sessions of at most 5 minutes, 01:00-06:59)
   against the Fitbit's onset, wake and waking episodes starting 01:00-06:59.

The network side is computed twice: with the person's own "in use" rule (what the portal uses) and with the plain
packet rule, so the gain of the calibration shows.

Left out of the summary (review of PR 82), each counted in the report:
- nights the person did not agree to: without the tick "my nights may go into the comparison for the thesis" in My
  week, nothing is compared at all (NotAgreed);
- away periods of the care plan;
- nights with a gap in the gateway's recording (one over 15 minutes, or over 30 minutes in all) between 18:00
  and the end of the quiet window, when the devices came back (store.night_recorded and night_mask, by the slots
  the gateway recorded for anybody on both days): a missing hour would count as "quiet", and the day still running
  has no morning yet. Checked per rule against that rule's own quiet window; C4 goes with the person's rule. A gap
  after the devices came back changes neither the quiet window nor C4; its slots are left out of the slot counts.
  Records from before the recorded slots were stored: both days have to be recorded whole.

- Fitbit sleeps that are not a night: less than NIGHT_OVERLAP_MIN of them between 00:00 and 06:00 (an evening doze,
  a watch that was charging overnight and only caught the evening).

Counted but kept: nights in which only the person's devices sent nothing for SILENT_FLAG_MIN or more before the
quiet window ended, while the gateway recorded others (`devices_silent_max_min`). That is a phone in airplane mode
or just silent, which is what the quiet window is about, but it is also devices away from the network (the
person away from home with the VPN off): the network cannot tell the two apart (review of PR 82).

A single person: a case study, not a validation study. The Fitbit's sleep
is itself an estimate (consumer wearables tend to miss short times awake).

    python -m cmn_frontend.wearable_compare --profile thierry [--first YYYY-MM-DD] [--last YYYY-MM-DD]
                                            [--csv nights.csv] [--json summary.json]
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import statistics
import sys
from datetime import date, timedelta
from typing import Any, Iterable

from . import care as care_mod, observed
from .profiles import Profile, ProfileStore, in_use_rule
from .settings import Settings, load_settings
from .store import NIGHT_MAX_GAP_SLOTS, DayStore, gaps_ok, night_mask, night_recorded
from .wearables import Wearables

BIN = observed.BIN_MIN
WIN_FROM = (observed.NIGHT_FROM_HOUR - 24) * 60      # -360: 18:00 of the evening before, in minutes from midnight
WIN_TO = observed.NIGHT_TO_HOUR * 60                 # 840: 14:00
N_BINS = (WIN_TO - WIN_FROM) // BIN
AWAKE_STAGES = {"AWAKE", "RESTLESS"}
WITHIN = (15, 30, 60)                                 # agreement: share of nights within this many minutes
EPISODE_MARGIN = BIN                                  # device use up to one slot before or after a waking counts
MICRO_HOURS = (60, 7 * 60)                            # C4_F5 counts 01:00-06:59
NIGHT_CORE = (0, 6 * 60)                              # the night a quiet window has to overlap (observed.quiet_window)
NIGHT_OVERLAP_MIN = 60                                # a Fitbit sleep with less of it in NIGHT_CORE is no night
SILENT_FLAG_MIN = 120                                 # counted: the person's devices silent this long before morning


class NotAgreed(Exception):
    """The person has not agreed that their nights go into the comparison."""


def is_night(night: dict[str, Any]) -> bool:
    """At least NIGHT_OVERLAP_MIN of the sleep lies between 00:00 and 06:00."""
    overlap = min(night["end_min"], NIGHT_CORE[1]) - max(night["start_min"], NIGHT_CORE[0])
    return overlap >= NIGHT_OVERLAP_MIN


# ---- one night ----

def night_slots(prev_active: list[bool] | None, active: list[bool] | None) -> list[bool] | None:
    """The 5-minute "in use" slots from 18:00 of the evening before to 14:00 (index 0: 18:00)."""
    if prev_active is None or active is None:
        return None
    start = observed.NIGHT_FROM_HOUR * 60 // BIN
    return list(prev_active[start:]) + list(active[: WIN_TO // BIN])


def asleep_slots(night: dict[str, Any]) -> list[bool]:
    """Asleep per 5-minute slot of the window from the Fitbit's stages (outside the sleep period: awake)."""
    segs = [(a, b) for a, b, t in night.get("stages") or [] if t not in AWAKE_STAGES]
    if not segs and not night.get("stages"):         # a night without stages: the whole period counts as asleep
        segs = [(night["start_min"], night["end_min"])]
    out = []
    for i in range(N_BINS):
        lo = WIN_FROM + i * BIN
        hi = lo + BIN
        covered = sum(max(0.0, min(hi, b) - max(lo, a)) for a, b in segs)
        out.append(covered >= BIN / 2)
    return out


def waking_episodes(night: dict[str, Any]) -> list[tuple[float, float]]:
    """The awake stages inside the sleep period, touching ones merged (Fitbit counts them as awakenings)."""
    eps: list[list[float]] = []
    for a, b, t in sorted(night.get("stages") or []):
        if t not in AWAKE_STAGES or b <= night["start_min"] or a >= night["end_min"]:
            continue
        if a <= night["start_min"] + 0.5 or b >= night["end_min"] - 0.5:
            continue                                  # lying awake before falling asleep or after waking up
        if eps and a <= eps[-1][1]:
            eps[-1][1] = max(eps[-1][1], b)
        else:
            eps.append([a, b])
    return [(a, b) for a, b in eps]


def _slot_range(a: float, b: float) -> range:
    return range(max(0, math.floor((a - WIN_FROM) / BIN)), min(N_BINS, math.ceil((b - WIN_FROM) / BIN)))


def compare_slots(night: dict[str, Any], slots: list[bool], recorded: list[bool] | None = None) -> dict[str, Any]:
    """Slot-level agreement of one night (see the module docstring); slots the gateway did not record are left
    out (`recorded`)."""
    rec = recorded or [True] * N_BINS
    asleep = asleep_slots(night)
    in_period = {i for i in _slot_range(night["start_min"], night["end_min"]) if rec[i]}
    n_asleep = sum(1 for i in range(N_BINS) if asleep[i] and rec[i])
    use_asleep = sum(1 for i in range(N_BINS) if asleep[i] and slots[i] and rec[i])
    quiet_asleep = n_asleep - use_asleep
    n_awake = sum(rec) - n_asleep
    use_awake = sum(1 for i in range(N_BINS) if not asleep[i] and slots[i] and rec[i])
    eps = [(a, b) for a, b in waking_episodes(night) if all(rec[i] for i in _slot_range(a, b))]
    seen = sum(1 for a, b in eps if any(slots[i] for i in _slot_range(a - EPISODE_MARGIN, b + EPISODE_MARGIN)))
    n_quiet = sum(1 for i in range(N_BINS) if not slots[i] and rec[i])
    return {
        "asleep_min": n_asleep * BIN, "use_while_asleep_min": use_asleep * BIN,
        "awake_in_period_min": sum(1 for i in in_period if not asleep[i]) * BIN,
        "use_awake_in_period_min": sum(1 for i in in_period if not asleep[i] and slots[i]) * BIN,
        "waking_episodes": len(eps), "waking_episodes_with_use": seen,
        # over the whole window
        "tp": quiet_asleep, "fn": use_asleep, "fp": n_quiet - quiet_asleep, "tn": use_awake,
        "awake_slots": n_awake,
    }


def _c4(rec: dict[str, Any] | None) -> dict[str, Any]:
    m = (rec or {}).get("metrics") or {}

    def num(k: str) -> float | None:
        try:
            v = float(m.get(k))
        except (TypeError, ValueError):
            return None
        return None if math.isnan(v) else v
    onset = num("C4_F1_OnsetDelayFrom2200Min")
    wake = num("C4_F2_WakeAfter0400Min")
    return {"c4_onset_min": None if onset is None else onset - 120,          # minutes from midnight
            "c4_wake_min": None if wake is None else 240 + wake,
            "c4_wake_clamped": wake == 0,                                      # woke at or before 04:00
            "c4_micro_sessions": num("C4_F5_NocturnalMicroSessionCount0106")}


def _diff(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else round(a - b, 1)


def quiet_of(slots: list[bool]) -> dict[str, float] | None:
    """observed.quiet_window of the window's slots (index 0: 18:00 of the evening before)."""
    offset = (24 - observed.NIGHT_FROM_HOUR) * 60 // BIN
    prev = [False] * (observed.NIGHT_FROM_HOUR * 60 // BIN) + slots[:offset]
    cur = slots[offset:] + [False] * (observed.BINS_PER_DAY - (len(slots) - offset))
    return observed.quiet_window(prev, cur)


def recorded_until_morning(slots: list[bool] | None, recorded: list[bool]) -> bool:
    """No outage (store.gaps_ok) from 18:00 until the devices came back in the morning."""
    qw = quiet_of(slots) if slots is not None else None
    if not qw:
        return False
    end = min(N_BINS, math.ceil((qw["quiet_end"] - WIN_FROM) / BIN) + 1)
    return gaps_ok(recorded[:end])


def silent_max_min(own: list[bool] | None, recorded: list[bool] | None, slots: list[bool] | None) -> int | None:
    """The longest stretch, in minutes, in which the gateway recorded but the person's devices sent nothing, from
    18:00 until the quiet window ended (`slots`: the person's rule; to 14:00 without a quiet window)."""
    if own is None or recorded is None:
        return None
    qw = quiet_of(slots) if slots is not None else None
    end = N_BINS if not qw else min(N_BINS, math.ceil((qw["quiet_end"] - WIN_FROM) / BIN))
    run = longest = 0
    for i in range(end):
        run = run + 1 if recorded[i] and not own[i] else 0
        longest = max(longest, run)
    return longest * BIN


def compare_night(night: dict[str, Any], slots_by_rule: dict[str, list[bool] | None],
                  rec: dict[str, Any] | None, away: bool, network: str | dict[str, str] = "ok",
                  recorded: list[bool] | None = None, own: list[bool] | None = None) -> dict[str, Any]:
    """One row: the Fitbit's night, and per rule the quiet window and the slot agreement; the C4 values.
    `network` (one for all rules, or per rule): "ok", "missing" (no record of one of the two days) or "partial"
    (a recording gap before that rule's quiet window ended): the network side only for "ok"; C4 with the first
    rule's (the person's). `recorded`, `own`: the slots the gateway recorded, and the person's own partitions."""
    net = network if isinstance(network, dict) else {k: network for k in slots_by_rule}
    first = net.get("portal", next(iter(net.values()), "ok"))
    silent = silent_max_min(own, recorded, slots_by_rule.get("portal"))
    slots_by_rule = {k: (v if net.get(k, first) == "ok" else None) for k, v in slots_by_rule.items()}
    if first != "ok":
        rec = None
    row: dict[str, Any] = {
        "date": night["date"], "away": away, "outside_night": not is_night(night), "network_data": first,
        "devices_silent_max_min": silent if first == "ok" else None,
        "fitbit_onset_min": night["start_min"], "fitbit_wake_min": night["end_min"],
        "fitbit_period_min": night.get("minutes_in_sleep_period") or round(night["end_min"] - night["start_min"]),
        "fitbit_asleep_min": night.get("minutes_asleep"), "fitbit_awake_min": night.get("minutes_awake"),
        "fitbit_awake_count": night.get("awake_count"),
    }
    for rule, slots in slots_by_rule.items():
        qw = quiet_of(slots) if slots is not None else None
        p = f"{rule}_"
        row[p + "network"] = slots is not None
        row[p + "network_data"] = net.get(rule, first)
        row[p + "quiet_start_min"] = qw["quiet_start"] if qw else None
        row[p + "quiet_end_min"] = qw["quiet_end"] if qw else None
        row[p + "last_use_min"] = qw.get("last_use") if qw else None
        row[p + "onset_diff_min"] = _diff(row[p + "quiet_start_min"], night["start_min"])
        row[p + "last_use_diff_min"] = _diff(row[p + "last_use_min"], night["start_min"])
        row[p + "wake_diff_min"] = _diff(row[p + "quiet_end_min"], night["end_min"])
        row[p + "duration_diff_min"] = (None if not qw else
                                        round(qw["quiet_hours"] * 60 - (night["end_min"] - night["start_min"]), 1))
        if slots is not None:
            row.update({p + k: v for k, v in compare_slots(night, slots, recorded).items()})
    c4 = _c4(rec)
    row.update(c4)
    row["c4_onset_diff_min"] = _diff(c4["c4_onset_min"], night["start_min"])
    row["c4_wake_diff_min"] = (None if c4["c4_wake_clamped"] else _diff(c4["c4_wake_min"], night["end_min"]))
    row["fitbit_wakings_0107"] = sum(1 for a, _ in waking_episodes(night) if MICRO_HOURS[0] <= a < MICRO_HOURS[1])
    return row


# ---- all nights ----

def _night_slots_by_date(records: list[tuple[date, dict[str, Any]]], rules: dict[str, dict[str, Any]]
                         ) -> dict[str, dict[date, list[bool] | None]]:
    activity = [rec.get("activity") for _, rec in records]
    index = {d: i for i, (d, _) in enumerate(records)}
    out: dict[str, dict[date, list[bool] | None]] = {}
    for name, r in rules.items():
        actives, status = observed.day_actives(activity, r["cutoff"], r["version"], r["hostless"],
                                               r["device_cutoffs"], r["night_isolated"])
        r["applied"] = "orgs" if status == "ok" else "packets"
        per: dict[date, list[bool] | None] = {}
        for d, i in index.items():
            j = index.get(d - timedelta(days=1))
            per[d] = night_slots(actives[j] if j is not None else None, actives[i])
        out[name] = per
    return out


def network_data(rec_by_date: dict[date, dict[str, Any]], d: date, slots: list[bool] | None = None
                 ) -> tuple[str, list[bool] | None]:
    """Whether the gateway recorded the night that ends on `d`: ("ok" | "partial" | "missing", recorded per slot
    or None). A night with a gap only after the devices came back under a rule (`slots`) is "ok" for that rule."""
    prev, cur = rec_by_date.get(d - timedelta(days=1)), rec_by_date.get(d)
    hours = (observed.NIGHT_FROM_HOUR, observed.NIGHT_TO_HOUR)
    status, mask = night_recorded(prev, cur, *hours), night_mask(prev, cur, *hours)
    if status == "partial" and mask is not None and recorded_until_morning(slots, mask):
        status = "ok"
    return status, mask


def compare(profile: Profile, settings: Settings, first: str | None = None, last: str | None = None,
            wear: Wearables | None = None) -> dict[str, Any]:
    """{"rules", "nights": [row], "summary": {...}} for one person. NotAgreed without the person's consent."""
    wear = wear or Wearables(settings.home_dir)
    if not wear.agreed_to_research(profile.id):
        raise NotAgreed(f"{profile.id} has not agreed that their Fitbit nights go into the comparison "
                        "(My week: \"My Fitbit nights may be compared with the network for the bachelor thesis\").")
    nights = wear.nights(profile.id, first, last)
    records = list(DayStore(settings.cache_dir).days(profile.cache_name))
    rec_by_date = {d: r for d, r in records}
    own = in_use_rule(profile)
    packets = {"rule": "packets", "cutoff": 0, "version": None, "hostless": 0, "device_cutoffs": None,
               "night_isolated": None}
    rules = {"portal": dict(own), "packets": dict(packets)}
    slots = _night_slots_by_date(records, rules)
    care = care_mod.CareStore(settings.home_dir).get(profile.id)
    away = care.get("away_periods") or []
    rows = []
    for n in nights:
        d = date.fromisoformat(n["date"])
        by_rule = {name: slots[name].get(d) for name in rules}
        status = {name: network_data(rec_by_date, d, by_rule[name])[0] for name in rules}
        mask = network_data(rec_by_date, d)[1]
        own_mask = night_mask(rec_by_date.get(d - timedelta(days=1)), rec_by_date.get(d),
                              observed.NIGHT_FROM_HOUR, observed.NIGHT_TO_HOUR, key="own_slots")
        rows.append(compare_night(n, by_rule, rec_by_date.get(d),
                                  care_mod.day_type(None, away, n["date"]) == "away_period", status, mask, own_mask))
    return {"profile": profile.id,
            "rules": {k: {"rule": v["rule"], "applied": v.get("applied"), "cutoff": v["cutoff"]} for k, v in rules.items()},
            "nights": rows, "summary": summarize(rows, list(rules))}


def agreement(diffs: Iterable[float | None]) -> dict[str, Any] | None:
    """Bias (mean difference), its SD, Bland-Altman limits, median and mean absolute difference, share within."""
    xs = [x for x in diffs if x is not None]
    if not xs:
        return None
    bias = statistics.fmean(xs)
    sd = statistics.stdev(xs) if len(xs) > 1 else 0.0
    out = {"n": len(xs), "bias_min": round(bias, 1), "sd_min": round(sd, 1),
           "limits_min": [round(bias - 1.96 * sd, 1), round(bias + 1.96 * sd, 1)],
           "median_min": round(statistics.median(xs), 1),
           "mean_abs_min": round(statistics.fmean(abs(x) for x in xs), 1)}
    for w in WITHIN:
        out[f"within_{w}"] = round(sum(1 for x in xs if abs(x) <= w) / len(xs), 3)
    return out


def _kappa(tp: int, fn: int, fp: int, tn: int) -> float | None:
    n = tp + fn + fp + tn
    if not n:
        return None
    po = (tp + tn) / n
    pe = ((tp + fn) * (tp + fp) + (fp + tn) * (fn + tn)) / (n * n)
    return None if pe >= 1 else round((po - pe) / (1 - pe), 3)


def _spearman(pairs: list[tuple[float, float]]) -> float | None:
    if len(pairs) < 3:
        return None

    def ranks(v: list[float]) -> list[float]:
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2
            i = j + 1
        return r
    a, b = ranks([x for x, _ in pairs]), ranks([y for _, y in pairs])
    try:
        return round(statistics.correlation(a, b), 3)
    except statistics.StatisticsError:
        return None


def summarize(rows: list[dict[str, Any]], rules: list[str]) -> dict[str, Any]:
    used = [r for r in rows if not r["away"] and not r["outside_night"]]
    out: dict[str, Any] = {"nights_fitbit": len(rows), "nights_away": sum(1 for r in rows if r["away"]),
                           "sleeps_outside_night": sum(1 for r in rows if r["outside_night"] and not r["away"]),
                           "nights_partial": sum(1 for r in used if r["network_data"] == "partial"),
                           "nights_missing": sum(1 for r in used if r["network_data"] == "missing"),
                           "nights_devices_silent": sum(1 for r in used if (r["devices_silent_max_min"] or 0)
                                                        >= SILENT_FLAG_MIN)}
    for rule in rules:
        p = f"{rule}_"
        withnet = [r for r in used if r[p + "network"]]
        s: dict[str, Any] = {"nights_with_network": len(withnet),
                             "nights_recording_gap": sum(1 for r in used if r[p + "network_data"] == "partial"),
                             "nights_without_quiet_window": sum(1 for r in withnet if r[p + "quiet_start_min"] is None),
                             "onset": agreement(r[p + "onset_diff_min"] for r in withnet),
                             "last_use": agreement(r[p + "last_use_diff_min"] for r in withnet),
                             "wake": agreement(r[p + "wake_diff_min"] for r in withnet),
                             "duration": agreement(r[p + "duration_diff_min"] for r in withnet)}
        tot = {k: sum(r[p + k] for r in withnet) for k in
               ("tp", "fn", "fp", "tn", "asleep_min", "use_while_asleep_min", "awake_in_period_min",
                "use_awake_in_period_min", "waking_episodes", "waking_episodes_with_use")}
        s["slots"] = {
            **tot,
            "asleep_quiet_share": round(tot["tp"] / (tot["tp"] + tot["fn"]), 3) if tot["tp"] + tot["fn"] else None,
            "awake_in_use_share": round(tot["tn"] / (tot["tn"] + tot["fp"]), 3) if tot["tn"] + tot["fp"] else None,
            "quiet_is_asleep_share": round(tot["tp"] / (tot["tp"] + tot["fp"]), 3) if tot["tp"] + tot["fp"] else None,
            "kappa": _kappa(tot["tp"], tot["fn"], tot["fp"], tot["tn"]),
            "wakings_with_use_share": (round(tot["waking_episodes_with_use"] / tot["waking_episodes"], 3)
                                       if tot["waking_episodes"] else None),
        }
        worst = sorted((r for r in withnet if r[p + "onset_diff_min"] is not None),
                       key=lambda r: -max(abs(r[p + "onset_diff_min"]), abs(r[p + "wake_diff_min"] or 0)))[:5]
        s["largest_gaps"] = [{"date": r["date"], "onset_diff_min": r[p + "onset_diff_min"],
                              "wake_diff_min": r[p + "wake_diff_min"]} for r in worst]
        out[rule] = s
    out["c4"] = {"onset": agreement(r["c4_onset_diff_min"] for r in used),
                 "wake": agreement(r["c4_wake_diff_min"] for r in used),
                 "wake_at_or_before_0400": sum(1 for r in used if r["c4_wake_clamped"]),
                 "micro_sessions_vs_wakings_spearman": _spearman(
                     [(r["c4_micro_sessions"], r["fitbit_wakings_0107"]) for r in used
                      if r["c4_micro_sessions"] is not None])}
    return out


# ---- output ----

def _hm(m: float | None) -> str:
    if m is None:
        return "  –  "
    m = int(round(m))
    return f"{(m // 60) % 24:02d}:{m % 60:02d}"


def _pm(x: float | None) -> str:
    return "   –" if x is None else f"{x:+4.0f}"


def _pct(x: float | None) -> str:
    return "–" if x is None else f"{round(x * 100)} %"


def report(res: dict[str, Any]) -> str:
    s = res["summary"]
    lines = [f"Fitbit sleeps of {res['profile']}: {s['nights_fitbit']}. Left out: {s['nights_away']} in away periods, "
             f"{s['sleeps_outside_night']} not a night (under {NIGHT_OVERLAP_MIN} min between 00:00 and 06:00), "
             f"{s['nights_partial']} with a gap in the gateway's recording before the devices came back "
             f"(one over {NIGHT_MAX_GAP_SLOTS * 5} min or more in all), "
             f"{s['nights_missing']} without network data.",
             f"Kept, but the person's devices sent nothing for {SILENT_FLAG_MIN // 60} h or more before the morning while "
             f"the gateway recorded (silent, or away from the network): {s['nights_devices_silent']}.",
             "Differences: network minus Fitbit, in minutes (positive: the devices went quiet / came back later).", ""]
    for rule in ("portal", "packets"):
        r, info = s[rule], res["rules"][rule]
        name = ("the person's rule" if rule == "portal" else "packet rule") + f" (applied: {info['applied']}"
        name += f", cutoff {info['cutoff']})" if info["applied"] == "orgs" else ")"
        lines.append(f"== Quiet window, {name}: {r['nights_with_network']} nights recorded whole "
                     f"({r['nights_recording_gap']} with a recording gap before this rule's morning), "
                     f"{r['nights_without_quiet_window']} without a quiet window")
        for k, label in (("onset", "went quiet vs fell asleep"), ("last_use", "last use vs fell asleep"),
                         ("wake", "came back vs woke up"),
                         ("duration", "length")):
            a = r[k]
            if a:
                lines.append(f"   {label:27} n={a['n']:3}  bias {a['bias_min']:+6.1f}  SD {a['sd_min']:5.1f}  "
                             f"limits {a['limits_min'][0]:+.0f}..{a['limits_min'][1]:+.0f}  "
                             f"|diff| mean {a['mean_abs_min']:5.1f}  within 15/30/60: "
                             f"{_pct(a['within_15'])} / {_pct(a['within_30'])} / {_pct(a['within_60'])}")
        sl = r["slots"]
        lines.append(f"   slots 18-14: asleep and quiet {_pct(sl['asleep_quiet_share'])}, a quiet slot is asleep "
                     f"{_pct(sl['quiet_is_asleep_share'])}, awake and in use {_pct(sl['awake_in_use_share'])}, "
                     f"kappa {sl['kappa']}")
        lines.append(f"   in use while asleep: {sl['use_while_asleep_min']} of {sl['asleep_min']} min; "
                     f"awake in bed with use: {sl['use_awake_in_period_min']} of {sl['awake_in_period_min']} min; "
                     f"wakings with device use: {sl['waking_episodes_with_use']} of {sl['waking_episodes']}")
        if r["largest_gaps"]:
            lines.append("   largest gaps: " + ", ".join(
                f"{g['date']} ({_pm(g['onset_diff_min']).strip()} / {_pm(g['wake_diff_min']).strip()})"
                for g in r["largest_gaps"]))
        lines.append("")
    c4 = s["c4"]
    lines.append("== Thesis metrics C4 (day records)")
    for k, label in (("onset", "C4_F1 onset vs fell asleep"), ("wake", "C4_F2 wake vs woke up")):
        a = c4[k]
        lines.append(f"   {label:27} " + ("no values" if not a else
                     f"n={a['n']:3}  bias {a['bias_min']:+6.1f}  SD {a['sd_min']:5.1f}  |diff| mean "
                     f"{a['mean_abs_min']:5.1f}  within 30: {_pct(a['within_30'])}"))
    lines.append(f"   C4_F2 at or before 04:00 (left out): {c4['wake_at_or_before_0400']} nights")
    lines.append(f"   C4_F5 micro-sessions vs Fitbit wakings 01-07, Spearman: {c4['micro_sessions_vs_wakings_spearman']}")
    lines.append("")
    lines.append("date        Fitbit asleep-awake   quiet (own rule)    diff on/wake   C4 onset/wake   wakings use/all")
    for r in res["nights"]:
        lines.append(f"{r['date']}  {_hm(r['fitbit_onset_min'])}-{_hm(r['fitbit_wake_min'])}          "
                     f"{_hm(r['portal_quiet_start_min'])}-{_hm(r['portal_quiet_end_min'])}         "
                     f"{_pm(r['portal_onset_diff_min'])} {_pm(r['portal_wake_diff_min'])}      "
                     f"{_hm(r['c4_onset_min'])}/{_hm(r['c4_wake_min'])}     "
                     + (f"{r.get('portal_waking_episodes_with_use', '–')}/{r.get('portal_waking_episodes', '–')}")
                     + ("  away" if r["away"] else "") + ("  not a night" if r["outside_night"] else "")
                     + {"ok": "", "missing": "  no network data", "partial": "  recording gap"}[r["network_data"]]
                     + (f"  devices silent {_hm(r['devices_silent_max_min'])} h"
                        if (r["devices_silent_max_min"] or 0) >= SILENT_FLAG_MIN else ""))
    return "\n".join(lines)


def to_csv(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return ""
    keys = list(dict.fromkeys(k for r in rows for k in r))
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=keys)
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m cmn_frontend.wearable_compare", description=__doc__.split("\n\n")[0])
    ap.add_argument("--profile", required=True)
    ap.add_argument("--first", help="first night (YYYY-MM-DD, the date it ends on)")
    ap.add_argument("--last", help="last night")
    ap.add_argument("--csv", help="write one row per night to this file ('-': standard output)")
    ap.add_argument("--json", help="write the summary to this file ('-': standard output)")
    args = ap.parse_args(argv)
    settings = load_settings()
    p = ProfileStore(settings).get(args.profile)
    if p is None:
        print(f"no profile {args.profile}", file=sys.stderr)
        return 1
    try:
        res = compare(p, settings, args.first, args.last)
    except NotAgreed as e:
        print(e, file=sys.stderr)
        return 1
    if not res["nights"]:
        print(f"{args.profile}: no Fitbit nights (connected? see python -m cmn_frontend.wearables status)")
        return 1
    if args.csv:
        text = to_csv(res["nights"])
        sys.stdout.write(text) if args.csv == "-" else open(args.csv, "w", encoding="utf-8").write(text)
    if args.json:
        text = json.dumps({k: res[k] for k in ("profile", "rules", "summary")}, indent=1)
        print(text) if args.json == "-" else open(args.json, "w", encoding="utf-8").write(text)
    if not args.csv and not args.json:
        print(report(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
