"""Different organisations per 5-minute slot and device: the "in use" signal for real devices.

A real phone syncs mail, calendars and backups and runs its own housekeeping all night. These bursts
are large, so a packet count per slot cannot tell them from use (process/BackgroundTraffic.md).
What does tell them apart is how many *different organisations* a slot reaches: an app or website in
use pulls in the service itself plus its analytics, ads and CDNs, while background traffic goes to
the same few servers, mostly the operating system's own.

Per device and slot, after the thesis background filter (metrics.common.drop_background), this
counts the different registered domains ("organisations", e.g. galaxus.com for static03.galaxus.com)
that the device exchanged traffic with; Microsoft 365's many domains count once (SERVICE_FAMILIES).
Left out:

- mail, calendar and contacts sync (it runs around the clock),
- operating system and infrastructure: Apple and iCloud services, content-delivery and DNS networks,
  WiFi calling, certificate checks, DNS service discovery,
- names of this deployment's own background (Swiss carrier WiFi, the HSG sync service, the
  gateway's WireGuard endpoint) and local names (``*.local``, ``wpad.home``, IP literals),
- the person's own hosts learned from a calibration night (``exclude``, see calibrate.py),
- packets without a known hostname.

A device's DNS lookups alone do not count (COUNT_DNS_LOOKUPS): a phone looks up many names it never
connects to (prefetching, SDKs that give up), so lookups inflate background bursts. Traffic counts
under the name the device looked up, not the CDN behind it: when the hostname of a packet is a CNAME
target (``e1234.dscb.akamaiedge.net``), the name that pointed to it (``www.galaxus.ch``) is used.

Counts are kept per device and the person counts as in use when *any* device reaches the cutoff,
so the background of a phone and a laptop never adds up. These hosts stay in the data for every
other feature; they only do not count towards "in use". observed.py applies the cutoff.

``criteria_background_mask`` is the narrower list for the thesis criteria of real people (opt-in per
profile, daily.prepare_day): only mail/calendar sync and the operating system's own services are
removed there, never CDNs (they carry the content of sites and streams) or unknown hosts.
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
from functools import lru_cache
from typing import Any, Iterable

import numpy as np
import pandas as pd

# Mail, calendar and contacts sync: polled all night by the phone's mail and calendar apps.
SYNC_HOST_PATTERNS = [
    r"\.tm\.svc\.cloud\.microsoft$",                  # Outlook app sync (atm2.outlook.mira.tm.svc…)
    r"^outlook\.(office365|office|live)\.com$",
    r"^autodiscover(-s)?\.",                          # Exchange account discovery (Outlook, iOS Mail)
    r"^(imap|pop|pop3|smtp)\d*\.",                    # any IMAP/POP/SMTP server
    r"(^|[.-])(caldav|carddav)[.-]",                  # caldav.gmx.net, p185-caldav.icloud.com
    r"^calendar\.google\.com$",
]

# Operating system and infrastructure, as organisations (registered domains).
INFRA_ORGS = frozenset({
    # Apple and iCloud: account, Find My, Game Center, software update, location, Siri, Private Relay
    "apple.com", "icloud.com", "icloud-content.com", "aaplimg.com", "apple-dns.net", "cdn-apple.com",
    "apple.news", "mzstatic.com", "apple-cloudkit.com", "apple-mapkit.com", "itunes-apple.com",
    # content-delivery and DNS networks (traffic is counted under the name that pointed to them)
    "akadns.net", "akamai.net", "akamaiedge.net", "akamaihd.net", "akahost.net", "edgekey.net",
    "edgesuite.net", "fastly.net", "fastly-edge.com", "fastlylb.net", "cloudfront.net",
    "azureedge.net", "msedge.net", "trafficmanager.net", "one.one",   # one.one.one.one (1.1.1.1)
    # WiFi calling registration (IMS); a WiFi call itself is caught by nothing here, see the doc
    "3gppnetwork.org",
    # certificate checks
    "digicert.com",
    # public DNS resolvers (encrypted DNS: the lookups themselves are not visible, see the doc)
    "quad9.net", "dns.google", "cloudflare-dns.com", "nextdns.io", "adguard-dns.com", "opendns.com",
})
INFRA_HOST_PATTERNS = [
    r"\.arpa$",          # DNS service discovery (_dns.resolver.arpa, service.arpa), reverse lookups
    r"\.apple$",         # Apple's own top-level domain (token.safebrowsing.apple)
]

# One service, many registered domains: counted as one organisation. Found on the HP (30.11.):
# Microsoft 365 apps (OneDrive, Outlook, Teams) syncing at night reached 12 Microsoft domains in one
# slot. Only Microsoft is joined: joining Google, Meta, YouTube, Snapchat, TikTok and others as well
# was tested and cost far more than it gave (scripted people, cutoff 7: recall 0.71 -> 0.49, at night
# 0.72 -> 0.30), because ordinary web use loads several of their domains (process/BackgroundTraffic.md).
SERVICE_FAMILIES: dict[str, tuple[str, ...]] = {
    "microsoft": ("microsoft.com", "microsoftonline.com", "live.com", "live.net", "outlook.com", "hotmail.com",
                  "office.com", "office.net", "office365.com", "sharepoint.com", "sharepointonline.com",
                  "onedrive.com", "1drv.com", "1drv.ms", "microsoftpersonalcontent.com", "svc.ms",
                  "azure.com", "azure.net", "azurewebsites.net", "windows.net", "windows.com",
                  "cloud.microsoft", "skype.com", "skypeassets.com", "appcenter.ms", "msauth.net",
                  "msftauth.net", "gfx.ms", "aka.ms", "lync.com", "msocdn.com", "msn.com", "bing.com"),
}
FAMILY_OF = {d: f for f, domains in SERVICE_FAMILIES.items() for d in domains}

# Background of this deployment, not of phones in general: kept apart from the generic lists so a
# new site knows what to replace (a person's own pollers come from their calibration night).
DEPLOYMENT_ORGS = frozenset({
    "pwlan.ch", "ellb.ch",       # Swisscom's carrier WiFi (auto-join and its checks)
    "duckdns.org",               # the phone's WireGuard app resolving the gateway's endpoint
})
DEPLOYMENT_HOST_PATTERNS = [
    r"^integration\.unisg\.ch$",  # HSG integration service, polled every night
    # the results portal: a patient's phone in the VPN looks it up (process/Registration.md section 6); the visit
    # itself goes to the gateway and the ingest drops it as gateway_service
    r"^cmn-gateway\.example\.ts\.net$",
]

# Names that never leave the home network: mDNS, router search domains, single labels.
LOCAL_SUFFIXES = (".local", ".lan", ".home", ".internal", ".localdomain", ".fritz.box", ".home.arpa")

COUNT_DNS_LOOKUPS = False   # lookups alone do not count, only traffic (see the module docstring)
MIN_ORG_PACKETS = 1         # packets an organisation needs in a slot to count (per device)

_SYNC_RE = re.compile("|".join(f"(?:{p})" for p in SYNC_HOST_PATTERNS))
_INFRA_RE = re.compile("|".join(f"(?:{p})" for p in INFRA_HOST_PATTERNS + DEPLOYMENT_HOST_PATTERNS))
# Two-part public suffixes kept whole (bbc.co.uk, not co.uk). metrics.common._sld, which the thesis
# features use (e.g. "Different sites"), does not do this; it is left unchanged so the evaluation's
# numbers stay as they are. Swiss and most other domains have no such suffix, so both agree there.
_TWO_PART_SUFFIXES = {"co.uk", "org.uk", "ac.uk", "gov.uk", "com.au", "net.au", "org.au", "co.jp",
                      "com.br", "co.nz", "co.za", "com.cn", "com.tr", "co.in", "co.kr"}
_CNAME_TOKEN = re.compile(r"^(?:b['\"])?([A-Za-z0-9_.-]+?)\.?['\"]?$")

ALGO_VERSION = "5"       # bump when the counting itself changes (not only the lists)


def signature(exclude: Iterable[str] = ()) -> str:
    """Version of the lists and rules a count was made with (stored with every day record). The
    rule is applied only when all of a person's records carry the current signature."""
    h = hashlib.md5()
    for part in (ALGO_VERSION, SYNC_HOST_PATTERNS, sorted(INFRA_ORGS), INFRA_HOST_PATTERNS,
                 sorted(DEPLOYMENT_ORGS), DEPLOYMENT_HOST_PATTERNS, sorted(FAMILY_OF.items()),
                 LOCAL_SUFFIXES, COUNT_DNS_LOOKUPS,
                 MIN_ORG_PACKETS, sorted(_TWO_PART_SUFFIXES), sorted(normalise_host(h) or "" for h in exclude)):
        h.update(repr(part).encode())
    return h.hexdigest()[:10]


def normalise_host(host: Any) -> str | None:
    if not isinstance(host, str):
        return None
    h = host.strip().lower().rstrip(".")
    return h or None


def is_public_suffix(host: str) -> bool:
    """A name under which only others register sites: a single label ("ch") or a known two-part suffix ("co.uk")."""
    return "." not in host or host in _TWO_PART_SUFFIXES


def organisation(host: str) -> str:
    """Registered domain of a hostname: 'static03.galaxus.com' -> 'galaxus.com' (two-part suffixes
    such as co.uk are kept whole)."""
    parts = host.split(".")
    if len(parts) >= 3 and ".".join(parts[-2:]) in _TWO_PART_SUFFIXES:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _is_ip(s: str) -> bool:
    try:
        ipaddress.ip_address(s)
        return True
    except ValueError:
        return False


def is_local_name(h: str) -> bool:
    """A name that never leaves the home network, or an address written as a name."""
    return "." not in h or h.endswith(LOCAL_SUFFIXES) or _is_ip(h)


def counted_organisation(host: str | None, exclude: frozenset[str] = frozenset()) -> str | None:
    """The organisation a host counts as for "in use", or None when it does not count."""
    h = normalise_host(host)
    if h is None or is_local_name(h) or h in exclude or _SYNC_RE.search(h) or _INFRA_RE.search(h):
        return None
    org = organisation(h)
    if org in INFRA_ORGS or org in DEPLOYMENT_ORGS or org in exclude:
        return None
    return FAMILY_OF.get(org, org)


def cname_heads(df: pd.DataFrame) -> dict[str, str]:
    """CNAME target -> the name that pointed to it, from the day's DNS answers. The ingest stores
    an answer's CNAME targets as non-IP tokens in DNS_ANS_IPS (b'clients.l.google.com.')."""
    if df.empty or "DNS_ANS_IPS" not in df.columns or "IsDNS" not in df.columns:
        return {}
    name_col = "DNS_ANS_NAME" if "DNS_ANS_NAME" in df.columns else "DNS_QNAME"
    if name_col not in df.columns:
        return {}
    ans = df.loc[df["IsDNS"].fillna(False).astype(bool) & df["DNS_ANS_IPS"].notna() & df[name_col].notna(),
                 [name_col, "DNS_ANS_IPS"]].drop_duplicates()
    out: dict[str, str] = {}
    for name, ips in ans.itertuples(index=False):
        head = normalise_host(name)
        if head is None:
            continue
        for tok in str(ips).split(","):
            tok = tok.strip()
            if not tok or _is_ip(tok):
                continue
            m = _CNAME_TOKEN.match(tok)
            target = normalise_host(m.group(1)) if m else None
            if target and target != head:
                out.setdefault(target, head)
    return out


def _head(host: str, heads: dict[str, str]) -> str:
    """Follow CNAME targets back to the first name (a few hops at most)."""
    seen = 0
    while host in heads and seen < 8:
        host = heads[host]
        seen += 1
    return host


@lru_cache(maxsize=1 << 14)
def _is_private(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    # broadcast (255.255.255.255 is "private" to Python), link-local and reserved addresses are no device
    return a.is_private and not (a.is_loopback or a.is_multicast or a.is_unspecified or a.is_link_local
                                 or a.is_reserved)


def device_ips(df: pd.DataFrame, known: Iterable[str] = ()) -> pd.Series:
    """The home-network side of every packet: a known device IP when one takes part, else the
    private side; for DNS between a device and the resolver (both private), the side that is not
    port 53; None when neither side is a device. Without IP columns every packet belongs to one
    device ("all")."""
    if not {"Source IP", "Destination IP"}.issubset(df.columns):
        return pd.Series("all", index=df.index)
    src, dst = df["Source IP"].astype(str), df["Destination IP"].astype(str)
    known = set(known)
    priv = {ip: _is_private(ip) for ip in pd.unique(pd.concat([src, dst], ignore_index=True))}
    sp, dp = src.map(priv).to_numpy(bool), dst.map(priv).to_numpy(bool)
    if "Source Port" in df.columns:
        from_resolver = pd.to_numeric(df["Source Port"], errors="coerce").to_numpy() == 53
    else:
        from_resolver = np.zeros(len(df), dtype=bool)
    # neither side a device (a DHCP request from 0.0.0.0 to the broadcast address): no device
    out = np.where(sp & ~dp, src, np.where(dp & ~sp, dst, np.where(sp & dp, np.where(from_resolver, dst, src), None)))
    if known:
        out = np.where(src.isin(known), src, np.where(dst.isin(known), dst, out))
    return pd.Series(out, index=df.index, dtype=object)


def device_names(df: pd.DataFrame, ip_to_name: dict[str, str] | None = None) -> pd.Series:
    """The device of every packet by name (device_ips, then the name the profile gives the address):
    addresses with the same name, such as a phone on WiFi and on the VPN, are one device."""
    ips = device_ips(df, ip_to_name or ())
    if not ip_to_name:
        return ips
    return ips.map(lambda ip: ip if ip is None else (ip_to_name.get(ip) or ip))


def _exclusions(exclude: Iterable[str]) -> frozenset[str]:
    return frozenset(h for h in (normalise_host(x) for x in exclude) if h)


def resolved_hosts(df: pd.DataFrame) -> pd.Series:
    """Per packet its hostname, followed back from CNAME targets to the name the device looked up
    (normalised; NaN when unknown)."""
    heads = cname_heads(df)
    hosts = df["ResolvedHost"]
    mapping = {h: (_head(n, heads) if (n := normalise_host(h)) else None) for h in pd.unique(hosts.dropna())}
    return hosts.map(mapping)


def row_orgs(df: pd.DataFrame, exclude: Iterable[str] = ()) -> pd.Series:
    """Per packet the organisation it counts for, NaN when it does not count (see the lists)."""
    ex = _exclusions(exclude)
    hosts = resolved_hosts(df)
    verdict = {h: counted_organisation(h, ex) for h in pd.unique(hosts.dropna())}
    return hosts.map(verdict)


def is_dns(df: pd.DataFrame) -> np.ndarray:
    if "IsDNS" not in df.columns:
        return np.zeros(len(df), dtype=bool)
    return df["IsDNS"].fillna(False).astype(bool).to_numpy()


def slot_of(ts: pd.Series, day, bin_min: int, n_bins: int) -> np.ndarray:
    minute = (ts - pd.Timestamp(day)).dt.total_seconds() // 60
    return (minute // bin_min).clip(0, n_bins - 1).astype(int).to_numpy()


def slot_orgs(df_day: pd.DataFrame, day, bin_min: int, n_bins: int, exclude: Iterable[str] = (),
              known_ips: Iterable[str] = (), count_dns: bool | None = None,
              min_packets: int | None = None) -> pd.DataFrame | None:
    """Distinct (device, slot, organisation) with the packets of each; None without hostnames.

    With `known_ips` as a dict (IP -> device name), devices are named, and addresses with the same
    name count as one device: a phone switching from WiFi to the VPN within a slot reaches the
    organisations of both addresses, not the larger of the two counts."""
    if "ResolvedHost" not in df_day.columns:
        return None
    cols = ["device", "slot", "org", "packets"]
    if df_day.empty:
        return pd.DataFrame(columns=cols)
    count_dns = COUNT_DNS_LOOKUPS if count_dns is None else count_dns
    min_packets = MIN_ORG_PACKETS if min_packets is None else min_packets
    org = row_orgs(df_day, exclude)          # CNAME heads come from the whole day, DNS rows included
    keep = org.notna().to_numpy()
    if not count_dns:
        keep = keep & ~is_dns(df_day)        # not in place: pandas 3 hands out read-only arrays
    if not keep.any():
        return pd.DataFrame(columns=cols)
    df = df_day
    kept = df.loc[keep]
    dev = device_names(kept, known_ips) if isinstance(known_ips, dict) else device_ips(kept, known_ips)
    frame = pd.DataFrame({"device": dev.to_numpy(),
                          "slot": slot_of(kept["Timestamp"], day, bin_min, n_bins),
                          "org": org[keep].to_numpy()})
    out = frame.groupby(["device", "slot", "org"], sort=False).size().reset_index(name="packets")
    return out[out["packets"] >= min_packets].reset_index(drop=True)


def counts(pairs: pd.DataFrame, n_bins: int) -> dict[str, list[int]]:
    """Different organisations per slot, per device."""
    out: dict[str, list[int]] = {}
    for dev, g in pairs.groupby("device", sort=True):
        out[str(dev)] = np.bincount(g["slot"].to_numpy(int), minlength=n_bins).astype(int).tolist()
    return out


def activity_orgs(df_day: pd.DataFrame, day, bin_min: int, n_bins: int,
                  ip_to_device: dict[str, str], exclude: Iterable[str] = ()) -> dict[str, Any] | None:
    """The day record's organisation fields, or None when the data has no hostnames.

    orgs: per slot, the most different organisations of any one device (the person is in use when
    any device is); orgs_devices: the same per device (named by ip_to_device, else by its IP: each
    device can have its own cutoff, Profile.in_use "device_cutoffs"); orgs_version: signature()
    of the lists used; orgs_unknown_share: share of the day's traffic packets without a hostname
    (high: the count cannot see much of the traffic, e.g. calls to bare addresses);
    orgs_hostless / orgs_hostless_devices: traffic packets without a hostname per slot, for the
    busiest device and per named device (calls and games go to bare addresses: Profile.in_use
    "hostless" counts a device as in use from that many, see observed.py); orgs_top: per slot
    ("HH:MM") the TOP_PER_SLOT organisations with the most packets, over all the person's devices,
    also in slots not counted as use (the assistant names them for professionals: what was in use,
    and which apps refreshed in the background)."""
    exclude = list(exclude)
    if df_day.empty:          # an empty day has no organisations (not "unknown")
        return {"orgs": [0] * n_bins, "orgs_devices": {}, "orgs_version": signature(exclude),
                "orgs_unknown_share": None, "orgs_hostless": [0] * n_bins, "orgs_hostless_devices": {},
                "orgs_top": {}}
    pairs = slot_orgs(df_day, day, bin_min, n_bins, exclude, known_ips=ip_to_device)
    if pairs is None:
        return None
    per_dev = counts(pairs, n_bins)
    traffic = df_day.loc[~is_dns(df_day)]
    unknown = float(traffic["ResolvedHost"].isna().mean()) if len(traffic) else None
    hostless = traffic.loc[traffic["ResolvedHost"].isna()]
    host_dev: dict[str, list[int]] = {}
    if len(hostless):
        # by device name: the packets of a phone's WiFi and VPN addresses add up
        frame = pd.DataFrame({"device": device_names(hostless, ip_to_device).to_numpy(),
                              "slot": slot_of(hostless["Timestamp"], day, bin_min, n_bins)})
        for dev, g in frame.groupby("device", sort=True):
            host_dev[str(dev)] = np.bincount(g["slot"].to_numpy(int), minlength=n_bins).astype(int).tolist()

    def busiest(per: dict[str, list[int]]) -> list[int]:
        return np.max(np.array(list(per.values())), axis=0).astype(int).tolist() if per else [0] * n_bins

    return {"orgs": busiest(per_dev),
            "orgs_devices": per_dev,
            "orgs_version": signature(exclude),
            "orgs_unknown_share": round(unknown, 3) if unknown is not None else None,
            "orgs_hostless": busiest(host_dev),
            "orgs_hostless_devices": host_dev,
            "orgs_top": top_per_slot(pairs, bin_min)}


TOP_PER_SLOT = 5


def top_per_slot(pairs: pd.DataFrame, bin_min: int, n: int = TOP_PER_SLOT) -> dict[str, list[list[Any]]]:
    """Per slot ("HH:MM") the n organisations with the most packets, over all devices."""
    if pairs is None or pairs.empty:
        return {}
    per = pairs.groupby(["slot", "org"], sort=False)["packets"].sum().reset_index()
    per = per.sort_values(["slot", "packets", "org"], ascending=[True, False, True])
    out: dict[str, list[list[Any]]] = {}
    for slot, g in per.groupby("slot", sort=True):
        minute = int(slot) * bin_min
        out[f"{minute // 60:02d}:{minute % 60:02d}"] = [[o, int(k)] for o, k in g.head(n)[["org", "packets"]].itertuples(index=False)]
    return out


def per_slot(df_day: pd.DataFrame, day, bin_min: int, n_bins: int,
             exclude: Iterable[str] = ()) -> list[int] | None:
    """Different counted organisations per slot (the busiest device); None without hostnames."""
    out = activity_orgs(df_day, day, bin_min, n_bins, {}, exclude)
    return None if out is None else out["orgs"]


# ── The thesis criteria of real people (opt-in, daily.prepare_day) ─────────────────────────────
# iCloud stays: C7_F8/C9_F8 count uploads to icloud.com on purpose (as the thesis filter keeps cloud
# sync). CDNs and unknown hosts stay: they carry the content of sites, streams and calls.
CRITERIA_KEEP_ORGS = frozenset({"icloud.com", "icloud-content.com"})
_CDN_ORGS = frozenset({"akadns.net", "akamai.net", "akamaiedge.net", "akamaihd.net", "akahost.net",
                       "edgekey.net", "edgesuite.net", "fastly.net", "fastly-edge.com", "fastlylb.net",
                       "cloudfront.net", "azureedge.net", "msedge.net", "trafficmanager.net"})


def is_criteria_background(host: str | None, exclude: frozenset[str] = frozenset()) -> bool:
    """Background of a real phone that should not count in the timing and sleep criteria."""
    h = normalise_host(host)
    if h is None or is_local_name(h):
        return False
    if h in exclude or _SYNC_RE.search(h) or _INFRA_RE.search(h):
        return True
    org = organisation(h)
    if org in CRITERIA_KEEP_ORGS or org in _CDN_ORGS:
        return False
    return org in INFRA_ORGS or org in DEPLOYMENT_ORGS or org in exclude


def criteria_background_mask(df: pd.DataFrame, exclude: Iterable[str] = ()) -> pd.Series:
    """Rows to or from criteria background (DNS rows included), after enrich_with_hostnames."""
    if df is None or df.empty or "ResolvedHost" not in df.columns:
        return pd.Series(False, index=getattr(df, "index", None), dtype=bool)
    ex = _exclusions(exclude)
    hosts = resolved_hosts(df)      # a CDN name counts as the name that pointed to it
    verdict = {h: is_criteria_background(h, ex) for h in pd.unique(hosts.dropna())}
    return hosts.map(verdict).eq(True)
