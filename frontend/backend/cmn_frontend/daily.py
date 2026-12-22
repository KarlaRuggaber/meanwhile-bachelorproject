"""Daily metrics per dataset, computed with the unchanged metric code of the thesis app.

Mirrors compute_all_daily() and _load_day_dataframe_cached() of
app/pages/01_Early_Signs_Overview.py, but processes one day at a time and keeps only the
resulting metric row, so memory stays at roughly one day of packets (~1-2 GB) instead of the
Streamlit app's cache of every day's DataFrame.
"""

from __future__ import annotations

import functools
import hashlib
import gc
import importlib
import ipaddress
import math
import os
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

from . import calls, orgs, sites
from .observed import drop_isolated_night
from .partitions import partition_start

# Columns the metric code reads; the rest of a partition (e.g. Capture File) is not loaded.
_ACTIVITY_BIN_MIN = 5
# The night window of sleep onset and wake (C4) starts at 22:00 of the day before (metrics.common.NIGHT_FROM_HOUR)
NIGHT_FROM_HOUR = 22

# Addresses the gateway gives devices on mobile data (WireGuard VPN). A device seen there is away
# from home; the same device on the home network is at home (routine_suggest.py). CMN_VPN_NETS:
# comma-separated networks.
VPN_NETS = tuple(ipaddress.ip_network(n.strip(), strict=False)
                 for n in os.environ.get("CMN_VPN_NETS", "10.42.2.0/24").split(",") if n.strip())


def in_vpn(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(str(ip))
    except ValueError:
        return False
    return any(a in n for n in VPN_NETS if n.version == a.version)


@dataclass
class MetricCode:
    """Handles to the thesis app's metric code, imported from app_dir."""
    compute_daily_base_record: Callable[[pd.DataFrame], dict]
    enrich_with_hostnames: Callable[[pd.DataFrame], pd.DataFrame]
    drop_background: Callable[[pd.DataFrame], pd.DataFrame]
    criteria: tuple[Any, ...]
    labels: dict[str, str]          # dist_col -> label from the criterion definitions
    criterion_of: dict[str, str]    # dist_col -> "C1".."C9"
    site_groups: dict[str, frozenset] = field(default_factory=dict)   # group -> site domains (SLD)


def _memoize_is_private_ip(modules: list[Any]) -> None:
    """Cache metrics.common.is_private_ip, a pure function of the IP string.

    The metric code calls it per packet inside row-wise DataFrame.apply (is_outbound/is_inbound),
    which is ~85 % of the run time on a busy day, while a day has only a few hundred distinct IPs.
    Results are unchanged (tests/test_export_api.py::test_ip_cache_does_not_change_results); the
    metric code itself is not modified, only the function object in the loaded modules is swapped.
    Disable with CMN_NO_IP_CACHE=1.
    """
    common = next(m for m in modules if m.__name__ == "metrics.common")
    original = getattr(common.is_private_ip, "__wrapped_original__", common.is_private_ip)
    cached_fn = functools.lru_cache(maxsize=1 << 16)(original)

    def is_private_ip(ip_str):
        try:
            return cached_fn(ip_str)
        except TypeError:  # unhashable input: fall back to the original
            return original(ip_str)

    is_private_ip.__wrapped_original__ = original  # type: ignore[attr-defined]
    for m in modules:
        if getattr(m, "is_private_ip", None) in (original, common.is_private_ip):
            m.is_private_ip = is_private_ip


def _restore_is_private_ip(modules: list[Any]) -> None:
    for m in modules:
        f = getattr(m, "is_private_ip", None)
        if f is not None and hasattr(f, "__wrapped_original__"):
            m.is_private_ip = f.__wrapped_original__


def load_metric_code(app_dir: Path, ip_cache: bool | None = None) -> MetricCode:
    app_dir = Path(app_dir).resolve()
    if str(app_dir) not in sys.path:
        sys.path.insert(0, str(app_dir))
    base = importlib.import_module("metrics.base_features")
    common = importlib.import_module("metrics.common")
    criteria, labels, criterion_of = [], {}, {}
    modules: list[Any] = [common, base]
    for i in range(1, 10):
        mod = importlib.import_module(f"metrics.criterion{i}")
        modules.append(mod)
        criteria.append(getattr(mod, f"Criterion{i}")())
        for d in getattr(mod, f"C{i}_DEFS", []):
            labels[d.dist_col] = d.label
            criterion_of[d.dist_col] = f"C{i}"
    if ip_cache is None:
        ip_cache = os.environ.get("CMN_NO_IP_CACHE", "") not in ("1", "true", "yes")
    (_memoize_is_private_ip if ip_cache else _restore_is_private_ip)(modules)
    return MetricCode(
        compute_daily_base_record=base.compute_daily_base_record,
        enrich_with_hostnames=common.enrich_with_hostnames,
        drop_background=common.drop_background,
        criteria=tuple(criteria),
        labels=labels,
        criterion_of=criterion_of,
        site_groups={"crisis": frozenset(getattr(common, "CRISIS_SLDS", ())),
                     # without the sites that are for any doctor or illness (sites.CORRECTIONS)
                     "therapy": frozenset(getattr(common, "THERAPY_SLDS", ())) - set(sites.CORRECTIONS),
                     "mental_health": frozenset(getattr(common, "MENTAL_HEALTH_SLDS", ())) - set(sites.CORRECTIONS)},
    )


def read_partitions(files: list[Path]) -> pd.DataFrame:
    frames = []
    for fp in files:
        try:
            frames.append(pd.read_parquet(fp))
        except Exception:
            continue  # same as the page: unreadable partitions are skipped
    if not frames:
        return pd.DataFrame(columns=["Timestamp"])
    return pd.concat(frames, ignore_index=True)


@dataclass(frozen=True)
class InUseOptions:
    """A person's settings for the day records (profiles.Profile.in_use): their own hosts that do
    not count towards "in use" (calibration night), whether the criteria of a real person are
    computed without the phone's sync and housekeeping (orgs.criteria_background_mask), and the
    organisation rule itself (cutoff, device cutoffs, hostless) when the criteria's timing features
    come from the in-use slots (timing_from_use, see TIMING_FEATURES)."""
    exclude: tuple[str, ...] = ()
    criteria_filter: bool = False
    cutoff: int = 0
    device_cutoffs: tuple[tuple[str, int], ...] = ()
    hostless: int = 0
    timing_from_use: bool = False
    night_isolated: tuple[str, ...] = ()     # laptop night rule (process/LaptopNightRule.md)

    @classmethod
    def of(cls, in_use: dict[str, Any] | None) -> "InUseOptions":
        """timing_from_use is on for a person with the organisation rule and a cutoff of their own
        (in_use "timing_from_use": false switches it off): their criteria then see the same use as
        the portal's quiet window and time in use."""
        in_use = in_use or {}
        cutoff = int(in_use.get("cutoff") or 0)
        timing = in_use.get("rule") == "orgs" and cutoff > 0 and in_use.get("timing_from_use", True) is not False
        return cls(tuple(sorted(str(h) for h in in_use.get("exclude") or [])),
                   bool(in_use.get("criteria_filter")),
                   cutoff if timing else 0,
                   tuple(sorted((str(k), int(v)) for k, v in (in_use.get("device_cutoffs") or {}).items())) if timing else (),
                   int(in_use.get("hostless") or 0) if timing else 0,
                   timing,
                   tuple(sorted(set(str(d) for d in in_use.get("night_isolated_devices") or []))) if timing else ())

    def signature(self) -> str:
        """Stored with the day record; a new calibration, filter or rule setting recomputes the days."""
        sig = f"{orgs.signature(self.exclude)}{'-cf' if self.criteria_filter else ''}"
        if self.timing_from_use:
            parts: tuple = (self.cutoff, self.device_cutoffs, self.hostless, sorted(TIMING_FEATURES))
            if self.night_isolated:       # only when set, so nobody else's days are recomputed
                parts += (("night_isolated", self.night_isolated),)
            rule = repr(parts)
            sig += "-t" + hashlib.md5(rule.encode()).hexdigest()[:6]
        return sig


NO_OPTIONS = InUseOptions()

# Criteria features that measure when and how much the devices were active, from all traffic (per
# minute or hour, idle gaps, sessions over all packets, first activity, night against day). For a real
# phone they see its sync and housekeeping all night (longest inactivity in one test: about 9 minutes), so
# with timing_from_use they are computed again on the packets of each device in the slots where it
# was in use. Features about what was used (sites, chats, searches, uploads, DHCP) keep all traffic.
TIMING_FEATURES = frozenset({
    # base record and C1
    "LateNightShare", "LongestInactivityHours", "ActiveNightMinutes", "ActiveDayMinutes", "ND_Ratio",
    "IS", "IV", "n_night_packets_today", "night_pkts_today", "day_pkts_today",
    "F6_Fano", "F7_HourlyCV", "F8_NightDayRatioPkts",
    # C4 sleep
    "C4_F1_OnsetDelayFrom2200Min", "C4_F1_OnsetLocalMin", "C4_F2_WakeAfter0400Min", "C4_F3_OnsetVar14dMin",
    "C4_F4_SleepDurationZAbs30d", "C4_F5_NocturnalMicroSessionCount0106", "C4_F6_MeanInterAwakGapMin0106",
    "C4_F7_DaytimeIdleRatio0818", "C4_F8_NightDayTrafficRatioBytes",
    # C5 sessions over all traffic
    "C5_F5_Sub30sSessions", "C5_F6_SessionFano",
    # C6 idle, sessions, request rhythm, first activity
    "C6_F1_LongestMiddayIdleMin", "C6_F2_DayActiveSessionCount", "C6_F3_DayIdleRatio_09_18",
    "C6_F4_UpstreamBpsPerActiveHour", "C6_F6_MedianInterReqSec", "C6_F7_InterReqFano",
    "C6_F8_FirstActivityMin", "C6_F9_ActivationDelayVsBase28d",
    # C8 bursts and micro-sessions over all traffic
    "C8_F2_DNSBurstRatePerHour", "C8_F3_NotificationMicroSessionsCount",
})


def active_slots(bins: dict[str, Any], options: InUseOptions) -> dict[str, np.ndarray]:
    """Per device (by name) the slots it was in use in, by the person's organisation rule (the device's
    own cutoff, else the person's; hostless packets too when set). For the devices of the laptop night
    rule (options.night_isolated) a lone slot between 00:00 and 06:00 does not count, after the
    hostless packets. The slots of the device's calls (bins["calls"]) always count, after that rule,
    as in the portal (observed._orgs_active and observed.build)."""
    n_bins = 24 * 60 // _ACTIVITY_BIN_MIN
    cutoffs = dict(options.device_cutoffs)
    hostless = bins.get("orgs_hostless_devices") or {}
    active: dict[str, np.ndarray] = {}
    for dev in set(bins.get("orgs_devices") or {}) | (set(hostless) if options.hostless else set()):
        a = np.asarray((bins.get("orgs_devices") or {}).get(dev, [0] * n_bins)) >= cutoffs.get(dev, options.cutoff)
        if options.hostless and dev in hostless:
            a = a | (np.asarray(hostless[dev]) >= options.hostless)
        if dev in options.night_isolated:
            a = np.asarray(drop_isolated_night(a.tolist(), _ACTIVITY_BIN_MIN), dtype=bool)
        active[dev] = a
    by_dev: dict[str, list[dict[str, Any]]] = {}
    for c in bins.get("calls") or []:
        by_dev.setdefault(c["device"], []).append(c)
    for dev, cs in by_dev.items():
        on = np.asarray(calls.call_bins(cs, _ACTIVITY_BIN_MIN, n_bins), dtype=bool)
        active[dev] = active.get(dev, np.zeros(n_bins, dtype=bool)) | on
    return active


def in_use_rows(df_day: pd.DataFrame, day: date, bins: dict[str, Any], ip_to_device: dict[str, str],
                options: InUseOptions) -> np.ndarray:
    """Per packet: its device (by name) was in use in its slot (active_slots)."""
    n_bins = 24 * 60 // _ACTIVITY_BIN_MIN
    active = active_slots(bins, options)
    if df_day.empty or not active:
        return np.zeros(len(df_day), dtype=bool)
    names = orgs.device_names(df_day, ip_to_device).to_numpy(object)
    slots = orgs.slot_of(df_day["Timestamp"], day, _ACTIVITY_BIN_MIN, n_bins)
    keep = np.zeros(len(df_day), dtype=bool)
    for dev, a in active.items():
        mine = names == dev
        keep = keep | (mine & a[slots])
    return keep


def _sites(df_day: pd.DataFrame, day: date, ip_to_device: dict[str, str], bins: dict[str, Any],
           options: InUseOptions) -> dict[str, Any]:
    """The sites of the day; for a person with the organisation rule and a cutoff also within use."""
    active = active_slots(bins, options) if options.cutoff > 0 and "orgs_devices" in bins else None
    return sites.day_sites(df_day, day, ip_to_device, active, options.exclude)


CALL_COLUMNS = ["Timestamp", "Protocol", "Source IP", "Destination IP", "Source Port", "Destination Port", "Length",
                "IsDNS", "DNS_ANS_IPS", "DNS_ANS_NAME"]


def call_rows(df: pd.DataFrame, day: date, ips: list[str] | None = None) -> pd.DataFrame:
    """The day's packets a call can be made of (calls.candidate_rows: no QUIC video, no service ports) of the
    devices shown, before any background or criteria filter; the index is the raw frame's, as prepare_day keeps it."""
    if df.empty or "Timestamp" not in df.columns or "Protocol" not in df.columns:
        return pd.DataFrame(columns=CALL_COLUMNS)
    out = calls.candidate_rows(df[[c for c in CALL_COLUMNS if c in df.columns]])
    out = out.assign(Timestamp=pd.to_datetime(out["Timestamp"], errors="coerce"))
    start = pd.Timestamp(day)
    return filter_devices(out[(out["Timestamp"] >= start) & (out["Timestamp"] < start + pd.Timedelta(days=1))], ips)


def day_calls(raw: pd.DataFrame, day: date, ip_to_device: dict[str, str], ips: list[str] | None = None
              ) -> list[dict[str, Any]]:
    """The calls of the day (calls.py) on the unfiltered packets of the devices shown."""
    return calls.day_calls(call_rows(raw, day, ips), day, ip_to_device)


def call_use_rows(rows: pd.DataFrame, day: date, day_calls: list[dict[str, Any]], ip_to_device: dict[str, str],
                  have: pd.Index) -> pd.DataFrame:
    """The packets of each device during its calls (from call_rows) that the day frame no longer has (`have`: its
    index): a call to a relay whose address has an operating system's name in the day's DNS is removed by the
    background and criteria filters, yet the timing features must see it as use, as the portal does."""
    if rows.empty or not day_calls:
        return rows.iloc[:0]
    rows = rows.loc[~rows.index.isin(have)]
    if "IsDNS" in rows.columns:
        rows = rows.loc[~rows["IsDNS"].fillna(False).astype(bool)]
    if rows.empty:
        return rows
    src = rows["Source IP"].astype(str)
    dev_ip = src.where(src.map(lambda a: (ip := calls._ip(a)) is not None and ip.is_private),
                       rows["Destination IP"].astype(str))
    dev = dev_ip.map(lambda a: ip_to_device.get(a) or a)
    minute = ((rows["Timestamp"] - pd.Timestamp(day)).dt.total_seconds() // 60).astype(int)
    keep = pd.Series(False, index=rows.index)
    for c in day_calls:
        keep |= (dev == c["device"]) & (minute >= int(c["start"])) & (minute <= int(c["end"]))
    out = rows.loc[keep].copy()
    out["Date"] = out["Timestamp"].dt.date
    out["Hour"] = out["Timestamp"].dt.hour
    return out


def prepare_day(df: pd.DataFrame, day: date, code: MetricCode,
                options: InUseOptions = NO_OPTIONS, kinds: Any = None) -> pd.DataFrame:
    """Timestamp normalisation, day filter, hostname enrichment, background removal (as the page).

    With options.criteria_filter (real people, opt-in), the phone's mail/calendar sync and operating
    system services are removed as well, so the timing and sleep criteria see the person's use.
    With `kinds` (sites.Categories, the variant CMN_CRITERIA_SITE_KINDS) each row gets its website's kind
    (sites.site_kinds) for the criteria."""
    if df.empty:
        return df
    df = df.copy()
    if "Timestamp" not in df.columns and {"Date", "Hour"}.issubset(df.columns):
        df["Timestamp"] = pd.to_datetime(df["Date"].astype(str)) + pd.to_timedelta(df["Hour"], unit="h")
    df["Timestamp"] = pd.to_datetime(df["Timestamp"], errors="coerce")
    start = pd.Timestamp(day)
    df = df[(df["Timestamp"] >= start) & (df["Timestamp"] < start + pd.Timedelta(days=1))].copy()
    df["Date"] = df["Timestamp"].dt.date
    df["Hour"] = df["Timestamp"].dt.hour
    df = code.drop_background(code.enrich_with_hostnames(df))
    if options.criteria_filter and not df.empty:
        df = df.loc[~orgs.criteria_background_mask(df, options.exclude)]
    df = df.dropna(subset=["Timestamp"]).sort_values("Timestamp")
    if kinds is not None:
        df[sites.SITE_KIND_COL] = sites.site_kinds(df, kinds)
    return df


def compute_metric_row(df_day: pd.DataFrame, day: date, history: pd.DataFrame,
                       code: MetricCode, prev_evening: pd.DataFrame | None = None) -> dict[str, Any]:
    """One ALL_DAILY row: base record plus every criterion metric (dist_col -> value).

    `prev_evening`: the day before's rows from 22:00 (prepared like the day), for the night window of
    sleep onset and wake (C4); None when that day is not known (the window then starts at 00:00)."""
    today = code.compute_daily_base_record(df_day)
    today["Date"] = pd.Timestamp(day).normalize()
    aux_ctx = {
        "prev_evening": prev_evening,
        "today_row": today,
        "ALL_DAILY": history,
        "IS_val": today.get("IS"),
        "IV_val": today.get("IV"),
        "nd_ratio": today.get("ND_Ratio"),
        "n_total_packets_today": today.get("n_total_packets_today"),
        "n_night_packets_today": today.get("n_night_packets_today"),
        "night_pkts_today": today.get("night_pkts_today"),
        "day_pkts_today": today.get("day_pkts_today"),
        "down_bytes_today": today.get("down_bytes_today"),
        "up_bytes_today": today.get("up_bytes_today"),
    }
    for crit in code.criteria:
        try:
            metrics = crit.compute(df_day, today, aux_ctx, history)
        except Exception:
            continue
        for m in metrics or []:
            if m.get("dist_col"):
                today[m["dist_col"]] = m.get("value")
    return today


def activity_bins(df_day: pd.DataFrame, day: date, ip_to_device: dict[str, str],
                  options: InUseOptions = NO_OPTIONS) -> dict[str, Any]:
    """Packets per 5-minute bin over the day, total and per simulated device (by local IP), the
    part of them over the VPN ("devices_vpn", only devices with a VPN address: away from home), and
    the different organisations per bin, for the busiest device ("orgs") and per named device
    ("orgs_devices"), see orgs.activity_orgs (left out when the data has no hostnames)."""
    n_bins = 24 * 60 // _ACTIVITY_BIN_MIN
    out: dict[str, Any] = {"bin_minutes": _ACTIVITY_BIN_MIN, "total": [0] * n_bins, "devices": {}}
    org_fields = orgs.activity_orgs(df_day, day, _ACTIVITY_BIN_MIN, n_bins, ip_to_device, options.exclude)
    if org_fields is not None:
        out.update(org_fields)
    if df_day.empty:
        return out
    minute = (df_day["Timestamp"] - pd.Timestamp(day)).dt.total_seconds() // 60
    b = (minute // _ACTIVITY_BIN_MIN).clip(0, n_bins - 1).astype(int)
    out["total"] = np.bincount(b, minlength=n_bins).astype(int).tolist()
    for col in ("Source IP", "Destination IP"):
        if col not in df_day.columns:
            return out
    # per device name: addresses with the same name (a phone on WiFi and on the VPN) are one device
    by_name: dict[str, list[str]] = {}
    for ip, dev in ip_to_device.items():
        by_name.setdefault(dev, []).append(ip)
    for dev, ips in by_name.items():
        mask = df_day["Source IP"].isin(ips) | df_day["Destination IP"].isin(ips)
        if mask.any():
            out["devices"][dev] = np.bincount(b[mask], minlength=n_bins).astype(int).tolist()
            vpn = [ip for ip in ips if in_vpn(ip)]
            if vpn:
                out.setdefault("devices_vpn", {})[dev] = np.bincount(
                    b[mask & (df_day["Source IP"].isin(vpn) | df_day["Destination IP"].isin(vpn))],
                    minlength=n_bins).astype(int).tolist()
    return out


VISIT_GAP_MIN = 10     # a new visit starts after 10 minutes without traffic to the same kind of site


def site_visits(df_day: pd.DataFrame, day: date, groups: dict[str, frozenset]) -> dict[str, Any]:
    """Visits per site group (crisis lines, therapy booking, mental-health information) on this day.

    The thesis metrics count packets to these domains, which says little to a clinician (one page
    load is hundreds of packets). Here the packets to a group's domains are joined into visits: a new
    visit starts after VISIT_GAP_MIN minutes without such traffic. Per group: number of visits, their
    start times (HH:MM) and the minutes spent (at least 1 per visit). Hostnames only, never content.
    """
    out: dict[str, Any] = {}
    if df_day.empty or "SLD" not in df_day.columns:
        return out
    for name, slds in groups.items():
        if not slds:
            continue
        ts = df_day.loc[df_day["SLD"].isin(slds), "Timestamp"].sort_values()
        if ts.empty:
            continue
        gaps = ts.diff().dt.total_seconds().fillna(float("inf")) > VISIT_GAP_MIN * 60
        visit_id = gaps.cumsum()
        starts, minutes, spans = [], 0, []
        for _, t in ts.groupby(visit_id):
            starts.append(t.iloc[0].strftime("%H:%M"))
            minutes += max(1, int(round((t.iloc[-1] - t.iloc[0]).total_seconds() / 60)))
            spans.append([t.iloc[0].hour * 60 + t.iloc[0].minute, t.iloc[-1].hour * 60 + t.iloc[-1].minute])
        # spans: [first, last] minute of each visit, to join them with help sites on no list (sites.help_visits);
        # never shown (observed.build leaves them out)
        out[name] = {"visits": len(starts), "starts": starts, "minutes": minutes, "spans": spans}
    return out


def local_ip_counts(df_day: pd.DataFrame) -> dict[str, int]:
    """Packets per local (private) IP address, for choosing a person's devices."""
    if df_day.empty or "Source IP" not in df_day.columns or "Destination IP" not in df_day.columns:
        return {}
    vc = pd.concat([df_day["Source IP"], df_day["Destination IP"]], ignore_index=True).astype(str).value_counts()
    out = {}
    for ip, n in vc.items():
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if a.is_private and not (a.is_loopback or a.is_multicast or a.is_link_local or a.is_unspecified):
            out[ip] = int(n)
    return out


def filter_devices(df_day: pd.DataFrame, ips: list[str] | None) -> pd.DataFrame:
    """Only the packets to or from one person's devices (None: all traffic of the source)."""
    if not ips or df_day.empty:
        return df_day
    keep = df_day["Source IP"].isin(ips) | df_day["Destination IP"].isin(ips)
    return df_day[keep].copy()


def json_safe(row: dict[str, Any]) -> dict[str, Any]:
    """Scalar metric values only; NaN/inf -> None, timestamps -> ISO strings."""
    out: dict[str, Any] = {}
    for k, v in row.items():
        if isinstance(v, (pd.Timestamp, datetime, date)):
            out[k] = pd.Timestamp(v).isoformat()
        elif isinstance(v, (bool, np.bool_)):
            out[k] = bool(v)
        elif isinstance(v, (int, np.integer)):
            out[k] = int(v)
        elif isinstance(v, (float, np.floating)):
            f = float(v)
            out[k] = f if math.isfinite(f) else None
        elif v is None or isinstance(v, str):
            out[k] = v
        # lists, dicts, Series: not part of the daily metric table
    return out


def prev_evening_files(files: list[Path]) -> list[Path]:
    """The partitions of the day before that the night window needs (from NIGHT_FROM_HOUR)."""
    return [p for p in files if (s := partition_start(p)) is not None and s.hour >= NIGHT_FROM_HOUR]


def _prev_evening(prev_files: list[Path] | None, day: date, code: MetricCode, ip_to_device: dict[str, str],
                  ips: list[str] | None, options: InUseOptions, prev_calls: list[dict[str, Any]] | None = None
                  ) -> tuple[pd.DataFrame | None, pd.DataFrame | None]:
    """The day before's rows from 22:00, prepared like the day: all of them and, with timing_from_use,
    those in the slots in use (the night of the timing features sees the same use as the day, its calls
    included, as the portal's quiet window does). `prev_calls`: the calls of the day before's own record,
    found with that whole day's DNS answers (a Meta relay in a provider's network may be known only from a
    lookup before 22:00, which the evening's partitions do not have); without it they are found here."""
    if not prev_files:
        return None, None
    prev_day = day - timedelta(days=1)
    raw = read_partitions(prev_files)
    crows = call_rows(raw, prev_day, ips) if options.timing_from_use else pd.DataFrame(columns=CALL_COLUMNS)
    df = filter_devices(prepare_day(raw, prev_day, code, options), ips)
    del raw
    df = df.loc[df["Timestamp"].dt.hour >= NIGHT_FROM_HOUR] if not df.empty else df
    crows = crows.loc[crows["Timestamp"].dt.hour >= NIGHT_FROM_HOUR] if not crows.empty else crows
    if not options.timing_from_use or (df.empty and crows.empty):
        return df, df
    if prev_calls is None:
        prev_calls = calls.day_calls(crows, prev_day, ip_to_device)
    bins = activity_bins(df, prev_day, ip_to_device, options)
    bins["calls"] = prev_calls
    used = df.loc[in_use_rows(df, prev_day, bins, ip_to_device, options)] if "orgs_devices" in bins else df.iloc[:0]
    extra = call_use_rows(crows, prev_day, prev_calls, ip_to_device, df.index)
    if not extra.empty:
        used = pd.concat([used, extra]).sort_values("Timestamp")
    return df, used


def compute_day(files: list[Path], day: date, history: pd.DataFrame, code: MetricCode,
                ip_to_device: dict[str, str], ips: list[str] | None = None,
                options: InUseOptions = NO_OPTIONS, prev_files: list[Path] | None = None,
                kinds: Any = None, prev_calls: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """The day record. `prev_files`: the day before's partitions from 22:00 (prev_evening_files), for the
    night window of sleep onset and wake; None when that day has no partitions. `kinds`: see prepare_day.
    `prev_calls`: the calls in the day before's record (see _prev_evening)."""
    prev_all, prev_used = _prev_evening(prev_files, day, code, ip_to_device, ips, options, prev_calls)
    raw = read_partitions(files)
    n_raw = int(len(raw))
    crows = call_rows(raw, day, ips)
    calls_today = calls.day_calls(crows, day, ip_to_device)
    df_day = prepare_day(raw, day, code, options, kinds)
    del raw
    local_ips = local_ip_counts(df_day)
    df_day = filter_devices(df_day, ips)
    if df_day.empty:
        row: dict[str, Any] = {"Date": pd.Timestamp(day)}
        bins = activity_bins(df_day, day, ip_to_device, options)
        bins["calls"] = calls_today
        first = last = None
    else:
        row = compute_metric_row(df_day, day, history, code, prev_all)
        bins = activity_bins(df_day, day, ip_to_device, options)
        bins["calls"] = calls_today          # before the sites: a call's slots are use (active_slots)
        bins["site_visits"] = site_visits(df_day, day, code.site_groups)
        bins["sites"] = _sites(df_day, day, ip_to_device, bins, options)
        first = df_day["Timestamp"].iloc[0].isoformat()
        last = df_day["Timestamp"].iloc[-1].isoformat()
    timing = None
    if options.timing_from_use and "orgs_devices" in bins:
        # the criteria's timing features again, on the packets of the slots in use only (the history
        # holds the earlier days' timing features from the same rule)
        keep = in_use_rows(df_day, day, bins, ip_to_device, options)
        used = df_day.loc[keep]
        extra = call_use_rows(crows, day, calls_today, ip_to_device, df_day.index)
        if not extra.empty:      # a call's packets that the filters removed: still use (call_use_rows)
            used = pd.concat([used, extra]).sort_values("Timestamp")
        use_row = compute_metric_row(used, day, history, code, prev_used) if not used.empty else {}
        for k in TIMING_FEATURES:
            if k in row or k in use_row:
                row[k] = use_row.get(k, float("nan"))
        timing = {"cutoff": options.cutoff, "device_cutoffs": dict(options.device_cutoffs),
                  "hostless": options.hostless, "packets": int(len(used))}
        if options.night_isolated:
            timing["night_isolated"] = list(options.night_isolated)
    n_kept = int(len(df_day))
    del df_day
    gc.collect()
    return {
        "metrics": json_safe(row),
        "activity": bins,
        "packets_raw": n_raw,
        "packets_kept": n_kept,
        "first_packet": first,
        "last_packet": last,
        "local_ips": local_ips,
        **({"timing_from_use": timing} if timing else {}),
    }


TRAFFIC_COLUMNS = ["Timestamp", "Date", "Hour", "Protocol", "Source IP", "Destination IP", "Source Port",
                   "Destination Port", "Length", "IsDNS", "DNS_QNAME", "DNS_ANS_IPS", "DNS_ANS_NAME"]


def read_traffic(files: list[Path]) -> pd.DataFrame:
    """The partitions with only the columns the traffic summary needs (less memory than all)."""
    frames = []
    for fp in files:
        try:
            frames.append(pd.read_parquet(fp, columns=TRAFFIC_COLUMNS))
        except Exception:
            try:
                frames.append(pd.read_parquet(fp))
            except Exception:
                continue
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["Timestamp"])


def activity_for_day(files: list[Path], day: date, code: MetricCode,
                     ip_to_device: dict[str, str], options: InUseOptions = NO_OPTIONS) -> dict[str, Any]:
    """Only the traffic summary of a day (for days whose metrics come from a daily table)."""
    raw = read_traffic(files)
    n_raw = int(len(raw))
    calls_today = calls.day_calls(call_rows(raw, day), day, ip_to_device)
    df_day = prepare_day(raw, day, code, options)
    del raw
    bins = activity_bins(df_day, day, ip_to_device, options)
    bins["calls"] = calls_today
    out = {
        "local_ips": local_ip_counts(df_day),
        "activity": {**bins, "site_visits": site_visits(df_day, day, code.site_groups),
                     "sites": _sites(df_day, day, ip_to_device, bins, options)},
        "packets_raw": n_raw,
        "packets_kept": int(len(df_day)),
        "first_packet": df_day["Timestamp"].iloc[0].isoformat() if len(df_day) else None,
        "last_packet": df_day["Timestamp"].iloc[-1].isoformat() if len(df_day) else None,
    }
    del df_day
    gc.collect()
    return out


def load_daily_table(path: Path) -> dict[date, dict[str, Any]]:
    """Daily metric rows of the evaluation (evaluation/daily.py: same compute_all_daily rows).

    Returns day -> JSON-safe metric row (Date as ISO timestamp, like compute_day's rows).
    Bookkeeping columns of the table (dataset, phase, profile) are dropped.
    """
    if not Path(path).is_file():
        return {}
    df = pd.read_csv(path)
    if "Date" not in df.columns:
        return {}
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    df = df.dropna(subset=["Date"])
    out = {}
    for row in df.drop(columns=[c for c in ("dataset", "phase", "profile") if c in df.columns]).to_dict("records"):
        out[row["Date"].date()] = json_safe(row)
    return out


def day_end(day: date) -> datetime:
    return datetime.combine(day, datetime.min.time()) + timedelta(days=1)
