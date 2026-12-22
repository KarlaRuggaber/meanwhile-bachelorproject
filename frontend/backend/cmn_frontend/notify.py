"""Email to clinicians when a new flag comes up (process/Notifications.md).

Who: professionals (multi users with `professional`), with notifications on (the default) and an email address.
What is new for a clinician: an open risk flag of a person they may see (not a persona) whose newest day was not yet
notified to them. A flag counts as open unless this clinician marked it as seen up to its newest day: "seen" is kept
per person, and a parent's mark must not stop a clinician's message.

When:
- a daily digest from the clinician's digest hour (Europe/Zurich), once per day, only with something new;
- right away, between DAY_FROM and DAY_TO, for crisis or self-harm sites. These are also read from the newest,
  incomplete day (usually today; yesterday while today has no data yet): a visit is a fact, not a deviation from a range, so it needs no complete day. When the day completes, the
  portal's flag has the same newest day and is not sent again; the digest lists only what was not sent yet.

A message names nobody unless the clinician switched names on (then it holds the display names, e.g. "Lea M.", which go
through Resend), and never holds values, times, sites or flag texts.
The first run for a clinician records what is open without sending (otherwise everything open today would go out).

State in <home>/notify_state.json, settings in <home>/notify.json (both owner-only). Sending: SMTP, on the HP through
Resend from our own sending subdomain (SPF, DKIM, DMARC), with the settings from the environment (SMTP_HOST, SMTP_PORT,
SMTP_USER, SMTP_PASSWORD, MAIL_FROM, optional MAIL_REPLY_TO); the container reads them from /etc/default/cmn-notify.
Port 465: implicit TLS; any other port: STARTTLS.

    python -m cmn_frontend.notify run [--dry-run] [--user NAME]    # hourly at :25 (cmn-notify.timer)
    python -m cmn_frontend.notify run --demo --user NAME [--dry-run]  # one digest from the personas' open flags
    python -m cmn_frontend.notify seed [--user NAME]               # record what is open now, send nothing
"""

from __future__ import annotations

import argparse
import json
import os
import re
import smtplib
import ssl
import sys
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from pathlib import Path
from typing import Any, Callable, Iterable

from . import auth
from .groundtruth import LOCAL_TZ
from .jsonfile import UnreadableFile, locked, read_json, write_json
from .notes import NoteStore
from .profiles import Profile, ProfileStore
from .settings import PRODUCT_NAME, Settings, load_settings

SETTINGS_FILE = "notify.json"
STATE_FILE = "notify_state.json"
SENSITIVE = "sensitive_sites"           # the crisis or self-harm sites flag (observed.py)
DEFAULT_DIGEST_HOUR = 7
DIGEST_HOURS = list(range(5, 13))       # offered in Settings; the timer runs at :25
LOG_DAYS = 30
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def day_hours() -> tuple[int, int]:
    """Immediate messages only from DAY_FROM to DAY_TO (local time), CMN_NOTIFY_DAY="7-21" by default."""
    try:
        a, b = (int(x) for x in os.environ.get("CMN_NOTIFY_DAY", "7-21").split("-"))
        if 0 <= a < b <= 24:
            return a, b
    except ValueError:
        pass
    return 7, 21


def portal_url() -> str:
    return os.environ.get("CMN_PORTAL_URL", "").strip()


def _write_json(path: Path, data: Any) -> None:
    """Only under locked(path) (jsonfile.py)."""
    write_json(path, data, ensure_ascii=False)


def _read_json(path: Path) -> dict[str, Any]:
    """{} while the file does not exist. A file that exists but cannot be read raises UnreadableFile: both files
    hold every clinician's entry, and a save would otherwise write one clinician's over all the others."""
    return read_json(path, missing={})


# ---- settings per clinician ----

@dataclass
class Prefs:
    enabled: bool = True                # on by default for professionals; nothing is sent without an address
    email: str = ""
    digest_hour: int = DEFAULT_DIGEST_HOUR
    immediate: bool = True              # crisis or self-harm sites right away (daytime)
    names: bool = False                 # the display names ("Lea M.") in the message, sent through Resend

    @property
    def active(self) -> bool:
        return self.enabled and bool(self.email)


class PrefStore:
    def __init__(self, home: Path):
        self.path = Path(home) / SETTINGS_FILE

    def get(self, username: str) -> Prefs:
        d = _read_json(self.path).get("users", {}).get(username) or {}
        known = {k: v for k, v in d.items() if k in Prefs.__dataclass_fields__}
        return Prefs(**known)

    def save(self, username: str, prefs: Prefs) -> Prefs:
        prefs.email = prefs.email.strip()
        if prefs.email and not EMAIL_RE.match(prefs.email):
            raise ValueError("that does not look like an email address")
        if not 0 <= int(prefs.digest_hour) <= 23:
            raise ValueError("the digest hour must be between 0 and 23")
        prefs.digest_hour = int(prefs.digest_hour)
        with locked(self.path):
            data = _read_json(self.path)
            data.setdefault("users", {})[username] = asdict(prefs)
            _write_json(self.path, data)
        return prefs


# ---- what is new ----

@dataclass
class Item:
    profile_id: str
    name: str
    flag_id: str
    newest_day: str
    sensitive: bool


def is_open_for(flag: dict[str, Any], seen: dict[str, dict[str, Any]], username: str) -> bool:
    """Open for this clinician: no seen mark of their own up to the flag's newest day (marks of others don't count)."""
    mark = seen.get(flag["id"]) or {}
    if mark.get("by") != username:
        return True
    return not (flag.get("days") and mark.get("last_day", "") >= max(flag["days"]))


def running_day_sensitive(tl: dict[str, Any]) -> str | None:
    """The date of the newest, incomplete day (usually today; yesterday while today has no data yet) if it has crisis
    or self-harm sites, as the portal's flag counts them
    (current phase, data, not an away period, the risk switched on), else None."""
    days = tl.get("days") or []
    if not days:
        return None
    d = days[-1]
    obs = d.get("observed") or {}
    focus = ((tl.get("observed") or {}).get("focus") or {}).get(SENSITIVE) or {}
    if d.get("complete") or d.get("phase") != "current" or not obs.get("has_data"):
        return None
    if obs.get("day_type") == "away_period" or not focus.get("enabled", True):
        return None
    return d["date"] if obs.get("sensitive") else None


def candidate_flags(tl: dict[str, Any]) -> list[dict[str, Any]]:
    """The risk flags of a timeline, with crisis or self-harm sites of the running day joined into their flag."""
    flags = [f for f in (tl.get("observed") or {}).get("flags") or []
             if f.get("kind", "risk") == "risk" and f.get("days")]
    today = running_day_sensitive(tl)
    if today:
        old = next((f for f in flags if f["id"] == SENSITIVE), None)
        if old is None:
            flags.append({"id": SENSITIVE, "kind": "risk", "days": [today], "sensitive": True})
        elif today not in old["days"]:
            flags = [f for f in flags if f is not old] + [{**old, "days": [*old["days"], today]}]
    return flags


def new_items(p: Profile, flags: Iterable[dict[str, Any]], seen: dict[str, dict[str, Any]],
              notified: dict[str, str], username: str) -> list[Item]:
    out = []
    for f in flags:
        if not is_open_for(f, seen, username):
            continue
        newest = max(f["days"])
        if notified.get(f["id"], "") >= newest:
            continue
        out.append(Item(p.id, p.name, f["id"], newest, bool(f.get("sensitive")) or f["id"] == SENSITIVE))
    return out


# ---- the message ----

def _people(n: int) -> str:
    return "1 person" if n == 1 else f"{n} people"


def _needs(n: int) -> str:
    return "needs" if n == 1 else "need"


def compose(items: list[Item], names: bool, kind: str = "digest") -> tuple[str, str]:
    """(subject, text). `kind`: "digest" or "immediate" (crisis or self-harm sites only). The text says what is new on
    its own (the subject only repeats it for the inbox list). Never values, times, sites or flag texts; names only
    with `names`."""
    by_person: dict[str, list[Item]] = {}
    for it in items:
        by_person.setdefault(it.profile_id, []).append(it)
    urgent = [pid for pid, its in by_person.items() if any(i.sensitive for i in its)]
    first = {pid: its[0].name for pid, its in by_person.items()}
    day_from, day_to = day_hours()
    if kind == "immediate":
        who = ", ".join(first[p] for p in urgent) if names else _people(len(urgent))
        subject = f"{PRODUCT_NAME}: {who} {_needs(len(urgent))} a look"
        lines = [f"{who} {_needs(len(urgent))} a look: new visits to crisis or self-harm sites.", "",
                 f"This email comes right away ({day_from:02d}:00–{day_to:02d}:00) instead of waiting for the daily digest."]
    else:
        n = len(by_person)
        if names:
            subject = f"{PRODUCT_NAME}: new observations for {', '.join(first.values())}"
            lines = ["New observations since the last email:", ""]
            for pid, its in by_person.items():
                if pid in urgent:
                    more = len(its) - 1
                    lines.append(f"{first[pid]}: crisis or self-harm sites" + (f", {more} more new" if more else ""))
                else:
                    lines.append(f"{first[pid]}: {len(its)} new")
        else:
            has = "has" if n == 1 else "have"
            subject = f"{PRODUCT_NAME}: {_people(n)} {has} new observations" + (
                f" ({len(urgent)} {_needs(len(urgent))} a look)" if urgent else "")
            lines = [f"{_people(n)} {has} new observations since the last email."]
            if urgent:
                lines.append(f"{len(urgent)} of them {_needs(len(urgent))} a look." if n > 1 else "This person needs a look.")
    url = portal_url()
    body = lines + [""]
    body += ([f"Open the person list (in the tailnet): {url}", ""] if url else ["Open the person list in the portal.", ""])
    body += ["-- ",
             f"{PRODUCT_NAME} is not watched around the clock and is not an emergency service.",
             "You get this because notifications are on for your login. Change them under Settings → Notifications."]
    return subject, "\n".join(body) + "\n"


def test_message() -> tuple[str, str]:
    url = portal_url()
    return (f"{PRODUCT_NAME}: test message",
            "This is a test message. Notifications reach you at this address.\n\n"
            + (f"The portal (in the tailnet): {url}\n\n" if url else "")
            + f"{PRODUCT_NAME} is not watched around the clock and is not an emergency service.\n")


# ---- sending ----

class NotConfigured(RuntimeError):
    pass


@dataclass
class SmtpSender:
    host: str = field(default_factory=lambda: os.environ.get("SMTP_HOST", "").strip())
    port: int = field(default_factory=lambda: int(os.environ.get("SMTP_PORT") or 587))
    user: str = field(default_factory=lambda: os.environ.get("SMTP_USER", "").strip())
    password: str = field(default_factory=lambda: os.environ.get("SMTP_PASSWORD", ""), repr=False)
    sender: str = field(default_factory=lambda: os.environ.get("MAIL_FROM", "").strip())
    reply_to: str = field(default_factory=lambda: os.environ.get("MAIL_REPLY_TO", "").strip())  # no mailbox behind the sender
    timeout: float = 30.0

    @property
    def configured(self) -> bool:
        return bool(self.host and self.user and self.password)

    def send(self, to: str, subject: str, text: str) -> None:
        if not self.configured:
            raise NotConfigured("sending email is not set up on the server (SMTP_HOST, SMTP_USER, SMTP_PASSWORD)")
        msg = EmailMessage()
        msg["From"] = self.sender or self.user
        msg["To"] = to
        msg["Subject"] = subject
        # smtplib adds neither; mail without them looks like spam to many filters (GMX put the first ones in junk)
        msg["Date"] = formatdate(localtime=True)
        domain = parseaddr(str(msg["From"]))[1].rpartition("@")[2] or None
        msg["Message-ID"] = make_msgid(domain=domain)
        if self.reply_to:
            msg["Reply-To"] = self.reply_to
        msg.set_content(text)
        ctx = ssl.create_default_context()
        if self.port == 465:
            with smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout, context=ctx) as s:
                s.login(self.user, self.password)
                s.send_message(msg)
        else:
            with smtplib.SMTP(self.host, self.port, timeout=self.timeout) as s:
                s.starttls(context=ctx)
                s.login(self.user, self.password)
                s.send_message(msg)


# ---- one run ----

def professionals(settings: Settings) -> list[auth.User]:
    return [u for u in auth.UserStore(settings.home_dir).all() if u.professional and u.role == "multi"]


def _default_timeline(settings: Settings) -> Callable[[Profile], dict[str, Any]]:
    from . import api, fasl                 # api imports this module for its routes
    cfg = fasl.load_config(settings.fasl_config)
    cats = api.site_categories(settings)
    return lambda p: api.build_timeline(p, settings, cfg, help_sites=cats)   # as clinicians see it


class Notifier:
    def __init__(self, settings: Settings, sender: Any = None, now: datetime | None = None,
                 timeline: Callable[[Profile], dict[str, Any]] | None = None, log: Callable[[str], None] | None = None):
        self.settings = settings
        self.home = Path(settings.home_dir)
        self.sender = sender if sender is not None else SmtpSender()
        self.now = (now or datetime.now(LOCAL_TZ)).astimezone(LOCAL_TZ)
        self._timeline_fn = timeline
        self._timelines: dict[str, dict[str, Any]] = {}
        self.prefs = PrefStore(self.home)
        self.notes = NoteStore(self.home)
        self.log = log or (lambda s: print(s, file=sys.stderr))

    def timeline(self, p: Profile) -> dict[str, Any] | None:
        """The person's timeline as clinicians see it, once per run (the same for every clinician; only "seen"
        differs). None when it cannot be built: a broken day record of one person must not stop everyone's email
        (as in the person list); that person is skipped this run and tried again in the next."""
        if p.id not in self._timelines:
            if self._timeline_fn is None:
                self._timeline_fn = _default_timeline(self.settings)
            try:
                self._timelines[p.id] = self._timeline_fn(p)
            except UnreadableFile:      # a store file (care.json, ...) is everyone's: the run stops and says which
                raise
            except Exception as e:      # noqa: BLE001
                self.log(f"person {p.id}: no timeline ({type(e).__name__}); skipped this run")
                self._timelines[p.id] = None
        return self._timelines[p.id]

    def people(self, user: auth.User, personas: bool = False) -> list[Profile]:
        """The people this clinician may see. A profile without a source (waiting for its first data) has nothing
        to tell and is left out on purpose, not logged as "no timeline" every hour."""
        return [p for p in ProfileStore(self.settings).all()
                if p.source and user.can_see(p) and bool(p.persona) == personas]

    def items_for(self, user: auth.User, notified: dict[str, dict[str, str]], personas: bool = False) -> list[Item]:
        out: list[Item] = []
        for p in self.people(user, personas):
            tl = self.timeline(p)
            if tl is not None:
                out += new_items(p, candidate_flags(tl), self.notes.seen(p.id), notified.get(p.id, {}), user.username)
        return out

    # state: {"users": {name: {"notified": {pid: {flag: day}}, "last_digest": "YYYY-MM-DD"}}, "sent": [...]}
    # Only the notify runs write it. A run (or seed) holds its lock from loading to saving, so two runs at the same
    # time (the timer and one started by hand) take turns, and the second sees what the first sent.
    @property
    def state_path(self) -> Path:
        return self.home / STATE_FILE

    def _load(self) -> dict[str, Any]:
        return _read_json(self.state_path)

    def _save(self, state: dict[str, Any]) -> None:
        cut = (self.now - timedelta(days=LOG_DAYS)).isoformat(timespec="seconds")
        state["sent"] = [e for e in state.get("sent", []) if e.get("at", "") >= cut]
        _write_json(self.state_path, state)

    @staticmethod
    def _mark(ust: dict[str, Any], items: list[Item]) -> None:
        for it in items:
            ust.setdefault("notified", {}).setdefault(it.profile_id, {})[it.flag_id] = it.newest_day

    def seed(self, only: str | None = None) -> dict[str, int]:
        """Record what is open now as notified, without sending."""
        with locked(self.state_path):
            return self._seed(only)

    def _seed(self, only: str | None) -> dict[str, int]:
        state = self._load()
        out = {}
        for u in professionals(self.settings):
            if only and u.username != only:
                continue
            ust = state.setdefault("users", {}).setdefault(u.username, {"notified": {}, "last_digest": None})
            items = self.items_for(u, ust.get("notified", {}))
            self._mark(ust, items)
            out[u.username] = len(items)
        self._save(state)
        return out

    def run(self, dry_run: bool = False, only: str | None = None) -> list[dict[str, Any]]:
        """One pass over all clinicians. Returns what was sent (or would be, with `dry_run`)."""
        with locked(self.state_path):
            return self._run(dry_run, only)

    def _run(self, dry_run: bool, only: str | None) -> list[dict[str, Any]]:
        state = self._load()
        users_state = state.setdefault("users", {})
        local = self.now
        today = local.date().isoformat()
        day_from, day_to = day_hours()
        done: list[dict[str, Any]] = []
        try:
            for u in professionals(self.settings):
                if only and u.username != only:
                    continue
                prefs = self.prefs.get(u.username)
                if not prefs.active:
                    continue
                if u.username not in users_state:       # first run for this clinician: record, send nothing
                    first = self.items_for(u, {})       # read first: a stop here must not leave an empty record
                    ust = users_state[u.username] = {"notified": {}, "last_digest": None}
                    self._mark(ust, first)
                    self.log(f"{u.username}: first run, recorded what is open, nothing sent")
                    continue
                ust = users_state[u.username]
                items = self.items_for(u, ust.get("notified", {}))
                digest_due = local.hour >= prefs.digest_hour and ust.get("last_digest") != today
                if digest_due:
                    kind, send = "digest", items
                elif prefs.immediate and day_from <= local.hour < day_to:
                    kind, send = "immediate", [i for i in items if i.sensitive]
                else:
                    kind, send = "", []
                if send:
                    subject, text = compose(send, prefs.names, kind)
                    entry = {"at": local.isoformat(timespec="seconds"), "user": u.username, "kind": kind,
                             "people": len({i.profile_id for i in send}), "items": len(send)}
                    if dry_run:
                        done.append({**entry, "to": prefs.email, "subject": subject, "text": text})
                        continue
                    try:
                        self.sender.send(prefs.email, subject, text)
                    except Exception as e:      # noqa: BLE001  the next run tries again; others still get theirs
                        self.log(f"{u.username}: sending failed ({type(e).__name__}: {e}); tried again next run")
                        continue
                    self._mark(ust, send)
                    state.setdefault("sent", []).append(entry)
                    done.append(entry)
                if digest_due and not dry_run:
                    ust["last_digest"] = today          # an empty digest day is done too: later flags wait for tomorrow
        except BaseException:   # e.g. a file that cannot be read: what was sent is recorded, never sent twice
            if not dry_run:
                try:
                    self._save(state)
                except Exception as e:      # noqa: BLE001  logged; the error that stopped the run is the one raised
                    self.log(f"notify state not saved ({type(e).__name__}: {e})")
            raise
        if not dry_run:
            self._save(state)
        return done

    def demo(self, username: str, dry_run: bool = False) -> dict[str, Any] | None:
        """One digest from the personas' open flags, for showing what it looks like. Changes no state."""
        u = next((x for x in professionals(self.settings) if x.username == username), None)
        if u is None:
            raise ValueError(f"{username} is not a professional")
        prefs = self.prefs.get(username)
        items = self.items_for(u, {}, personas=True)
        if not items:
            return None
        subject, text = compose(items, prefs.names, "digest")
        if not dry_run:
            if not prefs.email:
                raise ValueError(f"{username} has no email address")
            self.sender.send(prefs.email, subject, text)
        return {"to": prefs.email, "subject": subject, "text": text}


def last_sent(home: Path, username: str) -> str | None:
    sent = [e["at"] for e in _read_json(Path(home) / STATE_FILE).get("sent", []) if e.get("user") == username]
    return max(sent) if sent else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m cmn_frontend.notify", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="send what is due (hourly)")
    r.add_argument("--dry-run", action="store_true", help="print what would be sent; send and record nothing")
    r.add_argument("--demo", action="store_true", help="one digest from the personas' open flags to --user")
    r.add_argument("--user", help="only this clinician")
    s = sub.add_parser("seed", help="record what is open now as notified, send nothing")
    s.add_argument("--user", help="only this clinician")
    a = ap.parse_args(argv)
    n = Notifier(load_settings())
    if a.cmd == "seed":
        for name, k in n.seed(a.user).items():
            print(f"{name}: {k} open flag(s) recorded", file=sys.stderr)
        return 0
    if a.demo:
        if not a.user:
            ap.error("--demo needs --user")
        out = n.demo(a.user, a.dry_run)
        print(json.dumps(out, indent=1, ensure_ascii=False) if out else "no open persona flags", file=sys.stderr)
        return 0
    if not a.dry_run:   # a person whose phone sent its first data gets the source before their flags are read
        for p in ProfileStore(n.settings).fill_in_sources():
            print(f"profile {p.id}: source {p.source} filled in", file=sys.stderr)
    done = n.run(a.dry_run, a.user)
    for e in done:
        print(json.dumps(e, ensure_ascii=False) if a.dry_run else
              f"{e['user']}: {e['kind']}, {e['people']} people, {e['items']} item(s)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
