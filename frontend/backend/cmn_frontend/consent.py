"""Consent records (process/Registration.md 3.4): <home>/consent.json, owner-only, on the store helper (jsonfile.py).

- `participant`: the person (or a parent) agreed on the invite page, with the required checkbox under the study
  information. Written when the invite is accepted: the profile, the new username, the role, the time and the version
  of the text they saw (CONSENT_VERSION).
- `guardian`: a person under 18 was added, and whoever added them confirmed that the parents agreed. A clinician
  ticks "The parents agreed to taking part", a parent "I'm a parent or legal guardian and I agree"; `as` says which.

Entries are only ever added; deleting a person keeps their records. Before real patients take part, the ethics
commission decides whether the checkbox is enough as their consent.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from .audit import now_iso
from .jsonfile import UnreadableFile, locked, read_json, write_json

FILE = "consent.json"
# The version of the study information and consent text on the invite page. Raise it whenever that text changes:
# the page sends the version it showed, and an accept with another one is refused, so a record never claims a text
# the person did not see.
CONSENT_VERSION = 5          # 5: a person's days can become part of the typical range others are compared with
                             # (4: the name is replaced for the assistant, names in emails go through Resend;
                             # 3: the assistant doesn't get the name; process/Registration.md 3.6)
GUARDIAN_AS = ("clinician", "parent")


class ConsentStore:
    def __init__(self, home: Path):
        self.path = Path(home) / FILE

    def all(self) -> list[dict[str, Any]]:
        """Every record; none while the file does not exist. A file that exists but cannot be read raises
        UnreadableFile, so no save can write one record over all the others."""
        data = read_json(self.path, missing={"entries": []})
        entries = data.get("entries")
        if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
            raise UnreadableFile(self.path, 'no "entries" list')
        return entries

    def _add(self, entry: dict[str, Any]) -> dict[str, Any]:
        with locked(self.path):
            entries = self.all()
            entries.append(entry)
            write_json(self.path, {"entries": entries}, ensure_ascii=False)
        return entry

    def participant(self, profile: str | None, username: str, role: str, version: int,
                    now: datetime | None = None) -> dict[str, Any]:
        return self._add({"kind": "participant", "profile": profile, "username": username, "role": role,
                          "at": now_iso(now), "version": version})

    def guardian(self, profile: str, by: str, as_: str, now: datetime | None = None) -> dict[str, Any]:
        if as_ not in GUARDIAN_AS:
            raise ValueError(f"as: one of {', '.join(GUARDIAN_AS)}")
        return self._add({"kind": "guardian", "profile": profile, "by": by, "as": as_, "at": now_iso(now)})

    def for_profile(self, profile: str) -> list[dict[str, Any]]:
        return [e for e in self.all() if e.get("profile") == profile]
