"""Voice and video calls of a day, from the shape of the traffic (no content, no hostname needed).

Chat apps send messages as short bursts to their chat servers; a call is a different shape: one UDP
flow between a device and a relay that carries packets in both directions every second, at a steady,
roughly balanced rate, for minutes. Checked on Karla's and Thierry's traffic of 28.11.–05.12.2026:
WhatsApp/Meta calls (port 3478 to Meta's relays, 10–30 kbit/s each way, 20–35 packets per second) and
Teams calls (ports 3478–3481 to Microsoft, up to several Mbit/s with video). Video streams (QUIC on port
443, almost only downstream) and uploads (almost only upstream) do not have that shape.

Games and VPN tunnels can have it (a game at 30 packets per second each way, Cloudflare WARP on UDP
2408), so the shape alone is not enough: the flow must also go to a STUN/TURN port (3478–3481, what call
apps use to reach their relays) or to a known call relay (Meta, Microsoft, Apple). Calls that go straight
to the other phone on another port (seen twice for Karla, 1–2 minutes each) are missed for that reason.

What it cannot say: which app (WhatsApp, Instagram and Messenger share Meta's relays), who was called,
or anything said. A phone call over the mobile network never reaches the gateway; one over WiFi
calling goes through an encrypted tunnel to the operator and is not recognised either.

Rules (one flow = device address, remote address, both ports; a pause over FLOW_GAP_S starts a new one):
- UDP, not DNS, the remote address public (is_global), the remote port not 443 (QUIC) nor a service
  port (SERVICE_PORTS: time, discovery, VPN tunnels);
- to a STUN/TURN port (CALL_PORTS) or a known relay (service_of is not "other");
- at least MIN_SECONDS long, packets in at least MIN_BUSY of its seconds, at least MIN_PPS packets per
  second, at least MIN_KBPS in each direction, the smaller direction at least MIN_BALANCE of the larger;
- a device's flows that overlap or follow within MERGE_GAP_S are one call (a call uses an audio and a
  video flow, or moves to another relay), a video call when it reaches VIDEO_KBPS.

It runs on the day's packets before any background or criteria filter (daily.call_rows), so a relay whose
address also has an operating system's name in the day's DNS is never removed first.
"""

from __future__ import annotations

import ipaddress
from datetime import date
from typing import Any, Iterable

import numpy as np
import pandas as pd

FLOW_GAP_S = 30
MIN_SECONDS = 60
MIN_BUSY = 0.8
MIN_PPS = 15.0
MIN_KBPS = 8.0
MIN_BALANCE = 0.2
MERGE_GAP_S = 60
VIDEO_KBPS = 500.0
# DNS, NTP, DHCP, mDNS, SSDP, NetBIOS, IPsec/IKE, WireGuard, Tailscale, OpenVPN, L2TP, Cloudflare WARP,
# FortiClient (the CALL_PORTS rule already keeps them out; listed so a VPN on a relay's address is not a call)
SERVICE_PORTS = frozenset({53, 123, 67, 68, 546, 547, 5353, 1900, 137, 138, 500, 4500, 51820, 41641, 1194, 1701,
                           2408, 10443})
QUIC_PORT = 443
CALL_PORTS = frozenset(range(3478, 3482))    # STUN/TURN

# the relays' owners, for the record only (never shown by name): Meta (WhatsApp, Instagram, Messenger),
# Microsoft (Teams, Skype), Apple (FaceTime); everything else is "other"
SERVICE_NETS: dict[str, tuple] = {
    "meta": tuple(ipaddress.ip_network(n) for n in (
        "157.240.0.0/16", "31.13.24.0/21", "31.13.64.0/18", "163.70.128.0/17", "129.134.0.0/16",
        "102.132.96.0/20", "185.60.216.0/22", "69.171.224.0/19", "66.220.144.0/20", "173.252.64.0/18",
        "179.60.192.0/22", "204.15.20.0/22", "45.64.40.0/22", "103.4.96.0/22", "147.75.208.0/20",
        "57.141.0.0/16", "57.144.0.0/14")),
    "microsoft": tuple(ipaddress.ip_network(n) for n in ("52.112.0.0/14", "52.122.0.0/15", "13.107.64.0/18")),
    "apple": (ipaddress.ip_network("17.0.0.0/8"),),
}
# Meta also runs relays inside internet providers' networks (e.g. Swisscom's 193.135.x): an address in the same
# /24 as one of these names in the day's DNS answers is Meta's as well
META_NAMES = ("whatsapp.net", "whatsapp.com", "fbcdn.net", "facebook.com", "instagram.com", "messenger.com")


def _ip(x: Any):
    try:
        return ipaddress.ip_address(str(x))
    except ValueError:
        return None


def _meta_blocks(df: pd.DataFrame) -> set[str]:
    """/24 blocks (as "a.b.c") of the addresses the day's DNS answers give for Meta's names."""
    if not {"DNS_ANS_IPS", "DNS_ANS_NAME"}.issubset(df.columns):
        return set()
    a = df[df["DNS_ANS_IPS"].notna() & df["DNS_ANS_NAME"].notna()]
    out: set[str] = set()
    for name, ips in zip(a["DNS_ANS_NAME"].astype(str), a["DNS_ANS_IPS"].astype(str)):
        if not any(name.rstrip(".").endswith(n) for n in META_NAMES):
            continue
        for x in ips.split(","):
            ip = _ip(x.strip())
            if ip is not None and ip.version == 4:
                out.add(str(ip).rsplit(".", 1)[0])
    return out


def service_of(remote: str, meta_blocks: set[str] = frozenset()) -> str:
    ip = _ip(remote)
    if ip is None:
        return "other"
    for name, nets in SERVICE_NETS.items():
        if any(ip.version == n.version and ip in n for n in nets):
            return name
    if ip.version == 4 and str(ip).rsplit(".", 1)[0] in meta_blocks:
        return "meta"
    return "other"


PACKET_COLUMNS = ["Timestamp", "Protocol", "Source IP", "Destination IP", "Source Port", "Destination Port", "Length"]


def _kinds(addrs: Iterable[Any]) -> dict[str, str]:
    out = {}
    for a in addrs:
        ip = _ip(a)
        out[a] = "local" if ip is not None and ip.is_private else ("public" if ip is not None and ip.is_global else "")
    return out


def candidate_rows(df: pd.DataFrame) -> pd.DataFrame:
    """The packets a call can be made of (UDP between a local device and a public address, not DNS, not QUIC on
    443, no service port on either side) and the DNS answers for Meta's names (_meta_blocks); the index is kept.
    Everything else, video streams over QUIC above all, is dropped before any per-packet work."""
    if df is None or df.empty or not set(PACKET_COLUMNS).issubset(df.columns):
        return pd.DataFrame(columns=PACKET_COLUMNS)
    udp = df["Protocol"].astype(str).str.upper().eq("UDP")
    dns = df["IsDNS"].fillna(False).astype(bool) if "IsDNS" in df.columns else pd.Series(False, index=df.index)
    answers = pd.Series(False, index=df.index)
    if {"DNS_ANS_IPS", "DNS_ANS_NAME"}.issubset(df.columns):
        names = df["DNS_ANS_NAME"]
        has = df["DNS_ANS_IPS"].notna() & names.notna()
        if has.any():
            answers.loc[has] = names.loc[has].astype(str).str.rstrip(".").str.endswith(META_NAMES)
    ports_ok = ~df["Source Port"].isin(SERVICE_PORTS | {QUIC_PORT}) & ~df["Destination Port"].isin(SERVICE_PORTS | {QUIC_PORT})
    pre = udp & ~dns & ports_ok
    if pre.any():
        sub = df.loc[pre, ["Source IP", "Destination IP"]].astype(str)
        kind = _kinds(pd.unique(pd.concat([sub["Source IP"], sub["Destination IP"]])))
        sk, dk = sub["Source IP"].map(kind), sub["Destination IP"].map(kind)
        pre.loc[pre] = ((sk == "local") & (dk == "public")) | ((sk == "public") & (dk == "local"))
    return df.loc[pre | answers]


def call_flows(df: pd.DataFrame, day: date, meta_blocks: set[str] | None = None) -> pd.DataFrame:
    """The flows of a day that are calls: one row each with the device address, the remote address and
    port, start and end (seconds from midnight), kbit/s each way."""
    empty = pd.DataFrame(columns=["dev", "remote", "rport", "start", "end", "up_kbps", "down_kbps"])
    c = candidate_rows(df)
    blocks = _meta_blocks(c) if meta_blocks is None else meta_blocks
    if "IsDNS" in c.columns:
        c = c.loc[~c["IsDNS"].fillna(False).astype(bool)]
    if c.empty:
        return empty
    up = c["Source IP"].astype(str).map(_kinds(pd.unique(c["Source IP"].astype(str)))).eq("local")
    u = c
    r = pd.DataFrame({
        "dev": u["Source IP"].where(up, u["Destination IP"]).astype(str),
        "remote": u["Destination IP"].where(up, u["Source IP"]).astype(str),
        "rport": u["Destination Port"].where(up, u["Source Port"]),
        "lport": u["Source Port"].where(up, u["Destination Port"]),
        "sec": ((pd.to_datetime(u["Timestamp"]) - pd.Timestamp(day)).dt.total_seconds() // 1).astype(int),
        "upb": u["Length"].where(up, 0), "downb": u["Length"].where(~up, 0), "n": 1})
    relay = {a: service_of(a, blocks) != "other" for a in pd.unique(r["remote"])}
    r = r.loc[r["rport"].isin(CALL_PORTS) | r["remote"].map(relay)]
    if r.empty:
        return empty
    key = ["dev", "remote", "rport", "lport"]
    s = r.groupby(key + ["sec"], as_index=False)[["upb", "downb", "n"]].sum().sort_values(key + ["sec"])
    gap = s.groupby(key)["sec"].diff()
    s["seg"] = (gap.isna() | (gap > FLOW_GAP_S)).cumsum()
    f = s.groupby(key + ["seg"]).agg(start=("sec", "min"), end=("sec", "max"), busy=("sec", "size"),
                                      upb=("upb", "sum"), downb=("downb", "sum"), n=("n", "sum")).reset_index()
    f["dur"] = f["end"] - f["start"] + 1
    f = f.loc[f["dur"] >= MIN_SECONDS].copy()
    f["up_kbps"] = f["upb"] * 8 / f["dur"] / 1000
    f["down_kbps"] = f["downb"] * 8 / f["dur"] / 1000
    lo = np.minimum(f["up_kbps"], f["down_kbps"])
    hi = np.maximum(f["up_kbps"], f["down_kbps"])
    ok = ((f["busy"] / f["dur"] >= MIN_BUSY) & (f["n"] / f["dur"] >= MIN_PPS) & (lo >= MIN_KBPS)
          & (lo >= MIN_BALANCE * hi))
    return f.loc[ok, ["dev", "remote", "rport", "start", "end", "up_kbps", "down_kbps"]].reset_index(drop=True)


def day_calls(df: pd.DataFrame, day: date, ip_to_device: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """The calls of a day, in order: start and end (minutes from midnight), minutes, device (its name, else
    its address, as orgs.device_names), service ("meta", "microsoft", "apple" or "other") and whether it
    was a video call."""
    names = ip_to_device or {}
    flows = call_flows(df, day)
    if flows.empty:
        return []
    blocks = _meta_blocks(candidate_rows(df))
    flows = flows.assign(device=flows["dev"].map(lambda a: names.get(a) or a),
                         kbps=flows["up_kbps"] + flows["down_kbps"]).sort_values(["device", "start"])
    calls: list[dict[str, Any]] = []
    for device, g in flows.groupby("device", sort=False):
        cur: dict[str, Any] | None = None
        for row in g.itertuples(index=False):
            if cur is not None and row.start <= cur["end"] + MERGE_GAP_S:
                cur["end"] = max(cur["end"], row.end)
                cur["kbps"] = max(cur["kbps"], row.kbps)
                if row.end - row.start > cur["longest"]:
                    cur["longest"], cur["remote"] = row.end - row.start, row.remote
                continue
            if cur is not None:
                calls.append(cur)
            cur = {"device": device, "start": row.start, "end": row.end, "kbps": row.kbps,
                   "longest": row.end - row.start, "remote": row.remote}
        if cur is not None:
            calls.append(cur)
    out = []
    for c in sorted(calls, key=lambda c: c["start"]):
        out.append({"start": int(c["start"] // 60), "end": int(c["end"] // 60),
                    "minutes": round((c["end"] - c["start"] + 1) / 60, 1), "device": c["device"],
                    "service": service_of(c["remote"], blocks), "video": bool(c["kbps"] >= VIDEO_KBPS)})
    return out


def call_bins(calls: list[dict[str, Any]] | None, bin_min: int, n_bins: int) -> list[bool]:
    """The bins of the day a call was going on in (a call is use, even when its relay has no hostname)."""
    out = [False] * n_bins
    for c in calls or []:
        for b in range(max(0, int(c["start"]) // bin_min), min(n_bins - 1, int(c["end"]) // bin_min) + 1):
            out[b] = True
    return out
