"""Suggested changes to the weekly plan (routine), from the person's own recent days.

The routine is written by the person (onboarding, "My week") or the care team. When the days show a
different week, the portal proposes a change; nothing changes until someone applies it and saves.

- *Times* (bedtime, waking, on school/work days and on free days): the median of the quiet window
  ("went quiet", "back online") over the nights of that day type. Day type as in the plan, so a
  night before a Monday at school counts for "school or work days". Quiet devices are not sleep:
  the wording says so.
- *Week* (away / at home or free, per morning and afternoon): only from a phone that is seen on the
  home network and over the VPN (mobile data, daily.VPN_NETS). A phone off the home network for
  most of a half day is away; on it, at home. At home and free look the same, so a half day the
  plan calls "away" but the phone stayed home is proposed as "home" (Mon–Fri) or "free" (weekend).
- *Times away* (leaving, coming back): the longest stretch off the home network on away days.

Each suggestion carries the number of days behind it and a sentence with the evidence. Too few
days, or a phone that is only seen over the VPN (not living at this home network), give a note
instead of a suggestion.
"""

from __future__ import annotations

import statistics
from datetime import date, timedelta
from typing import Any

from . import care as care_mod

WINDOW_DAYS = 28          # the last four weeks
MIN_NIGHTS = 4            # per time suggestion
MIN_AWAY_DAYS = 3         # per leaving / coming-back suggestion
MIN_HALF_DAYS = 2         # per weekday and half
TIME_DIFF_MIN = 45        # bedtime or waking this far from the plan
AWAY_DIFF_MIN = 30        # leaving or coming back this far from the plan
HALF_HOURS = {"am": (8, 12), "pm": (13, 17)}
AWAY_SHARE = 0.75         # off the home network in >= 3 of 4 hours of a half day = away
MIN_AWAY_STRETCH_MIN = 120
MIN_SEEN_HOURS = 18       # a phone with background traffic: seen in >= 18 of 24 hours on a usual day
DAY_NAMES = {"mon": "Monday", "tue": "Tuesday", "wed": "Wednesday", "thu": "Thursday", "fri": "Friday",
             "sat": "Saturday", "sun": "Sunday"}
HALF_NAMES = {"am": "mornings", "pm": "afternoons"}
TYPE_WORDS = {"away": "away", "home": "at home", "free": "free"}
TIME_FIELDS = {        # field: (observed key, day group, wording)
    "bedtime": ("quiet_start", "work", "went quiet on nights before school or work days"),
    "wake": ("quiet_end", "work", "came back online on school or work days"),
    "bedtime_free": ("quiet_start", "free", "went quiet on nights before free days"),
    "wake_free": ("quiet_end", "free", "came back online on free days"),
}


def clock(m: float) -> str:
    """Minutes from midnight (negative = evening before) as HH:MM, rounded to 15 minutes."""
    m = int(round(m / 15.0) * 15) % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def plan_minutes(hhmm: str | None, evening: bool) -> int | None:
    """A plan time in the quiet-window scale: bedtimes from 12:00 on are the evening before (negative)."""
    m = care_mod.minutes(hhmm)
    if m is None:
        return None
    return m - 1440 if evening and m >= 720 else m


def _group(routine: dict[str, Any] | None, day: date) -> str:
    """'work' (away or at home) or 'free', by the plan; without a plan, Mon–Fri and the weekend."""
    if not routine:
        return "work" if day.weekday() < 5 else "free"
    t = care_mod.whole_day(routine["week"].get(care_mod.WEEKDAYS[day.weekday()]))
    return "free" if t == "free" else "work"


def phone_names(profile_devices: list[dict[str, Any]], routine: dict[str, Any] | None) -> list[str]:
    """Device names (as in the day records) of the person's phones: named so, or linked in the
    routine to a device of kind phone."""
    linked = {d.get("ip") for d in (routine or {}).get("devices", []) if d.get("kind") == "phone" and d.get("ip")}
    out = []
    for d in profile_devices:
        name = d.get("label") or d.get("ip")
        if name and ("phone" in name.lower() or d.get("ip") in linked) and name not in out:
            out.append(name)
    return out


def home_bins(activity: dict[str, Any], phones: list[str]) -> tuple[list[int], list[int]] | None:
    """Per 5-minute bin: packets of the phones on the home network, and over the VPN."""
    devs, vpn = activity.get("devices") or {}, activity.get("devices_vpn") or {}
    rows = [(devs[p], vpn.get(p) or [0] * len(devs[p])) for p in phones if p in devs]
    if not rows:
        return None
    n = len(rows[0][0])
    home = [sum(max(0, r[0][i] - r[1][i]) for r in rows) for i in range(n)]
    away = [sum(r[1][i] for r in rows) for i in range(n)]
    return home, away


def _hours(bins: list[int], per_hour: int) -> list[bool]:
    return [any(bins[h * per_hour:(h + 1) * per_hour]) for h in range(len(bins) // per_hour)]


def _longest_absence(home: list[int], bin_min: int, from_h: int = 6, to_h: int = 21) -> tuple[int, int] | None:
    """Start and end (minutes) of the longest run of bins without home traffic between from_h and to_h."""
    best, start = None, None
    lo, hi = from_h * 60 // bin_min, to_h * 60 // bin_min
    for i in range(lo, hi + 1):
        off = i < hi and home[i] == 0
        if off and start is None:
            start = i
        elif not off and start is not None:
            if best is None or i - start > best[1] - best[0]:
                best = (start, i)
            start = None
    if best is None or (best[1] - best[0]) * bin_min < MIN_AWAY_STRETCH_MIN:
        return None
    return best[0] * bin_min, best[1] * bin_min


def suggest(timeline_days: list[dict[str, Any]], routine: dict[str, Any] | None,
            away_periods: list[dict[str, Any]], profile_devices: list[dict[str, Any]],
            today: date | None = None) -> dict[str, Any]:
    """Suggestions and notes for the plan, from the last WINDOW_DAYS complete days with data.

    timeline_days: the timeline's days ("date", "complete", "observed"), each with the day record's
    "activity" (5-minute bins per device) added."""
    today = today or date.today()
    first = today - timedelta(days=WINDOW_DAYS)
    days = [(d, r) for r in timeline_days
            if first <= (d := date.fromisoformat(r["date"])) < today and r.get("complete")
            and (r.get("observed") or {}).get("has_data")
            and care_mod.day_type(routine, away_periods, r["date"]) != "away_period"]
    out: dict[str, Any] = {"suggestions": [], "notes": [],
                           "window": {"from": first.isoformat(), "to": (today - timedelta(days=1)).isoformat(),
                                      "days": len(days)}}
    if not days:
        out["notes"].append("No complete days with data in the last four weeks yet.")
        return out

    # --- bedtime and waking, from the quiet window ---
    for field, (key, group, words) in TIME_FIELDS.items():
        vals = [r["observed"].get(key) for d, r in days if _group(routine, d) == group]
        vals = [v for v in vals if v is not None]
        if len(vals) < MIN_NIGHTS:
            continue
        med = statistics.median(vals)
        current = (routine or {}).get(field)
        cur = plan_minutes(current, evening=key == "quiet_start")
        if cur is not None and abs(med - cur) < TIME_DIFF_MIN:
            continue
        out["suggestions"].append({
            "id": field, "field": field, "current": current, "proposed": clock(med), "n": len(vals),
            "text": f"The devices usually {words} at {clock(med)} (median of {len(vals)} "
                    f"{'nights' if key == 'quiet_start' else 'days'}); the plan says {current or 'nothing yet'}. "
                    "Quiet devices are not sleep: check before applying.",
        })

    # --- away or at home, from the phone on the home network vs. over the VPN ---
    phones = phone_names(profile_devices, routine)
    seen = []
    for d, r in days:
        act = r.get("activity") or {}
        hb = home_bins(act, phones) if phones else None
        if hb is None:
            continue
        per_hour = 60 // int(act.get("bin_minutes") or 5)
        home_h = _hours(hb[0], per_hour)
        any_h = _hours([a + b for a, b in zip(*hb)], per_hour)
        seen.append((d, hb[0], home_h, any_h, int(act.get("bin_minutes") or 5)))
    if not phones:
        out["notes"].append("Away or at home: no phone is known for this person, so it cannot be told from the network.")
        return out
    home_days = [s for s in seen if any(s[2])]
    if len(home_days) < max(MIN_HALF_DAYS, len(seen) // 3):
        out["notes"].append("Away or at home: the phone is (almost) never on the home network, only over mobile "
                            "data, so away and at home cannot be told apart.")
        return out
    if statistics.median(sum(s[3]) for s in seen) < MIN_SEEN_HOURS:
        out["notes"].append("Away or at home: the phone's traffic is too sparse to tell a quiet phone from one "
                            "that is away.")
        return out
    usable = [s for s in seen if sum(s[3]) >= MIN_SEEN_HOURS]

    week = (routine or {}).get("week") or {}
    for wd_i, wd in enumerate(care_mod.WEEKDAYS):
        for half, (h0, h1) in HALF_HOURS.items():
            obs = [s for s in usable if s[0].weekday() == wd_i]
            if len(obs) < MIN_HALF_DAYS:
                continue
            n_away = sum(1 for s in obs if sum(not s[2][h] for h in range(h0, h1)) >= AWAY_SHARE * (h1 - h0))
            current = care_mod.halves(week.get(wd), "free" if wd in ("sat", "sun") else "away")[half] if routine else None
            share = n_away / len(obs)
            proposed = None
            if share >= AWAY_SHARE and current != "away":
                proposed = "away"
            elif share <= 1 - AWAY_SHARE and current in ("away", None):
                proposed = "home" if wd_i < 5 else "free"
            if proposed is None:
                continue
            where = "off the home network" if proposed == "away" else "on the home network"
            n_where = n_away if proposed == "away" else len(obs) - n_away
            out["suggestions"].append({
                "id": f"week.{wd}.{half}", "field": "week", "day": wd, "half": half,
                "current": current, "proposed": proposed, "n": len(obs),
                "text": f"On {n_where} of {len(obs)} {DAY_NAMES[wd]} {HALF_NAMES[half]} ({h0:02d}–{h1:02d}) the phone was "
                        f"{where}; the plan says {TYPE_WORDS.get(current or '', 'nothing yet')}"
                        + (". At home and free look the same from the network: pick the right one." if proposed != "away" else "."),
            })

    # --- leaving and coming back on away days ---
    stretches = []
    for d, home, _, any_h, bin_min in usable:
        if routine and care_mod.day_type(routine, away_periods, d.isoformat()) != "away":
            continue
        if not routine and d.weekday() >= 5:
            continue
        st = _longest_absence(home, bin_min)
        if st:
            stretches.append(st)
    if len(stretches) >= MIN_AWAY_DAYS:
        for field, idx, words in (("away_from", 0, "left the home network"), ("away_to", 1, "came back")):
            med = statistics.median(s[idx] for s in stretches)
            current = (routine or {}).get(field)
            cur = care_mod.minutes(current)
            if cur is not None and abs(med - cur) < AWAY_DIFF_MIN:
                continue
            out["suggestions"].append({
                "id": field, "field": field, "current": current, "proposed": clock(med), "n": len(stretches),
                "text": f"On away days the phone usually {words} at {clock(med)} (median of {len(stretches)} days); "
                        f"the plan says {current or 'nothing yet'}.",
            })
    return out
