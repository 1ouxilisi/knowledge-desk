"""Request metrics: what the service can say about itself once it is public.

The point is not dashboards. It is that "P50 398 ms / P95 602 ms" currently
comes from a synthetic load test on one machine, and any real number has to
come from real requests. This records them the moment the service has any.

Kept deliberately small: an in-process, bounded window (500 samples). No
Prometheus, no external store — the container is ephemeral anyway, and a demo
that cannot explain its own numbers is worse than no numbers.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Deque, Dict, Optional, Tuple

LATENCY_WINDOW = 500
_STREAMING_PATHS = {"/api/chat", "/api/agent"}


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._started = time.time()
        self._requests = 0
        self._errors = 0
        self._refusals = 0
        self._answers = 0
        self._agent_runs = 0
        self._agent_tasks: Dict[str, int] = {
            "completed": 0, "awaiting_approval": 0, "cancelled": 0, "failed": 0,
        }
        self._latencies: Deque[Tuple[str, float]] = deque(maxlen=LATENCY_WINDOW)

    def request(self, path: str, status: int, ms: float) -> None:
        with self._lock:
            self._requests += 1
            if status >= 400:
                self._errors += 1
            # Streaming endpoints return their Response object as soon as headers
            # are ready, so middleware timing stops at ~4 ms and says nothing about
            # how long the user waited. Those are recorded by `stream()` instead.
            if path.startswith("/api/") and path not in _STREAMING_PATHS:
                self._latencies.append((path, ms))

    def task_created(self, status: str) -> None:
        with self._lock:
            if status not in self._agent_tasks:
                self._agent_tasks[status] = 0
            self._agent_tasks[status] += 1

    def stream(self, mode: str, ms: float, refused: Optional[bool]) -> None:
        """Record a finished conversation: how long the user waited, how it ended."""
        with self._lock:
            if mode == "agent":
                self._agent_runs += 1
            if refused is True:
                self._refusals += 1
            elif refused is False:
                self._answers += 1
            self._latencies.append((f"/api/{mode}", ms))

    def _percentile(self, values: list[float], q: float) -> float:
        if not values:
            return 0.0
        index = min(len(values) - 1, max(0, int(round(q * (len(values) - 1)))))
        return values[index]

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            samples = list(self._latencies)
            chats = [ms for path, ms in samples if path == "/api/chat"]
            agents = [ms for path, ms in samples if path == "/api/agent"]
            teams = [ms for path, ms in samples if path == "/api/team"]
            all_ms = [ms for _, ms in samples]
            answered = self._answers
            refused = self._refusals
            total = answered + refused
            return {
                "uptime_s": round(time.time() - self._started, 1),
                "requests": self._requests,
                "errors": self._errors,
                "answers": answered,
                "refusals": refused,
                "refusal_rate": round(refused / total, 3) if total else None,
                "agent_runs": self._agent_runs,
                "agent_tasks": dict(self._agent_tasks),
                "window": len(all_ms),
                "p50_ms": round(self._percentile(sorted(all_ms), 0.50), 1),
                "p95_ms": round(self._percentile(sorted(all_ms), 0.95), 1),
                "chat_p50_ms": round(self._percentile(sorted(chats), 0.50), 1),
                "chat_p95_ms": round(self._percentile(sorted(chats), 0.95), 1),
                "agent_p50_ms": round(self._percentile(sorted(agents), 0.50), 1),
                "agent_p95_ms": round(self._percentile(sorted(agents), 0.95), 1),
                "team_p50_ms": round(self._percentile(sorted(teams), 0.50), 1),
                "team_p95_ms": round(self._percentile(sorted(teams), 0.95), 1),
            }


METRICS = Metrics()
