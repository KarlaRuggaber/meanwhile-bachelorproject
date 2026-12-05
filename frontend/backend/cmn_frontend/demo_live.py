"""Live demo after the presentation (process/LiveDemo.md): visitors join the demo WiFi and watch their traffic.

Two live sources on the gateway, both within about a second:
- **sites:** tapfeed's feed (`/var/lib/tapcap/meta/feed.ndjson`), one JSON line per DNS query, TLS/QUIC SNI or device
  hostname: {"ts", "src", "mac", "type", "value"};
- **volume:** a raw packet socket per interface (AF_PACKET, needs CAP_NET_RAW) that only counts bytes per device
  and second; it reads the IP header and nothing else.

Everything is kept **in memory only**, for the last hour; nothing is written. The study devices
(`devices.real.csv`) are left out unless named with `--include` (e.g. Karla's phone over the VPN for a test).

Two pages, pushed by Server-Sent Events:
- **/ (the visitor's phone):** its own device only, found by the address it connects from; with site names; a toggle
  "show my sites on the big screen" (on by default, --names-default) and "Delete my data".
- **/screen (the presenter's screen):** all demo devices as "Device 1, 2, …", their live volume, and the live stream
  of full names (DNS or TLS), by kind only where a visitor switched names off. Only from the HP itself (an SSH tunnel)
  or the tailnet.

    python -m cmn_frontend.demo_live --feed /data/feed.ndjson --iface eno1 --iface wg0 \\
        --exclude-devices /data/devices.real.csv [--exclude-mac <the AP's MAC>] [--include 10.42.2.21] [--port 80]
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import ipaddress
import json
import os
import socket
import struct
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel

WINDOW_S = 3600                 # what is kept per device
VOLUME_S = 60                   # seconds of volume a page draws
REPEAT_S = 15                   # the same site of the same device within this many seconds is one line
RECENT_ON_OPEN = 200            # lines a page gets when it opens
DEVICE_NETS = (ipaddress.ip_network("10.42.0.0/24"), ipaddress.ip_network("10.42.2.0/24"))   # WiFi, VPN
GATEWAY_IPS = frozenset({"10.42.0.1", "10.42.2.1"})
NOT_DEVICES = GATEWAY_IPS | frozenset(str(a) for n in DEVICE_NETS for a in (n.network_address, n.broadcast_address))
SCREEN_NETS = (ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("100.64.0.0/10"),   # the HP, the tailnet
               ipaddress.ip_network("::1/128"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))

VIA_LABEL = {"dns": "DNS", "sni": "TLS"}   # a name look-up, or the name in an encrypted connection (TLS/QUIC)
KIND_LABEL = {
    "ads_tracking": "ads / tracking", "infrastructure": "infrastructure", "social": "social",
    "streaming": "streaming", "games": "games", "shopping": "shopping", "food": "food", "news": "news",
    "search": "search", "work_study": "work / study", "health": "health", "help": "help (mental health)",
    "other": "other", "unknown": "not known yet",
}


def _ip(s: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(s)
    except ValueError:
        return None


def in_nets(s: str, nets: Iterable[Any]) -> bool:
    a = _ip(s)
    return a is not None and any(a in n for n in nets)


def study_devices(path: Path | None) -> tuple[frozenset[str], frozenset[str]]:
    """(IPs, MACs) of the study devices in devices.real.csv (device,role,mac,ip,dataset; # comments). Read as
    leniently as demo-firewall and demo-wipe read it (spaces and upper case in the header, indented comments), so a
    study device that those two leave out is never shown on the big screen."""
    if path is None or not Path(path).is_file():
        return frozenset(), frozenset()
    ips, macs = set(), set()
    rows = [l for l in Path(path).read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.lstrip().startswith("#")]
    for r in csv.DictReader(rows):
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items() if isinstance(v, str) or v is None}
        if r.get("ip"):
            ips.add(r["ip"])
        if r.get("mac"):
            macs.add(r["mac"].lower())
    return frozenset(ips), frozenset(macs)


@dataclass
class Device:
    ip: str
    n: int                                   # "Device n" on the screen
    mac: str = ""
    names: bool = False                      # the visitor's choice: names on the big screen
    events: deque = field(default_factory=deque)
    volume: dict = field(default_factory=dict)   # second -> [down, up] bytes
    last_seen: dict = field(default_factory=dict)  # host -> ts (one line per site within REPEAT_S)


class State:
    """Demo devices, their recent sites and their volume per second. Thread-safe: the feed and the packet threads
    write, the web server reads."""

    def __init__(self, categorize: Callable[[str], str], clean: Callable[[str], str | None],
                 exclude_ips: frozenset[str] = frozenset(), exclude_macs: frozenset[str] = frozenset(),
                 include_ips: frozenset[str] = frozenset(), clock: Callable[[], float] = time.time,
                 names_default: bool = False):
        self.categorize, self.clean = categorize, clean
        self.names_default = names_default      # names on the big screen until a visitor switches them off
        self.exclude_ips, self.exclude_macs, self.include_ips = exclude_ips, exclude_macs, include_ips
        self.clock = clock
        self.devices: dict[str, Device] = {}
        self.numbers = 0                        # device numbers handed out; never reused
        self.lock = threading.Lock()
        self.listeners: list[Callable[[str, dict[str, Any]], None]] = []

    # ---- which addresses are demo devices ----
    def is_demo(self, ip: str, mac: str = "") -> bool:
        if ip in self.include_ips:
            return True
        if ip in NOT_DEVICES or not in_nets(ip, DEVICE_NETS):
            return False
        return ip not in self.exclude_ips and (mac or "").lower() not in self.exclude_macs

    def _device(self, ip: str, mac: str = "") -> tuple[Device, bool]:
        """The device at this address, and whether it is a new one in place of another. An address that shows up
        with another MAC belongs to another phone now (the first one left and DHCP gave its address away): that
        phone gets a new number and starts empty, so it never sees the earlier visitor's sites. Call with the lock
        held; tell "replaced" after releasing it when the second value is True."""
        mac = (mac or "").lower()
        d = self.devices.get(ip)
        replaced = d is not None and bool(mac) and bool(d.mac) and d.mac != mac
        if d is None or replaced:
            self.numbers += 1
            d = self.devices[ip] = Device(ip, self.numbers, names=self.names_default)
        if mac and not d.mac:
            d.mac = mac
        return d, replaced

    # ---- sites from the feed ----
    def add_feed(self, rec: dict[str, Any]) -> dict[str, Any] | None:
        """One feed line. Returns the event that was added (and told to the listeners), or None."""
        ip, mac, kind, value = str(rec.get("src") or ""), str(rec.get("mac") or ""), rec.get("type"), rec.get("value")
        if kind not in ("dns", "sni") or not value or not self.is_demo(ip, mac):
            return None
        site = self.clean(str(value))
        if not site:
            return None                         # reverse lookups, service records, bare addresses, local names
        host = str(value).strip().lower().rstrip(".")   # the full name as looked up, as detailed as it gets
        ts = float(rec.get("ts") or self.clock())
        with self.lock:
            d, replaced = self._device(ip, mac)
            if ts - d.last_seen.get(host, -1e9) < REPEAT_S:
                ev = None                       # shown less than REPEAT_S ago: at most one line per REPEAT_S
            else:
                d.last_seen[host] = ts
                ev = {"ts": ts, "host": host, "site": site, "via": kind, "kind": self.categorize(site)}
                d.events.append(ev)
                self._prune(d, ts)
        if replaced:
            self._tell("replaced", {"ip": ip})
        if ev is not None:
            self._tell("event", {"ip": ip, **ev})
        return ev

    # ---- volume from the packet sockets ----
    def add_bytes(self, ts: float, src: str, dst: str, length: int, src_mac: str = "", dst_mac: str = "") -> None:
        """One packet. The MACs come from the Ethernet header (none on wg0), so devices left out only by their MAC
        (e.g. the access point, which gets its address by DHCP) are left out here too."""
        sec = int(ts)
        for ip, mac, slot in ((src, src_mac, 1), (dst, dst_mac, 0)):   # from a device: up; to a device: down
            if self.is_demo(ip, mac):
                with self.lock:
                    d, replaced = self._device(ip, mac)
                    if sec not in d.volume and sec % 60 == 0:
                        self._prune(d, sec)             # once a minute, also for devices without sites
                    v = d.volume.setdefault(sec, [0, 0])
                    v[slot] += length
                if replaced:
                    self._tell("replaced", {"ip": ip})

    def volume(self, ip: str, now: float | None = None) -> list[list[int]]:
        """The last VOLUME_S whole seconds, oldest first: [down, up] bytes each."""
        end = int(now if now is not None else self.clock()) - 1
        with self.lock:
            d = self.devices.get(ip)
            vol = dict(d.volume) if d else {}
        return [list(vol.get(s, [0, 0])) for s in range(end - VOLUME_S + 1, end + 1)]

    # ---- the visitor's choices ----
    def set_names(self, ip: str, on: bool) -> None:
        """The visitor's switch. The big screen draws itself again, so names it already shows go when the switch
        goes off (not only on the lines after it)."""
        with self.lock:
            d, replaced = self._device(ip)
            changed, d.names = d.names != on, on
        if replaced:
            self._tell("replaced", {"ip": ip})
        if changed:
            self._tell("names", {"ip": ip})

    def delete(self, ip: str) -> None:
        """Delete my data: the device's sites and volume. It keeps its number; new traffic shows again."""
        with self.lock:
            d = self.devices.get(ip)
            if d:
                d.events.clear(); d.volume.clear(); d.last_seen.clear()
        self._tell("deleted", {"ip": ip})

    # ---- what the pages get ----
    def label(self, ip: str) -> str:
        d = self.devices.get(ip)
        return f"Device {d.n}" if d else "Device ?"

    def for_screen(self, ip: str, ev: dict[str, Any]) -> dict[str, Any]:
        """An event for the shared screen: the name only while the visitor's switch is on."""
        d = self.devices.get(ip)
        names = bool(d and d.names)
        return {"device": self.label(ip), "n": d.n if d else 0, "ts": ev["ts"],
                "kind": KIND_LABEL.get(ev["kind"], ev["kind"]), "host": ev["host"] if names else None,
                "via": VIA_LABEL.get(ev["via"], ev["via"])}

    def for_me(self, ev: dict[str, Any]) -> dict[str, Any]:
        return {"ts": ev["ts"], "host": ev["host"], "kind": KIND_LABEL.get(ev["kind"], ev["kind"]),
                "via": VIA_LABEL.get(ev["via"], ev["via"])}

    def screen_snapshot(self) -> dict[str, Any]:
        """With each device's last VOLUME_S seconds, so a reload (a names switch, a delete, a reconnect) keeps the
        graphs instead of starting them empty."""
        with self.lock:
            items = [(ip, ev) for ip, d in self.devices.items() for ev in d.events]
            devices = [(ip, {"device": f"Device {d.n}", "n": d.n, "names": d.names}) for ip, d in self.devices.items()]
        devices = [{**d, "volume": self.volume(ip)} for ip, d in devices]   # volume() takes the lock itself
        items.sort(key=lambda x: x[1]["ts"])
        return {"devices": devices, "names_default": self.names_default,
                "events": [self.for_screen(ip, ev) for ip, ev in items[-RECENT_ON_OPEN:]]}

    def me_snapshot(self, ip: str) -> dict[str, Any]:
        with self.lock:
            d = self.devices.get(ip)
            events = list(d.events)[-RECENT_ON_OPEN:] if d else []
            names = bool(d and d.names)
        return {"device": self.label(ip), "names": names, "events": [self.for_me(e) for e in events],
                "volume": self.volume(ip)}

    def volumes(self) -> dict[str, list[int]]:
        """Per device, the last whole second's [down, up], for the screen's live graphs."""
        now = int(self.clock()) - 1
        with self.lock:
            return {f"Device {d.n}": list(d.volume.get(now, [0, 0])) for d in self.devices.values()}

    # ---- internals ----
    def _prune(self, d: Device, now: float) -> None:
        while d.events and d.events[0]["ts"] < now - WINDOW_S:
            d.events.popleft()
        for s in [s for s in d.volume if s < now - WINDOW_S]:
            del d.volume[s]
        for h in [h for h, t in d.last_seen.items() if t < now - WINDOW_S]:
            del d.last_seen[h]

    def _tell(self, what: str, data: dict[str, Any]) -> None:
        for f in list(self.listeners):
            f(what, data)


# ---- readers (threads) ----

def follow_feed(path: Path, state: State, stop: threading.Event, from_start: bool = False) -> None:
    """Read new lines as tapfeed appends them; start at the end (old lines are not the demo's). A replaced or
    truncated file is reopened."""
    f, inode = None, None
    while not stop.is_set():
        if f is None:
            try:
                f = open(path, encoding="utf-8", errors="replace")
                inode = os.fstat(f.fileno()).st_ino
                if not from_start:
                    f.seek(0, os.SEEK_END)
            except OSError:
                stop.wait(1.0)
                continue
        line = f.readline()
        if line:
            try:
                state.add_feed(json.loads(line))
            except (ValueError, TypeError):
                pass
            continue
        try:
            st = os.stat(path)
            if st.st_ino != inode or st.st_size < f.tell():
                f.close(); f = None; from_start = True
                continue
        except OSError:
            pass
        stop.wait(0.2)


ETH_P_ALL = 0x0003
ARPHRD_ETHER = 1


def _mac(b: bytes) -> str:
    return ":".join(f"{x:02x}" for x in b)


def ip_header(frame: bytes, hatype: int) -> tuple[str, str, int, str, str] | None:
    """(source, destination, length, source MAC, destination MAC) of an IPv4 or IPv6 packet in a captured frame;
    None for anything else. The MACs are "" without an Ethernet header (wg0). Only the headers are read, never the
    content."""
    off, smac, dmac = 0, "", ""
    if hatype == ARPHRD_ETHER:
        if len(frame) < 14:
            return None
        dmac, smac = _mac(frame[0:6]), _mac(frame[6:12])
        etype = struct.unpack("!H", frame[12:14])[0]
        off = 14
        if etype == 0x8100 and len(frame) >= 18:              # VLAN tag
            etype = struct.unpack("!H", frame[16:18])[0]
            off = 18
        if etype not in (0x0800, 0x86DD):
            return None
    if len(frame) < off + 1:
        return None
    version = frame[off] >> 4
    if version == 4 and len(frame) >= off + 20:
        length = struct.unpack("!H", frame[off + 2:off + 4])[0]
        return socket.inet_ntoa(frame[off + 12:off + 16]), socket.inet_ntoa(frame[off + 16:off + 20]), length, smac, dmac
    if version == 6 and len(frame) >= off + 40:
        length = struct.unpack("!H", frame[off + 4:off + 6])[0] + 40
        return (socket.inet_ntop(socket.AF_INET6, frame[off + 8:off + 24]),
                socket.inet_ntop(socket.AF_INET6, frame[off + 24:off + 40]), length, smac, dmac)
    return None


def open_iface(iface: str) -> socket.socket:
    """A raw packet socket on one interface (needs CAP_NET_RAW). Raises OSError if the interface is missing, so main()
    can stop before the demo starts instead of losing that interface's volume silently. (An interface that exists but
    is down binds fine; its volume starts once it is up.)"""
    s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL))
    try:
        s.bind((iface, 0))
    except OSError:
        s.close()
        raise
    s.settimeout(0.5)
    return s


def count_bytes(s: socket.socket, state: State, stop: threading.Event) -> None:
    """Bytes per device and second on one interface's raw socket (open_iface)."""
    while not stop.is_set():
        try:
            frame, addr = s.recvfrom(128)             # the headers are enough
        except socket.timeout:
            continue
        except OSError:
            stop.wait(1.0)
            continue
        h = ip_header(frame, addr[3] if len(addr) > 3 else ARPHRD_ETHER)
        if h:
            state.add_bytes(time.time(), *h)


# ---- web server ----

class NamesBody(BaseModel):
    on: bool


def create_app(state: State, screen_nets: Iterable[Any] = SCREEN_NETS, join: dict[str, str] | None = None) -> Any:
    """join: what the big screen tells visitors (wifi, password, url); the password stays out of the repository."""
    join = {"wifi": "Meanwhile Demo", "password": "", "url": "http://10.42.0.1", **(join or {})}
    app = FastAPI(title="Meanwhile live demo")
    loop_holder: dict[str, asyncio.AbstractEventLoop] = {}
    queues: list[tuple[str | None, asyncio.Queue]] = []    # (device ip or None for the screen, queue)

    @app.on_event("startup")
    async def _start() -> None:
        loop_holder["loop"] = asyncio.get_running_loop()

        async def tick() -> None:                          # once a second: the volume to every page
            while True:
                await asyncio.sleep(1.0)
                vols = state.volumes()
                for ip, q in list(queues):
                    if ip is None:
                        q.put_nowait(("volume", vols))
                    else:
                        q.put_nowait(("volume", {"volume": state.volume(ip)[-1]}))
        asyncio.get_running_loop().create_task(tick())

    def listener(what: str, data: dict[str, Any]) -> None:
        loop = loop_holder.get("loop")
        if loop is None:
            return
        for ip, q in list(queues):
            if what == "event":
                if ip is None:
                    msg = ("event", state.for_screen(data["ip"], data))
                elif ip == data["ip"]:
                    msg = ("event", state.for_me(data))
                else:
                    continue
            elif what == "deleted":
                if ip is None:
                    msg = ("reload", {})
                elif ip == data["ip"]:
                    msg = ("deleted", {})
                else:
                    continue
            elif what == "names":                          # the screen hides or shows that phone's names again
                if ip is None:
                    msg = ("reload", {})
                else:
                    continue
            elif what == "replaced":                       # another phone at that address: both pages start over
                if ip is None or ip == data["ip"]:
                    msg = ("reload", {})
                else:
                    continue
            else:
                continue
            loop.call_soon_threadsafe(q.put_nowait, msg)

    state.listeners.append(listener)

    def caller(request: Request) -> str:
        return request.client.host if request.client else ""

    def screen_only(request: Request) -> None:
        if not in_nets(caller(request), screen_nets):
            raise HTTPException(403, "The screen view is only for the presenter's laptop.")

    def sse(ip: str | None) -> StreamingResponse:
        q: asyncio.Queue = asyncio.Queue()
        entry = (ip, q)
        queues.append(entry)

        async def gen():
            try:
                yield ": open\n\n"
                while True:
                    try:
                        what, data = await asyncio.wait_for(q.get(), timeout=15)
                        yield f"event: {what}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
            finally:
                if entry in queues:
                    queues.remove(entry)
        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.get("/", response_class=HTMLResponse)
    def visitor_page() -> str:
        return VISITOR_HTML

    @app.get("/api/me")
    def me(request: Request) -> dict[str, Any]:
        ip = caller(request)
        if not state.is_demo(ip):
            return {"demo": False}
        return {"demo": True, **state.me_snapshot(ip)}

    @app.get("/api/me/stream")
    async def me_stream(request: Request) -> StreamingResponse:
        ip = caller(request)
        if not state.is_demo(ip):
            raise HTTPException(403, "Only for devices on the demo WiFi.")
        return sse(ip)

    @app.post("/api/me/names")
    def me_names(body: NamesBody, request: Request) -> dict[str, Any]:
        ip = caller(request)
        if not state.is_demo(ip):
            raise HTTPException(403, "Only for devices on the demo WiFi.")
        state.set_names(ip, body.on)
        return {"names": body.on}

    @app.post("/api/me/delete")
    def me_delete(request: Request) -> dict[str, Any]:
        ip = caller(request)
        if not state.is_demo(ip):
            raise HTTPException(403, "Only for devices on the demo WiFi.")
        state.delete(ip)
        return {"deleted": True}

    @app.get("/screen", response_class=HTMLResponse)
    def screen_page(request: Request) -> str:
        screen_only(request)
        return SCREEN_HTML

    @app.get("/api/screen")
    def screen(request: Request) -> dict[str, Any]:
        screen_only(request)
        return {**state.screen_snapshot(), "join": join}

    @app.get("/api/screen/stream")
    async def screen_stream(request: Request) -> StreamingResponse:
        screen_only(request)
        return sse(None)

    return app


# ---- the two pages (plain HTML, no build step) ----

_STYLE = """
:root { --ink:#262626; --text2:#57524d; --muted:#8a837c; --line:#e9e2da; --beige:#f6ece2; --bg:#fbf6f1; }
* { box-sizing:border-box; }
body { margin:0; font-family: Arial, Helvetica, sans-serif; color:var(--ink); background:var(--bg); }
h1, h2 { font-family: Palatino, "Book Antiqua", Georgia, serif; font-weight:400; margin:0 0 6px; }
.wrap { max-width: 980px; margin: 0 auto; padding: 16px; }
.card { background:#fff; border:1px solid var(--line); border-radius:14px; padding:14px 16px; margin: 0 0 14px; }
.muted { color:var(--muted); } .small { font-size:13px; }
.stream { list-style:none; margin:0; padding:0; font-family: ui-monospace, Menlo, monospace; font-size:14px; }
.stream li { padding:3px 0; border-bottom:1px solid var(--line); display:flex; gap:10px; animation: in .4s ease; }
.stream .t { color:var(--muted); min-width: 68px; white-space:nowrap; } .stream b { white-space:nowrap; }
.stream .v { color:var(--muted); font-size:11px; min-width:28px; padding-top:2px; white-space:nowrap; }
.stream .h { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.stream .k { color:var(--text2); margin-left:auto; white-space:nowrap; }
@keyframes in { from { background: var(--beige); } to { background: transparent; } }
.pill { display:inline-block; padding:4px 12px; border-radius:99px; border:1px solid var(--line); background:#fff;
  font:inherit; font-size:13px; color:var(--text2); cursor:pointer; }
.pill.on { background:var(--ink); color:#fff; border-color:var(--ink); }
canvas { width:100%; height:60px; display:block; }
.dot { display:inline-block; width:10px; height:10px; border-radius:50%; margin-right:6px; vertical-align:middle; }
"""

_COMMON_JS = """
const COLORS = ['#3d6f8f','#b3243a','#2e7d32','#8a5a12','#6a5d51','#7b4fa0','#0f7c80','#c25e00','#5a6b1f','#9c2b6d'];
const color = (n) => COLORS[(n - 1) % COLORS.length];
const pad = (n) => String(n).padStart(2, '0');
const clock = (ts) => { const d = new Date(ts * 1000); return pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds()); };
const rate = (b) => b >= 1e6 ? (b / 1e6).toFixed(1) + ' MB/s' : b >= 1e3 ? Math.round(b / 1e3) + ' kB/s' : b + ' B/s';
function draw(canvas, series, col) {
  const r = window.devicePixelRatio || 1, w = canvas.clientWidth, h = canvas.clientHeight;
  canvas.width = w * r; canvas.height = h * r; const c = canvas.getContext('2d'); c.scale(r, r); c.clearRect(0, 0, w, h);
  const max = Math.max(1000, ...series.map((v) => v[0] + v[1]));
  const slots = Math.max(60, series.length), off = slots - series.length, bw = w / slots;   // newest on the right
  series.forEach((v, j) => {
    const i = j + off;
    const down = v[0] / max * (h - 2), up = v[1] / max * (h - 2);
    c.fillStyle = col; c.globalAlpha = 0.85; c.fillRect(i * bw, h - down, Math.max(1, bw - 1), down);
    c.globalAlpha = 0.35; c.fillRect(i * bw, h - down - up, Math.max(1, bw - 1), up);
  });
  c.globalAlpha = 1;
}
"""

VISITOR_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Meanwhile: your traffic, live</title>
<style>""" + _STYLE + """</style></head><body><div class="wrap">
<h1>What the router sees from your phone</h1>
<p class="muted small" id="who">Connecting…</p>
<div class="card"><div class="small muted">Data right now (dark: down, light: up)</div><canvas id="vol"></canvas>
<div class="small" id="now"></div></div>
<div class="card"><h2>Live: sites your phone reaches</h2>
<p class="small muted">The full names your phone asks for: <b>DNS</b> is a name look-up, <b>TLS</b> the name at the
start of an encrypted connection (the site's name, never the page). Apps also talk in the background, so lines appear
even when you don't touch your phone.</p>
<ul class="stream" id="stream"></ul></div>
<div class="card"><h2>What we don't see</h2>
<p class="small">No pages, messages, search terms or passwords: they are encrypted. Not who you talk to, and not what
you ask an AI chatbot. Only which sites, when, and how much data.</p></div>
<div class="card">
<button class="pill" id="names">Show my sites on the big screen: off</button>
<button class="pill" id="del">Delete my data</button>
<p class="small muted">Nothing is kept after the event. Switched off, the big screen shows only the kind of site
(e.g. "social"), never its name.</p></div>
</div><script>""" + _COMMON_JS + """
const list = document.getElementById('stream'), vol = [], namesBtn = document.getElementById('names');
let names = false, n = 1;
function row(e) {
  const li = document.createElement('li');
  li.innerHTML = '<span class="t"></span><span class="v"></span><span class="h"></span><span class="k"></span>';
  li.children[0].textContent = clock(e.ts); li.children[1].textContent = e.via; li.children[2].textContent = e.host;
  li.children[2].title = e.host; li.children[3].textContent = e.kind;
  list.prepend(li); while (list.children.length > 300) list.lastChild.remove();
}
function setNames(on) { names = on; namesBtn.textContent = 'Show my sites on the big screen: ' + (on ? 'on' : 'off'); namesBtn.classList.toggle('on', on); }
async function load() {
  const me = await (await fetch('/api/me')).json();
  if (!me.demo) { document.getElementById('who').textContent = 'This page works on the "Meanwhile Demo" WiFi.'; return false; }
  n = parseInt(me.device.split(' ')[1]) || 1;
  document.getElementById('who').innerHTML = 'You are <b style="color:' + color(n) + '">' + me.device + '</b> on the big screen.';
  setNames(me.names); list.innerHTML = ''; me.events.forEach(row);
  vol.length = 0; me.volume.forEach((v) => vol.push(v)); draw(document.getElementById('vol'), vol, color(n));
  return true;
}
async function start() {
  if (!(await load())) return;
  const es = new EventSource('/api/me/stream');
  // A reconnect means the service may have restarted and numbered the phones again: load the page's state again.
  let opened = false;
  es.onopen = () => { if (opened) load(); opened = true; };
  es.addEventListener('reload', () => load());
  es.addEventListener('event', (m) => row(JSON.parse(m.data)));
  es.addEventListener('volume', (m) => { const v = JSON.parse(m.data).volume; vol.push(v); while (vol.length > 60) vol.shift();
    draw(document.getElementById('vol'), vol, color(n)); document.getElementById('now').textContent = 'down ' + rate(v[0]) + ', up ' + rate(v[1]); });
  es.addEventListener('deleted', () => { list.innerHTML = ''; vol.length = 0; draw(document.getElementById('vol'), vol, color(n)); });
}
namesBtn.onclick = async () => { const r = await fetch('/api/me/names', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ on: !names }) }); if (r.ok) setNames(!names); };
document.getElementById('del').onclick = async () => { if (!confirm('Delete everything shown about your phone?')) return; await fetch('/api/me/delete', { method: 'POST' }); };
start();
</script></body></html>"""

SCREEN_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Meanwhile: live</title>
<style>""" + _STYLE + """
html, body { height:100%; }
.screen { height:100vh; display:grid; grid-template-rows:auto auto minmax(0, 1fr); gap:14px; padding:18px 24px; }
.screen h1 { margin:0; }
.join { display:grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap:14px; }
.step { background:#fff; border:1px solid var(--line); border-radius:14px; padding:14px 18px; display:flex; gap:14px;
  align-items:flex-start; }
.step .no { flex:none; width:36px; height:36px; border-radius:50%; background:var(--ink); color:#fff;
  font:600 20px/36px Arial, sans-serif; text-align:center; }
.step .lbl { color:var(--text2); font-size:17px; margin-bottom:4px; }
.step .big { font-size:30px; font-weight:700; line-height:1.15; overflow-wrap:anywhere; }
.step .sub { font-size:17px; color:var(--text2); margin-top:4px; }
.step .sub b { color:var(--ink); }
.grid { display:grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.3fr); gap:16px; min-height:0; }
.col { display:flex; flex-direction:column; min-height:0; }
.tiles { flex:1; min-height:0; display:grid; gap:10px; }
.tile { background:#fff; border:1px solid var(--line); border-radius:12px; padding:8px 10px; min-height:0;
  display:flex; flex-direction:column; container-type:size; }
.tile .head { font-size:clamp(14px, 9cqh, 26px); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.tile .head .dot { width:.7em; height:.7em; } .tile .head .r { font-size:.8em; }
.tile .plot { flex:1; min-height:0; position:relative; margin-top:4px; }
.tile canvas { position:absolute; inset:0; width:100%; height:100%; }
.empty { flex:1; display:flex; align-items:center; justify-content:center; border:2px dashed var(--line);
  border-radius:12px; color:var(--muted); font-size:22px; text-align:center; padding:20px; }
.col.card { margin:0; } .stream { font-size:16px; flex:1; min-height:0; overflow:hidden; }
@media (max-width: 800px) { .screen { height:auto; } .join, .grid { grid-template-columns: minmax(0, 1fr); }
  .tiles { height:60vh; flex:none; } }
</style></head><body><div class="screen">
<h1>Live: what the router sees</h1>
<div class="join">
<div class="step"><div class="no">1</div><div><div class="lbl">Join the WiFi</div><div class="big" id="ssid">Meanwhile Demo</div>
<div id="pw-line"><div class="lbl" style="margin-top:10px">Password</div><div class="big" id="pw"></div></div></div></div>
<div class="step"><div class="no">2</div><div><div class="lbl">Open in your browser</div><div class="big" id="url">10.42.0.1</div>
<div class="sub">Turn off any VPN on your phone first.</div></div></div>
<div class="step"><div class="no">3</div><div><div class="lbl">See only your phone</div>
<div class="sub" style="margin-top:0">Your page shows <b>which Device you are</b> here and your sites live.</div></div></div>
</div>
<div class="grid"><div class="col"><h2>Devices</h2><div class="tiles" id="tiles"></div>
<div class="empty" id="empty">Waiting for the first phone…</div></div>
<div class="col card"><h2>Live stream</h2><ul class="stream" id="stream"></ul></div></div>
</div><script>""" + _COMMON_JS + """
const list = document.getElementById('stream'), tiles = document.getElementById('tiles'), series = {};
const ASPECT = 2.2;   // the width/height a tile looks best at: the columns are chosen so tiles come closest to it
function layout() {
  const n = tiles.children.length;
  document.getElementById('empty').style.display = n ? 'none' : '';
  tiles.style.display = n ? '' : 'none';
  if (!n) return;
  const W = tiles.clientWidth, H = tiles.clientHeight, gap = 10;
  let best = 1, bestScore = -1;
  for (let c = 1; c <= n; c++) {
    const r = Math.ceil(n / c), w = (W - gap * (c - 1)) / c, h = (H - gap * (r - 1)) / r;
    const score = Math.min(w, h * ASPECT);
    if (score > bestScore + 0.5) { best = c; bestScore = score; }
  }
  tiles.style.gridTemplateColumns = 'repeat(' + best + ', minmax(0, 1fr))';
  tiles.style.gridTemplateRows = 'repeat(' + Math.ceil(n / best) + ', minmax(0, 1fr))';
  for (const t of tiles.children) draw(t.querySelector('canvas'), series[t.dataset.name], color(+t.dataset.n));
}
new ResizeObserver(layout).observe(document.querySelector('.grid'));
function tile(name, n) {
  let t = document.getElementById('t-' + n);
  if (!t) { t = document.createElement('div'); t.className = 'tile'; t.id = 't-' + n; t.dataset.name = name; t.dataset.n = n;
    t.innerHTML = '<div class="head"><span class="dot"></span><b></b> <span class="muted r"></span></div><div class="plot"><canvas></canvas></div>';
    t.querySelector('.dot').style.background = color(n); t.querySelector('b').textContent = name;
    series[name] = []; tiles.appendChild(t); layout(); }
  return t;
}
function row(e) {
  tile(e.device, e.n);
  const li = document.createElement('li');
  li.innerHTML = '<span class="t"></span><span><span class="dot"></span><b></b></span><span class="v"></span><span class="h"></span><span class="k"></span>';
  li.children[0].textContent = clock(e.ts); li.querySelector('.dot').style.background = color(e.n);
  li.querySelector('b').textContent = e.device; li.children[2].textContent = e.via;
  li.children[3].textContent = '\\u2192 ' + (e.host || 'name hidden'); if (!e.host) li.children[3].classList.add('muted');
  li.children[4].textContent = e.kind;
  list.prepend(li); while (list.children.length > 400) list.lastChild.remove();
}
async function start() {
  const s = await (await fetch('/api/screen')).json();
  list.innerHTML = ''; tiles.innerHTML = ''; for (const k in series) delete series[k];
  s.devices.forEach((d) => { tile(d.device, d.n); series[d.device].push(...(d.volume || [])); }); s.events.forEach(row); layout();
  const j = s.join || {};
  if (j.wifi) document.getElementById('ssid').textContent = j.wifi;
  if (j.password) document.getElementById('pw').textContent = j.password;
  else { const l = document.getElementById('pw-line'); l.className = 'sub'; l.textContent = 'No password needed.'; }
  if (j.url) document.getElementById('url').textContent = j.url.replace(/^https?:[/][/]/, '').replace(/[/]$/, '');
}
const es = new EventSource('/api/screen/stream');
// A reconnect means the service may have restarted and numbered the phones again: draw everything again.
let opened = false;
es.onopen = () => { if (opened) start(); opened = true; };
es.addEventListener('event', (m) => row(JSON.parse(m.data)));
es.addEventListener('reload', () => start());
es.addEventListener('volume', (m) => {
  const v = JSON.parse(m.data);
  for (const [name, val] of Object.entries(v)) {
    const n = parseInt(name.split(' ')[1]) || 1, t = tile(name, n), sr = series[name];
    sr.push(val); while (sr.length > 60) sr.shift();
    draw(t.querySelector('canvas'), sr, color(n)); t.querySelector('.r').textContent = rate(val[0] + val[1]);
  }
});
start();
</script></body></html>"""


# ---- command line ----

def _categorizer() -> tuple[Callable[[str], str], Callable[[str], str | None]]:
    """The portal's site kinds (fixed lists, public lists, stored answers; never a model call) and host cleaning."""
    from . import sites
    from .api import site_categories
    from .settings import load_settings
    cats = site_categories(load_settings())
    return cats.of, sites.clean_host


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m cmn_frontend.demo_live", description=__doc__.split("\n\n")[0])
    ap.add_argument("--feed", default="/var/lib/tapcap/meta/feed.ndjson")
    ap.add_argument("--iface", action="append", default=[], help="interface to count bytes on (repeatable)")
    ap.add_argument("--exclude-devices", help="devices.real.csv: the study devices, left out")
    ap.add_argument("--exclude-mac", action="append", default=[],
                    help="a MAC to leave out as well, e.g. the access point (repeatable)")
    ap.add_argument("--include", action="append", default=[], help="an address to show anyway (e.g. a test phone)")
    ap.add_argument("--names-default", choices=("on", "off"), default="on",
                    help="site names on the big screen before a visitor touches the switch (default on, Karla 04.12.)")
    ap.add_argument("--wifi-name", default="Meanwhile Demo", help="the demo WiFi, shown on the big screen")
    ap.add_argument("--wifi-password", default="", help="its password, shown on the big screen (not in the repo)")
    ap.add_argument("--visitor-url", default="http://10.42.0.1", help="the visitor page, shown on the big screen")
    ap.add_argument("--listen", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=80)
    a = ap.parse_args(argv)
    ips, macs = study_devices(Path(a.exclude_devices) if a.exclude_devices else None)
    include = frozenset(x for v in a.include for x in v.replace(",", " ").split() if x)
    categorize, clean = _categorizer()
    macs = macs | {m.strip().lower() for v in a.exclude_mac for m in v.replace(",", " ").split() if m.strip()}
    socks = []
    for iface in a.iface:
        try:
            socks.append(open_iface(iface))
        except OSError as e:
            print(f"demo-live: cannot count bytes on {iface}: {e}. Does it exist? Stopping.", file=sys.stderr)
            return 1
    if not a.exclude_mac:
        print("demo-live: warning: no --exclude-mac; the access point (DHCP, known only by its MAC) will show as a "
              "device. Set DEMO_EXCLUDE_MACS.", file=sys.stderr)
    state = State(categorize, clean, ips - include, macs, include, names_default=a.names_default == "on")
    stop = threading.Event()
    threading.Thread(target=follow_feed, args=(Path(a.feed), state, stop), daemon=True).start()
    for sock in socks:
        threading.Thread(target=count_bytes, args=(sock, state, stop), daemon=True).start()
    import uvicorn
    print(f"demo-live: feed {a.feed}, interfaces {a.iface or 'none'}, "
          f"{len(ips)} study addresses and {len(macs)} MACs left out, shown anyway: {sorted(include) or 'none'}, "
          f"names on the screen by default: {a.names_default}", file=sys.stderr)
    join = {"wifi": a.wifi_name, "password": a.wifi_password, "url": a.visitor_url}
    uvicorn.run(create_app(state, join=join), host=a.listen, port=a.port, log_level="warning",
                timeout_graceful_shutdown=2)   # the live streams never end by themselves
    stop.set()
    return 0


if __name__ == "__main__":
    sys.exit(main())
