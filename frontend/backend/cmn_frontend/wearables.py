"""Fitbit sleep through the Google Health API, next to the network's quiet window (process/Wearables.md).

The wearable checks the network's sleep proxy: night by night, when the devices went quiet against when the
person slept. It is a second source, labelled as such; the thesis scoring (metrics, criteria, gate) does not use it.

Who decides: the person. Only the person's own login (a single-profile user) connects, chooses who may see the
data (clinicians, parents, the assistant) and disconnects; Google's Limited Use rules allow others to read it only
with the person's explicit agreement. Clinicians see whether a person is connected (Settings), and the nights only
when the person allowed it. Scripted personas cannot connect.

Flow:
1. `start`: the portal sends the person to Google's login with the read-only sleep scope, offline access (a refresh
   token) and a one-time `state`, which is also set as a cookie in the person's browser.
2. Google sends the browser back to /api/wearables/google/callback. `finish` checks the state against the cookie,
   swaps the code for tokens, checks that the sleep scope was granted and the Google Health profile is linked,
   and records the consent. A first sync runs right away.
3. `sync` (hourly at :20, cmn-wearables.timer): per connected person, the main sleep of each night since the last
   run (the last RECHECK_DAYS nights again, since Fitbit computes the stages after the night), from the reconcile
   endpoint, which removes duplicates across sources and marks the main sleep. Naps are skipped.
4. `disconnect`: revokes the token at Google and deletes everything stored for the person; it reports whether
   Google confirmed the revoke, so My week can ask the person to remove the app in their Google account.

Storage in <home>/wearables/ (owner-only, never in git): state.json (consent and sync status per person),
tokens.json, and <person>/<YYYY-MM-DD>.json per night. A night belongs to the date it ends on, as the portal's quiet
window does; its times are minutes from that date's midnight (negative: the evening before), as quiet_start/end.

Settings from the environment (the container reads /etc/default/cmn-wearables, wearables.env.example):
GOOGLE_HEALTH_CLIENT_ID, GOOGLE_HEALTH_CLIENT_SECRET, and GOOGLE_HEALTH_REDIRECT_URI (default: CMN_PORTAL_URL +
/api/wearables/google/callback). Without them the portal offers no connection.

    python -m cmn_frontend.wearables sync [--profile ID] [--since YYYY-MM-DD]   # hourly at :20
    python -m cmn_frontend.wearables status
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hmac
import json
import logging
import os
import secrets
import shutil
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
from urllib.request import Request, urlopen

from .jsonfile import UnreadableFile, read_json

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API_URL = "https://health.googleapis.com/v4"
SCOPE_SLEEP = "https://www.googleapis.com/auth/googlehealth.sleep.readonly"
CALLBACK_PATH = "/api/wearables/google/callback"
STATE_COOKIE = "cmn_wearables_state"

SOURCE = "google"


@dataclass(frozen=True)
class Device:
    """A wearable the person can pick in My week. `id` is the source stored per person and per night, and the part
    of the connect path (/api/profiles/{pid}/wearables/{id}/start); `name` is what the portal shows."""
    id: str
    name: str
    via: str


# One wearable per person at a time (process/Wearables.md, "Wearables in general"). A new one (WHOOP, Apple Health,
# section 11) adds an entry here and its own login and sync code.
DEVICES = (Device(SOURCE, "Fitbit", "Google Health"),)
OTHER_WEARABLES = "WHOOP, Apple Watch, Garmin, Oura"   # not supported yet: My week says so


def device_name(source: str | None) -> str | None:
    """The name the portal shows for a stored source ("google" -> "Fitbit"); None for none."""
    return next((d.name for d in DEVICES if d.id == source), source) if source else None

FIRST_DAYS = 90            # the first sync goes back this far (the API has no lookback limit; --since for more)
RECHECK_DAYS = 3           # nights fetched again on every run: their stages may arrive later
PAGE_SIZE = 25             # the maximum for sleep
STATE_MINUTES = 10         # a login must come back from Google within this time
RETRIES = 3                # on 429 and 5xx, with exponential backoff; then the rest waits for the next run
SHARE_KEYS = ("clinicians", "parents", "assistant", "research")
# research: the nights may go into the comparison for the thesis (wearable_compare.py); off until the person ticks it
# Everything off until the person ticks it: Google's Limited Use wants an explicit yes before others read the data
# (review of PR 85). A choice already stored stays as it is.
DEFAULT_SHARE = {"clinicians": False, "parents": False, "assistant": False, "research": False}
GOOGLE_CONNECTIONS_URL = "https://myaccount.google.com/connections"
# 403 reasons that mean the person's own permission is missing: only then must the person connect again. Every
# other 403 (API disabled for the project, quota, billing, an unknown reason) waits for the next run like a 5xx.
PERSON_REASONS = {"ACCESS_TOKEN_SCOPE_INSUFFICIENT", "insufficientPermissions", "ACCOUNT_NOT_LINKED"}


class WearableError(Exception):
    """A failure to show the person (or the sync log) in plain words."""


class ReconnectNeeded(WearableError):
    """Google no longer accepts the connection (revoked, expired, or unused for months)."""


@dataclass
class GoogleConfig:
    client_id: str = field(default_factory=lambda: os.environ.get("GOOGLE_HEALTH_CLIENT_ID", "").strip())
    client_secret: str = field(default_factory=lambda: os.environ.get("GOOGLE_HEALTH_CLIENT_SECRET", ""), repr=False)
    redirect_uri: str = field(default_factory=lambda: (
        os.environ.get("GOOGLE_HEALTH_REDIRECT_URI", "").strip()
        or (os.environ.get("CMN_PORTAL_URL", "").strip().rstrip("/") + CALLBACK_PATH
            if os.environ.get("CMN_PORTAL_URL", "").strip() else "")))

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.redirect_uri)


# ---- HTTP (replaceable in tests) ----

Http = Callable[..., tuple[int, dict[str, Any]]]


def urllib_http(method: str, url: str, *, headers: dict[str, str] | None = None,
                data: dict[str, str] | None = None, timeout: float = 30) -> tuple[int, dict[str, Any]]:
    """(status, JSON body) of one request; form-encoded `data`. A network failure raises WearableError."""
    body = urlencode(data).encode() if data is not None else None
    h = {"Accept": "application/json", **(headers or {})}
    if body is not None:
        h["Content-Type"] = "application/x-www-form-urlencoded"
    req = Request(url, data=body, method=method, headers=h)
    try:
        with urlopen(req, timeout=timeout) as r:
            raw = r.read()
            status = r.status
    except HTTPError as e:
        raw, status = e.read(), e.code
    except (URLError, TimeoutError, OSError) as e:
        raise WearableError(f"Google could not be reached ({e})") from e
    try:
        return status, (json.loads(raw) if raw else {})
    except ValueError:
        return status, {"raw": raw[:200].decode("utf-8", "replace")}


class HideCallbackQuery(logging.Filter):
    """Leaves Google's one-time login code (the callback's query) out of the web server's access log."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str) \
                and args[2].startswith(CALLBACK_PATH + "?"):
            record.args = (*args[:2], CALLBACK_PATH + "?…", *args[3:])
        return True


def hide_callback_query(logger_name: str = "uvicorn.access") -> None:
    log = logging.getLogger(logger_name)
    if not any(isinstance(f, HideCallbackQuery) for f in log.filters):
        log.addFilter(HideCallbackQuery())


# ---- files ----

def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _read_json(path: Path) -> dict[str, Any]:
    """state.json or tokens.json: {} while it does not exist. A file that exists but cannot be read raises
    UnreadableFile: each holds every person's entry, and a save would otherwise write one person's over the others.
    Named with its folder (wearables/state.json): the name alone does not say which state.json."""
    return read_json(path, missing={}, name=f"{path.parent.name}/{path.name}")


def _read_night(path: Path) -> dict[str, Any]:
    """One stored night: {} when it does not exist or cannot be read. A night file holds only that night, so the
    next sync writing it again from Google repairs it and loses nothing else."""
    try:
        return read_json(path, missing={})
    except UnreadableFile:
        return {}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# ---- the sleep data points ----

def _parse_time(s: str | None) -> datetime | None:
    """RFC-3339 ("2026-04-20T22:30:00Z", fractions of any length) as an aware UTC datetime."""
    if not s:
        return None
    s = s.strip().replace("Z", "+00:00")
    if "." in s:            # Python wants at most 6 fraction digits
        head, rest = s.split(".", 1)
        frac = "".join(c for c in rest if c.isdigit())
        tz = rest[len(frac):]
        s = f"{head}.{frac[:6].ljust(6, '0')}{tz}"
    try:
        t = datetime.fromisoformat(s)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _offset(s: Any) -> int | None:
    """A duration string such as "-14400s" in seconds."""
    if s is None:
        return None
    try:
        return int(float(str(s).rstrip("s")))
    except ValueError:
        return None


def _int(x: Any) -> int | None:
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


def _civil_date(c: Any) -> date | None:
    d = (c or {}).get("date") if isinstance(c, dict) else None
    try:
        return date(int(d["year"]), int(d["month"]), int(d["day"]))
    except (TypeError, KeyError, ValueError):
        return None


def normalize(dp: dict[str, Any]) -> dict[str, Any] | None:
    """One night from a sleep data point, or None for a nap or a point without its times.

    Times are local (each point's own UTC offset) and in minutes from midnight of the date the sleep ended on.
    `minutes_to_fall_asleep` is what Google gives: 0 for automatic logs, set only for edited ones (process/
    Wearables.md), so None unless the log was edited or the value is above 0."""
    s = dp.get("sleep") or {}
    meta = s.get("metadata") or {}
    if meta.get("nap"):
        return None
    iv = s.get("interval") or {}
    t0, t1 = _parse_time(iv.get("startTime")), _parse_time(iv.get("endTime"))
    if t0 is None or t1 is None or t1 <= t0:
        return None
    off0 = _offset(iv.get("startUtcOffset"))
    off1 = _offset(iv.get("endUtcOffset"))
    off0 = off1 if off0 is None else off0
    off1 = off0 if off1 is None else off1
    off0 = off0 or 0
    off1 = off1 or 0
    local_end = (t1 + timedelta(seconds=off1)).replace(tzinfo=None)
    night = _civil_date(iv.get("civilEndTime")) or local_end.date()
    midnight = datetime(night.year, night.month, night.day)

    def minutes(t: datetime, off: int) -> float:
        return round(((t + timedelta(seconds=off)).replace(tzinfo=None) - midnight).total_seconds() / 60, 1)

    def segments(items: Any) -> list[list[Any]]:
        out = []
        for st in items or []:
            a, b = _parse_time(st.get("startTime")), _parse_time(st.get("endTime"))
            if a is None or b is None:
                continue
            oa = _offset(st.get("startUtcOffset"))
            ob = _offset(st.get("endUtcOffset"))
            out.append([minutes(a, off0 if oa is None else oa), minutes(b, off1 if ob is None else ob),
                        st.get("type") or "SLEEP_STAGE_TYPE_UNSPECIFIED"])
        return sorted(out)

    summ = s.get("summary") or {}
    stages = segments(s.get("stages"))
    by_type = {x.get("type"): x for x in summ.get("stagesSummary") or [] if isinstance(x, dict)}
    awake_count = _int((by_type.get("AWAKE") or {}).get("count"))
    if awake_count is None and stages:
        awake_count = sum(1 for st in stages if st[2] == "AWAKE")
    latency = _int(summ.get("minutesToFallAsleep"))
    if latency is not None and latency == 0 and not meta.get("manuallyEdited"):
        latency = None
    dev = ((dp.get("dataSource") or {}).get("device") or {}).get("displayName")

    def local_iso(t: datetime, off: int) -> str:
        return t.astimezone(timezone(timedelta(seconds=off))).isoformat(timespec="seconds")

    return {
        "source": SOURCE, "id": dp.get("name") or dp.get("dataPointName") or "",
        "date": night.isoformat(),
        "main_sleep": bool(meta.get("mainSleep")),
        "type": s.get("type") or "SLEEP_TYPE_UNSPECIFIED",
        "stages_status": meta.get("stagesStatus"), "processed": meta.get("processed"),
        "manually_edited": bool(meta.get("manuallyEdited")),
        "start": local_iso(t0, off0), "end": local_iso(t1, off1),
        "start_min": minutes(t0, off0), "end_min": minutes(t1, off1),
        "minutes_in_sleep_period": _int(summ.get("minutesInSleepPeriod")),
        "minutes_asleep": _int(summ.get("minutesAsleep")),
        "minutes_awake": _int(summ.get("minutesAwake")),
        "minutes_after_wake_up": _int(summ.get("minutesAfterWakeUp")),
        "minutes_to_fall_asleep": latency,
        "awake_count": awake_count,
        "stages": stages,
        "short_awakenings": segments(s.get("shortAwakenings")),
        "device": dev,
        "updated": s.get("updateTime") or dp.get("updateTime"),
    }


# ---- a night for the quiet-window chart (process/FitbitQuietChart.md) ----

NIGHT_CORE = (0, 6 * 60)       # the night a quiet window has to overlap (observed.quiet_window)
NIGHT_OVERLAP_MIN = 60         # a sleep with less of it in NIGHT_CORE is no night (also wearable_compare)
CHART_TZ = ZoneInfo("Europe/Zurich")     # the gateway's times (groundtruth.LOCAL_TZ)
CHART_NIGHT = (-6 * 60, 14 * 60)         # 18:00 the evening before to 14:00, the quiet window's night
CHART_AWAKE_MIN = 5                      # awake parts (awake_parts, touching stages merged) shorter than this: not drawn


def is_night(night: dict[str, Any]) -> bool:
    """At least NIGHT_OVERLAP_MIN of the sleep lies between 00:00 and 06:00, in the sleep's own local time."""
    overlap = min(night["end_min"], NIGHT_CORE[1]) - max(night["start_min"], NIGHT_CORE[0])
    return overlap >= NIGHT_OVERLAP_MIN


AWAKE_STAGES = {"AWAKE", "RESTLESS"}


def awake_parts(night: dict[str, Any], edges: bool = True) -> list[tuple[float, float]]:
    """The awake stages (AWAKE, RESTLESS) inside the sleep period, touching ones merged. With `edges` False, without
    the lying awake before falling asleep or after waking up."""
    eps: list[list[float]] = []
    for a, b, t in sorted(night.get("stages") or []):
        if t not in AWAKE_STAGES or b <= night["start_min"] or a >= night["end_min"]:
            continue
        if not edges and (a <= night["start_min"] + 0.5 or b >= night["end_min"] - 0.5):
            continue                                  # lying awake before falling asleep or after waking up
        if eps and a <= eps[-1][1]:
            eps[-1][1] = max(eps[-1][1], b)
        else:
            eps.append([a, b])
    return [(a, b) for a, b in eps]


def waking_episodes(night: dict[str, Any]) -> list[tuple[float, float]]:
    """The wakings (Fitbit counts them as awakenings): awake_parts without the lying awake at the start and the
    end. For the comparison and the number of wakings (wearable_compare)."""
    return awake_parts(night, edges=False)


def chart_night(n: dict[str, Any]) -> dict[str, Any] | None:
    """The short form of a stored night for the quiet-window chart, in the gateway's time (Europe/Zurich), or None.

    In this order (review of PR 84): a night by `is_night` on the stored local times; then every minute moves by the
    same amount, the Zurich offset at the end minus the stored offset at the end (the stages keep no offset of
    their own), counted from the Zurich midnight of the Zurich date of the end; a night that then doesn't lie within
    CHART_NIGHT is not drawn. A night in Switzerland moves by 0, also across the switch to summer time. Only times,
    awake parts and totals: no other stages, no device, no Google ids."""
    try:
        if not is_night(n):
            return None
        end = datetime.fromisoformat(n["end"])
        local_date = date.fromisoformat(n["date"])
    except (KeyError, TypeError, ValueError):
        return None
    if end.utcoffset() is None:
        return None
    zend = end.astimezone(CHART_TZ)
    zdate = zend.date()
    move = (zend.utcoffset() - end.utcoffset()).total_seconds() / 60 - (zdate - local_date).days * 24 * 60
    start, stop = n["start_min"] + move, n["end_min"] + move
    if start < CHART_NIGHT[0] or stop > CHART_NIGHT[1]:
        return None
    # every awake part, also the lying awake before falling asleep and after waking up (review of PR 84: the time
    # to fall asleep is one reason for the chart); touching stages merged, as in the comparison
    awake = [[round(max(a + move, start), 1), round(min(b + move, stop), 1)]
             for a, b in awake_parts(n) if b - a >= CHART_AWAKE_MIN]
    return {"date": zdate.isoformat(), "start_min": round(start, 1), "end_min": round(stop, 1), "awake": awake,
            "minutes_asleep": n.get("minutes_asleep"), "minutes_awake": n.get("minutes_awake"),
            "awake_count": n.get("awake_count"), "pending": n.get("processed") is False}


def chart_nights(nights: list[dict[str, Any]], first: str | None = None,
                 last: str | None = None) -> list[dict[str, Any]]:
    """`chart_night` of each stored night, filtered by its Zurich date (which can differ from the file's date), one
    per date: the longest."""
    best: dict[str, dict[str, Any]] = {}
    for n in nights:
        c = chart_night(n)
        if c is None or (first and c["date"] < first) or (last and c["date"] > last):
            continue
        cur = best.get(c["date"])
        if cur is None or c["end_min"] - c["start_min"] > cur["end_min"] - cur["start_min"]:
            best[c["date"]] = c
    return [best[d] for d in sorted(best)]


def main_nights(points: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The main sleep per date: the one Google marks as main, else the longest."""
    best: dict[str, dict[str, Any]] = {}
    for dp in points:
        n = normalize(dp)
        if n is None:
            continue
        cur = best.get(n["date"])
        key = (n["main_sleep"], n["end_min"] - n["start_min"])
        if cur is None or key > (cur["main_sleep"], cur["end_min"] - cur["start_min"]):
            best[n["date"]] = n
    return best


def error_reasons(body: Any) -> set[str]:
    """The machine-readable reasons of a Google error body: ErrorInfo details and the older errors[].reason."""
    err = body.get("error") if isinstance(body, dict) else None
    if not isinstance(err, dict):
        return set()
    out = {d.get("reason") for d in err.get("details") or [] if isinstance(d, dict)}
    out |= {e.get("reason") for e in err.get("errors") or [] if isinstance(e, dict)}
    return {r for r in out if isinstance(r, str) and r}


# ---- who may see what ----

def may_see(user: Any, share: dict[str, Any] | None) -> bool:
    """The person always; clinicians and researchers, and parents, only as the person allowed."""
    if getattr(user, "role", "") == "single":
        return True
    share = share or {}
    return bool(share.get("clinicians")) if getattr(user, "professional", False) else bool(share.get("parents"))


def clean_share(share: dict[str, Any] | None) -> dict[str, bool]:
    share = share or {}
    return {k: bool(share.get(k, DEFAULT_SHARE[k])) for k in SHARE_KEYS}


# ---- the service ----

class Wearables:
    def __init__(self, home: Path, config: GoogleConfig | None = None, http: Http | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 background: Callable[[Callable[[], Any]], None] | None = None):
        self.dir = Path(home) / "wearables"
        self.config = config or GoogleConfig()
        self.http = http or urllib_http
        self.sleep = sleep
        self.background = background or (lambda f: threading.Thread(target=f, daemon=True).start())

    # files and locking (the API and the hourly sync run in different processes)
    @property
    def state_path(self) -> Path:
        return self.dir / "state.json"

    @property
    def tokens_path(self) -> Path:
        return self.dir / "tokens.json"

    def night_dir(self, pid: str) -> Path:
        return self.dir / pid

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        with open(self.dir / ".lock", "a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def _update(self, fn: Callable[[dict[str, Any]], Any], path: Path | None = None) -> Any:
        path = path or self.state_path
        with self._locked():
            data = _read_json(path)
            out = fn(data)
            _write_json(path, data)
            return out

    def _profile_state(self, pid: str) -> dict[str, Any] | None:
        return (_read_json(self.state_path).get("profiles") or {}).get(pid)

    def _set_profile(self, pid: str, create: bool = False, **kw: Any) -> None:
        """Update a person's state; only `create` adds one (a sync must not bring back a disconnected person)."""
        def f(d: dict[str, Any]) -> None:
            profiles = d.setdefault("profiles", {})
            if pid in profiles or create:
                profiles.setdefault(pid, {}).update(kw)
        self._update(f)

    # ---- status ----

    def status(self, pid: str, persona: bool = False) -> dict[str, Any]:
        st = self._profile_state(pid) or {}
        connected = st.get("status") in ("connected", "reconnect")
        available = self.config.configured and not persona
        reason = ("" if available else
                  "Scripted people have no wearable." if persona else
                  "No wearable connection is set up on this portal yet.")
        devices = [{"id": d.id, "name": d.name, "via": d.via, "available": available,
                    "reason": "" if available else reason} for d in DEVICES]
        source = (st.get("source") or SOURCE) if connected else None
        return {"available": available, "reason": reason, "connected": connected,
                "device": device_name(source), "devices": devices, "other_wearables": OTHER_WEARABLES,
                "status": st.get("status") or "off", "source": source,
                "connected_at": st.get("connected_at"), "last_sync": st.get("last_sync"),
                "last_night": st.get("last_night"), "nights": st.get("nights", 0), "error": st.get("error"),
                "share": clean_share(st.get("share")) if connected else dict(DEFAULT_SHARE)}

    def agreed_to_research(self, pid: str) -> bool:
        """The person ticked that their nights may go into the comparison for the thesis."""
        st = self._profile_state(pid) or {}
        return st.get("status") in ("connected", "reconnect") and clean_share(st.get("share"))["research"]

    def connected(self) -> list[str]:
        return sorted(pid for pid, st in (_read_json(self.state_path).get("profiles") or {}).items()
                      if st.get("status") == "connected")

    # ---- connecting ----

    def start(self, pid: str, username: str, share: dict[str, Any] | None, now: datetime | None = None) -> tuple[str, str]:
        """(Google login URL, state); the state also goes into a cookie of the person's browser."""
        if not self.config.configured:
            raise WearableError("The Fitbit connection is not set up on this portal yet.")
        now = now or _now()
        state = secrets.token_urlsafe(24)

        def f(d: dict[str, Any]) -> None:
            pending = {k: v for k, v in (d.get("pending") or {}).items()
                       if (_parse_time(v.get("exp")) or now) > now}
            pending[state] = {"pid": pid, "username": username, "share": clean_share(share),
                              "exp": _iso(now + timedelta(minutes=STATE_MINUTES))}
            d["pending"] = pending
        self._update(f)
        url = AUTH_URL + "?" + urlencode({
            "client_id": self.config.client_id, "redirect_uri": self.config.redirect_uri,
            "response_type": "code", "scope": SCOPE_SLEEP, "access_type": "offline", "prompt": "consent",
            "state": state})
        return url, state

    def finish(self, state: str, code: str | None, cookie_state: str | None, error: str | None = None,
               now: datetime | None = None) -> str:
        """Check the way back from Google, store the tokens and the consent; the person's profile id."""
        now = now or _now()

        def take(d: dict[str, Any]) -> dict[str, Any] | None:
            return (d.get("pending") or {}).pop(state, None) if state else None
        pend = self._update(take)
        if not pend or not cookie_state or not hmac.compare_digest(state, cookie_state):
            raise WearableError("This login link is not valid (or was used already). Please start again in My week.")
        if (_parse_time(pend.get("exp")) or now) <= now:
            raise WearableError("The login took too long. Please start again in My week.")
        if error:
            raise WearableError("Nothing was connected: access was not granted on Google's page."
                                if error == "access_denied" else f"Google reported an error ({error}).")
        if not code:
            raise WearableError("Google sent no login code. Please start again in My week.")
        status, tok = self.http("POST", TOKEN_URL, data={
            "code": code, "client_id": self.config.client_id, "client_secret": self.config.client_secret,
            "redirect_uri": self.config.redirect_uri, "grant_type": "authorization_code"})
        if status != 200 or not tok.get("access_token"):
            raise WearableError(f"Google did not accept the login ({tok.get('error') or status}).")
        if SCOPE_SLEEP not in (tok.get("scope") or "").split():
            self._revoke(tok.get("refresh_token") or tok["access_token"])
            raise WearableError("Access to sleep data was not ticked on Google's page, so nothing was connected.")
        if not tok.get("refresh_token"):
            raise WearableError("Google gave no lasting access. Please disconnect the app in your Google account "
                                "and connect again.")
        st, body = self.http("GET", f"{API_URL}/users/me/identity",
                             headers={"Authorization": f"Bearer {tok['access_token']}"})
        if st == 400 and "ACCOUNT_NOT_LINKED" in json.dumps(body):
            self._revoke(tok["refresh_token"])
            raise WearableError("Your Fitbit is not linked to Google Health yet. Open the Google Health (Fitbit) app "
                                "on your phone, sign in with this Google account, and connect again.")
        pid = pend["pid"]
        self._store_tokens(pid, tok, now, create=True)
        self._set_profile(pid, create=True, source=SOURCE, status="connected", connected_at=_iso(now),
                          connected_by=pend.get("username"), share=clean_share(pend.get("share")),
                          error=None, last_sync=None, last_night=None, nights=0)
        self.background(lambda: self._safe_sync(pid))
        return pid

    def _store_tokens(self, pid: str, tok: dict[str, Any], now: datetime, create: bool = False) -> bool:
        """Store the tokens; a renewal (not `create`) only while the person is still connected, checked under the
        lock that disconnect deletes under, so a sync that renews meanwhile cannot write them back."""
        def f(d: dict[str, Any]) -> bool:
            if pid not in d and not create:
                return False
            cur = d.get(pid) or {}
            d[pid] = {"refresh_token": tok.get("refresh_token") or cur.get("refresh_token"),
                      "access_token": tok["access_token"],
                      "expires_at": _iso(now + timedelta(seconds=int(tok.get("expires_in") or 3600))),
                      "scope": tok.get("scope") or cur.get("scope")}
            return True
        return bool(self._update(f, self.tokens_path))

    def set_share(self, pid: str, share: dict[str, Any]) -> dict[str, Any]:
        st = self._profile_state(pid)
        if not st or st.get("status") not in ("connected", "reconnect"):
            raise WearableError("No Fitbit is connected.")
        self._set_profile(pid, share=clean_share(share))
        return self.status(pid)

    def disconnect(self, pid: str) -> dict[str, Any]:
        """Revoke the access at Google and delete everything stored for this person. {"deleted": anything was
        stored, "revoked": True (Google confirmed), False (failed: the access may still be active in the person's
        Google account) or None (no token was stored)}."""
        tok = _read_json(self.tokens_path).get(pid) or {}
        _read_json(self.state_path)     # a file that cannot be read stops here, before Google revokes anything
        revoked = None
        if tok.get("refresh_token") or tok.get("access_token"):
            revoked = self._revoke(tok.get("refresh_token") or tok["access_token"])
        with self._locked():            # one lock with the sync's writing of nights (sync)
            tokens = _read_json(self.tokens_path)
            state = _read_json(self.state_path)     # both read before either is written
            had = tokens.pop(pid, None) is not None
            _write_json(self.tokens_path, tokens)
            state["pending"] = {k: v for k, v in (state.get("pending") or {}).items() if v.get("pid") != pid}
            had = (state.get("profiles") or {}).pop(pid, None) is not None or had
            _write_json(self.state_path, state)
            nd = self.night_dir(pid)
            if nd.is_dir():
                shutil.rmtree(nd)
                had = True
        return {"deleted": had, "revoked": revoked}

    def _revoke(self, token: str) -> bool:
        """Whether Google confirmed the revoke. A failure does not stop the deletion of our copy."""
        try:
            status, _ = self.http("POST", REVOKE_URL, data={"token": token})
        except WearableError:
            return False
        return status == 200

    # ---- tokens and requests ----

    def _access_token(self, pid: str, now: datetime, force: bool = False) -> str:
        tok = _read_json(self.tokens_path).get(pid) or {}
        exp = _parse_time(tok.get("expires_at"))
        if not force and tok.get("access_token") and exp and exp - timedelta(seconds=60) > now:
            return tok["access_token"]
        if not tok.get("refresh_token"):
            raise ReconnectNeeded("No lasting access is stored. Please connect again.")
        status, body = self.http("POST", TOKEN_URL, data={
            "client_id": self.config.client_id, "client_secret": self.config.client_secret,
            "refresh_token": tok["refresh_token"], "grant_type": "refresh_token"})
        if status in (400, 401) and body.get("error") in ("invalid_grant", "unauthorized_client"):
            raise ReconnectNeeded("Google no longer accepts the connection (removed in the Google account, or unused "
                                  "for months). Please connect again.")
        if status != 200 or not body.get("access_token"):
            raise WearableError(f"Google did not renew the access ({body.get('error') or status}).")
        if not self._store_tokens(pid, body, now):
            raise WearableError("The Fitbit was disconnected meanwhile.")
        return body["access_token"]

    def _get(self, pid: str, url: str, now: datetime) -> dict[str, Any]:
        token = self._access_token(pid, now)
        refreshed = False
        for attempt in range(RETRIES + 1):
            status, body = self.http("GET", url, headers={"Authorization": f"Bearer {token}"})
            if status == 200:
                return body
            if status == 401 and not refreshed:
                token, refreshed = self._access_token(pid, now, force=True), True
                continue
            if status == 403:
                reasons = error_reasons(body)
                if reasons & PERSON_REASONS:
                    raise ReconnectNeeded("Google refused access to the sleep data. Please connect again.")
                raise WearableError(f"Google refused the request ({', '.join(sorted(reasons)) or 'no reason given'}),"
                                    " probably a problem of the portal's Google project; the next run tries again.")
            if (status == 429 or status >= 500) and attempt < RETRIES:
                self.sleep(2 ** attempt)
                continue
            err = (body.get("error") or {}) if isinstance(body.get("error"), dict) else {}
            raise WearableError(f"Google answered {status}{': ' + err['message'] if err.get('message') else ''}; "
                                "the next run tries again.")
        raise WearableError("Google answered too often with 'try later'; the next run tries again.")

    def fetch(self, pid: str, since: date, now: datetime) -> list[dict[str, Any]]:
        """All sleep data points that ended on `since` or later (reconciled across sources)."""
        points: list[dict[str, Any]] = []
        token = ""
        base = f"{API_URL}/users/me/dataTypes/sleep/dataPoints:reconcile"
        while True:
            q = {"filter": f'sleep.interval.civil_end_time >= "{since.isoformat()}"', "pageSize": str(PAGE_SIZE)}
            if token:
                q["pageToken"] = token
            body = self._get(pid, f"{base}?{urlencode(q)}", now)
            points += [p for p in body.get("dataPoints") or [] if isinstance(p, dict)]
            token = body.get("nextPageToken") or ""
            if not token:
                return points

    # ---- syncing ----

    def sync(self, pid: str, since: date | None = None, now: datetime | None = None) -> dict[str, Any]:
        """Fetch and store this person's nights; returns {written, nights, last_night}."""
        now = now or _now()
        st = self._profile_state(pid) or {}
        if st.get("status") != "connected":
            return {"written": 0, "skipped": "not connected"}
        if since is None:
            last = st.get("last_night")
            since = (date.fromisoformat(last) - timedelta(days=RECHECK_DAYS) if last
                     else now.date() - timedelta(days=FIRST_DAYS))
        try:
            nights = main_nights(self.fetch(pid, since, now))
        except ReconnectNeeded as e:
            self._set_profile(pid, status="reconnect", error=str(e), last_sync=_iso(now))
            raise
        except WearableError as e:
            self._set_profile(pid, error=str(e), last_sync=_iso(now))
            raise
        with self._locked():            # disconnect deletes under the same lock: no night is written after it
            state = _read_json(self.state_path)
            cur = (state.get("profiles") or {}).get(pid)
            if not cur or cur.get("status") != "connected":
                return {"written": 0, "skipped": "disconnected meanwhile"}
            written = 0
            nd = self.night_dir(pid)
            for day, n in sorted(nights.items()):
                p = nd / f"{day}.json"
                old = _read_night(p)
                if {k: v for k, v in old.items() if k != "fetched_at"} == n:
                    continue
                _write_json(p, {**n, "fetched_at": _iso(now)})
                written += 1
            stored = sorted(x.stem for x in nd.glob("*.json")) if nd.is_dir() else []
            last_night = stored[-1] if stored else None
            cur.update(last_sync=_iso(now), error=None, nights=len(stored), last_night=last_night)
            _write_json(self.state_path, state)
        return {"written": written, "nights": len(stored), "last_night": last_night}

    def _safe_sync(self, pid: str) -> None:
        try:
            self.sync(pid)
        except WearableError:
            pass         # recorded in the status; the hourly run tries again

    def sync_all(self, since: date | None = None, only: str | None = None, now: datetime | None = None,
                 out: Callable[[str], None] = print) -> int:
        failed = 0
        for pid in self.connected():
            if only and pid != only:
                continue
            try:
                r = self.sync(pid, since, now)
                out(f"{pid}: {r.get('written', 0)} night(s) written, {r.get('nights', 0)} stored, "
                    f"last {r.get('last_night') or '-'}")
            except WearableError as e:
                failed += 1
                out(f"{pid}: {e}")
        return failed

    # ---- reading ----

    def nights(self, pid: str, first: str | None = None, last: str | None = None) -> list[dict[str, Any]]:
        nd = self.night_dir(pid)
        if not nd.is_dir():
            return []
        out = []
        for p in sorted(nd.glob("*.json")):
            if (first and p.stem < first) or (last and p.stem > last):
                continue
            n = _read_night(p)
            if n:
                out.append(n)
        return out


def main(argv: list[str] | None = None) -> int:
    from .settings import load_settings

    ap = argparse.ArgumentParser(prog="python -m cmn_frontend.wearables", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync", help="fetch new nights of every connected person (hourly)")
    s.add_argument("--profile", help="only this person")
    s.add_argument("--since", type=date.fromisoformat, help="fetch again from this date (YYYY-MM-DD)")
    sub.add_parser("status", help="who is connected, last sync and errors")
    args = ap.parse_args(argv)
    w = Wearables(load_settings().home_dir)
    if args.cmd == "sync":
        if not w.config.configured:
            print("not set up: GOOGLE_HEALTH_CLIENT_ID, GOOGLE_HEALTH_CLIENT_SECRET and a redirect URI are missing")
            return 0
        return 1 if w.sync_all(args.since, args.profile) else 0
    for pid, st in sorted((_read_json(w.state_path).get("profiles") or {}).items()):
        print(f"{pid:16} {st.get('status', '-'):10} since {st.get('connected_at') or '-':21} "
              f"last sync {st.get('last_sync') or '-':21} nights {st.get('nights', 0):4}  {st.get('error') or ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
