"""Invite and reset links (process/Registration.md 3.3): <home>/invites.json, owner-only, on the store helper (jsonfile.py).

Nobody hands out passwords. A clinician makes a link, the person opens it and chooses their own username and
password; a forgotten password gets a reset link the same way.

Kinds:
- `patient`: a `single` login for the person (profile);
- `parent`: a `multi` login without `professional`, with only this person;
- `clinician`: a `multi` login with `professional` and `*` (command line only: `users invite`);
- `reset`: a new password for `username`. From the portal only for the person's own login and their parents'
  (auth.is_login_of), never for a login with `*` or `professional`; for those the study team uses `users reset`.

Who makes them (kinds_for): the clinicians assigned to the person (3.9) make `patient`, `parent` and `reset`; a parent
who added the person (Profile.created_by) makes the `patient` invite only, so a child added by a parent still gets
a login. Everybody else gets a 403.

A link is valid for INVITE_DAYS and works once. The token is secrets.token_urlsafe(32); only its SHA-256 is stored,
so the link is shown once, when it is made. A new patient invite revokes the person's open one, a new reset link
the open one for the same login. The link is <CMN_PORTAL_URL>/#invite=<token>: after the `#`, so it never reaches the
server's logs; the page sends the token in a POST body.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .audit import now_iso
from .jsonfile import UnreadableFile, locked, read_json, write_json
from .settings import PRODUCT_NAME

FILE = "invites.json"
INVITE_DAYS = 7
KINDS = ("patient", "parent", "clinician", "reset")
PORTAL_KINDS = ("patient", "parent", "reset")        # what the portal makes; `clinician` only on the command line
CONSENT_KINDS = ("patient", "parent")                # the invite page asks for consent (3.4)
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,100}$")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass
class Invite:
    id: str
    token_sha256: str
    kind: str
    profile: str | None             # None: a clinician invite, or a reset from the command line
    username: str | None            # reset: whose password; else None
    created_by: str | None
    created_at: str
    expires_at: str
    used_at: str | None = None
    used_by: str | None = None      # the login that was created, or whose password was set
    revoked_at: str | None = None

    def status(self, now: datetime | None = None) -> str:
        """open, used, revoked or expired."""
        if self.used_at:
            return "used"
        if self.revoked_at:
            return "revoked"
        if _parse(self.expires_at) <= (now or utcnow()):
            return "expired"
        return "open"

    def public(self, now: datetime | None = None) -> dict[str, Any]:
        """For the portal and the log: everything but the token's hash."""
        d = asdict(self)
        d.pop("token_sha256")
        d["status"] = self.status(now)
        return d


class InviteNotFound(LookupError):
    """No invite has this token (or this id)."""


class InviteClosed(RuntimeError):
    """The invite is used, revoked or expired (`status`), or no longer fits (a reset whose login changed)."""

    def __init__(self, status: str, message: str | None = None):
        self.status = status
        super().__init__(message or closed_message(status))


def closed_message(status: str) -> str:
    return {
        "used": "This link was used already. Please ask your clinician for a new one.",
        "revoked": "This link is no longer valid. Please ask your clinician for a new one.",
        "expired": "This link has expired. Please ask your clinician for a new one.",
    }.get(status, "This link is no longer valid. Please ask your clinician for a new one.")


NOT_FOUND = "This link is not valid. Please check that it was copied completely, or ask your clinician for a new one."


class InviteStore:
    def __init__(self, home: Path):
        self.path = Path(home) / FILE

    def all(self) -> list[Invite]:
        """Every invite; none while the file does not exist. A file that exists but cannot be read raises
        UnreadableFile, so no save can write a list with only one invite over it."""
        data = read_json(self.path, missing={"invites": []})
        entries = data.get("invites")
        if not isinstance(entries, list):
            raise UnreadableFile(self.path, 'no "invites" list')
        try:
            return [Invite(**d) for d in entries]
        except TypeError as e:
            raise UnreadableFile(self.path, f"an invite is incomplete or has an unknown field ({e})") from e

    def _save(self, invites: list[Invite]) -> None:
        """Only under locked(self.path)."""
        write_json(self.path, {"invites": [asdict(i) for i in invites]})

    def get(self, invite_id: str) -> Invite | None:
        return next((i for i in self.all() if i.id == invite_id), None)

    def find(self, token: str) -> Invite | None:
        """The invite with this token (any status), else None."""
        if not isinstance(token, str) or not _TOKEN_RE.match(token):
            return None
        digest = hash_token(token)
        found = None
        for inv in self.all():
            if hmac.compare_digest(inv.token_sha256, digest):
                found = inv
        return found

    def for_profile(self, profile: str) -> list[Invite]:
        return [i for i in self.all() if i.profile == profile]

    def create(self, kind: str, profile: str | None, created_by: str | None, username: str | None = None,
               now: datetime | None = None) -> tuple[Invite, str, list[Invite]]:
        """A new link: (the invite, its token, the open invites it revoked). The token is returned once and only its
        hash is stored. A patient invite revokes the person's open patient invite; a reset link the open reset link
        for the same login."""
        if kind not in KINDS:
            raise ValueError(f"kind: one of {', '.join(KINDS)}")
        if kind in ("patient", "parent") and not profile:
            raise ValueError(f"a {kind} invite needs a person")
        if kind == "reset" and not username:
            raise ValueError("a reset link needs the login (username)")
        now = now or utcnow()
        token = secrets.token_urlsafe(32)
        with locked(self.path):
            invites = self.all()
            revoked = []
            for inv in invites:
                same = ((kind == "patient" and inv.kind == "patient" and inv.profile == profile)
                        or (kind == "reset" and inv.kind == "reset" and inv.username == username))
                if same and inv.status(now) == "open":
                    inv.revoked_at = now_iso(now)
                    revoked.append(inv)
            taken = {i.id for i in invites}
            invite_id = "inv_" + secrets.token_hex(4)
            while invite_id in taken:
                invite_id = "inv_" + secrets.token_hex(4)
            inv = Invite(id=invite_id, token_sha256=hash_token(token), kind=kind, profile=profile,
                         username=username if kind == "reset" else None, created_by=created_by,
                         created_at=now_iso(now), expires_at=now_iso(now + timedelta(days=INVITE_DAYS)))
            invites.append(inv)
            self._save(invites)
        return inv, token, revoked

    def revoke(self, invite_id: str, now: datetime | None = None) -> Invite:
        """Revoke an open invite. InviteNotFound, or InviteClosed when it is used, revoked or expired already."""
        now = now or utcnow()
        with locked(self.path):
            invites = self.all()
            inv = next((i for i in invites if i.id == invite_id), None)
            if inv is None:
                raise InviteNotFound(invite_id)
            status = inv.status(now)
            if status != "open":
                raise InviteClosed(status, f"This link is {status} already.")
            inv.revoked_at = now_iso(now)
            self._save(invites)
        return inv

    def revoke_open(self, profile: str, now: datetime | None = None) -> list[Invite]:
        """Revoke every open invite of a person (when the person is deleted). Nothing open: no lock, no write."""
        now = now or utcnow()
        if not any(i.profile == profile and i.status(now) == "open" for i in self.all()):
            return []
        with locked(self.path):
            invites = self.all()
            out = []
            for inv in invites:
                if inv.profile == profile and inv.status(now) == "open":
                    inv.revoked_at = now_iso(now)
                    out.append(inv)
            if out:
                self._save(invites)
        return out

    def use(self, token: str, action: Callable[[Invite], str], now: datetime | None = None) -> Invite:
        """Use an invite once: under the lock it must still be open, `action(invite)` does what it is for (creates
        the login, or sets the password) and returns the username, and only then is the invite marked used. If
        `action` raises, the invite stays open and nothing is saved. Two accepts with the same link at the same
        moment: the second waits for the lock and finds it used (InviteClosed). InviteNotFound for an unknown
        token."""
        now = now or utcnow()
        digest = hash_token(token) if isinstance(token, str) and _TOKEN_RE.match(token) else None
        with locked(self.path):
            invites = self.all()
            inv = next((i for i in invites if digest and hmac.compare_digest(i.token_sha256, digest)), None)
            if inv is None:
                raise InviteNotFound("token")
            status = inv.status(now)
            if status != "open":
                raise InviteClosed(status)
            inv.used_by = action(inv)
            inv.used_at = now_iso(now)
            self._save(invites)
        return inv


# ---- who makes which invites (3.3, 3.9) ----

def manages(user: Any, profile: Any) -> bool:
    """An assigned clinician of this person: they manage the person's logins (invites, reset links, revoking)."""
    return user.role == "multi" and bool(user.professional) and user.username in (profile.clinicians or [])


def kinds_for(user: Any, profile: Any) -> tuple[str, ...]:
    """The invites this login may make (and list and revoke) for the person; () for none."""
    if manages(user, profile):
        return PORTAL_KINDS
    if user.role == "multi" and not user.professional and profile.created_by == user.username:
        return ("patient",)             # a parent who added the person: the person's own invite only
    return ()


# ---- the link and the email ----

def invite_link(token: str, base: str) -> str:
    """<CMN_PORTAL_URL>/#invite=<token>; without the setting the path alone ("/#invite=..."), which the page puts its
    own address in front of."""
    return f"{base.strip().rstrip('/')}/#invite={token}"


def expiry_text(expires_at: str) -> str:
    from .groundtruth import LOCAL_TZ
    return _parse(expires_at).astimezone(LOCAL_TZ).strftime("%d.%m.%Y, %H:%M")


def invite_email(kind: str, link: str, expires_at: str) -> tuple[str, str]:
    """Subject and text of the email with the link. It names nobody (the display name stays on our server)."""
    until = expiry_text(expires_at)
    where = ("Open it on your phone, with the study VPN switched on (the portal only opens there):"
             if kind == "patient" else
             "Open it on a device that reaches the portal: a phone with the study VPN switched on, or a device in "
             "the study's tailnet:")
    if kind == "reset":
        subject = f"{PRODUCT_NAME}: set a new password"
        intro = f"Here is a link to choose a new password for your {PRODUCT_NAME} login."
        after = "On the page you choose a new password; your username stays the same."
    elif kind == "parent":
        subject = f"{PRODUCT_NAME}: your invite as a parent"
        intro = (f"You were invited to {PRODUCT_NAME}, the study portal a clinician looks at together with the person "
                 "taking part, as their parent.")
        after = f"On the page you read what {PRODUCT_NAME} is for and choose your username and password."
    else:
        subject = f"{PRODUCT_NAME}: your invite"
        intro = (f"Your clinician invited you to {PRODUCT_NAME}, the study portal you look at together with "
                 "them.")
        after = f"On the page you read what {PRODUCT_NAME} is for and choose your username and password."
    text = "\n".join([
        "Hello,", "", intro, where, "", link, "",
        f"The link works once, until {until} (Swiss time). {after}", "",
        "If you did not expect this message, ignore it or ask your clinician.", "",
        "-- ",
        f"{PRODUCT_NAME} is not watched around the clock and is not an emergency service.", ""])
    return subject, text
