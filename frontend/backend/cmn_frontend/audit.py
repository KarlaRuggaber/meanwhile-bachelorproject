"""The log of who changed logins and people (process/Registration.md 3.5): <home>/audit.jsonl, one JSON line per event.

Events: a person added or deleted, an invite created, revoked or used, a password reset, a clinician assigned or taken
off, a clinician's access switched, and the logins the study team adds, replaces or removes on the command line or
switches to professional and back. Who, what and when; never a token, a password or an email address. Not shown in
the portal: it is for the study team.

A line is appended with one write to a file opened with O_APPEND (owner-only), so lines from the portal's threads,
the command line and the timers never mix. A failed write is logged and does not undo what was done.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

FILE = "audit.jsonl"
COMMAND_LINE = "(command line)"     # `by` of what the study team did on the command line; no username has brackets

EVENTS = ("profile_created", "profile_deleted", "invite_created", "invite_revoked", "invite_used", "password_reset",
          "clinician_added", "clinician_removed", "access_changed", "login_added", "login_replaced", "login_removed",
          "professional_changed")
# Never written, whatever a caller passes (the test checks the file for them, too).
_SECRET = {"token", "password", "password_hash", "token_sha256", "email"}

log = logging.getLogger(__name__)


def now_iso(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class AuditLog:
    def __init__(self, home: Path):
        self.path = Path(home) / FILE

    def add(self, event: str, by: str | None, now: datetime | None = None, **fields: Any) -> None:
        if event not in EVENTS:
            raise ValueError(f"unknown audit event {event!r}")
        entry = {"at": now_iso(now), "event": event, "by": by,
                 **{k: v for k, v in fields.items() if k not in _SECRET and v is not None}}
        line = (json.dumps(entry, ensure_ascii=False, sort_keys=False) + "\n").encode("utf-8")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, line)
            finally:
                os.close(fd)
        except OSError as e:
            log.error("audit log %s: %s not written (%s)", self.path, event, e)

    def entries(self) -> list[dict[str, Any]]:
        """Every entry, oldest first (for the tests and the study team); a line that does not parse is skipped."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        out = []
        for line in text.splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out
