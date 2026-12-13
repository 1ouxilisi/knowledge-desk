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
