"""HTTP API for the React UI. Reads the per-day cache only; it never computes metrics itself.

    uvicorn cmn_frontend.api:app --host 127.0.0.1 --port 8600

Every /api route except /api/health and /api/login needs a session (cookie set by /api/login).
A single-profile user sees only their own profile; a multi-profile user (clinician, parent) can
choose between their profiles and edit them (name, source, devices, baseline period).
"""

from __future__ import annotations

import hmac
import importlib
import math
import os
import statistics
import sys
import time
from dataclasses import asdict
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import assistant, auth, care as care_mod, fasl, llm, metric_names, norms, notify, observability, observed, orgs, routine_suggest, setup_assist, site_lists, sites, speech as speech_mod, wearables as wearables_mod
from . import sources as based_on   # the route function `sources` below would shadow the name
from .notes import NoteStore
from .groundtruth import blocks_on_day, day_summary, load_devices, load_plan, phase_by_day
from .personas import PHASE_LABEL, persona_meta
from .profiles import Device, Profile, ProfileStore, attention_summary, carry_in_use, in_use_rule, resolve_devices
from .settings import PRODUCT_NAME, Settings, load_settings
from .store import DAY_PARTITIONS, RECORDED_SHARE, DayStore, recorded_all_day  # noqa: F401 (also used by tests)

DEFAULT_BASELINE_DAYS = 14


@lru_cache(maxsize=1)
def _metric_labels(app_dir: str) -> tuple[dict[str, str], dict[str, str]]:
    """dist_col -> label / criterion, from the thesis app's criterion definitions."""
    try:
        from .daily import load_metric_code
        code = load_metric_code(app_dir)  # type: ignore[arg-type]
        from .metric_names import plain_labels
        return plain_labels(code.labels.keys()), code.criterion_of
    except Exception:
        return {}, {}


def _baseline_stats(days: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    """Mean and SD of every metric over the complete baseline days (for trend bands)."""
    base = [d for d in days if d["phase"] == "baseline" and d["complete"]]
    keys = {k for d in base for k in d["metrics"]}
    out = {}
    for k in sorted(keys):
        vals = [d["metrics"][k] for d in base if isinstance(d["metrics"].get(k), (int, float))
                and not isinstance(d["metrics"].get(k), bool) and math.isfinite(d["metrics"][k])]
        if len(vals) >= 2:
            out[k] = {"mean": statistics.fmean(vals), "sd": statistics.stdev(vals), "n": len(vals)}
    return out


def _periods(profile: Profile, days: list[date], plan_phases: dict[str, str]) -> tuple[dict[date, str], dict]:
    """Phase per day ("baseline", "current", or outside) and each phase's planned span.

    Scripted sources take baseline and clinical phase from their plan. Other sources use the
    profile's baseline period (default: the first 14 days with data); every later day is "current".
    """
    if plan_phases:
        label = {d: PHASE_LABEL.get(p, p) for d, p in plan_phases.items()}
        first = min(plan_phases)
        out = {}
        for d in days:
            iso = d.isoformat()
            out[d] = label.get(iso) or ("pre-run" if iso < first else "post-run")
        spans = {}
        for ph in ("baseline", "current"):
            ds = sorted(x for x, p in label.items() if p == ph)
            spans[ph] = {"planned_first": ds[0] if ds else None, "planned_last": ds[-1] if ds else None,
                         "planned_days": len(ds)}
        return out, spans
    if profile.baseline_first and profile.baseline_last:
        b0, b1 = date.fromisoformat(profile.baseline_first), date.fromisoformat(profile.baseline_last)
    elif days:
        b0 = days[0]
        b1 = b0 + timedelta(days=DEFAULT_BASELINE_DAYS - 1)
    else:
        return {}, {}
    out = {d: "baseline" if b0 <= d <= b1 else ("current" if d > b1 else "before") for d in days}
    spans = {
        "baseline": {"planned_first": b0.isoformat(), "planned_last": b1.isoformat(),
                     "planned_days": (b1 - b0).days + 1},
        "current": {"planned_first": (b1 + timedelta(days=1)).isoformat(),
                    "planned_last": days[-1].isoformat() if days and days[-1] > b1 else None,
                    "planned_days": max(0, (days[-1] - b1).days) if days else 0},
    }
    return out, spans


def _hourly(activity: dict[str, Any] | None) -> list[int] | None:
    """Packets per hour of the day (24 values) from the 5-minute activity bins."""
    if not activity or not activity.get("total"):
        return None
    per = max(1, 60 // int(activity.get("bin_minutes") or 5))
    tot = activity["total"]
    return [int(sum(tot[h * per:(h + 1) * per])) for h in range(24)]


def orgs_cutoff(p: Profile) -> int:
    """The organisation rule's cutoff for this person, 0 for the packet rule (see in_use_rule)."""
    return in_use_rule(p)["cutoff"]


def profile_meta(p: Profile) -> dict[str, Any]:
    meta = persona_meta(p.persona) if p.persona else persona_meta("")
    return {**meta, "name": p.name, "id": p.id, "source": p.source,
            "scripted": bool(p.persona)}


# Real people: counts that grow with the recorded hours are not scored on a day that was not recorded all day (the
# first day, today so far, an outage), as their band comes from whole days (fasl_config_people.json's F1 band fired
# mostly on such days; review of PR 76). The value is still shown; only its μ is left out (0).
PARTIAL_DAY_UNSCORED = ("F1_DistinctSocial",)
def _scored_metrics(rec: dict[str, Any], scripted: bool) -> dict[str, Any]:
    if scripted or recorded_all_day(rec):
        return rec["metrics"]
    return {**rec["metrics"], **{k: None for k in PARTIAL_DAY_UNSCORED if k in rec["metrics"]}}


def build_timeline(profile: Profile, settings: Settings, cfg: fasl.FaslConfig,
                   reference_source: str | None = None, age_band: str | None = None,
                   can_see: Callable[[str], bool] | None = None,
                   help_sites: sites.Categories | None = None,
                   records: list[tuple[date, dict[str, Any]]] | None = None) -> dict[str, Any]:
    """`can_see(profile id)`: whose names the viewer may read in the reference group (None: no names).
    The visits per site group are counted from the day's sites (shown_site_visits): without `help_sites` as parents
    may see them, with it (professionals only) also help sites on no list and help_sites.PROFESSIONALS_ONLY."""
    cfg = fasl.person_config(cfg, settings.people_config, bool(profile.persona))
    care = care_mod.CareStore(settings.home_dir).get(profile.id)
    clinical = care.get("clinical") or {}
    store = DayStore(settings.cache_dir)
    records = list(store.days(profile.cache_name)) if records is None else records
    blocks = load_plan(settings.run_dir, profile.source)
    has_plan = bool(blocks)
    phase_of, spans = _periods(profile, [d for d, _ in records], phase_by_day(blocks))
    scores = fasl.score_days([_scored_metrics(r, bool(profile.persona)) for _, r in records], cfg)

    days = []
    for i, ((day, rec), sc) in enumerate(zip(records, scores)):
        days.append({
            "date": day.isoformat(),
            "weekday": day.strftime("%a"),
            "phase": phase_of.get(day, "unknown"),
            "complete": i + 1 < len(records),   # a later day has data: the ingest moved on
            "n_partitions": rec.get("n_partitions"),
            "packets_kept": rec.get("packets_kept"),
            "first_packet": rec.get("first_packet"),
            "last_packet": rec.get("last_packet"),
            "computed_at": rec.get("computed_at"),
            "ground_truth": day_summary(blocks_on_day(blocks, day)) if has_plan else None,
            "metrics": observed.measurable({k: v for k, v in rec["metrics"].items() if k != "Date"}),
            "hourly": _hourly(rec.get("activity")),
            "L": sc["L"],
            "parts": sc["parts"],
        })

    gate = cfg.gate
    configured = [c for c in fasl.CRIT_KEYS if cfg.configured(c)]
    # Default: the gate per phase, each on that phase's complete days only (as the evaluation's
    # score_phases). The rolling window mixes phases; it is an optional extra view.
    by_phase = {}
    for ph in ("baseline", "current"):
        sel = [d for d in days if d["phase"] == ph and d["complete"]]
        res = fasl.phase_gate({c: [d["L"][c] for d in sel] for c in configured}, gate)
        by_phase[ph] = {**res, **spans.get(ph, {"planned_first": None, "planned_last": None, "planned_days": 0}),
                        "counted": [d["date"] for d in sel][-gate.window:] if gate.window > 0 else [],
                        "in_progress": [d["date"] for d in days if d["phase"] == ph and not d["complete"]]}
    present = {c: fasl.gate_present_rolling([d["L"][c] for d in days], gate.theta, gate.need_days,
                                            gate.window)
               for c in configured}
    baseline_stats = _baseline_stats(days)
    labels, _ = _metric_labels(str(settings.app_dir))
    day_types = {d["date"]: care_mod.day_type(care.get("routine"), care.get("away_periods") or [], d["date"])
                 for d in days}
    rule = in_use_rule(profile)
    activity = shown_site_visits(records, settings, help_sites, profile.cache_name)
    obs = observed.build(days, activity, baseline_stats,
                         lambda k: labels.get(k, k),
                         reference=typical_reference(settings, profile, reference_source, age_band, can_see,
                                                     rule=observed.effective_rule(activity, rule["cutoff"], rule["version"],
                                                                                  rule["hostless"], rule["device_cutoffs"],
                                                                                  rule["night_isolated"] or ())),
                         day_types=day_types, focus=clinical.get("focus"), normals=clinical.get("normals"),
                         changes=care_mod.change_flags_on(care.get("clinical")),   # one rule: the care plan's (K5)
                         active_orgs=rule["cutoff"], orgs_version=rule["version"], active_hostless=rule["hostless"],
                         device_cutoffs=rule["device_cutoffs"], night_isolated=rule["night_isolated"])
    if obs.get("reference") is not None:
        obs["reference"]["available"] = list(REFERENCE_SOURCES)
    if help_sites is not None:                                   # professionals: which site it was
        for f in obs["flags"]:
            if f.get("id") == "sensitive_sites":
                f["sites"] = crisis_flag_sites(f.get("days") or [], records, settings, help_sites)
    return {
        "profile": {**profile.to_json(), "has_plan": has_plan,
                    "phase_labels": {"baseline": "Baseline", "current": "Clinical" if has_plan else "Recent"}},
        "persona": profile_meta(profile),
        "status": "ready" if records else "pending",
        "days": days,
        # the criteria this person is scored with (fasl.person_config): /api/config has the thesis config's
        "criteria": cfg.criteria,
        "gate": {"params": {"theta": gate.theta, "N": gate.need_days, "M": gate.window,
                            "core": list(gate.core), "min_present": gate.min_present},
                 "phases": by_phase,
                 "rolling": {"present": present, "episode": fasl.episode_flags(present, gate),
                             "note": "rolling window over the last M days; mixes phases"}},
        "baseline_stats": baseline_stats,
        "observed": obs,
        "care": care,
    }


_REF_CACHE: dict[tuple, dict[str, list[float]]] = {}


def _folder_sig(p: Profile, settings: Settings) -> tuple[int, float]:
    """(number of day records, newest mtime) of a person's cache folder: changes when a day is synced."""
    folder = settings.cache_dir / p.cache_name
    files = list(folder.glob("*.json")) if folder.is_dir() else []
    return len(files), max((_mtime(f) for f in files), default=0.0)


def _reference_values(p: Profile, settings: Settings) -> tuple[dict[str, list[float]], str]:
    """Observed track values of one person's days that count as healthy reference (cached).

    The person's away periods (holidays, hospital stays) are left out, as in their own usual range."""
    rule = in_use_rule(p)
    key = (p.id, p.cache_name, p.reference_mode, p.baseline_first, p.baseline_last, observed.active_packets(),
           repr(rule), *_folder_sig(p, settings), _mtime(settings.home_dir / "care.json"))
    if key in _REF_CACHE:
        return _REF_CACHE[key]
    records = list(DayStore(settings.cache_dir).days(p.cache_name))
    phase_of, _ = _periods(p, [d for d, _ in records], phase_by_day(load_plan(settings.run_dir, p.source)))
    days = [{"date": day.isoformat(), "phase": phase_of.get(day, "unknown"), "complete": i + 1 < len(records),
             "packets_kept": rec.get("packets_kept"), "metrics": observed.measurable(rec.get("metrics", {}))}
            for i, (day, rec) in enumerate(records)]
    care = care_mod.CareStore(settings.home_dir).get(p.id)
    day_types = {d["date"]: care_mod.day_type(care.get("routine"), care.get("away_periods") or [], d["date"])
                 for d in days}
    out = observed.build(days, [rec.get("activity") for _, rec in records], {}, day_types=day_types,
                         active_orgs=rule["cutoff"], orgs_version=rule["version"], active_hostless=rule["hostless"],
                         device_cutoffs=rule["device_cutoffs"], night_isolated=rule["night_isolated"])
    mode = p.reference_mode
    vals = observed.track_values(
        days, lambda d: d["complete"] and d["observed"]["has_data"] and d["observed"]["day_type"] != "away_period"
        and (mode == "all" or d["phase"] == "baseline"))
    _REF_CACHE[key] = (vals, out["params"]["active_rule"])
    return _REF_CACHE[key]


def reference_signature(settings: Settings) -> tuple:
    """Changes whenever the pooled reference group could change (its people, their days, care plans)."""
    return (_mtime(settings.home_dir / "care.json"),) + tuple(
        (p.id, p.source, p.reference_mode, *_folder_sig(p, settings))
        for p in ProfileStore(settings).all() if p.reference_mode != "none")


def healthy_reference(settings: Settings, viewed: Profile, with_values: bool = False,
                      can_see: Callable[[str], bool] | None = None,
                      rule: str | None = None) -> dict[str, Any] | None:
    """Pooled days of the other people in the reference group (never the viewed person's own source).

    By default the scripted personas' baseline days: they live a healthy everyday profile
    (profiles/tier0-healthy) before their clinical phase. Healthy volunteers can be added by
    setting a person's healthy reference to "all days".

    `people` names only those the viewer may see (`can_see(profile id)`; None: nobody), so a parent
    with access to one child never learns who else is in the group; `n_people` counts everyone.
    With `rule` (the viewed person's "in use" rule), the tracks derived from "in use" (quiet window,
    time in use, night use) are pooled only from people counted with the same rule.
    """
    pooled: dict[str, list[float]] = {}
    people, n_people, n_days = [], 0, 0
    for p in ProfileStore(settings).all():
        if p.reference_mode == "none" or p.source == viewed.source:
            continue
        vals, their_rule = _reference_values(p, settings)
        if rule is not None and their_rule != rule:
            vals = {k: v for k, v in vals.items() if k not in observed.IN_USE_TRACKS}
        if not vals:
            continue
        n_people += 1
        if can_see is not None and can_see(p.id):
            people.append(p.name)
        n_days += max(len(v) for v in vals.values())
        for k, v in vals.items():
            pooled.setdefault(k, []).extend(v)
    stats = observed.reference_stats(pooled)
    if not stats:
        return None
    return {"stats": stats, "n_days": n_days, "people": people, "n_people": n_people,
            **({"values": pooled} if with_values else {})}


REFERENCE_SOURCES = ("pooled", "external")


def reference_source_default() -> str:
    src = os.environ.get("CMN_REFERENCE_SOURCE", "pooled")
    return src if src in REFERENCE_SOURCES else "pooled"


def typical_reference(settings: Settings, viewed: Profile, source: str | None = None,
                      age_band: str | None = None,
                      can_see: Callable[[str], bool] | None = None,
                      rule: str | None = None) -> dict[str, Any] | None:
    """The typical (reference-group) range for the viewed person, from the chosen source.

    "pooled" (default): other people's usual days, empirical percentiles. "external": published
    norms for the behaviours our metrics stand in for (norms.json), by age band, normal assumption.
    """
    source = source if source in REFERENCE_SOURCES else reference_source_default()
    if source == "external":
        return norms.external_reference(age_band)
    pooled = healthy_reference(settings, viewed, with_values=True, can_see=can_see, rule=rule)
    if not pooled:
        return None
    ref = observed.pooled_reference(pooled["values"], pooled["n_days"], pooled["people"])
    return {**ref, "n_people": pooled["n_people"]} if ref else None


_ATTENTION_CACHE: dict[tuple[str, bool], tuple[tuple, dict[str, Any]]] = {}


def _mtime(path: Any) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def profile_attention(p: Profile, settings: Settings, cfg_fn: Any, seen: dict[str, Any],
                      ref_sig: tuple | None = None, professional: bool = False) -> dict[str, Any]:
    """{flags, alert} for the person list: open risk flags and whether a crisis/self-harm flag is on.

    Cached until the person's day records, the care plan, the notes, the profiles, the FASL config or
    the reference group's days change (flags "than typical" depend on those), so a list of many people
    does not rebuild every timeline on each request. `ref_sig`: reference_signature(), computed once
    per list. `professional`: as a clinician sees the flags (help_sites.PROFESSIONALS_ONLY and help sites on no list
    count), else as a parent does; each is kept apart.
    """
    n_files, newest = _folder_sig(p, settings)
    cats = site_categories(settings) if professional else None
    home = settings.home_dir
    key = (repr(p.to_json()), n_files, newest,
           _mtime(home / "care.json"), _mtime(home / "notes.json"), _mtime(home / "profiles.json"),
           _mtime(settings.fasl_config), _mtime(settings.people_config), observed.active_packets(), repr(in_use_rule(p)),
           _mtime(home / sites.NotRelevantStore.FILE),
           reference_source_default(), norms.age_band(),
           ref_sig if ref_sig is not None else reference_signature(settings), getattr(cats, "cache_key", None))
    hit = _ATTENTION_CACHE.get((p.id, professional))
    if hit and hit[0] == key:
        return hit[1]
    if not n_files:
        out = {"flags": 0, "alert": False}
    else:
        tl = build_timeline(p, settings, cfg_fn(), help_sites=cats)
        out = attention_summary(tl["observed"]["flags"], seen)
    _ATTENTION_CACHE[(p.id, professional)] = (key, out)
    return out


# Day record fields that name sites or services (orgs.top_per_slot, sites.day_sites): never in the day
# view of any login; professionals get them through the assistant only.
# calls: the relay's owner and the device's network name; the portal shows calls from `observed` (minutes, times)
SITE_FIELDS = frozenset({"orgs_top", "sites", "calls"})
# When a device was away from home (on mobile data): the person and professionals only, never parents
# (review of PR 53, 02.12.). The same for the suggestions drawn from it (routine_suggest: half days, leaving and
# coming back); parents keep the bedtime and waking suggestions.
AWAY_FIELDS = frozenset({"devices_vpn"})
AWAY_SUGGESTIONS = frozenset({"week", "away_from", "away_to"})


def sees_away(user: auth.User) -> bool:
    return user.role == "single" or user.professional


# Values of a night for the person and professionals only, not yet for parents (Thierry on PR 82, option A of
# process/QuietWindowOnset.md): the last use before the long quiet.
PARENT_HIDDEN_OBSERVED = frozenset({"last_use"})


def hide_from_parents(tl: dict[str, Any]) -> dict[str, Any]:
    days = [{**d, "observed": {k: v for k, v in d["observed"].items() if k not in PARENT_HIDDEN_OBSERVED}}
            if isinstance(d.get("observed"), dict) else d for d in tl.get("days") or []]
    return {**tl, "days": days}
# Day record fields keyed by device: the person sees "Device 1", ... instead of the network's labels.
PER_DEVICE_FIELDS = ("devices", "devices_vpn", "orgs_devices", "orgs_hostless_devices")


_CATS_CACHE: dict[tuple, sites.Categories] = {}


def _mtime_ns(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _thesis_lists(settings: Settings) -> Any:
    """metrics.common of the thesis app, for its lists only: no need to load the metric code."""
    app = str(Path(settings.app_dir).resolve())
    if app not in sys.path:
        sys.path.insert(0, app)
    return importlib.import_module("metrics.common")


def site_categories(settings: Settings) -> sites.Categories:
    """What is known about hostnames: the thesis lists, the public lists and the stored answers. Loaded
    again when the answers or the list file change, so new answers show without a restart."""
    home, app = Path(settings.home_dir), str(Path(settings.app_dir).resolve())
    key = (str(home), app, _mtime_ns(home / sites.SiteStore.FILE), _mtime_ns(home / site_lists.FILE),
           _mtime_ns(home / sites.NotRelevantStore.FILE))
    if key not in _CATS_CACHE:
        _CATS_CACHE.clear()               # one entry: the old lookup's connection closes with it
        cats = sites.Categories.load(home, _thesis_lists(settings))
        cats.cache_key = key              # shown_site_visits keeps its counts per answers and list file
        _CATS_CACHE[key] = cats
    return _CATS_CACHE[key]


_HELP_CACHE: dict[tuple, dict[str, Any]] = {}


def shown_site_visits(records: Any, settings: Settings, cats: sites.Categories | None = None,
                      who: str = "") -> list[dict[str, Any] | None]:
    """The activity of each day record, with the visits per site group counted from the day's sites (sites.group_visits)
    in place of the export's: sites on the help lists (help_sites.py and the thesis lists, without the doctor sites of
    sites.CORRECTIONS), and with `cats` (professionals) also help sites on no list. Parents (no `cats`) never get
    help_sites.PROFESSIONALS_ONLY. observed.build reads these visits, so the signals of a day and their flag follow
    them. A record without sites (computed before the sites were kept) keeps the export's visits.

    Kept per person, day and record (`who`: the person's cache name), so a page shown again does not walk the
    day's sites again; a new export of the day, a new help list or new model answers count afresh."""
    groups = sites.help_groups(_thesis_lists(settings), professional=cats is not None)
    marked = sites.not_relevant(getattr(settings, "home_dir", None))     # for everyone, parents included
    keep = bool(who) and (cats is None or hasattr(cats, "cache_key"))
    lists_key = (hash(tuple(sorted(groups.items()))), getattr(cats, "cache_key", None), marked)
    if len(_HELP_CACHE) > 20000:
        _HELP_CACHE.clear()
    out: list[dict[str, Any] | None] = []
    for d, rec in records:
        act = rec.get("activity")
        if not act or act.get("sites") is None:
            out.append(act)
            continue
        key = (who, d.isoformat(), rec.get("computed_at"), rec.get("last_packet"), lists_key)
        visits = _HELP_CACHE.get(key) if keep else None
        if visits is None:
            visits = sites.group_visits(act["sites"], groups, cats, marked)
            if keep:
                _HELP_CACHE[key] = visits
        out.append({**act, "site_visits": visits, "site_visits_from_sites": True})
    return out


HELP_REVIEW_DAYS = 30    # Settings, review of the classifier's help hits: the last 30 days
HELP_REVIEW_MAX = 100

# The site groups behind the crisis or self-harm flag: those of the C9 metrics (crisis lines, therapy booking).
C9_SITE_GROUPS = frozenset(g for k, g in metric_names.SITE_GROUP_OF.items() if k.startswith("C9_"))


def crisis_flag_sites(flag_days: list[str], records: Any, settings: Settings, cats: sites.Categories,
                      top: int = 3) -> list[dict[str, Any]]:
    """The most visited sites behind the crisis or self-harm flag on its days, for professionals only (expert call
    03.12.: "you can see which one it was"): [{host, visits}], most visits first. Sites marked as not relevant are
    left out, as they are when the flag is counted."""
    groups = sites.help_groups(_thesis_lists(settings), professional=True)
    marked = sites.not_relevant(settings.home_dir)
    days = set(flag_days)
    count: dict[str, int] = {}
    for d, rec in records:
        if d.isoformat() not in days:
            continue
        for g, hosts in sites.group_hosts((rec.get("activity") or {}).get("sites"), groups, cats, marked).items():
            if g in C9_SITE_GROUPS:
                for h, n in hosts.items():
                    count[h] = count.get(h, 0) + n
    crisis = groups["crisis"]
    # "mark": the domain a "not relevant" mark would cover (cleaned, so www. goes); crisis-list sites cannot be marked
    return [{"host": h, "visits": n, "mark": sites.clean_host(h) or h, "markable": not sites.crisis_listed(h, crisis)}
            for h, n in sorted(count.items(), key=lambda x: (-x[1], x[0]))[:top]]


def person_device_names(profile_devices: list[dict[str, Any]], keys: Any,
                        cutoff_keys: Any = ()) -> dict[str, str]:
    """"Device 1", "Device 2", ... for the person's own view, so the same device has the same name
    everywhere: the profile's devices in their order, then the devices with their own cutoff
    (Profile.in_use device_cutoffs, which both the overview and the day view know), then any other
    device of the day (named by its IP; it appears only in the day view)."""
    order = [d.get("label") or d.get("ip") for d in profile_devices]
    order += sorted(k for k in set(cutoff_keys) if k not in order)
    order += sorted(k for k in set(keys) if k not in order)
    return {k: f"Device {i + 1}" for i, k in enumerate(dict.fromkeys(order))}


def in_use_device_keys(in_use: dict[str, Any] | None, devices: list[dict[str, Any]],
                       all_devices: bool = True) -> list[str]:
    """The devices a person's in-use settings name (their own cutoff, the laptop night rule, resolved to
    the day records' keys): numbered right after the profile's devices by person_device_names, the same
    way in every view (overview, person list, day view)."""
    iu = in_use or {}
    night, _ = resolve_devices(iu.get("night_isolated_devices"), devices, all_devices)
    return sorted(set(iu.get("device_cutoffs") or {}) | set(night))


def person_devices(profile_devices: list[dict[str, Any]], cutoff_keys: Any = ()) -> list[dict[str, str]]:
    """The profile's device list as the person sees it: one entry per device ("Device 1", ... as in
    person_device_names; a phone with a WiFi and a VPN address is one device), no addresses."""
    names = person_device_names(profile_devices, (), cutoff_keys=cutoff_keys)
    return [{"ip": "", "label": n}
            for n in dict.fromkeys(names[d.get("label") or d.get("ip")] for d in profile_devices)]


def for_person(tl: dict[str, Any]) -> dict[str, Any]:
    """What a single-profile user (the person themself) may see.

    No expected outcomes, condition, persona description or scripted plan, so the view cannot
    suggest symptoms (no expectation or placebo effect). The second period is called "Recent".
    """
    tl = dict(tl)
    params = (tl.get("observed") or {}).get("params") or {}
    cutoffs = params.get("active_device_cutoffs")
    night = params.get("active_night_isolated")
    if cutoffs or night:    # device names of scripted runs name the condition: renamed as in the day view
        names = person_device_names(tl["profile"].get("devices") or [], (),
                                    cutoff_keys=sorted(set(cutoffs or {}) | set(night or [])))
        renamed = {"active_device_cutoffs": {names[k]: v for k, v in cutoffs.items()} if cutoffs else cutoffs,
                   "active_night_isolated": [names[k] for k in night] if night else night}
        tl["observed"] = {**tl["observed"], "params": {**tl["observed"]["params"], **renamed}}
    tl["persona"] = {"id": tl["persona"]["id"], "name": tl["persona"]["name"], "source": "",
                     "scripted": False, "condition": "", "summary": "", "profile": None,
                     "baseline_profile": None, "expected": {}, "episode": None}
    # in_use names the devices and holds the hosts learned on the calibration night (the rule
    # itself is in observed.params), so it stays with clinicians and parents
    cutoff_keys = in_use_device_keys(tl["profile"].get("in_use"), tl["profile"].get("devices") or [],
                                     tl["profile"].get("all_devices", True))
    tl["profile"] = {**tl["profile"], "persona": None, "has_plan": False, "source": "", "in_use": None,
                     "devices": person_devices(tl["profile"].get("devices") or [], cutoff_keys),
                     "phase_labels": {"baseline": "Usual weeks", "current": "Recent"}}
    # Raw metrics of every criterion are not needed for the person's view, and some (crisis lines,
    # self-harm sites) must not reach their browser at all; the scored criteria's parts stay.
    tl["days"] = [{**d, "ground_truth": None, "metrics": {},
                   "observed": dict(d["observed"]) if "observed" in d else None} for d in tl["days"]]
    unscored = ("C3_", "C5_", "C6_", "C7_", "C9_")
    tl["baseline_stats"] = {k: v for k, v in tl.get("baseline_stats", {}).items() if not k.startswith(unscored)}
    if "observed" in tl:
        tl["observed"] = {**tl["observed"], "flags": list(tl["observed"]["flags"]), "focus": {}}
        observed.for_person(tl["observed"], tl["days"])
    if "care" in tl:     # the person sees their own routine and away periods, not the clinical setup
        tl["care"] = {"routine": tl["care"].get("routine"), "away_periods": tl["care"].get("away_periods", []),
                      "clinical": None, "updated": {k: v for k, v in tl["care"].get("updated", {}).items() if k != "clinical"}}
    return tl


class ChatMessage(BaseModel):
    role: str
    content: str
    sig: str | None = None          # assistant turns: the signature this server sent with the answer


class NoteBody(BaseModel):
    date: str
    text: str


class SeenBody(BaseModel):
    last_day: str


class RoutineBody(BaseModel):
    routine: dict[str, Any]


class AwayBody(BaseModel):
    away_periods: list[dict[str, Any]]


class ClinicalBody(BaseModel):
    clinical: dict[str, Any]


class SuggestBody(BaseModel):
    kind: str                       # "routine" | "focus"
    text: str = ""


class AssistantBody(BaseModel):
    messages: list[ChatMessage]
    focus: str | None = None


class AssistantSettingsBody(BaseModel):
    enabled: bool
    model: str
    api_key: str | None = None      # None: keep the stored key; "": remove it
    provider: str | None = None     # "anthropic" | "local"; None: keep the current one
    base_url: str | None = None     # local: OpenAI-compatible endpoint; None: keep
    fallback: bool | None = None    # local: Claude answers when the local model is unreachable; None: keep


class SiteBody(BaseModel):
    host: str


class NotifyBody(BaseModel):
    enabled: bool
    email: str = ""
    digest_hour: int = notify.DEFAULT_DIGEST_HOUR
    immediate: bool = True
    names: bool = False


class WearableShareBody(BaseModel):
    """Who besides the person may see their wearable's nights (wearables.py; Google's Limited Use rules)."""
    clinicians: bool = True
    parents: bool = False
    assistant: bool = False
    research: bool = False          # the nights may go into the comparison for the thesis (wearable_compare.py)


class AssistantCheckBody(BaseModel):
    base_url: str
    model: str
    api_key: str | None = None      # for an endpoint other than the stored one (the stored key never goes there)


class LoginBody(BaseModel):
    username: str
    password: str


class DeviceBody(BaseModel):
    ip: str
    label: str = ""


class ProfileBody(BaseModel):
    id: str | None = None
    name: str
    source: str
    all_devices: bool = True
    devices: list[DeviceBody] = []
    baseline_first: str | None = None
    baseline_last: str | None = None
    reference: str | None = None       # healthy reference: none | baseline | all


def create_app(settings: Settings | None = None, llm_client: Any = None,
               speech_transport: Any = None, mail_sender: Any = None,
               wearables: wearables_mod.Wearables | None = None) -> FastAPI:
    settings = settings or load_settings()
    assistant_cfg = assistant.AssistantConfig(settings.home_dir)
    app = FastAPI(title=f"{PRODUCT_NAME} – results API")
    app.add_middleware(GZipMiddleware, minimum_size=2048)
    users = auth.UserStore(settings.home_dir)
    profiles = ProfileStore(settings)
    notes = NoteStore(settings.home_dir)
    carestore = care_mod.CareStore(settings.home_dir)
    speech = speech_mod.Speech(transport=speech_transport)
    wear = wearables or wearables_mod.Wearables(settings.home_dir)
    wearables_mod.hide_callback_query()
    keys: dict[str, bytes] = {}

    def answer_key() -> bytes:     # created on the first answer, not at import (tests, tools)
        if "k" not in keys:
            keys["k"] = assistant.secret_key(settings.home_dir)
        return keys["k"]

    def config() -> fasl.FaslConfig:
        return fasl.load_config(settings.fasl_config)  # re-read: edits apply without restart

    def current_user(request: Request) -> auth.User:
        name = auth.read_session(settings.home_dir, request.cookies.get(auth.SESSION_COOKIE))
        user = users.get(name) if name else None
        if user is None:
            raise HTTPException(401, "please log in")
        return user

    def multi_user(user: auth.User = Depends(current_user)) -> auth.User:
        if user.role != "multi":
            raise HTTPException(403, "only for multi-profile users")
        return user

    def professional_user(user: auth.User = Depends(multi_user)) -> auth.User:
        if not user.professional:
            raise HTTPException(403, "only for clinicians and researchers")
        return user

    def visible(user: auth.User) -> list[Profile]:
        return [p for p in profiles.all() if user.can_see(p.id)]

    def profile_for(user: auth.User, pid: str) -> Profile:
        p = profiles.get(pid)
        if p is None or not user.can_see(pid):
            raise HTTPException(404, f"no profile {pid}")
        return p

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "cache_dir": str(settings.cache_dir),
                "datasets": DayStore(settings.cache_dir).datasets(),
                "has_users": bool(users.all())}

    @app.post("/api/login")
    def login(body: LoginBody, response: Response) -> dict[str, Any]:
        user = users.verify(body.username.strip(), body.password)
        if user is None:
            raise HTTPException(401, "Invalid login data")
        response.set_cookie(auth.SESSION_COOKIE, auth.make_session(settings.home_dir, user.username),
                            max_age=auth.SESSION_SECONDS, httponly=True, samesite="strict",
                            secure=os.environ.get("CMN_COOKIE_SECURE", "") in ("1", "true", "yes"))
        return user.public()

    @app.post("/api/logout")
    def logout(response: Response) -> dict[str, bool]:
        response.delete_cookie(auth.SESSION_COOKIE)
        return {"ok": True}

    @app.get("/api/me")
    def me(user: auth.User = Depends(current_user)) -> dict[str, Any]:
        return user.public()

    @app.get("/api/norms")
    def norms_list(user: auth.User = Depends(multi_user)) -> dict[str, Any]:
        """The published norms the typical range can be taken from (norms.json), for "About the data". Clinicians and
        parents only: the person never sees the typical range."""
        data = norms.load()
        keep = ("id", "source", "track", "stat", "unit", "label", "location", "proxy_note", "age", "age_note")
        return {"sources": {k: {f: v.get(f, "") for f in ("citation", "url", "population", "method")}
                            for k, v in data.get("sources", {}).items()},
                "entries": [{k: e.get(k) for k in keep} for e in data.get("entries", [])],
                "age_bands": list(norms.AGE_BANDS), "age_band": norms.age_band()}

    @app.get("/api/config")
    def get_config(user: auth.User = Depends(current_user)) -> dict[str, Any]:
        labels, crit_of = _metric_labels(str(settings.app_dir))
        cfg = config()
        configured = [c for c in fasl.CRIT_KEYS if cfg.configured(c)]
        extra = {} if user.role == "single" else {
            "observability": observability.table(configured), "risk_criteria": observability.RISK_CRITERIA,
            "risks": [{"id": r.id, "title": r.title, "track": r.track} for r in observed.RISKS]
                     + [{"id": "sensitive_sites", "title": "Crisis or self-harm sites", "track": "sensitive_days"}],
        }
        return {**cfg.to_json(), **extra, "criterion_names": fasl.CRIT_NAMES,
                "metric_labels": labels, "metric_criterion": crit_of,
                "fasl_config_path": str(settings.fasl_config)}

    @app.get("/api/profiles")
    def list_profiles(user: auth.User = Depends(current_user)) -> list[dict[str, Any]]:
        store = DayStore(settings.cache_dir)
        out = []
        ref_sig = None if user.role == "single" else reference_signature(settings)   # once per list
        for p in visible(user):
            days = [d for d, _ in store.days(p.cache_name)]
            meta = profile_meta(p)
            person = user.role == "single"
            cfg_json = p.to_json()
            if person:     # source and device names of scripted runs name the condition
                cfg_json.update(source="", persona=None, in_use=None,
                                devices=person_devices(cfg_json.get("devices") or [],
                                                       in_use_device_keys(p.in_use, cfg_json.get("devices") or [],
                                                                          p.all_devices)))
            out.append({"id": p.id, "name": p.name, "condition": "" if person else meta["condition"],
                        "source": "" if person else p.source, "scripted": False if person else meta["scripted"], "n_days": len(days), "config": cfg_json,
                        "first_day": days[0].isoformat() if days else None,
                        "last_day": days[-1].isoformat() if days else None,
                        **({} if person else {"attention": _attention(p, ref_sig, user.professional)})})
        return out

    def _attention(p: Profile, ref_sig: tuple | None = None, professional: bool = False) -> dict[str, Any]:
        try:
            return profile_attention(p, settings, config, notes.seen(p.id), ref_sig, professional)
        except Exception:     # a broken day record must not break the person list
            return {"flags": 0, "alert": False}

    @app.get("/api/profiles/{pid}")
    def timeline(pid: str, reference: str | None = None, age_band: str | None = None,
                 user: auth.User = Depends(current_user)) -> dict[str, Any]:
        if reference is not None and reference not in REFERENCE_SOURCES:
            raise HTTPException(400, f"reference must be one of {', '.join(REFERENCE_SOURCES)}")
        if age_band is not None and age_band not in norms.AGE_BANDS:
            raise HTTPException(400, f"age_band must be one of {', '.join(norms.AGE_BANDS)}")
        tl = build_timeline(profile_for(user, pid), settings, config(), reference, age_band,
                            can_see=user.can_see,
                            help_sites=site_categories(settings) if user.professional else None)
        if user.role == "single":
            return for_person(tl)
        if not sees_away(user):
            tl = hide_from_parents(tl)
        return {**tl, "notes": notes.notes(pid), "seen": notes.seen(pid)}

    # ---- onboarding and care plan ----

    def _care_out(user: auth.User, pid: str) -> dict[str, Any]:
        c = carestore.get(pid)
        if user.role == "multi":
            return c
        out = {**c, "clinical": None}       # the purpose is part of the clinical setup
        for k in ("purpose", "change_flags"):
            out.pop(k, None)
        return out

    @app.put("/api/profiles/{pid}/care/routine")
    def put_routine(pid: str, body: RoutineBody, user: auth.User = Depends(current_user)) -> dict[str, Any]:
        profile_for(user, pid)       # the person edits their own routine; links stay with clinicians
        try:
            carestore.set_routine(pid, body.routine, user.username, keep_links=user.role == "single")
        except ValueError as e:
            raise HTTPException(422, str(e))
        return _care_out(user, pid)

    @app.put("/api/profiles/{pid}/care/away")
    def put_away(pid: str, body: AwayBody, user: auth.User = Depends(current_user)) -> dict[str, Any]:
        profile_for(user, pid)
        try:
            carestore.set_away(pid, body.away_periods, user.username)
        except ValueError as e:
            raise HTTPException(422, str(e))
        return _care_out(user, pid)

    @app.get("/api/profiles/{pid}/care/suggestions")
    def routine_suggestions(pid: str, user: auth.User = Depends(current_user)) -> dict[str, Any]:
        """Suggested changes to the weekly plan from the last four weeks of the person's days
        (routine_suggest.py). Nothing is changed here: the form applies a suggestion, Save stores it."""
        p = profile_for(user, pid)
        c = carestore.get(pid)
        records = list(DayStore(settings.cache_dir).days(p.cache_name))      # read once, for both
        tl = build_timeline(p, settings, config(), records=records)
        activity = {d.isoformat(): rec.get("activity") or {} for d, rec in records}
        days = [{**d, "activity": activity.get(d["date"], {})} for d in tl["days"]]
        out = routine_suggest.suggest(days, c.get("routine"), c.get("away_periods") or [],
                                      [{"ip": d.ip, "label": d.label} for d in p.devices])
        if not sees_away(user):
            out["suggestions"] = [s for s in out["suggestions"] if s["field"] not in AWAY_SUGGESTIONS]
            out["notes"] = [n for n in out["notes"] if not n.startswith("Away or at home")]
        return out

    @app.put("/api/profiles/{pid}/care/clinical")
    def put_clinical(pid: str, body: ClinicalBody, user: auth.User = Depends(multi_user)) -> dict[str, Any]:
        profile_for(user, pid)
        try:
            carestore.set_clinical(pid, body.clinical, user.username,
                                   [r.id for r in observed.RISKS] + ["sensitive_sites"],
                                   [t.key for t in observed.TRACKS])
        except ValueError as e:
            raise HTTPException(422, str(e))
        return _care_out(user, pid)

    @app.post("/api/profiles/{pid}/setup-suggestion")
    def setup_suggestion(pid: str, body: SuggestBody, user: auth.User = Depends(current_user)) -> dict[str, Any]:
        profile_for(user, pid)
        st = assistant_cfg.load()
        if not st["enabled"]:
            raise HTTPException(503, "The assistant is turned off (Settings → Assistant).")
        clients = {"client": llm_client}
        try:
            if body.kind == "routine":
                if not body.text.strip():
                    raise ValueError("describe the week first")
                return {"routine": setup_assist.suggest_routine(st, body.text[:4000], **clients)}
            if body.kind == "focus":
                if user.role != "multi":
                    raise HTTPException(403, "only for clinicians and parents")
                c = carestore.get(pid)
                notes_text = {k: (c.get("clinical") or {}).get(k, "") for k in ("history", "concerns", "treatment")}
                if body.text.strip():
                    notes_text["additional"] = body.text[:4000]
                if not any(v.strip() for v in notes_text.values()):
                    raise ValueError("enter the history or concerns first")
                risks = [{"id": r.id, "title": r.title} for r in observed.RISKS] + \
                        [{"id": "sensitive_sites", "title": "Crisis or self-harm sites"}]
                return {"focus": setup_assist.suggest_focus(st, notes_text, c.get("routine"), risks, **clients)}
        except ValueError as e:
            raise HTTPException(422, str(e))
        raise HTTPException(400, "kind must be routine or focus")

    # ---- notes and flags marked as seen (clinicians and parents) ----

    def _valid_day(day: str) -> str:
        try:
            return date.fromisoformat(day).isoformat()
        except ValueError:
            raise HTTPException(400, "day must be YYYY-MM-DD")

    @app.post("/api/profiles/{pid}/notes")
    def add_note(pid: str, body: NoteBody, user: auth.User = Depends(multi_user)) -> dict[str, Any]:
        profile_for(user, pid)
        try:
            notes.add(pid, _valid_day(body.date), body.text, user.username)
        except ValueError as e:
            raise HTTPException(422, str(e))
        return {"notes": notes.notes(pid)}

    @app.delete("/api/profiles/{pid}/notes/{note_id}")
    def delete_note(pid: str, note_id: str, user: auth.User = Depends(multi_user)) -> dict[str, Any]:
        profile_for(user, pid)
        if not notes.delete(pid, note_id):
            raise HTTPException(404, "no such note")
        return {"notes": notes.notes(pid)}

    @app.put("/api/profiles/{pid}/flags/{flag_id}/seen")
    def mark_seen(pid: str, flag_id: str, body: SeenBody, user: auth.User = Depends(multi_user)) -> dict[str, Any]:
        profile_for(user, pid)
        notes.mark_seen(pid, flag_id[:40], _valid_day(body.last_day), user.username)
        return {"seen": notes.seen(pid)}

    @app.delete("/api/profiles/{pid}/flags/{flag_id}/seen")
    def unmark_seen(pid: str, flag_id: str, user: auth.User = Depends(multi_user)) -> dict[str, Any]:
        profile_for(user, pid)
        notes.unmark_seen(pid, flag_id[:40])
        return {"seen": notes.seen(pid)}

    @app.get("/api/profiles/{pid}/days/{day}")
    def day_detail(pid: str, day: str, user: auth.User = Depends(current_user)) -> dict[str, Any]:
        p = profile_for(user, pid)
        try:
            d = date.fromisoformat(day)
        except ValueError:
            raise HTTPException(400, "day must be YYYY-MM-DD")
        rec = DayStore(settings.cache_dir).load(p.cache_name, d)
        if rec is None:
            raise HTTPException(404, f"no data for {pid} on {day}")
        blocks = [] if user.role == "single" else blocks_on_day(load_plan(settings.run_dir, p.source), d)
        activity = rec.get("activity")
        if activity:        # which sites and services: only for professionals, through the assistant
            hidden = SITE_FIELDS if sees_away(user) else SITE_FIELDS | AWAY_FIELDS
            activity = {k: v for k, v in activity.items() if k not in hidden}
        if user.role == "single" and activity:
            activity = {k: v for k, v in activity.items() if k != "site_visits"}   # never crisis sites for the person
            names = person_device_names([{"ip": d.ip, "label": d.label} for d in p.devices],
                                        [k for key in PER_DEVICE_FIELDS for k in activity.get(key) or {}],
                                        cutoff_keys=in_use_device_keys(p.in_use, [{"ip": d.ip, "label": d.label}
                                                                                  for d in p.devices], p.all_devices))
            activity["devices"] = {names[d]: v for d, v in activity.get("devices", {}).items()}
            for key in PER_DEVICE_FIELDS[1:]:
                if key in activity:
                    activity[key] = {names.get(d, d): v for d, v in activity[key].items()}
        return {"profile": pid, "date": day, "activity": activity,
                "blocks": [b.to_json() for b in blocks],
                "packets_raw": rec.get("packets_raw"), "packets_kept": rec.get("packets_kept"),
                "n_partitions": rec.get("n_partitions"),
                "last_partition_start": rec.get("last_partition_start")}

    # ---- dictation: local speech to text (Whisper on this machine) ----

    @app.get("/api/transcribe")
    async def transcribe_status(user: auth.User = Depends(current_user)) -> dict[str, Any]:
        return await speech.status()

    @app.post("/api/transcribe")
    async def transcribe(request: Request, user: auth.User = Depends(current_user)) -> dict[str, Any]:
        size = request.headers.get("content-length")
        if size and size.isdigit() and int(size) > speech_mod.MAX_AUDIO_BYTES:
            raise HTTPException(413, "The recording is too long.")
        audio = await request.body()
        if not audio:
            raise HTTPException(400, "No recording received.")
        if len(audio) > speech_mod.MAX_AUDIO_BYTES:
            raise HTTPException(413, "The recording is too long.")
        ctype = request.headers.get("content-type", "")
        if not (ctype.startswith("audio/") or ctype.startswith("video/webm") or ctype == "application/octet-stream"):
            raise HTTPException(415, "Not an audio recording.")
        try:
            return await speech.transcribe(audio, ctype)
        except speech_mod.SpeechError as e:
            raise HTTPException(e.status, str(e))

    # ---- explanation assistant ----

    @app.get("/api/assistant")
    def assistant_status(user: auth.User = Depends(current_user)) -> dict[str, Any]:
        pub = assistant_cfg.public()
        pub["enabled"] = pub["enabled"] and pub["has_key"]
        if user.role != "multi":
            pub = {k: pub[k] for k in ("enabled", "notice")}
        return pub

    @app.put("/api/assistant")
    def assistant_settings(body: AssistantSettingsBody, user: auth.User = Depends(multi_user)) -> dict[str, Any]:
        try:
            assistant_cfg.save(body.enabled, body.model, body.api_key, body.provider, body.base_url, body.fallback)
        except ValueError as e:
            raise HTTPException(422, str(e))
        return assistant_cfg.public()

    @app.post("/api/assistant/check")
    def assistant_check(body: AssistantCheckBody, user: auth.User = Depends(multi_user)) -> dict[str, Any]:
        """Local provider: is the endpoint reachable from this server and does it serve the model?"""
        try:
            url = llm.check_base_url(body.base_url)
        except ValueError as e:
            raise HTTPException(422, str(e))
        if body.api_key is not None:
            key = body.api_key.strip()
        else:   # the stored key only goes to the endpoint it was set up for, never to a URL typed here
            key = assistant_cfg.local_key_for(url)
        return llm.check_local(url, body.model.strip(), key, client=llm_client)

    # ---- sites marked as not relevant (professionals; sites.NotRelevantStore, for everyone) ----

    not_relevant_store = sites.NotRelevantStore(settings.home_dir)

    def not_relevant_list() -> dict[str, Any]:
        return {"sites": [{"host": h, **v} for h, v in sorted(not_relevant_store.load().items())]}

    @app.get("/api/sites/not-relevant")
    def sites_not_relevant(user: auth.User = Depends(professional_user)) -> dict[str, Any]:
        return not_relevant_list()

    @app.post("/api/sites/not-relevant")
    def mark_not_relevant(body: SiteBody, user: auth.User = Depends(professional_user)) -> dict[str, Any]:
        """A crisis or help site that is none (expert call 03.12.): it no longer counts as one, for everyone."""
        try:
            not_relevant_store.add(body.host, user.username,
                                   sites.help_groups(_thesis_lists(settings), professional=True)["crisis"])
        except ValueError as e:
            raise HTTPException(422, str(e))
        return not_relevant_list()

    @app.get("/api/sites/help-review")
    def help_review(user: auth.User = Depends(professional_user)) -> dict[str, Any]:
        """Settings: the sites the model or a public list counted as help in the last HELP_REVIEW_DAYS days, over all
        people, without naming anyone (Thierry, PR 65: fine privacy-wise, professionals only)."""
        since = date.today() - timedelta(days=HELP_REVIEW_DAYS)
        store = DayStore(settings.cache_dir)
        day_sites = [(d.isoformat(), (rec.get("activity") or {}).get("sites"))
                     for p in profiles.all() for d, rec in store.days(p.cache_name, since)]   # older files unread
        hits = sites.model_help_hits(day_sites, sites.help_groups(_thesis_lists(settings), professional=True),
                                     site_categories(settings), sites.not_relevant(settings.home_dir))
        return {"window_days": HELP_REVIEW_DAYS, "sites": hits[:HELP_REVIEW_MAX]}

    @app.delete("/api/sites/not-relevant/{host}")
    def unmark_not_relevant(host: str, user: auth.User = Depends(professional_user)) -> dict[str, Any]:
        not_relevant_store.remove(host)
        return not_relevant_list()

    # ---- email notifications (professionals only; notify.py) ----

    notify_prefs = notify.PrefStore(settings.home_dir)
    last_test: dict[str, float] = {}

    def notify_public(user: auth.User) -> dict[str, Any]:
        sender = mail_sender if mail_sender is not None else notify.SmtpSender()
        day_from, day_to = notify.day_hours()
        return {**asdict(notify_prefs.get(user.username)), "configured": bool(getattr(sender, "configured", True)),
                "digest_hours": notify.DIGEST_HOURS, "day_hours": [day_from, day_to],
                "last_sent": notify.last_sent(settings.home_dir, user.username)}

    @app.get("/api/notify")
    def notify_status(user: auth.User = Depends(professional_user)) -> dict[str, Any]:
        return notify_public(user)

    @app.put("/api/notify")
    def notify_settings(body: NotifyBody, user: auth.User = Depends(professional_user)) -> dict[str, Any]:
        try:
            notify_prefs.save(user.username, notify.Prefs(**body.model_dump()))
        except ValueError as e:
            raise HTTPException(422, str(e))
        return notify_public(user)

    @app.post("/api/notify/test")
    def notify_test(user: auth.User = Depends(professional_user)) -> dict[str, Any]:
        """A fixed test message to the saved address (at most one a minute per login)."""
        prefs = notify_prefs.get(user.username)
        if not prefs.email:
            raise HTTPException(409, "Save an email address first.")
        now = time.monotonic()
        if now - last_test.get(user.username, -1e9) < 60:
            raise HTTPException(429, "One test message a minute; please wait a moment.")
        sender = mail_sender if mail_sender is not None else notify.SmtpSender()
        subject, text = notify.test_message()
        try:
            sender.send(prefs.email, subject, text)
        except notify.NotConfigured as e:
            raise HTTPException(503, str(e)[:1].upper() + str(e)[1:] + ".")
        except Exception as e:      # noqa: BLE001  SMTP, network: say what happened, never the password
            raise HTTPException(502, f"Sending failed: {type(e).__name__}. Check the address, or ask the team to check "
                                     "the mail settings on the server.")
        last_test[user.username] = now
        return {"ok": True, "message": f"Test message sent to {prefs.email}."}

    def _assistant_context(pid: str, user: auth.User,
                           focus: str | None = None) -> tuple[dict[str, Any], bool, dict[str, str]]:
        """The data the assistant gets for this page (the same for a question and for the warm-up);
        professionals also get the services per hour and, for the day on screen (`focus`), per slot."""
        p = profile_for(user, pid)
        person = user.role == "single"
        tl = build_timeline(p, settings, config(),
                            help_sites=site_categories(settings) if user.professional and not person else None)
        if person:
            tl = for_person(tl)
        else:
            if not sees_away(user):
                tl = hide_from_parents(tl)
            tl["notes"] = notes.notes(pid)
        if not tl["days"]:
            raise HTTPException(409, "No data for this profile yet.")
        labels, _ = _metric_labels(str(settings.app_dir))
        ctx = assistant.build_context(tl, config(), person, labels)
        if not person and user.professional:
            records = list(DayStore(settings.cache_dir).days(p.cache_name))
            services = assistant.services_context(records, focus) or {}
            by_kind = assistant.sites_context(records, site_categories(settings), focus)
            if by_kind:
                services["sites"] = by_kind
            if services:
                ctx["services"] = services
        return ctx, person, labels

    @app.post("/api/profiles/{pid}/assistant/warm")
    def warm(pid: str, user: auth.User = Depends(current_user)) -> dict[str, Any]:
        """Local model only: read this page's data now, in the background, so the first question is fast."""
        st = assistant_cfg.load()
        if not st["enabled"] or st.get("provider") != "local":
            return {"warm": "not_local"}
        ctx, person, _ = _assistant_context(pid, user)
        return {"warm": llm.warm_local(st, assistant.system_blocks(ctx, person), client=llm_client)}

    @app.post("/api/profiles/{pid}/assistant")
    def ask(pid: str, body: AssistantBody, user: auth.User = Depends(current_user)) -> StreamingResponse:
        st = assistant_cfg.load()
        if not st["enabled"]:
            raise HTTPException(503, "The assistant is turned off (Settings → Assistant).")
        ctx, person, labels = _assistant_context(pid, user, body.focus)
        scope = f"{user.username}|{pid}"
        try:     # only answers this server signed count as earlier answers (no forged history)
            msgs = assistant.clean_messages(
                [m.model_dump() for m in body.messages], body.focus,
                verify=lambda text, sig: bool(sig) and hmac.compare_digest(
                    sig, assistant.answer_signature(answer_key(), scope, text)))
        except ValueError as e:
            raise HTTPException(422, str(e))
        chunks = assistant.stream_answer(st, assistant.system_blocks(ctx, person), msgs,
                                         client=llm_client)
        # The hidden <based_on> block never reaches the text; one record follows it (sources.py).
        # Safety net: no clinical terms reach the person, whatever the model writes (visible text only),
        # and the emergency numbers when the person asks about hurting themself.
        question = body.messages[-1].content if body.messages else ""
        guard = (lambda c: assistant.with_crisis_help(assistant.guard_person(c, question=question), question)) if person else None
        chunks = based_on.answer_stream(chunks, ctx, person, body.focus, labels, guard=guard,
                                       sign=lambda text: assistant.answer_signature(answer_key(), scope, text))
        return StreamingResponse(chunks, media_type="text/plain; charset=utf-8",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    # ---- configuration (multi-profile users) ----

    @app.get("/api/sources")
    def sources(user: auth.User = Depends(multi_user)) -> list[dict[str, Any]]:
        store = DayStore(settings.cache_dir)
        out = []
        for src in profiles.sources():
            days = [d for d, _ in store.days(src)]
            out.append({"source": src, "n_days": len(days),
                        "first_day": days[0].isoformat() if days else None,
                        "last_day": days[-1].isoformat() if days else None,
                        "has_plan": (settings.run_dir / f"{src}.csv").is_file()})
        return out

    @app.get("/api/sources/{source}/devices")
    def source_devices(source: str, user: auth.User = Depends(multi_user)) -> list[dict[str, Any]]:
        """Local IP addresses seen in a source (from the whole-source day records), with labels."""
        if source not in profiles.sources():
            raise HTTPException(404, f"no source {source}")
        totals: dict[str, int] = {}
        seen_days: dict[str, int] = {}
        last_seen: dict[str, str] = {}
        for day, rec in DayStore(settings.cache_dir).days(source):
            for ip, n in (rec.get("local_ips") or {}).items():
                totals[ip] = totals.get(ip, 0) + int(n)
                seen_days[ip] = seen_days.get(ip, 0) + 1
                last_seen[ip] = day.isoformat()
        known = {ip: d for ip, d in load_devices(settings.devices_csv).items()}
        assigned: dict[str, list[str]] = {}
        for p in profiles.all():
            if p.source == source and not p.all_devices:
                for ip in p.device_ips:
                    assigned.setdefault(ip, []).append(p.name)
        labels = {d.ip: d.label for p in profiles.all() if p.source == source for d in p.devices if d.label}
        ips = sorted(set(totals) | {ip for ip, d in known.items() if d.get("dataset") == source},
                     key=lambda ip: -totals.get(ip, 0))
        return [{"ip": ip, "packets": totals.get(ip, 0), "days": seen_days.get(ip, 0),
                 "last_seen": last_seen.get(ip),
                 "label": labels.get(ip) or known.get(ip, {}).get("device", ""),
                 "role": known.get(ip, {}).get("role", ""),
                 "assigned_to": assigned.get(ip, [])} for ip in ips]

    def _save(body: ProfileBody, pid: str, old: Profile | None) -> dict[str, Any]:
        devices = [Device(d.ip.strip(), d.label.strip()) for d in body.devices]
        # in_use is set by calibrate.py, not by the form: kept while the source stays the same; the laptop
        # night rule's devices follow their addresses, and the ones that no longer match are reported
        source_names = {ip: d["device"] for ip, d in load_devices(settings.devices_csv).items()
                        if d.get("dataset") == body.source and d.get("device")}       # as export_dataset
        in_use, dropped = (carry_in_use(old.in_use, old.devices, devices, body.all_devices, pid, old.all_devices,
                                        source_names)
                           if old and old.source == body.source else (None, []))
        p = Profile(id=pid, name=body.name.strip(), source=body.source, all_devices=body.all_devices,
                    devices=devices,
                    baseline_first=body.baseline_first or None, baseline_last=body.baseline_last or None,
                    persona=old.persona if old and old.source == body.source else None,
                    reference=body.reference or None, in_use=in_use)
        try:
            profiles.upsert(p)
        except ValueError as e:
            raise HTTPException(422, str(e))
        pending = not any(True for _ in DayStore(settings.cache_dir).days(p.cache_name))
        return {**p.to_json(), "pending": pending, "night_isolated_dropped": dropped}

    @app.post("/api/profiles")
    def create_profile(body: ProfileBody, user: auth.User = Depends(multi_user)) -> dict[str, Any]:
        pid = (body.id or body.name).strip().lower().replace(" ", "-")
        if profiles.get(pid):
            raise HTTPException(409, f"profile {pid} exists")
        out = _save(body, pid, None)
        if "*" not in user.profiles:      # a parent who adds a person can see that person
            users.grant(user.username, pid)
        return out

    @app.put("/api/profiles/{pid}")
    def update_profile(pid: str, body: ProfileBody, user: auth.User = Depends(multi_user)) -> dict[str, Any]:
        old = profile_for(user, pid)
        return _save(body, pid, old)

    @app.delete("/api/profiles/{pid}")
    def delete_profile(pid: str, user: auth.User = Depends(multi_user)) -> dict[str, Any]:
        profile_for(user, pid)
        gone = wear.disconnect(pid)   # a connected wearable: revoked at Google, its nights deleted
        return {"ok": profiles.delete(pid), "wearable_revoked": gone["revoked"]}

    # ---- wearables (wearables.py, process/Wearables.md) ----

    def own_profile(user: auth.User, pid: str) -> Profile:
        """Only the person connects a wearable and decides who sees it (Google's Limited Use rules)."""
        p = profile_for(user, pid)
        if user.role != "single":
            raise HTTPException(403, "Only the person can connect a wearable and choose who sees it, in My week.")
        return p

    def wearable_status_for(user: auth.User, p: Profile) -> dict[str, Any]:
        """The person sees everything. Whom the person allowed to see the nights (wearables.may_see) also sees
        when it was connected, the last night and errors; everybody else only whether a Fitbit is connected.
        The sharing choices are the person's alone."""
        st = wear.status(p.id, persona=bool(p.persona))
        if user.role == "single":
            return st
        base = {k: st[k] for k in ("available", "reason", "connected", "status")}
        if st["connected"] and wearables_mod.may_see(user, st["share"]):
            base.update({k: st[k] for k in ("source", "connected_at", "last_sync", "last_night", "nights", "error")})
        return base

    @app.get("/api/wearables")
    def wearables_overview(user: auth.User = Depends(multi_user)) -> dict[str, Any]:
        """Settings → People: whether each person connected a Fitbit (no sleep data; details as allowed)."""
        return {"available": wear.config.configured,
                "profiles": {p.id: wearable_status_for(user, p) for p in visible(user)}}

    @app.get("/api/profiles/{pid}/wearables")
    def wearable_status(pid: str, user: auth.User = Depends(current_user)) -> dict[str, Any]:
        return wearable_status_for(user, profile_for(user, pid))

    @app.post("/api/profiles/{pid}/wearables/google/start")
    def wearable_start(pid: str, body: WearableShareBody, response: Response,
                       user: auth.User = Depends(current_user)) -> dict[str, str]:
        p = own_profile(user, pid)
        if p.persona:
            raise HTTPException(409, "Scripted people have no wearable.")
        try:
            url, state = wear.start(pid, user.username, body.model_dump())
        except wearables_mod.WearableError as e:
            raise HTTPException(409, str(e))
        # Lax, not Strict: it has to come along when Google sends the browser back
        response.set_cookie(wearables_mod.STATE_COOKIE, state, max_age=wearables_mod.STATE_MINUTES * 60,
                            httponly=True, samesite="lax", path=wearables_mod.CALLBACK_PATH,
                            secure=os.environ.get("CMN_COOKIE_SECURE", "") in ("1", "true", "yes"))
        return {"url": url}

    @app.get(wearables_mod.CALLBACK_PATH)
    def wearable_callback(request: Request, state: str = "", code: str | None = None,
                          error: str | None = None) -> RedirectResponse:
        """Google sends the browser back here. The session cookie (SameSite=Strict) does not come along on that
        redirect, so the one-time state, bound to this browser by its own cookie, stands in for the login."""
        try:
            wear.finish(state, code, request.cookies.get(wearables_mod.STATE_COOKIE), error)
            target = "/?wearables=connected"
        except wearables_mod.WearableError as e:
            target = "/?wearables=error&msg=" + quote(str(e))
        resp = RedirectResponse(target, status_code=303)
        resp.delete_cookie(wearables_mod.STATE_COOKIE, path=wearables_mod.CALLBACK_PATH)
        return resp

    @app.put("/api/profiles/{pid}/wearables/share")
    def wearable_share(pid: str, body: WearableShareBody, user: auth.User = Depends(current_user)) -> dict[str, Any]:
        p = own_profile(user, pid)
        try:
            wear.set_share(pid, body.model_dump())
        except wearables_mod.WearableError as e:
            raise HTTPException(409, str(e))
        return wear.status(pid, persona=bool(p.persona))

    @app.delete("/api/profiles/{pid}/wearables")
    def wearable_disconnect(pid: str, user: auth.User = Depends(current_user)) -> dict[str, Any]:
        p = own_profile(user, pid)
        gone = wear.disconnect(pid)
        return {**wear.status(pid, persona=bool(p.persona)), "revoked": gone["revoked"],
                "google_connections_url": wearables_mod.GOOGLE_CONNECTIONS_URL}

    @app.get("/api/profiles/{pid}/wearables/nights")
    def wearable_nights(pid: str, first: str | None = None, last: str | None = None,
                        user: auth.User = Depends(current_user)) -> dict[str, Any]:
        """The wearable's nights, for the person and for whom the person allowed (wearables.may_see)."""
        profile_for(user, pid)
        st = wear.status(pid)
        if not st["connected"] or not wearables_mod.may_see(user, st["share"]):
            raise HTTPException(403, "The person has not shared their Fitbit sleep with you.")
        return {"source": "Fitbit (Google Health)", "nights": wear.nights(pid, first, last)}

    if settings.web_dist.is_dir():
        app.mount("/", StaticFiles(directory=settings.web_dist, html=True), name="web")
    return app


app = create_app()
