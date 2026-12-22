"""A limit on failed attempts: the login today, the invite endpoints of PR 3 too (process/Registration.md 3.3).

The portal listens on 127.0.0.1 behind two proxies: Tailscale Serve for the tailnet and nginx for the phones in the
study VPN (gateway-vpn/README.md). Every request reaches it from 127.0.0.1, so a count per ``request.client`` would
let one mistyped password slow down every login. nginx sets ``X-Forwarded-For`` to the phone's tunnel address and
overwrites whatever the phone sent; Tailscale Serve sets it to the tailnet address and overwrites it too (checked on
the gateway 21.12., tailscale 1.104.7). So the key depends on whether the header is there:

- with ``X-Forwarded-For`` the limit counts per address: one phone's failures never slow down another phone or a
  clinician in the tailnet;
- without it (a proxy that sends none, as Serve might in another version, or a request on the gateway itself) it
  counts per username, so two people don't slow each other down. A request with the header never lands in this
  count, whatever username it sends.

The counts live in memory: restarting the portal clears them.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from contextlib import contextmanager
from typing import Callable, Iterator

from fastapi import HTTPException, Request

MAX_FAILURES = 10          # failed attempts per key within WINDOW_SECONDS; the next one waits until the oldest is older
WINDOW_SECONDS = 15 * 60
MAX_KEYS = 10_000          # keys kept at most, so made-up usernames cannot fill the memory
RUNNING_RETRY_SECONDS = 1  # Retry-After while a key is full only because of attempts still running


def limit_key(request: Request, fallback: str) -> str:
    """What a failed attempt counts under: the client's address when a proxy set X-Forwarded-For, else `fallback`
    (the username for /api/login). Both proxies overwrite the header, so it holds one address; should a list ever
    arrive, the last entry is the one written by the proxy in front of the portal."""
    addr = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
    return f"addr:{addr}" if addr else f"name:{fallback}"


class Attempt:
    """One attempt in progress (FailureLimit.attempt). Call failed() when the password or token was wrong."""

    def __init__(self) -> None:
        self.is_failed = False

    def failed(self) -> None:
        self.is_failed = True


class FailureLimit:
    """Failed attempts per key in a sliding window. A key with `max_failures` failures in the last `window` seconds
    is refused until the oldest of them is older than the window.

    An attempt takes its slot when it starts, under the lock, and gives it back unless it failed. So checking and
    counting are one step: attempts that arrive at the same moment (one phone can send about 40 at once over HTTP/2,
    AnyIO's thread pool) cannot all get past the limit before the first of them has failed (review of PR 93).
    Attempts still running are counted apart from the failures: a key that is full only because of them is told to
    try again in a moment, since they may well succeed (a double click with the right password after 9 failures),
    and only real failures set the long wait (second review of PR 93).

    A refused attempt does not count, so waiting always helps. A successful attempt gives back only its own slot and
    leaves the earlier failures: otherwise a participant could log in to their own account between guesses at
    somebody else's password and never reach the limit."""

    def __init__(self, max_failures: int = MAX_FAILURES, window: float = WINDOW_SECONDS,
                 clock: Callable[[], float] = time.monotonic, max_keys: int = MAX_KEYS):
        self.max_failures = max_failures
        self.window = window
        self.clock = clock
        self.max_keys = max_keys
        self._failures: dict[str, deque[float]] = {}     # in order of the latest attempt, the oldest first
        self._running: dict[str, int] = {}               # attempts in progress per key (at most the thread pool's)
        self._lock = threading.Lock()        # the sync routes run in a thread pool

    def _recent(self, key: str, now: float) -> deque[float]:
        """The key's failures within the window; a key with none left is forgotten. Call with the lock held."""
        times = self._failures.get(key, deque())
        while times and times[0] <= now - self.window:
            times.popleft()
        if not times:
            self._failures.pop(key, None)
        return times

    def _refusal(self, key: str, now: float) -> HTTPException | None:
        """Why `key` has to wait now, or None. Call with the lock held."""
        times = self._recent(key, now)
        if len(times) >= self.max_failures:
            wait = max(1, math.ceil(times[len(times) - self.max_failures] + self.window - now))
            minutes = math.ceil(wait / 60)
            return HTTPException(429, f"Too many failed attempts. Please try again in {minutes} "
                                      f"minute{'' if minutes == 1 else 's'}.", headers={"Retry-After": str(wait)})
        if len(times) + self._running.get(key, 0) >= self.max_failures:
            return HTTPException(429, "Too many attempts at the same time. Please try again in a moment.",
                                 headers={"Retry-After": str(RUNNING_RETRY_SECONDS)})
        return None

    def wait_seconds(self, key: str) -> int:
        """0 while `key` may try, else the seconds until it may try again (Retry-After)."""
        with self._lock:
            refusal = self._refusal(key, self.clock())
            return int(refusal.headers["Retry-After"]) if refusal else 0

    def _take(self, key: str) -> None:
        """Refuse with 429 (and Retry-After) while `key` has to wait, else take a slot."""
        with self._lock:
            refusal = self._refusal(key, self.clock())
            if refusal:
                raise refusal
            self._running[key] = self._running.get(key, 0) + 1
            if key in self._failures:
                self._failures[key] = self._failures.pop(key)   # to the end: the latest attempt

    def _end(self, key: str, failed: bool) -> None:
        """Give the slot back, or turn it into a failure."""
        with self._lock:
            running = self._running.pop(key, 0) - 1
            if running > 0:
                self._running[key] = running
            if not failed:
                return
            now = self.clock()
            times = self._recent(key, now)
            if key in self._failures:
                del self._failures[key]        # put back below, at the end: the latest attempt
            elif len(self._failures) >= self.max_keys:
                for k in list(self._failures):
                    self._recent(k, now)
                while len(self._failures) >= self.max_keys:   # still full: forget the key that tried longest ago
                    del self._failures[next(iter(self._failures))]
            self._failures[key] = times
            times.append(now)

    @contextmanager
    def attempt(self, key: str) -> Iterator[Attempt]:
        """One login (or invite) attempt under `key`: refused with 429 while the key has to wait, before the password
        or token is checked, so a refused attempt tells nothing about it. The slot turns into a failure only when the
        block calls `failed()`; a success or an error gives it back.

            with limit.attempt(key) as attempt:
                if not ok():
                    attempt.failed()
                    raise HTTPException(401, ...)
        """
        self._take(key)
        current = Attempt()
        try:
            yield current
        finally:
            self._end(key, current.is_failed)

    def keys(self) -> list[str]:
        """The keys with failures in the window, oldest attempt first (for the tests)."""
        with self._lock:
            now = self.clock()
            return [k for k in list(self._failures) if self._recent(k, now)]
