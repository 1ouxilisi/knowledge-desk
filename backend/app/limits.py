"""Cheap protection for a public demo: per-IP rate limit and an optional token.

Not a quota system. A free Space runs a cross encoder on every chat request,
so one crawler looping the endpoint makes the demo unusable for everyone else.
A 60-second sliding window per IP is enough to stop that; it is not enough to
stop a botnet, and it says so instead of pretending otherwise.

Both are off by default (`RAG_RATE_LIMIT=0`, no `RAG_API_TOKEN`). The Space sets
the limit to 30/min because it is actually public.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from typing import Deque, Dict, Optional, Tuple

WINDOW_S = 60
LOGIN_MAX_KEYS = 4096


class RateLimiter:
    def __init__(self, per_minute: int = 0) -> None:
        self.per_minute = max(0, int(per_minute))
        self._lock = threading.Lock()
        self._events: Dict[str, Deque[float]] = {}

    def check(self, key: str) -> Tuple[bool, int]:
        """True when allowed; otherwise the number of seconds to wait."""
        if self.per_minute <= 0:
            return True, 0
        now = time.monotonic()
        with self._lock:
            events = self._events.get(key)
            if events is None:
                events = deque(maxlen=self.per_minute)
                self._events[key] = events
            while events and now - events[0] > WINDOW_S:
                events.popleft()
            if len(events) >= self.per_minute:
                return False, max(1, int(WINDOW_S - (now - events[0])) + 1)
            events.append(now)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._events.clear()


def client_key(host: str, forwarded: str = "") -> str:
    """Behind a platform proxy every request looks like one IP, so the limit
    would become a global one. Prefer the first X-Forwarded-For entry.

    That header can be forged; this limiter is a crawler brake, not a security
    boundary, and the docstring says so instead of implying otherwise.
    """
    first = (forwarded or "").split(",")[0].strip()
    return first or host or "-"


def token_from_env(env: Optional[dict] = None) -> str:
    source = env if env is not None else os.environ
    return (source.get("RAG_API_TOKEN") or "").strip()


# Process-wide limiter, configured once from the environment.
LIMITER = RateLimiter(int(os.environ.get("RAG_RATE_LIMIT", "0") or 0))

class LoginGuard:
    """Per-account failed-login throttle held in process memory.

    After ``max_failures`` failures inside ``lock_seconds`` the account's email
    is refused with 429 until the oldest failure ages out.  This is deliberately
    account-level so rotating source IPs does not reset the count; trade-off is
    that someone who knows an email can temporarily lock it, which is why the
    lockout is short and configurable.  Restarting the process clears it.
    """

    def __init__(self, max_failures: int = 5, lock_seconds: int = 300) -> None:
        self.max_failures = max(0, int(max_failures))
        self.lock_seconds = max(1, int(lock_seconds))
        self._lock = threading.Lock()
        self._failures: Dict[str, Deque[float]] = {}

    def retry_after(self, key: str, now: Optional[float] = None) -> int:
        if self.max_failures <= 0:
            return 0
        current = time.monotonic() if now is None else now
        with self._lock:
            events = self._events(key, current)
            if len(events) >= self.max_failures:
                return max(1, int(self.lock_seconds - (current - events[0])) + 1)
            return 0

    def record_failure(self, key: str, now: Optional[float] = None) -> int:
        if self.max_failures <= 0:
            return 0
        current = time.monotonic() if now is None else now
        with self._lock:
            if len(self._failures) >= LOGIN_MAX_KEYS and key not in self._failures:
                self._failures.pop(next(iter(self._failures)), None)
            events = self._events(key, current)
            events.append(current)
            if len(events) >= self.max_failures:
                return max(1, int(self.lock_seconds - (current - events[0])) + 1)
            return 0

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)

    def reset_all(self) -> None:
        with self._lock:
            self._failures.clear()

    def _events(self, key: str, current: float) -> Deque[float]:
        events = self._failures.get(key)
        if events is None:
            events = deque(maxlen=self.max_failures)
            self._failures[key] = events
        while events and current - events[0] >= self.lock_seconds:
            events.popleft()
        if not events:
            self._failures.pop(key, None)
            events = deque(maxlen=self.max_failures)
            self._failures[key] = events
        return events


# Process-wide failed-login throttle, configured once from the environment.
LOGIN_GUARD = LoginGuard(
    int(os.environ.get("RAG_LOGIN_MAX_FAILURES", "5") or 0),
    int(os.environ.get("RAG_LOGIN_LOCK_SECONDS", "300") or 300),
)
