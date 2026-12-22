"""Reading and saving the portal's own JSON files: profiles, logins, care plans, notes, notification and wearable
state, assistant settings and the sites marked as not relevant (process/Registration.md, 3.8).

A file that does not exist yet is the store's empty start. A file that exists but cannot be read or parsed (a
trailing comma after a hand edit, a wrong owner, a disk error) is an error that names the file. The stores read
the whole file, change one entry and write the whole file back, so reading such a file as empty would replace
every other entry with nothing on the next save: one comma in profiles.json, then any save, and every person
was gone (review of the registration proposal, PR 88).

Saves are locked. A store loads, changes and writes the file under `locked(path)`: an exclusive flock on
<file>.lock next to it, so two saves at the same moment (two API threads, the portal and a command line in its own
process, a timer) run one after the other and the second never drops what the first wrote. Reads that save nothing
take no lock; the write itself stays atomic (temp file and os.replace), so a read never sees half a file.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Iterator


class UnreadableFile(RuntimeError):
    """A store's file exists but cannot be read or parsed. Nothing is written over it.

    Not a ValueError or OSError on purpose: the API turns ValueError into a 400 (a wrong input), and some
    callers read a missing or broken optional file as empty with `except (OSError, ValueError)`.
    """

    def __init__(self, path: Path | str, reason: str, name: str | None = None):
        self.path = Path(path)
        self.reason = reason
        self.name = name or self.path.name
        super().__init__(f"{self.path} cannot be read ({reason}). Nothing was written; "
                         "fix the file or restore it from a backup.")

    @property
    def public(self) -> str:
        """For the API's answer: the file's name, not the server's folders."""
        return (f"{self.name} cannot be read ({self.reason}). Nothing was changed; "
                "fix the file on the server or restore it from a backup.")


def read_json(path: Path | str, missing: Any = None, kind: type = dict, name: str | None = None) -> Any:
    """The parsed file, or `missing` when it does not exist. UnreadableFile when it exists but cannot be read, is
    not JSON, or is not a `kind` at the top (an object by default). `name`: how the API names the file (default: the
    file's name), e.g. with its folder when the name alone is ambiguous."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return missing
    except OSError as e:
        raise UnreadableFile(path, e.strerror or type(e).__name__, name) from e
    except UnicodeDecodeError as e:
        raise UnreadableFile(path, f"not UTF-8 text: {e.reason} at byte {e.start}", name) from e
    try:
        data = json.loads(text)
    except ValueError as e:
        raise UnreadableFile(path, f"not valid JSON: {e}", name) from e
    if not isinstance(data, kind):
        raise UnreadableFile(path, f"expected a JSON {_JSON_NAME.get(kind, kind.__name__)} at the top, "
                                   f"found {_JSON_NAME.get(type(data), type(data).__name__)}", name)
    return data


_JSON_NAME = {dict: "object", list: "array", str: "string", int: "number", float: "number", bool: "true or false",
              type(None): "null"}


class LockedTwice(RuntimeError):
    """`locked()` asked for a file this thread already holds: a second flock on a new open of the lock file would
    wait forever for the first (the lock belongs to the open file, not to the process). A bug in the store, raised
    instead of hanging."""


_held = threading.local()


def lock_path(path: Path | str) -> Path:
    """The lock file of a store file: <file>.lock in the same folder."""
    path = Path(path)
    return path.with_name(path.name + ".lock")


@contextlib.contextmanager
def locked(path: Path | str) -> Iterator[None]:
    """Hold the exclusive lock of the store file `path` for one load, change and save.

    An fcntl.flock on <file>.lock, opened fresh for each operation, so it holds across threads (each open is its own
    lock) and across processes (the portal in its container, `docker exec`, the command line, the timers: the lock
    file lies next to the store file on the same volume). Take it once per operation and never inside an operation
    that already holds it: a second `locked()` on the same file in the same thread raises LockedTwice instead of
    waiting forever. Closing the file releases the lock, also when the process dies."""
    path = Path(path)
    key = str(path.resolve())
    held: set[str] = _held.__dict__.setdefault("paths", set())
    if key in held:
        raise LockedTwice(f"{path} is already locked by this thread")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path(path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        held.add(key)
        try:
            yield
        finally:
            held.discard(key)
    finally:
        os.close(fd)


def write_json(path: Path | str, data: Any, ensure_ascii: bool = True, sort_keys: bool = False) -> None:
    """Write the whole file at once: a temp file in the same folder (owner-only), then os.replace, so a reader sees
    the old file or the new one, never half of it. Called by a store inside `locked(path)`."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, ensure_ascii=ensure_ascii, sort_keys=sort_keys)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
