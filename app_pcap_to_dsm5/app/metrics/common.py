# metrics/common.py


from __future__ import annotations
import os, re, ipaddress, math
from typing import Dict, Any, Tuple, List, Callable

import numpy as np
import pandas as pd
from datetime import datetime

# ──────────────────────────────────────────────────────────────────────────────
# Constants / curated sets used by feature resolvers
# ──────────────────────────────────────────────────────────────────────────────

# XMPP and XMPP over TLS. The thesis also had 443 here ("most chats multiplex on 443"), but 443 is all HTTPS, so
# every web page counted as chat: on the gateway run 150 of about 155 "distinct social" domains a day
# (F1_DistinctSocial) and most of the upstream "chat" rate (C2_F4) were ordinary web traffic
# (profiles/thesis-alignment.md B13). Chat over 443 is found by its domain (SOCIAL_SLDS).
MSG_PORTS = [5222, 5223]

SOCIAL_SLDS = {
    "facebook.com","fbcdn.net","instagram.com","whatsapp.com","snapchat.com",
    "tiktok.com","tiktokcdn.com","twitter.com","x.com","reddit.com","discord.com",
    "discord.gg","telegram.org","signal.org","wechat.com","line.me","vk.com",
    "gmx.com","slack.com","xing.com","skype.com","teams.microsoft.com","yammer.com"
}

STREAMING_SLDS = {
    "googlevideo.com","youtube.com","ytimg.com","netflix.com","nflxvideo.net",
    "primevideo.com","amazonvideo.com","cloudfront.net","disneyplus.com",
    "spotify.com","soundcloud.com","deezer.com","hulu.com",
    # DACH public broadcasters / portals
    "srf.ch","play.srf.ch","zdf.de","ard.de","ardmediathek.de","orf.at","tvthek.orf.at","rtlplus.com"
}

PRODUCTIVITY_SLDS = {
    "notion.so","todoist.com","trello.com","asana.com",
    "microsoft.com","office.com","outlook.com","live.com",
    "google.com","calendar.google.com","docs.google.com",
    "github.com","gitlab.com","bitbucket.org","evernote.com",
    # DACH email/productivity portals
    "gmx.net","web.de","posteo.de","proton.me","tutanota.com"
}

# Correction of the PRODUCTIVITY list (26.10.2026, process/process.md week 7): google.com,
# microsoft.com and live.com host far more than productivity tools (search, logins, ads,
# analytics, WebRTC STUN). Within these shared domains only the hosts below count; the label
# directly left of the domain decides (docs.google.com -> "docs"). The entries
# calendar.google.com / docs.google.com in PRODUCTIVITY_SLDS could never match before, because
# every host is reduced to its last two labels. Measured: a scripted day with no work or study
# block at all had 11 932 "productivity" hits, all from google.com hosts such as www., accounts.,
# news., analytics. and stun.l.google.com.
PRODUCTIVITY_SHARED_HOSTS = {
    "google.com": {"docs", "drive", "mail", "calendar", "meet", "keep", "tasks", "sheets", "slides",
                   "forms", "classroom", "sites", "script", "scholar"},
    # www: the runner's study mix opens www.microsoft.com/.../microsoft-365 as its no-login
    # stand-in for Office (traffic-runner/config/mixes.yaml)
    "microsoft.com": {"teams", "to-do", "www"},
    "live.com": {"outlook", "mail"},
}


# Variant (05.12., profiles/thesis-alignment.md "Site kinds in the criteria"): the caller may add a column with the
# kind of each row's website from the portal's site classification (frontend/backend/cmn_frontend/sites.py: the
# thesis lists, public lists, stored answers of a model). Then a site of kind "social" also counts as a social network
# for F1_DistinctSocial and F2_MeanSocialDurSec (social_site_mask); chat and productivity stay on the thesis lists (the
# evaluation of 05.12. in process/AISiteCategories.md: counted as chat or productivity, the kinds turned C2 the wrong
# way). Without the column (the thesis app, the evaluation's default) nothing changes.
SITE_KIND_COL = "SiteKind"


def _kind_is(df: pd.DataFrame, kind: str) -> pd.Series | bool:
    if df is None or SITE_KIND_COL not in df.columns:
        return False
    return (df[SITE_KIND_COL] == kind).fillna(False).astype(bool)


def social_mask(df: pd.DataFrame) -> pd.Series:
    """Rows to a social or messaging site where people write: SLD in SOCIAL_SLDS (the thesis list). The basis of
    chat_mask; the site kinds do not count here (variant evaluated 05.12., process/AISiteCategories.md: a network's
    video servers counted as chat turned C2 the wrong way)."""
    mask = pd.Series(False, index=df.index)
    if "SLD" in df.columns:
        mask |= df["SLD"].isin(SOCIAL_SLDS)
    return mask


def social_site_mask(df: pd.DataFrame) -> pd.Series:
    """Rows to a social network in the wider sense, for the "how many networks, how long" metrics (F1, F2):
    social_mask, or (variant) a site of kind "social", whose content servers count as well."""
    return social_mask(df) | _kind_is(df, "social")


def productivity_mask(df: pd.DataFrame) -> pd.Series:
    """Rows that count as a productivity-site hit (C2_F6): SLD in PRODUCTIVITY_SLDS, and for the
    shared domains in PRODUCTIVITY_SHARED_HOSTS only their productivity hosts. The site kind "work_study" does not
    count (variant evaluated 05.12.: it cost the SAD persona C2)."""
    if df is None or df.empty or "SLD" not in df.columns:
        return pd.Series(False, index=getattr(df, "index", None), dtype=bool)
    sld = df["SLD"]
    plain = sld.isin(PRODUCTIVITY_SLDS - set(PRODUCTIVITY_SHARED_HOSTS))
    shared = sld.isin(set(PRODUCTIVITY_SHARED_HOSTS))
    if not shared.any() or "ResolvedHost" not in df.columns:
        return plain
    hosts = df.loc[shared, "ResolvedHost"].astype(str).str.lower().str.rstrip(".")
    slds = sld[shared]
    allowed = [
        (h[: -len(s) - 1].rsplit(".", 1)[-1] in PRODUCTIVITY_SHARED_HOSTS[s]) if h.endswith("." + s) else False
        for h, s in zip(hosts, slds)
    ]
    out = plain.copy()
    out.loc[shared] = allowed
    return out


# Machine background (26.10): requests a device sends by itself, without the user. They run
# around the clock (also at night) and would otherwise count as activity in the sleep and
# timing features: a 30-minute quiet period, active minutes, sessions, first activity of the
# day. Measured in the thesis ONU captures (Windows laptop, Android phone) and sent by the
# runner containers as their background traffic (traffic-runner/config/background.yaml).
# Only pure housekeeping hosts: user logins (accounts.google.com, login.live.com) and cloud
# sync (counted on purpose by C7_F8/C9_F8) stay in the data.
BACKGROUND_HOST_PATTERNS = [
    # Windows: update, telemetry, settings, connectivity check (NCSI), time, push (WNS)
    r"(^|\.)update\.microsoft\.com$", r"(^|\.)windowsupdate\.com$",
    r"\.events\.data\.microsoft\.com$", r"^settings-win\.data\.microsoft\.com$",
    r"(^|\.)msftconnecttest\.com$", r"(^|\.)msftncsi\.com$", r"^time\.windows\.com$",
    r"\.notify\.windows\.com$", r"(^|\.)wns\.windows\.com$",
    # Chrome and Android: network time, component updates, Safe Browsing, connectivity check, push (FCM)
    r"^clients\d*\.google\.com$", r"^update\.googleapis\.com$", r"^safebrowsing\.googleapis\.com$",
    r"^sb-ssl\.google\.com$", r"(^|\.)gvt[12]\.com$", r"^connectivitycheck\.(gstatic|android)\.com$",
    r"^mtalk\.google\.com$", r"^android\.clients\.google\.com$", r"^time\.android\.com$",
    # Apple: push, captive-portal check, time
    r"\.push\.apple\.com$", r"^captive\.apple\.com$", r"^time\.apple\.com$",
    # certificate revocation (OCSP/CRL) and time servers
    r"(^|\.)ocsp\.", r"^ocsp\d*\.", r"^crl\d*\.", r"\.o\.lencr\.org$", r"(^|\.)pool\.ntp\.org$",
]
_BACKGROUND_RE = re.compile("|".join(f"(?:{p})" for p in BACKGROUND_HOST_PATTERNS))


def background_mask(df: pd.DataFrame) -> pd.Series:
    """Rows to or from a machine-background host (BACKGROUND_HOST_PATTERNS), DNS rows included.
    Packets whose host is unknown (no DNS answer in the data) cannot be classified and stay."""
    if df is None or df.empty or "ResolvedHost" not in df.columns:
        return pd.Series(False, index=getattr(df, "index", None), dtype=bool)
    hosts = df["ResolvedHost"].dropna().astype(str).str.lower().str.rstrip(".")
    verdict = {h: bool(_BACKGROUND_RE.search(h)) for h in pd.unique(hosts)}
    return hosts.map(verdict).reindex(df.index, fill_value=False).astype(bool)


def drop_background(df: pd.DataFrame) -> pd.DataFrame:
    """The data without machine background, for every feature (after enrich_with_hostnames)."""
    if df is None or df.empty:
        return df
    return df.loc[~background_mask(df)]


FOOD_DELIVERY_SLDS = {
    "ubereats.com","deliveroo.com","just-eat.co.uk","justeat.com",
    "doordash.com","grubhub.com","lieferando.de","takeaway.com",
    "dominos.com","pizza.de","foodpanda.com","wolt.com",
    # DACH variants
    "justeat.ch","just-eat.ch","lieferando.at","lieferando.ch","mjam.at","pizza.ch","pizza.at"
}

DIET_SLDS = {
    "myfitnesspal.com","fitbit.com","loseit.com","yazio.com",
    "cronometer.com","noom.com","lifesum.com","weightwatchers.com","fatsecret.com",
    # DACH tracking portals
    "fddb.info","fatsecret.de"
}

SMART_SCALE_SLDS = {
    "withings.com","garmin.com","renpho.com","tanita.com","xiaomi.com","fitbit.com",
    "beurer.com","omronconnect.com"
}

# For C7/C9 (mental health / crisis / cloud uploads)
MENTAL_HEALTH_SLDS = {
    "psychologytoday.com","mind.org.uk","mentalhealth.gov","betterhelp.com",
    "verywellmind.com","healthline.com","headtohealth.gov.au",
    # DACH resources
    "depression.ch","promente.at","seelsorge.net","psy.ch","psychenet.de"
}
CRISIS_SLDS = {
    "988lifeline.org","samiritans.org","samaritans.org","be-friending.org",
    "telefonseelsorge.de","befrienders.org","crisistextline.org",
    # DACH hotlines
    "telefonseelsorge.at","143.ch","147.ch"
}
THERAPY_SLDS = {
    "psychologytoday.com","zocdoc.com","therapyroute.com","goodtherapy.org",
    # DACH therapy finders / booking
    "therapie.de","psychotherapiesuche.de","psychotherapie.at","psychotherapie.ch","doctolib.de","doctolib.at","doktor.ch"
}
CLOUD_STORAGE_SLDS = {"drive.google.com","dropbox.com","icloud.com","box.com","onedrive.live.com"}

SELF_HARM_FORUM_PATTERNS = [
    r"/r/suicidewatch", r"/r/selfharm", r"/r/depression", r"/suicidewatch", r"/selfharm"
]
SUICIDE_QUERY_PATTERNS = [
    r"painless\+?suicide", r"how\+?to\+?hang", r"end\+?my\+?life", r"overdose\+?mg",
    r"helium\+?suicide", r"jump\+?off\+?bridge", r"suicide\+?methods?"
]

TRACKER_BURST_THRESHOLD = 3  # used by DIET tracker bursts

# ──────────────────────────────────────────────────────────────────────────────
# Tiny network helpers (direction, timing, sessions, circular std)
# ──────────────────────────────────────────────────────────────────────────────

# -------------------- DNS/host enrichment (minimal, safe) --------------------
import pandas as pd
import numpy as np

def _sld(host: str | None) -> str | None:
    """
    Very light eTLD+1 extractor (naïve): 'sub.domain.tld' -> 'domain.tld'.
    If host is already short or invalid, return as-is/None.
    """
    if not host or not isinstance(host, str):
        return None
    parts = host.strip().split(".")
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return host.strip()

# Extension of the thesis lists (25.10.2026, process/process.md week 6): video CDN hosts of
# broadcasters whose videos are not served from their own domain. The host is attributed to the
# service, so every SLD-based list (STREAMING_SLDS, ...) counts it; ResolvedHost keeps the real
# host. Only measured hosts are listed: SRF Play streamed 97 % of its downstream from
# srf-vod-amd.akamaized.net (pilot 23.10, 1 h), which the SLD rule reduced to akamaized.net,
# a CDN that no list contains. Other akamaized.net hosts (scripts, images) are left alone.
SERVICE_HOSTS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"^srf-?vod[a-z0-9-]*\.akamaized\.net$"), "srf.ch"),
]


def _service_sld(host) -> str | None:
    """The service a known CDN host belongs to (SERVICE_HOSTS), else None."""
    if not isinstance(host, str):
        return None
    h = host.strip().lower().rstrip(".")
    for pattern, service in SERVICE_HOSTS:
        if pattern.match(h):
            return service
    return None


def build_dns_map(df: pd.DataFrame) -> dict[str, str]:

    if df is None or df.empty or "IsDNS" not in df.columns:
        return {}

    mapping: dict[str, str] = {}

    # Restrict to DNS answer rows if available
    dns_rows = df[df["IsDNS"] == True].copy()

    # Prefer DNS_ANS_NAME; fall back to DNS_QNAME
    name_col = "DNS_ANS_NAME" if "DNS_ANS_NAME" in dns_rows.columns else None
    if name_col is None or dns_rows[name_col].isna().all():
        name_col = "DNS_QNAME" if "DNS_QNAME" in dns_rows.columns else None
    if name_col is None:
        return {}

    if "DNS_ANS_IPS" not in dns_rows.columns:
        return {}

    for _, r in dns_rows.iterrows():
        name = r.get(name_col)
        if not isinstance(name, str) or not name.strip():
            continue
        ips_raw = r.get("DNS_ANS_IPS")
        if ips_raw is None or (isinstance(ips_raw, float) and np.isnan(ips_raw)):
            continue

        # DNS_ANS_IPS can be "1.2.3.4, 5.6.7.8" or a list
        if isinstance(ips_raw, (list, tuple, set)):
            ips = [str(x).strip() for x in ips_raw if str(x).strip()]
        else:
            ips = [p.strip() for p in str(ips_raw).split(",") if p.strip()]

        for ip in ips:
            # Do not overwrite a previous mapping unless the previous is empty
            if ip and ip not in mapping:
                mapping[ip] = name.strip()

    return mapping


_IP_TOKEN = re.compile(r"^[0-9A-Fa-f:.]+$")


def dns_answers(df: pd.DataFrame) -> pd.DataFrame:
    """One row per (answer time, client, answered IP, name) from the DNS answer rows. The client
    is the answer's destination (resolver -> client); CNAME tokens in DNS_ANS_IPS are dropped."""
    cols = ["Timestamp", "client", "ip", "name"]
    need = {"IsDNS", "Timestamp", "Destination IP", "DNS_ANS_IPS"}
    if df is None or df.empty or not need.issubset(df.columns):
        return pd.DataFrame(columns=cols)
    d = df.loc[(df["IsDNS"] == True) & df["DNS_ANS_IPS"].notna()]
    if d.empty:
        return pd.DataFrame(columns=cols)
    name = d["DNS_ANS_NAME"] if "DNS_ANS_NAME" in d.columns else pd.Series(None, index=d.index)
    if "DNS_QNAME" in d.columns:
        name = name.where(name.notna(), d["DNS_QNAME"])
    a = pd.DataFrame({"Timestamp": pd.to_datetime(d["Timestamp"], errors="coerce"),
                      "client": d["Destination IP"], "name": name,
                      "ip": d["DNS_ANS_IPS"].astype(str).str.split(",")})
    a = a.explode("ip")
    a["ip"] = a["ip"].str.strip()
    a["name"] = a["name"].astype(str).str.strip()
    a = a[a["ip"].str.match(_IP_TOKEN) & a["Timestamp"].notna() & (a["name"] != "") & (a["name"] != "None")]
    return a[cols]


TIMED_CHUNK = 500_000  # packets per merge in _timed_hosts


def _timed_hosts(out: pd.DataFrame, remote: pd.Series, inbound: np.ndarray | None) -> tuple[np.ndarray, np.ndarray]:
    """(row positions, names): per packet the name of the latest DNS answer its client (the
    private side; `inbound` marks server -> client packets) received for the remote IP before
    the packet, only for packets that have one. Shared CDN/Google IPs serve many names, so a
    day-wide IP -> name map labels later traffic with the wrong host (gateway night 27.10:
    clients2.google.com requests counted as google.com, the Windows connectivity check as a
    TikTok host), see process/Deployment.md section 7.12."""
    result = (np.array([], dtype=np.int64), np.array([], dtype=object))
    if "Timestamp" not in out.columns:
        return result
    ans = dns_answers(out)
    if ans.empty:
        return result
    # Only IPs answered with more than one name need the join: for all others it gives the same
    # name as the day-wide map, and skipping them keeps the memory of a 9 M-packet day low.
    names_per_ip = ans.groupby("ip")["name"].nunique()
    ans = ans[ans["ip"].isin(names_per_ip.index[names_per_ip > 1])]
    if ans.empty:
        return result
    is_dns = out["IsDNS"].fillna(False).astype(bool) if "IsDNS" in out.columns else False
    sel = remote.isin(set(ans["ip"])) & ~is_dns
    if not sel.any():
        return result
    # One integer key per (client, IP) pair instead of two string columns: a busy day has
    # ~9 M packets, and string keys per packet would cost GBs in the app container.
    clients = pd.Index(pd.unique(ans["client"].astype(str)))
    ips = pd.Index(pd.unique(ans["ip"]))

    def key(c: pd.Series, i: pd.Series) -> np.ndarray:
        ci, ii = clients.get_indexer(c.astype(str)), ips.get_indexer(i.astype(str))
        return np.where((ci >= 0) & (ii >= 0), ci.astype(np.int64) * len(ips) + ii, -1)

    ans = pd.DataFrame({"Timestamp": ans["Timestamp"].astype("datetime64[ns]").to_numpy(),
                        "key": key(ans["client"], ans["ip"]),
                        "name": ans["name"].to_numpy()}).sort_values("Timestamp", kind="stable")
    # In chunks: the extra memory stays at one chunk (the app container already holds the day).
    rows = np.flatnonzero(sel.to_numpy())
    got_rows, got_names = [], []
    for chunk in np.array_split(rows, max(1, -(-len(rows) // TIMED_CHUNK))):
        src = out["Source IP"].iloc[chunk].to_numpy() if "Source IP" in out.columns else out["Destination IP"].iloc[chunk].to_numpy()
        client = src if inbound is None else np.where(inbound[chunk], out["Destination IP"].iloc[chunk].to_numpy(), src)
        pk = pd.DataFrame({"Timestamp": pd.to_datetime(out["Timestamp"].iloc[chunk], errors="coerce").astype("datetime64[ns]").to_numpy(),
                           "key": key(pd.Series(client), remote.iloc[chunk]), "row": chunk})
        pk = pk[pk["Timestamp"].notna() & (pk["key"] >= 0)].sort_values("Timestamp", kind="stable")
        if pk.empty:
            continue
        m = pd.merge_asof(pk, ans, on="Timestamp", by="key", direction="backward")
        m = m[m["name"].notna()]
        got_rows.append(m["row"].to_numpy())
        got_names.append(m["name"].to_numpy())
    if not got_rows:
        return result
    return np.concatenate(got_rows), np.concatenate(got_names)


def enrich_with_hostnames(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return df

    # Shallow copy: only new columns are added below, so the caller's frame stays unchanged
    # without copying a multi-GB day. A frame that already has ResolvedHost (enriched twice)
    # gets a real copy, since .loc fills that column in place (pandas 2 has no copy-on-write).
    out = df.copy(deep="ResolvedHost" in df.columns)
    if "Destination IP" not in out.columns:
        # Nothing to map; still try to create empty columns to keep callers happy
        if "ResolvedHost" not in out.columns:
            out["ResolvedHost"] = pd.Series([None] * len(out), index=out.index)
        if "SLD" not in out.columns:
            out["SLD"] = pd.Series([None] * len(out), index=out.index)
        return out

    ip2host = build_dns_map(out)
    # Fill ResolvedHost via IP map where available. Look up the remote side of each
    # packet: the destination for outgoing packets, the source for incoming ones
    # (server -> client). Looking up the destination only left every inbound packet
    # without a hostname, so e.g. streaming_inbound_mask never matched.
    # Per client and time first (the latest answer the client got for that IP before the packet,
    # since 27.10); the day-wide first-answer map only where there is none, e.g. for connections
    # opened before the capture or answers seen in another dataset's file.
    if ip2host:
        remote = out["Destination IP"]
        inbound = None
        if "Source IP" in out.columns:
            # distinct addresses of both columns (no concatenated copy of both columns)
            ips = pd.unique(np.concatenate([pd.unique(out["Source IP"].dropna()), pd.unique(out["Destination IP"].dropna())]))
            private = {ip: is_private_ip(ip) for ip in ips}
            src_priv = out["Source IP"].map(private).fillna(False).astype(bool)
            dst_priv = out["Destination IP"].map(private).fillna(False).astype(bool)
            inbound = (dst_priv & ~src_priv).to_numpy()
            remote = remote.where(~inbound, out["Source IP"])
            del src_priv, dst_priv
        rows, names = _timed_hosts(out, remote, inbound)
        if len(rows):
            # Built from codes into one array whose rows point to the few distinct name
            # strings: converting a 5 M-row string column to Python objects cost ~0.5 GB.
            hosts = pd.Index(pd.unique(np.concatenate([np.array(list(ip2host.values()), dtype=object), names])))
            day_code = np.append(hosts.get_indexer(list(ip2host.values())), -1)  # index -1 -> -1
            code = day_code[pd.Index(list(ip2host.keys())).get_indexer(remote)]  # one 8-byte array
            code[rows] = hosts.get_indexer(names)
            table = np.append(hosts.to_numpy(dtype=object), np.nan)  # code -1 -> NaN
            out["ResolvedHost"] = table[code]
        else:
            out["ResolvedHost"] = remote.map(ip2host)
    else:
        out["ResolvedHost"] = None

    # If we still have gaps, optionally fall back to DNS_QNAME/ANS_NAME on DNS rows themselves
    if "ResolvedHost" in out.columns:
        needs_fill = out["ResolvedHost"].isna()
        if needs_fill.any():
            if "DNS_ANS_NAME" in out.columns:
                out.loc[needs_fill & out["DNS_ANS_NAME"].notna(), "ResolvedHost"] = out.loc[
                    needs_fill & out["DNS_ANS_NAME"].notna(), "DNS_ANS_NAME"
                ]
            if "DNS_QNAME" in out.columns:
                needs_fill = out["ResolvedHost"].isna()
                out.loc[needs_fill & out["DNS_QNAME"].notna(), "ResolvedHost"] = out.loc[
                    needs_fill & out["DNS_QNAME"].notna(), "DNS_QNAME"
                ]
    else:
        out["ResolvedHost"] = None

    # Compute SLD from the resolved host (if any); known CDN hosts count for their service
    if "ResolvedHost" in out.columns:
        # once per distinct host (a day has 5 M+ packets but a few thousand hosts)
        out["SLD"] = out["ResolvedHost"].map({h: _sld(h) for h in pd.unique(out["ResolvedHost"].dropna())})
        services = {h: s for h in pd.unique(out["ResolvedHost"].dropna()) if (s := _service_sld(h))}
        if services:
            mapped = out["ResolvedHost"].map(services)
            out["SLD"] = mapped.where(mapped.notna(), out["SLD"])
    else:
        out["SLD"] = None
    return out



def is_private_ip(ip_str: str) -> bool:
    try:
        return ipaddress.ip_address(ip_str).is_private
    except Exception:
        return False

def is_outbound(src: str, dst: str) -> bool:
    return is_private_ip(src) and (not is_private_ip(dst))

def is_inbound(src: str, dst: str) -> bool:
    return (not is_private_ip(src)) and is_private_ip(dst)

# Vectorized forms of the row-wise checks above. A day has millions of rows but only a few
# thousand distinct addresses, so each distinct value is checked once and the result mapped
# back. Same results as df.apply(lambda r: is_outbound(...), axis=1), without building a
# Python object per row (that took several GB and minutes per day).

def private_ip_mask(ips: pd.Series) -> pd.Series:
    """is_private_ip for every row (missing values are not private)."""
    if ips is None or len(ips) == 0:
        return pd.Series(False, index=getattr(ips, "index", None), dtype=bool)
    keys = ips.astype(object).where(ips.notna(), "")
    verdict = {v: is_private_ip(v) for v in pd.unique(keys)}
    return keys.map(verdict).astype(bool)


def outbound_mask(df: pd.DataFrame) -> pd.Series:
    """Rows from a private to a public address (is_outbound per row)."""
    if df is None or df.empty:
        return pd.Series(False, index=getattr(df, "index", None), dtype=bool)
    return private_ip_mask(df["Source IP"]) & ~private_ip_mask(df["Destination IP"])


def inbound_mask(df: pd.DataFrame) -> pd.Series:
    """Rows from a public to a private address (is_inbound per row)."""
    if df is None or df.empty:
        return pd.Series(False, index=getattr(df, "index", None), dtype=bool)
    return ~private_ip_mask(df["Source IP"]) & private_ip_mask(df["Destination IP"])


def dhcp_mask(df: pd.DataFrame, ports: set[int] = frozenset({67, 68, 546, 547})) -> pd.Series:
    """UDP rows with a DHCPv4/v6 port on either side (_is_dhcp_row per row)."""
    if df is None or df.empty or "Protocol" not in df.columns:
        return pd.Series(False, index=getattr(df, "index", None), dtype=bool)
    udp = df["Protocol"].astype(str).str.upper().eq("UDP")
    hit = pd.Series(False, index=df.index)
    for col in ("Source Port", "Destination Port"):
        if col in df.columns:
            hit |= pd.to_numeric(df[col], errors="coerce").isin(sorted(ports))
    return (udp & hit).astype(bool)

def interarrival_seconds(df: pd.DataFrame) -> np.ndarray:
    if df.empty or "Timestamp" not in df.columns:
        return np.array([], dtype=int)
    ts = df["Timestamp"].sort_values().values
    if len(ts) < 2:
        return np.array([], dtype=int)
    return np.diff(ts).astype("timedelta64[s]").astype(int)

def sessions_from_timestamps(df: pd.DataFrame, gap_sec: int = 300) -> List[Tuple[pd.Timestamp, pd.Timestamp]]:
    """Split sorted timestamps into sessions separated by > gap_sec seconds.

    Vectorized (numpy on the timestamp column): the earlier version turned every packet's
    timestamp into a Python object and looped over them, ~1 GB and a minute for a 9 M-row day.
    Same sessions as before; only the Timestamp column is read, so callers need not sort or copy.
    """
    if df.empty or "Timestamp" not in df.columns:
        return []
    times = np.sort(pd.to_datetime(df["Timestamp"]).dropna().to_numpy())
    if times.size == 0:
        return []
    breaks = np.flatnonzero(np.diff(times) > np.timedelta64(int(gap_sec), "s"))
    starts = np.concatenate(([0], breaks + 1))
    ends = np.concatenate((breaks, [times.size - 1]))
    return [(pd.Timestamp(times[s]), pd.Timestamp(times[e])) for s, e in zip(starts, ends)]

def coef_variation(x: np.ndarray | List[float]) -> float | None:
    x = np.asarray(x, dtype=float)
    if x.size < 2:
        return None
    m = float(np.mean(x))
    if m <= 0:
        return None
    s = float(np.std(x, ddof=1))
    return s / m

def circular_std_minutes(timestamps: List[datetime]) -> float | None:
    """Circular SD of times-of-day (in minutes)."""
    if not timestamps or len(timestamps) < 3:
        return None
    mins = np.array([t.hour*60 + t.minute + t.second/60.0 for t in timestamps], dtype=float)
    ang = 2*np.pi*(mins/1440.0)
    C = np.cos(ang).sum(); S = np.sin(ang).sum()
    R = np.sqrt(C**2 + S**2)/len(ang)
    if R <= 0:
        return None
    std_rad = np.sqrt(-2.0*np.log(R))
    return float(std_rad * (1440.0/(2*np.pi)))

def chat_mask(df: pd.DataFrame) -> pd.Series:
    """Heuristic chat subset: social sites (social_mask) OR known messaging ports."""
    mask = social_mask(df)
    if "Destination Port" in df.columns:
        mask |= df["Destination Port"].isin(MSG_PORTS)
    return mask

def streaming_inbound_mask(df: pd.DataFrame) -> pd.Series:
    """Inbound streaming subset (public -> private) on known streaming SLDs."""
    mask = pd.Series(False, index=df.index)
    if "SLD" in df.columns:
        mask |= df["SLD"].isin(STREAMING_SLDS)
    if {"Source IP","Destination IP"}.issubset(df.columns):
        mask &= inbound_mask(df)
    return mask

# ──────────────────────────────────────────────────────────────────────────────
# Single-catalog loader (sheet 'metrics') + row selection
# ──────────────────────────────────────────────────────────────────────────────

def ensure_full_day_minutes(df_time: pd.DataFrame, day, value_col: str, fill_value=0) -> pd.DataFrame:
    day = pd.to_datetime(day).normalize()
    idx = pd.date_range(day, day + pd.Timedelta(days=1), freq="1min", inclusive="left")
    return (df_time.set_index("Timestamp")
                   .reindex(idx, fill_value=fill_value)
                   .rename_axis("Timestamp")
                   .reset_index())


# You may override by env var METRICS_CATALOG_PATH or programmatic call.
_CATALOG_CACHE: Dict[str, pd.DataFrame] = {}
_CATALOG_PATH_OVERRIDE: str | None = None

def set_catalog_path(path: str) -> None:
    """Optional: set absolute/relative path to metrics_catalog.xlsx."""
    global _CATALOG_PATH_OVERRIDE, _CATALOG_CACHE
    _CATALOG_PATH_OVERRIDE = os.path.abspath(path) if path else None
    _CATALOG_CACHE.clear()

def _catalog_path() -> str:
    if _CATALOG_PATH_OVERRIDE:
        return _CATALOG_PATH_OVERRIDE
    env = os.environ.get("METRICS_CATALOG_PATH", "").strip()
    if env:
        return os.path.abspath(env)
    here = os.path.dirname(__file__)
    return os.path.abspath(os.path.join(here, "metrics_catalog.xlsx"))

def _empty_metrics_df() -> pd.DataFrame:
    return pd.DataFrame(columns=[
        "FullID","Criterion","Feature","Label","DistCol","ValueRef",
        "OK_Threshold","HigherIsWorse","Fmt","FormulaLaTeX",
        "LatexNumbersTemplate","ExplanationMD","MissingImpactMD","Notes"
    ])

def _load_catalog_df() -> pd.DataFrame:
    path = _catalog_path()
    if path in _CATALOG_CACHE:
        return _CATALOG_CACHE[path]
    if not os.path.isfile(path):
        df = _empty_metrics_df()
        _CATALOG_CACHE[path] = df
        return df
    try:
        df = pd.read_excel(path, sheet_name="metrics")
    except Exception:
        df = _empty_metrics_df()
    _CATALOG_CACHE[path] = df
    return df


def load_metric_catalog(path: str | None = None) -> pd.DataFrame:
    """
    Back‑compat: return the metrics catalog as a DataFrame.
    If `path` is provided, override the catalog location for this process.
    """
    if path:
        try:
            set_catalog_path(path)
        except Exception:
            pass
    return _load_catalog_df()


def _to_bool(x) -> bool:
    if isinstance(x, bool): return x
    s = str(x).strip().lower()
    return s in {"1","true","yes","y","t"}

def _to_float(x):
    try:
        return float(x)
    except Exception:
        return None

def catalog_rows(criterion_tag: str) -> List[Dict[str, Any]]:
    df = _load_catalog_df()
    if df.empty:
        return []
    ct = str(criterion_tag).strip().upper()
    mask = False
    if "Criterion" in df.columns:
        mask = (df["Criterion"].astype(str).str.upper() == ct)
    if "FullID" in df.columns:
        mask = mask | df["FullID"].astype(str).str.upper().str.startswith(ct + "/")

    sub = df.loc[mask].copy()
    if sub.empty:
        return []

    # Clean & normalize a few columns used in the criterion classes
    for col in ("Label","DistCol","ValueRef","Fmt","FormulaLaTeX","LatexNumbersTemplate",
                "ExplanationMD","MissingImpactMD","Notes"):
        if col in sub.columns:
            sub[col] = sub[col].apply(
                lambda x: (str(x).strip() if isinstance(x, str) and x.strip().lower() != "nan" else None)
            )

    if "OK_Threshold" in sub:
        sub["OK_Threshold"] = sub["OK_Threshold"].apply(_to_float)
    if "HigherIsWorse" in sub:
        sub["HigherIsWorse"] = sub["HigherIsWorse"].apply(_to_bool)

    return sub.to_dict(orient="records")

# ──────────────────────────────────────────────────────────────────────────────
# Formatters used by the UI (Fmt & LatexNumbersTemplate)
# ──────────────────────────────────────────────────────────────────────────────

def fmt_from_template(tpl: str | None) -> Callable[[Any], str]:

    tpl = tpl or "{v}"
    def _fmt(v: Any) -> str:
        if v is None or (isinstance(v, float) and (np.isnan(v) or not np.isfinite(v))):
            return "N/A"
        try:
            return tpl.format(v=v)
        except Exception:
            try:
                return tpl.format(v=float(v))
            except Exception:
                return str(v)
    return _fmt

class _SafeMap(dict):
    def __missing__(self, k):  # missing keys become empty strings
        return ""

def latex_fill_from_template(template: str | None, ctx: Dict[str, Any] | None) -> str | None:
    """Robust templating for LatexNumbersTemplate (no KeyError on missing keys)."""
    if not template:
        return None
    try:
        return template.format_map(_SafeMap(**(ctx or {})))
    except Exception:
        return None

def update_extras_with_value(extras: Dict[str, Any] | None, value: Any) -> Dict[str, Any]:
    out = dict(extras or {})
    out.setdefault("value", value)
    try:
        out.setdefault("value_int", int(round(float(value))))
    except Exception:
        pass
    return out



FUNC_REGISTRY: Dict[str, Callable[..., Tuple[float | None, Dict[str, Any]]]] = {}


_FUNC_CALL_RE = re.compile(r"^\s*FUNC\s*:\s*([A-Za-z0-9_]+)\s*(?:\((.*)\))?\s*$")

def _parse_kwargs_str(s: str) -> dict:
    import ast
    out = {}
    if not s or not s.strip():
        return out
    parts = [p.strip() for p in s.split(",") if p.strip()]
    for p in parts:
        if "=" not in p:
            continue
        k, v = p.split("=", 1)
        k = k.strip()
        v = v.strip()
        try:
            out[k] = ast.literal_eval(v)
        except Exception:
            out[k] = v.strip("'\"")
    return out

def resolve_value(
    value_ref: str,
    df_day: pd.DataFrame,
    today: dict | None,
    aux_ctx: dict | None,
    today_row: dict | None
) -> Tuple[float | None, Dict[str, Any]]:

    if not isinstance(value_ref, str) or ":" not in value_ref:
        return (np.nan, {})

    src, rest = value_ref.split(":", 1)
    src = src.strip().upper()

    try:
        if src == "AUX":
            return ((aux_ctx or {}).get(rest.strip(), np.nan), {})
        if src == "TODAY":
            return ((today or {}).get(rest.strip(), np.nan), {})
        if src == "TR":
            return ((today_row or {}).get(rest.strip(), np.nan), {})
        if src == "CONST":
            return (float(rest.strip()), {})
        if src == "FUNC":
            m = _FUNC_CALL_RE.match(value_ref)
            if not m:
                # bare "FUNC:Name"
                fn = FUNC_REGISTRY.get(rest.strip())
                return fn(df_day, today, aux_ctx, today_row) if fn else (np.nan, {})
            fname = m.group(1).strip()
            kwargs = _parse_kwargs_str(m.group(2) or "")
            fn = FUNC_REGISTRY.get(fname)
            return fn(df_day, today, aux_ctx, today_row, **kwargs) if fn else (np.nan, {})
    except Exception:
        return (np.nan, {})

    return (np.nan, {})

# ──────────────────────────────────────────────────────────────────────────────
# Function resolvers used in the catalog  (C2..C9)
# Each returns: (value, extras: dict)
# ──────────────────────────────────────────────────────────────────────────────

# —— C2: Anhedonia — chat activity / passivity ———————————————

def _fn_chat_session_count(df: pd.DataFrame, *_):
    d = df[chat_mask(df)]
    if d.empty:
        return (np.nan, {})
    sess = sessions_from_timestamps(d, gap_sec=300)
    return (float(len(sess)), {"chat_sessions": len(sess)})

def _fn_median_reply_latency_sec(df: pd.DataFrame, *_):
    req = ["Timestamp","Source IP","Destination IP"]
    if not all(c in df.columns for c in req):
        return (np.nan, {})
    d = df[chat_mask(df)][req].sort_values("Timestamp").copy()
    if d.empty:
        return (np.nan, {})
    d["inb"]  = inbound_mask(d)
    d["outb"] = outbound_mask(d)
    ts = d["Timestamp"].values; inn = d["inb"].values; out = d["outb"].values
    gaps = []
    for i in range(len(d) - 1):
        if inn[i] and out[i + 1]:
            delta = (ts[i + 1] - ts[i]).astype("timedelta64[s]").astype(int)
            if 0 < delta <= 120:
                gaps.append(delta)
    if not gaps:
        return (np.nan, {})
    med = float(np.median(gaps))
    return (med, {"reply_pairs": len(gaps), "reply_median_s": med})

def _fn_mean_upstream_rate_bps(df: pd.DataFrame, *_):
    req = ["Timestamp","Source IP","Destination IP","Length"]
    if not all(c in df.columns for c in req):
        return (np.nan, {})
    chat = df[chat_mask(df)]
    if chat.empty:
        return (np.nan, {})
    sess = sessions_from_timestamps(chat, gap_sec=300)
    rates = []
    for a,b in sess:
        win = chat[(chat["Timestamp"]>=a) & (chat["Timestamp"]<=b)]
        if win.empty:
            continue
        dur = max(1.0, (b-a).total_seconds())
        up_b = win[outbound_mask(win)]["Length"].sum()
        rates.append(float(up_b)/dur)
    return (float(np.mean(rates)) if rates else np.nan, {"sessions_n": len(sess)})

def _fn_passive_active_byte_ratio(df: pd.DataFrame, *_):
    req = ["Source IP","Destination IP","Length"]
    if not all(c in df.columns for c in req):
        return (np.nan, {})
    Bp = float(df.loc[streaming_inbound_mask(df), "Length"].sum())
    chat = df[chat_mask(df)]
    Ba = float(chat.loc[outbound_mask(chat), "Length"].sum()) if not chat.empty else 0.0
    if Ba > 0:
        return (Bp/Ba, {"Bp": int(Bp), "Ba": int(Ba)})
    return (np.inf if Bp > 0 else np.nan, {"Bp": int(Bp), "Ba": int(Ba)})

# —— C3: Appetite/Weight — deliveries / diet / scale ————————————

def _fn_food_delivery_hits_day(df: pd.DataFrame, *_):
    if "SLD" not in df.columns:
        return (np.nan, {})
    rows = df[df["SLD"].isin(FOOD_DELIVERY_SLDS)]
    if rows.empty:
        return (0.0, {"orders_total": 0})
    sess = sessions_from_timestamps(rows, gap_sec=300)
    return (float(len(sess)), {"orders_total": len(sess)})

def _fn_late_night_delivery_ratio(df: pd.DataFrame, *_):
    if "SLD" not in df.columns or "Timestamp" not in df.columns:
        return (np.nan, {})
    rows = df[df["SLD"].isin(FOOD_DELIVERY_SLDS)].copy()
    if rows.empty:
        return (np.nan, {})
    sess = sessions_from_timestamps(rows, gap_sec=300)
    starts = [a for (a, _) in sess]
    if not starts:
        return (np.nan, {})
    night = sum(1 for t in starts if pd.to_datetime(t).hour >= 22 or pd.to_datetime(t).hour < 6)
    return (night/len(starts), {"orders_night": night, "orders_total": len(starts)})

def _fn_mean_inter_order_days_day(df: pd.DataFrame, *_):
    if "SLD" not in df.columns or "Timestamp" not in df.columns:
        return (np.nan, {})
    rows = df[df["SLD"].isin(FOOD_DELIVERY_SLDS)].copy()
    if rows.empty:
        return (np.nan, {})
    sess = sessions_from_timestamps(rows, gap_sec=300)
    if len(sess) < 2:
        return (np.nan, {"orders_in_day": len(sess)})
    starts = sorted([pd.to_datetime(a) for (a,_) in sess])
    diffs_days = np.diff(np.array(starts, dtype="datetime64[s]")).astype("timedelta64[s]").astype(int)/86400.0
    return (float(np.mean(diffs_days)), {"orders_in_day": len(sess)})

def _fn_diet_site_visits_day(df: pd.DataFrame, *_):
    if "SLD" not in df.columns:
        return (np.nan, {})
    n = int(df[df["SLD"].isin(DIET_SLDS)].shape[0])
    return (float(n), {"diet_hits": n})

def _fn_calorie_tracker_burst_count(df: pd.DataFrame, *_ , window_minutes: int = 10):
    if "SLD" not in df.columns or "Timestamp" not in df.columns:
        return (np.nan, {})
    rows = df[df["SLD"].isin(DIET_SLDS)].copy()
    if rows.empty:
        return (0.0, {"burst_windows": 0, "threshold": TRACKER_BURST_THRESHOLD})
    rows["bin"] = pd.to_datetime(rows["Timestamp"]).dt.floor(f"{window_minutes}min")
    counts = rows.groupby(["SLD","bin"]).size().reset_index(name="cnt")
    bursts = int((counts["cnt"] >= TRACKER_BURST_THRESHOLD).sum())
    return (float(bursts), {"burst_windows": bursts, "threshold": TRACKER_BURST_THRESHOLD})

def _fn_smart_scale_upload_events(df: pd.DataFrame, *_):
    if "SLD" not in df.columns or "Timestamp" not in df.columns:
        return (np.nan, {})
    rows = df[df["SLD"].isin(SMART_SCALE_SLDS)].copy()
    if {"Source IP","Destination IP"}.issubset(rows.columns):
        rows = rows[outbound_mask(rows)]
    if rows.empty:
        return (0.0, {"uploads": 0})
    sess = sessions_from_timestamps(rows, gap_sec=600)
    return (float(len(sess)), {"uploads": len(sess)})

def _fn_weigh_in_time_var_min_day(df: pd.DataFrame, *_):
    if "SLD" not in df.columns or "Timestamp" not in df.columns:
        return (np.nan, {})
    rows = df[df["SLD"].isin(SMART_SCALE_SLDS)].copy()
    tlist = pd.to_datetime(rows["Timestamp"]).tolist()
    if len(tlist) < 3:
        return (np.nan, {"n_events": len(tlist)})
    val = circular_std_minutes(tlist)
    return (float(val) if val is not None else np.nan, {"n_events": len(tlist)})

# —— C4: Sleep — onset/wake/fragmentation/day-idle —————————————

def _minutes_from_2200(ts: pd.Timestamp) -> float:
    anchor = ts.normalize() + pd.Timedelta(hours=22)
    if ts < anchor:
        # times after midnight belong to the next day relative to 22:00 anchor
        return (ts + pd.Timedelta(days=1) - anchor).total_seconds()/60.0
    return (ts - anchor).total_seconds()/60.0

# The night for sleep onset and wake (C4_F1, C4_F2) runs from 22:00 of the day before to 12:00 of the day.
# The thesis looked only at hours 22-04 of the same calendar day: after a night with traffic every few
# minutes its first pause of 30 minutes ran from 04:59 to the first packet after 22:00 of the same day, so the
# "wake" was the evening (about 1080 min after 04:00, profiles/thesis-alignment.md B3).
NIGHT_FROM_HOUR = 22      # of the day before (aux_ctx["prev_evening"], when the caller has that day)
NIGHT_TO_HOUR = 12        # of the day itself
NIGHT_CORE = (0, 6)       # the quiet period has to overlap 00:00-06:00, so an evening or midday pause is no night


def prev_evening(df_prev: pd.DataFrame | None) -> pd.DataFrame | None:
    """The rows of the day before from NIGHT_FROM_HOUR on, which is all the night window needs of it."""
    if df_prev is None or "Timestamp" not in df_prev.columns:
        return None
    ts = pd.to_datetime(df_prev["Timestamp"], errors="coerce")
    return df_prev.loc[ts.dt.hour >= NIGHT_FROM_HOUR]


def find_night_idle_gap(df: pd.DataFrame, min_gap_min: int = 30, day=None,
                        prev: pd.DataFrame | None = None):
    """Return (onset_ts, wake_ts, gap_minutes) of the night's quiet period, or (None, None, None).

    The quiet period is the longest pause of at least `min_gap_min` between two packets from 22:00 of the
    day before to 12:00 of `day` (the first packet after 12:00 can still end it) that overlaps 00:00-06:00.
    `df` holds the day's rows, `prev` the day before's rows from 22:00 (prev_evening). Without `prev` the
    window starts at 00:00. A pause from the start of the window has no onset (None): the devices were
    already quiet at 22:00 the day before, or at 00:00 when the day before is not known."""
    if df is None or "Timestamp" not in df.columns:
        return None, None, None
    ts = pd.to_datetime(df["Timestamp"], errors="coerce").dropna()
    if day is None:
        if ts.empty:
            return None, None, None
        day = ts.min()
    day = pd.Timestamp(day).normalize()
    start = day - pd.Timedelta(hours=24 - NIGHT_FROM_HOUR) if prev is not None else day
    end = day + pd.Timedelta(hours=NIGHT_TO_HOUR)
    if prev is not None and "Timestamp" in prev.columns:
        ts = pd.concat([pd.to_datetime(prev["Timestamp"], errors="coerce").dropna(), ts])
    ts = ts.sort_values()
    # vectorised (a busy day has millions of packets; review of PR 74): the pause before each point, from the
    # point before it or from the window's start
    points = pd.concat([ts[(ts >= start) & (ts < end)], ts[ts >= end].iloc[:1]])
    if points.empty:
        return None, None, None
    # in nanoseconds whatever the unit of the column: the ingest's Parquet files hold microseconds
    ns = points.astype("datetime64[ns]").astype("int64").to_numpy()
    onsets = np.concatenate(([pd.Timestamp(start).value], ns[:-1]))
    gaps = (ns - onsets) / 1e9 / 60.0
    ok = (gaps >= float(min_gap_min)) & (ns > (day + pd.Timedelta(hours=NIGHT_CORE[0])).value)
    ok[1:] &= ns[:-1] < (day + pd.Timedelta(hours=NIGHT_CORE[1])).value      # the first pause has no onset
    if not ok.any():
        return None, None, None
    i = int(np.argmax(np.where(ok, gaps, -np.inf)))                           # the first of equal pauses
    return (None if i == 0 else points.iloc[i - 1]), points.iloc[i], float(gaps[i])


def longest_inactivity_hours(df: pd.DataFrame, day=None, prev: pd.DataFrame | None = None) -> float:
    """Longest pause between two packets, in hours (C1 LongestInactivityHours, the basis of C4_F4).

    The thesis took it within the calendar day, so a quiet night was cut at midnight: the pause from the
    evening's last packet to 00:00 was lost, and a night without any packet before 00:00 started only there
    (profiles/thesis-alignment.md B14). With `prev` (the day before's rows from 22:00, prev_evening) the pauses
    run from 22:00 of the day before, as the night window of C4_F1/C4_F2 does: from that evening's last packet,
    or from 22:00 when the devices were already quiet then. With `day` but without `prev` (the day before is not
    known: a person's first day, a day after an outage) they run from 00:00 of `day`, as that night window does then;
    the calendar-day value (the thesis', without `day` and `prev`) would put 2 to 4 h next to 8 h nights in one
    history (review of PR 76). A pause after the day's last packet never counts: the night after belongs to the next day."""
    if df is None or "Timestamp" not in df.columns:
        return np.nan
    ts = pd.to_datetime(df["Timestamp"], errors="coerce").dropna()
    if prev is not None:
        if day is None:
            day = ts.min() if not ts.empty else None
        if day is not None:
            start = pd.Timestamp(day).normalize() - pd.Timedelta(hours=24 - NIGHT_FROM_HOUR)
            before = pd.to_datetime(prev["Timestamp"], errors="coerce").dropna() if "Timestamp" in prev.columns else ts.iloc[:0]
            ts = pd.concat([pd.Series([start]), before[before >= start], ts], ignore_index=True)
    elif day is not None:
        ts = pd.concat([pd.Series([pd.Timestamp(day).normalize()]), ts], ignore_index=True)
    ts = ts.sort_values()
    if ts.shape[0] < 2:
        return np.nan
    gaps_s = np.diff(ts.values).astype("timedelta64[s]").astype(int)
    return float(np.max(gaps_s) / 3600.0) if gaps_s.size else np.nan


def wake_after_0400_min(wake: pd.Timestamp, day=None) -> float:
    """Minutes from 04:00 of the day to the wake (0 before 04:00)."""
    day = pd.Timestamp(day if day is not None else wake).normalize()
    delta = (wake - (day + pd.Timedelta(hours=4))).total_seconds() / 60.0
    return float(delta) if delta > 0 else 0.0


def _night_args(today: dict | None, aux_ctx: dict | None):
    return (today or {}).get("Date"), prev_evening((aux_ctx or {}).get("prev_evening"))


def _fn_sleep_onset_delay_from_2200_min(df: pd.DataFrame, today: dict | None = None, aux_ctx: dict | None = None, *_):
    day, prev = _night_args(today, aux_ctx)
    onset, wake, gap_m = find_night_idle_gap(df, 30, day, prev)
    if onset is None:
        return (np.nan, {})
    return (_minutes_from_2200(onset), {"onset_hhmm": f"{onset.hour:02d}:{onset.minute:02d}", "gap_minutes": int(gap_m) if gap_m else None})

def _fn_wake_after_0400_min(df: pd.DataFrame, today: dict | None = None, aux_ctx: dict | None = None, *_):
    day, prev = _night_args(today, aux_ctx)
    onset, wake, gap_m = find_night_idle_gap(df, 30, day, prev)
    if wake is None:
        return (np.nan, {})
    return (wake_after_0400_min(wake, day), {"wake_hhmm": f"{wake.hour:02d}:{wake.minute:02d}"})

def _fn_onset_time_var_14d_min(df: pd.DataFrame, __, aux_ctx: dict | None, ___, *_):
    """Needs ALL_DAILY['C4_F1_OnsetLocalMin'] (optional). Returns NaN if not present."""
    ALL = (aux_ctx or {}).get("ALL_DAILY")
    if ALL is None or ALL.empty or "C4_F1_OnsetLocalMin" not in ALL.columns:
        return (np.nan, {})
    hist = pd.to_numeric(ALL["C4_F1_OnsetLocalMin"], errors="coerce").dropna().tail(14).to_numpy()
    if hist.size < 3:
        return (np.nan, {})
    mins = np.asarray(hist, dtype=float)
    ang = 2*np.pi*(mins/1440.0); C = np.cos(ang).sum(); S = np.sin(ang).sum()
    R = np.sqrt(C**2 + S**2)/len(ang)
    if R <= 0:
        return (np.nan, {})
    std_min = float(np.sqrt(-2.0*np.log(R)) * (1440.0/(2*np.pi)))
    return (std_min, {})

def _fn_sleep_duration_zabs_30d(df: pd.DataFrame, today: dict | None, aux_ctx: dict | None, *_):
    L_today = (today or {}).get("LongestInactivityHours")
    ALL = (aux_ctx or {}).get("ALL_DAILY")
    if L_today is None or ALL is None or ALL.empty or "LongestInactivityHours" not in ALL.columns:
        return (np.nan, {})
    hist = pd.to_numeric(ALL["LongestInactivityHours"], errors="coerce").dropna().tail(30).to_numpy()
    if hist.size < 7:
        return (np.nan, {})
    mu = float(np.mean(hist)); sd = float(np.std(hist, ddof=1))
    if not np.isfinite(sd) or sd <= 0:
        return (np.nan, {})
    return (abs((float(L_today) - mu)/sd), {})

def _fn_nocturnal_micro_session_count_0106(df: pd.DataFrame, *_):
    if df.empty or "Timestamp" not in df.columns:
        return (np.nan, {})
    night = df[df["Timestamp"].dt.hour.isin([1,2,3,4,5,6])]
    if night.empty:
        return (0.0, {})
    sess = sessions_from_timestamps(night, gap_sec=300)
    durations = [(b-a).total_seconds()/60.0 for a,b in sess]
    count = sum(1 for m in durations if m <= 5.0)
    return (float(count), {"micro_sessions": int(count)})

def _fn_mean_inter_awak_gap_min_0106(df: pd.DataFrame, *_):
    night = df[df["Timestamp"].dt.hour.isin([1,2,3,4,5,6])]
    if night.empty:
        return (np.nan, {})
    sess = sessions_from_timestamps(night, gap_sec=300)
    if len(sess) < 2:
        return (np.nan, {})
    gaps = [(sess[i+1][0] - sess[i][1]).total_seconds()/60.0 for i in range(len(sess)-1)]
    gaps = [g for g in gaps if g >= 0]
    return (float(np.mean(gaps)) if gaps else np.nan, {})

def _fn_daytime_idle_ratio_0818(df: pd.DataFrame, *_):
    if df.empty or "Timestamp" not in df.columns:
        return (np.nan, {})
    per_min = df.set_index("Timestamp").assign(cnt=1)["cnt"].resample("1Min").sum()
    day = per_min[per_min.index.hour.isin(range(8,18))]
    if day.empty:
        return (np.nan, {})
    idle = int((day == 0).sum())
    return (idle/float(len(day)), {"idle_day_minutes": idle, "total_day_minutes": int(len(day))})

def _fn_night_day_traffic_ratio_bytes(df: pd.DataFrame, *_):
    if df.empty or "Timestamp" not in df.columns:
        return (np.nan, {})
    has_len = "Length" in df.columns
    d = df.copy()
    d["bucket"] = d["Timestamp"].dt.hour.apply(lambda h: "night" if h in [0,1,2,3,4,5] else ("day" if 6 <= h < 22 else "ignore"))
    dn = d[d["bucket"]=="night"]; dd = d[d["bucket"]=="day"]
    if has_len:
        bn = float(dn["Length"].sum()); bd = float(dd["Length"].sum())
    else:
        bn = float(len(dn)); bd = float(len(dd))
    if bd <= 0 and bn <= 0: return (np.nan, {})
    if bd <= 0: return (np.inf, {"bytes_night": int(bn), "bytes_day": 0})
    return (bn/bd, {"bytes_night": int(bn), "bytes_day": int(bd)})

# —— C5: Psychomotor — DHCP, dwell, typing, session burstiness ————————

_DHCP_PORTS_V4 = {67, 68}; _DHCP_PORTS_V6 = {546, 547}

def _is_dhcp_row(row) -> bool:
    try:
        if str(row.get("Protocol","")).upper() != "UDP":
            return False
        ports = set()
        sp = row.get("Source Port", None); dp = row.get("Destination Port", None)
        if pd.notna(sp): ports.add(int(sp))
        if pd.notna(dp): ports.add(int(dp))
        return len(ports & (_DHCP_PORTS_V4 | _DHCP_PORTS_V6)) > 0
    except Exception:
        return False

def _fn_dhcp_reassoc_per_hour(df: pd.DataFrame, *_):
    if df.empty or "Timestamp" not in df.columns:
        return (np.nan, {})
    d = df.loc[dhcp_mask(df)].sort_values("Timestamp")
    events_total = int(d.shape[0])
    if df["Timestamp"].notna().any():
        span_h = (df["Timestamp"].max() - df["Timestamp"].min()).total_seconds()/3600.0
        hours_considered = float(min(24.0, max(1.0, span_h)))
    else:
        hours_considered = 24.0
    val = float(events_total / hours_considered) if hours_considered > 0 else np.nan
    return (val, {"events_total": events_total, "hours_considered": hours_considered})

def _fn_mean_wifi_dwell_minutes(df: pd.DataFrame, *_):
    d = df.loc[dhcp_mask(df)].sort_values("Timestamp")
    n = int(d.shape[0])
    if n < 2:
        return (np.nan, {})
    gaps_min = (d["Timestamp"].diff().dt.total_seconds().dropna()/60.0).to_numpy()
    return (float(np.mean(gaps_min)) if gaps_min.size else np.nan, {"n_events": n})

def _chat_outbound_timestamps(df: pd.DataFrame) -> pd.Series:
    if df.empty or "Timestamp" not in df.columns:
        return pd.Series([], dtype="datetime64[ns]")
    m = chat_mask(df)
    chat = df.loc[m]
    if chat.empty or (not {"Source IP","Destination IP"}.issubset(chat.columns)):
        return pd.Series([], dtype="datetime64[ns]")
    chat = chat.loc[outbound_mask(chat)]
    return chat["Timestamp"].sort_values()

def _fn_median_iks_sec(df: pd.DataFrame, *_):
    ts = _chat_outbound_timestamps(df)
    if ts.empty:
        return (np.nan, {})
    gaps = ts.diff().dt.total_seconds().dropna()
    gaps = gaps[(gaps > 0) & (gaps <= 3.0)]
    if gaps.empty:
        return (np.nan, {})
    return (float(gaps.median()), {"n_gaps": int(gaps.shape[0])})

def _fn_iks_std_sec(df: pd.DataFrame, *_):
    ts = _chat_outbound_timestamps(df)
    if ts.empty:
        return (np.nan, {})
    gaps = ts.diff().dt.total_seconds().dropna()
    gaps = gaps[(gaps > 0) & (gaps <= 3.0)]
    if gaps.shape[0] < 3:
        return (np.nan, {})
    return (float(gaps.std(ddof=1)), {"n_gaps": int(gaps.shape[0])})

def _session_durations_sec(df: pd.DataFrame, gap_sec: int = 300) -> np.ndarray:
    if df.empty or "Timestamp" not in df.columns:
        return np.array([], dtype=float)
    sess = sessions_from_timestamps(df.sort_values("Timestamp"), gap_sec=gap_sec)
    if not sess:
        return np.array([], dtype=float)
    return np.array([(b - a).total_seconds() for a, b in sess], dtype=float)

def _fn_sub30s_session_count(df: pd.DataFrame, *_):
    L = _session_durations_sec(df, gap_sec=300)
    if L.size == 0:
        return (0.0, {"n_sessions_short": 0, "n_sessions_total": 0})
    n_short = int((L < 30.0).sum())
    return (float(n_short), {"n_sessions_short": n_short, "n_sessions_total": int(L.size)})

def _fn_session_fano(df: pd.DataFrame, *_):
    L = _session_durations_sec(df, gap_sec=300)
    if L.size < 3:
        return (np.nan, {})
    meanL = float(np.mean(L))
    if meanL <= 0:
        return (np.nan, {})
    varL = float(np.var(L, ddof=0))
    return (varL/meanL, {"mean_len_sec": meanL, "var_len_sec": varL, "n_sessions": int(L.size)})

# —— C6: Fatigue — optional per-day resolvers (when not pulled from TODAY) ———

def _fn_upstream_bps_per_active_hour(df: pd.DataFrame, *_):
    req = {"Timestamp","Source IP","Destination IP","Length"}
    if not req.issubset(df.columns):
        return (np.nan, {})
    up_mask = outbound_mask(df)
    up_bytes = float(df.loc[up_mask, "Length"].sum())
    per_min = df.set_index("Timestamp").assign(cnt=1)["cnt"].resample("1Min").sum()
    per_h = per_min.resample("1h").sum()
    n_active_h = int((per_h > 0).sum())
    if n_active_h <= 0:
        return (np.nan, {})
    return (up_bytes/(n_active_h*3600.0), {"up_bytes": int(up_bytes), "active_hours": n_active_h})

def _fn_post_chat_count(df: pd.DataFrame, *_):
    if not {"Timestamp","Source IP","Destination IP","Length"}.issubset(df.columns):
        return (np.nan, {})
    up_mask = outbound_mask(df)
    small = (df["Length"].fillna(0) <= 300)
    msgp = df["Destination Port"].isin(MSG_PORTS) if "Destination Port" in df.columns else False
    sldp = social_mask(df)
    mask = (up_mask & small & (msgp | sldp))
    return (float(int(mask.sum())), {})

def _fn_median_inter_req_sec(df: pd.DataFrame, *_):
    if not {"Timestamp","Source IP","Destination IP","Length"}.issubset(df.columns):
        return (np.nan, {})
    up_mask = outbound_mask(df)
    small = (df["Length"].fillna(0) <= 300)
    req_ts = df.loc[up_mask & small, "Timestamp"].sort_values()
    if req_ts.shape[0] < 2:
        return (np.nan, {})
    diffs = np.diff(req_ts.values).astype("timedelta64[s]").astype(int)
    return (float(np.median(diffs)), {"n_gaps": int(len(diffs))})

def _fn_inter_req_fano(df: pd.DataFrame, *_):
    if not {"Timestamp","Source IP","Destination IP","Length"}.issubset(df.columns):
        return (np.nan, {})
    up_mask = outbound_mask(df)
    small = (df["Length"].fillna(0) <= 300)
    req_ts = df.loc[up_mask & small, "Timestamp"].sort_values()
    if req_ts.shape[0] < 3:
        return (np.nan, {})
    diffs = np.diff(req_ts.values).astype("timedelta64[s]").astype(int).astype(float)
    mu = float(np.mean(diffs))
    if mu <= 0:
        return (np.nan, {})
    return (float(np.var(diffs)/mu), {"n_gaps": int(len(diffs))})

def _fn_first_activity_min(df: pd.DataFrame, *_):
    if df.empty or "Timestamp" not in df.columns:
        return (np.nan, {})
    ts = df[df["Timestamp"].dt.hour >= 4]["Timestamp"]
    if ts.empty:
        return (np.nan, {})
    t0 = ts.min()
    return (float(t0.hour*60 + t0.minute + t0.second/60.0), {"first_hhmm": f"{t0.hour:02d}:{t0.minute:02d}"})

# Generic: delta from median of ALL_DAILY[col]
def _fn_delta_from_median(df, today, aux_ctx, today_row, *, col: str, window: int = 28, **_):
    ALL = (aux_ctx or {}).get("ALL_DAILY")
    if ALL is None or ALL.empty or "Date" not in ALL.columns or col not in ALL.columns:
        return (np.nan, {"col": col, "window": window})
    # today date
    if isinstance(today, dict) and "Date" in today:
        today_date = pd.to_datetime(today["Date"]).normalize()
    else:
        today_date = pd.to_datetime(df["Timestamp"].iloc[0]).normalize() if len(df) else pd.NaT
    if pd.isna(today_date):
        return (np.nan, {"col": col, "window": window})
    ALL = ALL.copy()
    ALL["Date"] = pd.to_datetime(ALL["Date"]).dt.normalize()
    prev = ALL[(ALL["Date"] < today_date)].tail(window)
    prev_med = float(prev[col].median()) if (not prev.empty and prev[col].notna().any()) else np.nan
    trow = ALL[ALL["Date"] == today_date]
    today_val = float(trow[col].iloc[-1]) if (not trow.empty and pd.notna(trow[col].iloc[-1])) else np.nan
    delta = (today_val - prev_med) if (np.isfinite(today_val) and np.isfinite(prev_med)) else np.nan
    return (delta, {"baseline_median": prev_med, "today_val": today_val, "window": window})

# —— C7: Worthlessness / guilt — visits, search ratio, posting share ———————

def _fn_mental_health_site_visits_day(df: pd.DataFrame, *_):
    if "SLD" not in df.columns:
        return (np.nan, {})
    n = int(df[df["SLD"].isin(MENTAL_HEALTH_SLDS)].shape[0])
    return (float(n), {"mh_hits": n})

def _extract_queries_series(df: pd.DataFrame) -> pd.Series:
    """Best-effort source of plaintext queries from DNS_QNAME / DNS_ANS_NAME / URL."""
    if "DNS_QNAME" in df.columns and df["DNS_QNAME"].notna().any():
        return df["DNS_QNAME"].dropna().astype(str)
    if "DNS_ANS_NAME" in df.columns and df["DNS_ANS_NAME"].notna().any():
        return df["DNS_ANS_NAME"].dropna().astype(str)
    if "URL" in df.columns and df["URL"].notna().any():
        return df["URL"].dropna().astype(str)
    return pd.Series([], dtype=str)

def _fn_negative_self_search_ratio(df: pd.DataFrame, *_):
    q = _extract_queries_series(df)
    if q.empty:
        return (np.nan, {})
    patt = re.compile(r"(am\+?i\+?(?:worthless|useless|a\+?burden)|i\+?hate\+?myself|why\+?am\+?i\+?useless)", re.I)
    neg = int(q.str.contains(patt).sum())
    total = int(q.shape[0])
    return (neg/total if total else np.nan, {"neg": neg, "total": total})

def _fn_social_outgoing_share_upstream(df: pd.DataFrame, *_):
    if "SLD" not in df.columns:
        return (np.nan, {})
    soc = df[social_mask(df)]
    if soc.empty:
        return (np.nan, {})
    if {"Source IP","Destination IP","Length"}.issubset(soc.columns):
        up = float(soc.loc[outbound_mask(soc), "Length"].sum())
        down = float(soc.loc[inbound_mask(soc), "Length"].sum())
    else:
        up = float(len(soc)); down = 0.0
    den = up + down
    return (up/den if den > 0 else np.nan, {"bytes_up": int(up), "bytes_down": int(down)})

def _fn_account_delete_unsubscribe_count(df: pd.DataFrame, *_):
    # Works only if URL/Path columns exist; otherwise returns 0/NaN gracefully.
    col = None
    for c in ("URL","HTTP_Path","Path"):
        if c in df.columns:
            col = c; break
    if not col:
        return (np.nan, {})
    patt = re.compile(r"(delete[_-]?account|unsubscribe)", re.I)
    n = int(df[col].dropna().astype(str).str.contains(patt).sum())
    return (float(n), {"events": n})

def _fn_settings_privacy_dwell_sec(df: pd.DataFrame, *_):
    # Requires per-flow timing; if unavailable, fall back to 0
    if "URL" not in df.columns:
        return (np.nan, {})
    if "FlowDurationSec" in df.columns:
        mask = df["URL"].astype(str).str.contains(r"/(settings|privacy)", case=False, regex=True)
        sec = float(df.loc[mask, "FlowDurationSec"].sum())
        return (sec, {"flows": int(mask.sum())})
    return (np.nan, {})

def _fn_cloud_upload_bytes_today(df: pd.DataFrame, *_):
    if "SLD" not in df.columns:
        return (np.nan, {})
    rows = df[df["SLD"].isin(CLOUD_STORAGE_SLDS)]
    if rows.empty:
        return (0.0, {"up_bytes": 0})
    if {"Source IP","Destination IP","Length"}.issubset(rows.columns):
        up = rows.loc[outbound_mask(rows), "Length"].sum()
        return (float(up), {"up_bytes": int(up)})
    # Fall back to counts if byte lengths are missing
    return (float(len(rows)), {"events": int(len(rows))})

# —— C8: Concentration — burstiness, dwell, notifications ————————————————

def _fn_dns_burst_rate_per_hour(df: pd.DataFrame, *_):
    if "SLD" not in df.columns or "Timestamp" not in df.columns:
        return (np.nan, {})
    d = df[["Timestamp","SLD"]].dropna()
    if d.empty:
        return (np.nan, {})
    # Sliding window via 60s bins (approximation): count bins with >=3 distinct SLDs
    d["bin"] = pd.to_datetime(d["Timestamp"]).dt.floor("60s")
    by = d.groupby("bin")["SLD"].nunique()
    bursts = int((by >= 3).sum())
    # normalize per hour of observed data
    span_h = max(1.0, (d["bin"].max() - d["bin"].min()).total_seconds()/3600.0)
    return (bursts/span_h, {"bursts": bursts, "hours": span_h})

def _fn_notification_micro_sessions_count(df: pd.DataFrame, *_):
    """
    Count '<30s, 2-step' sessions likely triggered by notifications:
      inbound burst (push) followed by immediate short outbound fetch.
    We approximate by sessions <30s with at least one inbound then outbound packet.
    """
    if "Timestamp" not in df.columns or not {"Source IP","Destination IP"}.issubset(df.columns):
        return (np.nan, {})
    sess = sessions_from_timestamps(df, gap_sec=120)  # tighter gap for tiny peeks
    count = 0
    for a,b in sess:
        dur = (b-a).total_seconds()
        if dur >= 30: 
            continue
        win = df[(df["Timestamp"]>=a) & (df["Timestamp"]<=b)]
        if win.empty:
            continue
        has_in = bool(inbound_mask(win).any())
        has_out= bool(outbound_mask(win).any())
        if has_in and has_out:
            count += 1
    return (float(count), {"micro_sessions": count})

def _fn_repeated_query_ratio_60m(df: pd.DataFrame, *_):
    q = _extract_queries_series(df)
    if q.empty:
        return (np.nan, {})
    # Within-day proxy: exact repeats / total
    total = int(q.shape[0])
    uniq  = int(q.nunique())
    rep = max(0, total - uniq)
    return (rep/total if total else np.nan, {"repeats": rep, "total": total})

# —— C9: Suicidal ideation — crisis / method / night spikes ——————————————

def _fn_crisis_line_hits(df: pd.DataFrame, *_):
    if "SLD" not in df.columns:
        return (np.nan, {})
    n = int(df[df["SLD"].isin(CRISIS_SLDS)].shape[0])
    return (float(n), {"crisis_hits": n})

def _fn_suicide_method_query_ratio(df: pd.DataFrame, *_):
    q = _extract_queries_series(df)
    if q.empty:
        return (np.nan, {})
    patt = re.compile("|".join(SUICIDE_QUERY_PATTERNS), re.I)
    hits = int(q.str.contains(patt).sum())
    total = int(q.shape[0])
    return (hits/total if total else np.nan, {"hits": hits, "total": total})

def _fn_self_harm_forum_visits(df: pd.DataFrame, *_):
    # Needs page addresses (URL). Without them it is not available, as the other two forum metrics: the hostname
    # says nothing about the page. Until 01.12.2026 it then counted every reddit.com packet, also Reddit's ad
    # tracker on other sites and ordinary browsing.
    if "URL" not in df.columns:
        return (np.nan, {})
    patt = re.compile("|".join(SELF_HARM_FORUM_PATTERNS), re.I)
    n = int(df["URL"].dropna().astype(str).str.contains(patt).sum())
    return (float(n), {"visits": n})

def _fn_self_harm_forum_up_bytes(df: pd.DataFrame, *_):
    if "URL" not in df.columns or not {"Source IP","Destination IP","Length"}.issubset(df.columns):
        return (np.nan, {})
    mask = df["URL"].astype(str).str.contains("|".join(SELF_HARM_FORUM_PATTERNS), case=False, regex=True)
    rows = df.loc[mask]
    if rows.empty:
        return (0.0, {})
    up = rows.loc[outbound_mask(rows), "Length"].sum()
    return (float(up), {"up_bytes": int(up)})

def _fn_self_harm_forum_mean_session_len_sec(df: pd.DataFrame, *_):
    if "URL" not in df.columns or "Timestamp" not in df.columns:
        return (np.nan, {})
    rows = df[df["URL"].astype(str).str.contains("|".join(SELF_HARM_FORUM_PATTERNS), case=False, regex=True)]
    if rows.empty:
        return (np.nan, {})
    L = _session_durations_sec(rows, gap_sec=300)
    return (float(np.mean(L)) if L.size else np.nan, {"n_sessions": int(L.size)})

def _fn_will_insurance_downloads(df: pd.DataFrame, *_):
    if "URL" not in df.columns:
        return (np.nan, {})
    patt = re.compile(r"(estate|last-?will|testament|insurance).*\.pdf", re.I)
    n = int(df["URL"].dropna().astype(str).str.contains(patt).sum())
    return (float(n), {"downloads": n})

def _fn_cloud_backup_up_bytes_today(df: pd.DataFrame, *_):
    # Same as cloud uploads but kept separate for C9 wording if you prefer
    return _fn_cloud_upload_bytes_today(df, *_)

def _fn_account_deletion_requests(df: pd.DataFrame, *_):
    return _fn_account_delete_unsubscribe_count(df, *_)

def _fn_night_suicide_query_bursts(df: pd.DataFrame, *_):
    if "Timestamp" not in df.columns:
        return (np.nan, {})
    q = _extract_queries_series(df)
    if q.empty:
        return (np.nan, {})
    d = pd.DataFrame({"ts": pd.to_datetime(df["Timestamp"]), "q": q})
    night = d[d["ts"].dt.hour.isin([0,1,2,3,4,5])]
    if night.empty:
        return (0.0, {})
    night["bin"] = night["ts"].dt.floor("60s")
    patt = re.compile("|".join(SUICIDE_QUERY_PATTERNS), re.I)
    grp = night.groupby("bin")["q"].apply(lambda s: int(s.astype(str).str.contains(patt).sum()))
    bursts = int((grp >= 2).sum())
    return (float(bursts), {"bursts": bursts})

def _fn_night_negative_search_ratio(df: pd.DataFrame, *_):
    if "Timestamp" not in df.columns:
        return (np.nan, {})
    q = _extract_queries_series(df)
    if q.empty:
        return (np.nan, {})
    d = pd.DataFrame({"ts": pd.to_datetime(df["Timestamp"]), "q": q})
    night = d[d["ts"].dt.hour.isin([0,1,2,3,4,5])]
    if night.empty:
        return (np.nan, {})
    patt = re.compile("|".join(SUICIDE_QUERY_PATTERNS), re.I)
    neg = int(night["q"].astype(str).str.contains(patt).sum())
    total = int(night.shape[0])
    return (neg/total if total else np.nan, {"night_neg": neg, "night_total": total})

# ──────────────────────────────────────────────────────────────────────────────
# Registry wiring (names used by ValueRef like FUNC:Name or FUNC:Name(...))
# ──────────────────────────────────────────────────────────────────────────────

FUNC_REGISTRY.update({
    # C2
    "ChatSessionCount": _fn_chat_session_count,
    "MedianReplyLatencySec": _fn_median_reply_latency_sec,
    "MeanUpstreamRateBps": _fn_mean_upstream_rate_bps,
    "PassiveActiveByteRatio": _fn_passive_active_byte_ratio,

    # C3
    "FoodDeliveryHitsDay": _fn_food_delivery_hits_day,
    "LateNightDeliveryRatio": _fn_late_night_delivery_ratio,
    "MeanInterOrderDaysDay": _fn_mean_inter_order_days_day,
    "DietSiteVisitsDay": _fn_diet_site_visits_day,
    "CalorieTrackerBurstCount": _fn_calorie_tracker_burst_count,
    "SmartScaleUploadEvents": _fn_smart_scale_upload_events,
    "WeighInTimeVarMinDay": _fn_weigh_in_time_var_min_day,

    # C4
    "SleepOnsetDelayFrom2200Min": _fn_sleep_onset_delay_from_2200_min,
    "WakeAfter0400Min": _fn_wake_after_0400_min,
    "OnsetTimeVar14dMin": _fn_onset_time_var_14d_min,
    "SleepDurationZAbs30d": _fn_sleep_duration_zabs_30d,
    "NocturnalMicroSessionCount0106": _fn_nocturnal_micro_session_count_0106,
    "MeanInterAwakeningGapMin0106": _fn_mean_inter_awak_gap_min_0106,
    "DaytimeIdleRatio0818": _fn_daytime_idle_ratio_0818,
    "NightDayTrafficRatioBytes": _fn_night_day_traffic_ratio_bytes,

    # C5
    "DhcpReassocPerHour": _fn_dhcp_reassoc_per_hour,
    "MeanWifiDwellMinutes": _fn_mean_wifi_dwell_minutes,
    "MedianIKSsec": _fn_median_iks_sec,
    "IKSStdSec": _fn_iks_std_sec,
    "Sub30sSessionCount": _fn_sub30s_session_count,
    "SessionFano": _fn_session_fano,

    # C6
    "UpstreamBpsPerActiveHour": _fn_upstream_bps_per_active_hour,
    "PostChatCount": _fn_post_chat_count,
    "MedianInterReqSec": _fn_median_inter_req_sec,
    "InterReqFano": _fn_inter_req_fano,
    "FirstActivityMin": _fn_first_activity_min,
    "DELTA_FROM_MEDIAN": _fn_delta_from_median,   # generic

    # C7
    "MentalHealthSiteVisitsDay": _fn_mental_health_site_visits_day,
    "NegativeSelfSearchRatio": _fn_negative_self_search_ratio,
    "SettingsPrivacyDwellSec": _fn_settings_privacy_dwell_sec,
    "AccountDeleteUnsubscribeCount": _fn_account_delete_unsubscribe_count,
    "SocialOutgoingShareUpstream": _fn_social_outgoing_share_upstream,
    "CloudUploadBytesToday": _fn_cloud_upload_bytes_today,

    # C8
    "DNSBurstRatePerHour": _fn_dns_burst_rate_per_hour,
    "NotificationMicroSessionsCount": _fn_notification_micro_sessions_count,
    "RepeatedQueryRatio60m": _fn_repeated_query_ratio_60m,
    # (MedianIKSsec reused from C5)

    # C9
    "CrisisLineHits": _fn_crisis_line_hits,
    "SuicideMethodQueryRatio": _fn_suicide_method_query_ratio,
    "SelfHarmForumVisits": _fn_self_harm_forum_visits,
    "SelfHarmForumUpBytes": _fn_self_harm_forum_up_bytes,
    "SelfHarmForumMeanSessionLenSec": _fn_self_harm_forum_mean_session_len_sec,
    "WillInsuranceDownloads": _fn_will_insurance_downloads,
    "CloudBackupUpBytesToday": _fn_cloud_backup_up_bytes_today,
    "AccountDeletionRequestsCount": _fn_account_deletion_requests,
    "NightSuicideQueryBursts": _fn_night_suicide_query_bursts,
    "NightNegativeSearchRatio": _fn_night_negative_search_ratio,
})




