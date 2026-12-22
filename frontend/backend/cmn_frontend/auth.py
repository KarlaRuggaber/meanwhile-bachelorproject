"""Logins: a local users file with hashed passwords, and signed session cookies.

    python -m cmn_frontend.users add anna --role single --profile ben
    python -m cmn_frontend.users add dr-meier --role multi --profiles all

Roles:
- "single": sees exactly one person profile (the simple view).
- "multi":  clinicians, parents: choose between their profiles and configure which devices
            belong to which person.

The users file (<home>/users.json) and the session key (<home>/session.key) stay on this machine;
neither is in git. Passwords are stored as scrypt hashes.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .jsonfile import UnreadableFile, locked, read_json, write_json

ROLES = ("single", "multi")
SESSION_COOKIE = "cmn_session"
SESSION_SECONDS = 12 * 3600
# New passwords (an invite, a reset link, the command line; process/Registration.md 3.3). The logins from before keep
# theirs until they change it.
MIN_PASSWORD = 10
# Usernames chosen on the invite page: lowercase, so nobody has to remember how they wrote it at the login.
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,39}$")


def check_new_password(password: str) -> None:
    if len(password or "") < MIN_PASSWORD:
        raise ValueError(f"password: at least {MIN_PASSWORD} characters")


def check_username(username: str) -> None:
    if not USERNAME_RE.match(username or ""):
        raise ValueError("username: 3 to 40 characters, lowercase letters, digits, . _ or -, starting with a letter "
                         "or digit")


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        kind, salt, digest = stored.split("$")
    except ValueError:
        return False
    if kind != "scrypt":
        return False
    return hmac.compare_digest(hash_password(password, bytes.fromhex(salt)), stored)


@dataclass
class User:
    username: str
    role: str                     # "single" | "multi"
    profiles: list[str] = field(default_factory=list)   # profile ids; ["*"] = all (multi only)
    password_hash: str = ""
    # a clinician or researcher (multi only, not a parent): their assistant also names the services
    # (organisations) a person's devices reached per hour and slot (assistant.services_context)
    professional: bool = False

    def can_see(self, profile: Any) -> bool:
        """Whether this login sees the person `profile` (a Profile: its id and its assigned clinicians).

        `*` sees everybody; otherwise the profiles in the login's own list, and for a clinician (professional) also
        the people they are assigned to (Profile.clinicians). Clinicians keep `*` for now; `users access <name>
        assigned` turns it into an empty list, and they then see exactly the people assigned to them, in the portal,
        the emails (notify.py) and the assistant, which all ask here (process/Registration.md 3.9)."""
        pid = profile.id
        if "*" in self.profiles or pid in self.profiles:
            return True
        return self.professional and self.role == "multi" and self.username in (getattr(profile, "clinicians", None) or ())

    @property
    def access(self) -> str:
        """For a clinician: "all" (`*`) or "assigned" (only the people assigned to them, and any listed)."""
        return "all" if "*" in self.profiles else "assigned"

    def public(self) -> dict[str, Any]:
        return {"username": self.username, "role": self.role, "profiles": self.profiles,
                "professional": self.professional}


class UserStore:
    def __init__(self, home: Path):
        self.path = Path(home) / "users.json"

    def all(self) -> list[User]:
        """Every login; none while the file does not exist. A file that exists but cannot be read raises
        UnreadableFile, so no save can write a list with only one login over it."""
        data = read_json(self.path, missing={"users": []})
        entries = data.get("users")
        if not isinstance(entries, list):
            raise UnreadableFile(self.path, 'no "users" list')
        try:
            return [User(**u) for u in entries]
        except TypeError as e:
            raise UnreadableFile(self.path, f"a login is incomplete or has an unknown field ({e})") from e

    def get(self, username: str) -> User | None:
        return next((u for u in self.all() if u.username == username), None)

    def find_login(self, username: str) -> User | None:
        """The login for what someone typed at the login page: the username as written, else the one login that
        matches it ignoring case (a phone that writes Lea for lea). Two old logins that differ only in case (new ones
        cannot, UserStore.create) match only as written."""
        users = self.all()
        exact = next((u for u in users if u.username == username), None)
        if exact is not None:
            return exact
        folded = [u for u in users if u.username.lower() == username.lower()]
        return folded[0] if len(folded) == 1 else None

    def _save(self, users: list[User]) -> None:
        """Only under locked(self.path): every change loads, changes and saves under the lock (jsonfile.py)."""
        write_json(self.path, {"users": [asdict(u) for u in users]})

    @staticmethod
    def _new_user(username: str, password: str, role: str, profiles: list[str], professional: bool) -> User:
        if role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}")
        if professional and role != "multi":
            raise ValueError("only a multi-profile user can be a professional")
        if not username or not password:
            raise ValueError("username and password are required")
        if role == "single" and (len(profiles) != 1 or profiles == ["*"]):
            raise ValueError("a single-profile user needs exactly one profile")
        return User(username, role, list(profiles), hash_password(password), professional)

    def add(self, username: str, password: str, role: str, profiles: list[str],
            professional: bool = False) -> User:
        """Add a login, or replace the one with this username, password included (the command line asks first)."""
        user = self._new_user(username, password, role, profiles, professional)
        with locked(self.path):
            users = [u for u in self.all() if u.username != username]
            self._save(users + [user])
        return user

    def create(self, username: str, password: str, role: str, profiles: list[str],
               professional: bool = False) -> User:
        """A new login from an invite (process/Registration.md 3.3): never replaces one. UserExists if the username
        is taken (also written another way, Lea for lea), or, for the person's own login (`single`), if their
        profile has one already: a person has one login, a forgotten password gets a reset link. ValueError for a
        username or password that does not fit the rules."""
        check_username(username)
        check_new_password(password)
        user = self._new_user(username, password, role, profiles, professional)     # hashing: before the lock
        with locked(self.path):
            users = self.all()
            if any(u.username.lower() == username.lower() for u in users):
                raise UserExists("This username is taken. Please choose another one.")
            if role == "single" and any(u.role == "single" and u.profiles == user.profiles for u in users):
                raise UserExists("This person has a login already.")
            self._save(users + [user])
        return user

    def patient_login(self, profile_id: str) -> User | None:
        """The person's own login (role `single`), if they have one."""
        return next((u for u in self.all() if u.role == "single" and u.profiles == [profile_id]), None)

    def parents(self, profile_id: str) -> list[User]:
        """Parents of a person: logins with `multi`, without `professional` and without `*`, whose list names them."""
        return [u for u in self.all() if is_parent_of(u, profile_id)]

    def set_access(self, username: str, access: str) -> User:
        """A clinician sees everybody ("all", `*`) or only the people assigned to them ("assigned": `*` is taken out of
        their list, User.can_see). Profiles listed by id stay in the list, so nobody is dropped without notice
        (review of PR 96). Only for clinicians (multi with professional)."""
        if access not in ("all", "assigned"):
            raise ValueError("access: all or assigned")
        with locked(self.path):
            users = self.all()
            user = next((u for u in users if u.username == username), None)
            if user is None:
                raise ValueError(f"no user {username}")
            if user.role != "multi" or not user.professional:
                raise ValueError("only a clinician (multi with professional) can be switched; a parent's list is "
                                 "their own people")
            user.profiles = ["*"] if access == "all" else [p for p in user.profiles if p != "*"]
            self._save(users)
        return user

    def set_professional(self, username: str, on: bool) -> User:
        with locked(self.path):
            users = self.all()
            user = next((u for u in users if u.username == username), None)
            if user is None:
                raise ValueError(f"no user {username}")
            if on and user.role != "multi":
                raise ValueError("only a multi-profile user can be a professional")
            user.professional = on
            self._save(users)
        return user

    def set_password(self, username: str, password: str) -> None:
        if not password:
            raise ValueError("password is required")
        password_hash = hash_password(password)       # the slow part, before the lock
        with locked(self.path):
            users = self.all()
            for u in users:
                if u.username == username:
                    u.password_hash = password_hash
                    self._save(users)
                    return
        raise KeyError(username)

    def grant(self, username: str, profile_id: str) -> None:
        with locked(self.path):
            users = self.all()
            for u in users:
                if u.username == username and profile_id not in u.profiles:
                    u.profiles.append(profile_id)
            self._save(users)

    def remove(self, username: str) -> bool:
        with locked(self.path):
            users = self.all()
            keep = [u for u in users if u.username != username]
            self._save(keep)
        return len(keep) != len(users)

    def verify(self, username: str, password: str) -> User | None:
        u = self.find_login(username)
        if u is None:
            hash_password(password)       # same work for unknown users
            return None
        return u if check_password(password, u.password_hash) else None


class UserExists(ValueError):
    """UserStore.create(): the username is taken, or the person has a login already."""


def is_parent_of(user: User, profile_id: str) -> bool:
    """A parent's login for this person: multi, not a clinician, not `*`, and the person in its own list."""
    return (user.role == "multi" and not user.professional and "*" not in user.profiles
            and profile_id in user.profiles)


def is_login_of(user: User, profile_id: str) -> bool:
    """A login that belongs to this person: their own (single) or a parent's. Only these get reset links from the
    portal; never a login with `*` or `professional`, since every clinician sees every person and could otherwise
    reset another clinician's password and log in as them (process/Registration.md 3.3)."""
    if user.role == "single":
        return user.profiles == [profile_id]
    return is_parent_of(user, profile_id)


def _session_key(home: Path) -> bytes:
    p = Path(home) / "session.key"
    try:
        return p.read_bytes()
    except OSError:
        p.parent.mkdir(parents=True, exist_ok=True)
        key = secrets.token_bytes(32)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key)
        return key


def session_stamp(home: Path, user: User) -> str:
    """Ties a session to the login's password as it is now: a new password (a reset link, `users passwd`, `users add
    --replace`) changes it, and so does a new login that takes over the username of a removed one. So such a change
    ends every session that was open before (review of PR 96). A keyed hash of the stored hash, not readable from the
    cookie."""
    return hmac.new(_session_key(home), user.password_hash.encode(), hashlib.sha256).hexdigest()[:16]


def make_session(home: Path, username: str, now: float | None = None, stamp: str = "") -> str:
    payload: dict[str, Any] = {"u": username, "exp": int((now or time.time()) + SESSION_SECONDS)}
    if stamp:
        payload["g"] = stamp
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
    sig = hmac.new(_session_key(home), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def login_session(home: Path, user: User, now: float | None = None) -> str:
    """The session cookie for this login, with its stamp (session_stamp)."""
    return make_session(home, user.username, now, session_stamp(home, user))


def session_user(home: Path, token: str | None, users: "UserStore", now: float | None = None) -> User | None:
    """The login of a valid, unexpired session whose stamp still fits the login's password, else None. A session from
    before the stamp (or before a new password) is refused: its holder logs in again."""
    data = _session_data(home, token, now)
    if data is None:
        return None
    user = users.get(str(data.get("u") or ""))
    if user is None or not hmac.compare_digest(str(data.get("g") or ""), session_stamp(home, user)):
        return None
    return user


def read_session(home: Path, token: str | None, now: float | None = None) -> str | None:
    """Username of a valid, unexpired session token, else None (without checking its stamp: session_user does)."""
    data = _session_data(home, token, now)
    return data.get("u") if data is not None else None


def _session_data(home: Path, token: str | None, now: float | None = None) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    body, sig = token.rsplit(".", 1)
    good = hmac.new(_session_key(home), body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, good):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(body.encode()))
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("exp", 0) < (now or time.time()):
        return None
    return data
