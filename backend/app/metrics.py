"""Request metrics: what the service can say about itself once it is public.

The point is not dashboards. It is that "P50 398 ms / P95 602 ms" currently
comes from a synthetic load test on one machine, and any real number has to
come from real requests. This records them the moment the service has any.

Kept deliberately small: a bounded window (500 samples). In product mode the
counters and window also mirror to the existing SQLite ``settings`` table (at
most once per 2 seconds, plus a forced flush on shutdown / metrics read) so a
restart does not erase the only real-traffic numbers. ``uptime_s`` still starts
from the current process. Still no Prometheus and no multi-replica aggregation.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from collections import deque
from typing import Any, Deque, Dict, Optional, Tuple

from .db import Database

LATENCY_WINDOW = 500
_STREAMING_PATHS = {"/api/chat", "/api/agent"}
_STATE_KEY = "metrics_state"
_SAVE_INTERVAL_S = 2.0


class Metrics:
    def __init__(self, db: Optional[Database] = None) -> None:
        self._lock = threading.Lock()
        self._started = time.time()
        self._requests = 0
        self._errors = 0
        self._refusals = 0
        self._answers = 0
        self._agent_runs = 0
        self._latencies: Deque[Tuple[str, float]] = deque(maxlen=LATENCY_WINDOW)
        self._db: Optional[Database] = None
        self._dirty = False
        self._last_save = 0.0
        if db is not None:
            self.attach(db)

    # ------------------------------------------------------------- persistence

    @staticmethod
    def _nonneg_int(value: Any) -> int:
        if isinstance(value, bool):
            return 0
        if isinstance(value, (int, float)) and value >= 0:
            return int(value)
        return 0

    def attach(self, db: Database) -> None:
        """Load persisted counters/window from ``settings`` (best effort)."""
        with self._lock:
            self._db = db
            try:
                row = db.query_one("SELECT value FROM settings WHERE key=?", (_STATE_KEY,))
                if row:
                    state = json.loads(row["value"])
                    if isinstance(state, dict):
                        self._requests = self._nonneg_int(state.get("requests"))
                        self._errors = self._nonneg_int(state.get("errors"))
                        self._refusals = self._nonneg_int(state.get("refusals"))
                        self._answers = self._nonneg_int(state.get("answers"))
                        self._agent_runs = self._nonneg_int(state.get("agent_runs"))
                        samples = state.get("latencies")
                        if isinstance(samples, list):
                            restored: list[Tuple[str, float]] = []
                            for item in samples:
                                if (
                                    isinstance(item, (list, tuple))
                                    and len(item) == 2
                                    and isinstance(item[0], str)
                                    and isinstance(item[1], (int, float))
                                    and not isinstance(item[1], bool)
                                ):
                                    restored.append((item[0], float(item[1])))
                            self._latencies.extend(restored[-LATENCY_WINDOW:])
            except Exception as exc:
                print(
                    f"[knowledge-desk] metrics state load failed: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
            self._last_save = time.monotonic()
            self._dirty = False

    def _persist_locked(self, force: bool = False) -> None:
        if self._db is None:
            return
        now = time.monotonic()
        if not force and now - self._last_save < _SAVE_INTERVAL_S:
            return
        payload = json.dumps(
            {
                "requests": self._requests,
                "errors": self._errors,
                "refusals": self._refusals,
                "answers": self._answers,
                "agent_runs": self._agent_runs,
                "latencies": [[path, ms] for path, ms in self._latencies],
            },
            ensure_ascii=False,
        )
        try:
            self._db.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (_STATE_KEY, payload),
            )
            self._last_save = now
            self._dirty = False
        except Exception as exc:
            print(
                f"[knowledge-desk] metrics state persist failed: {exc}",
                file=sys.stderr,
                flush=True,
            )

    def flush(self) -> None:
        with self._lock:
            if self._db is not None and self._dirty:
                self._persist_locked(force=True)

    # ---------------------------------------------------------------- recording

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
            self._dirty = True
            self._persist_locked()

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
            self._dirty = True
            self._persist_locked()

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
                "window": len(all_ms),
                "persisted": self._db is not None,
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
