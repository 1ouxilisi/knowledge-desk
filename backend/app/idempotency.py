"""Durable replay cache for streaming chat / agent requests.

A retry can arrive after the process that produced the first stream has
restarted (rolling deploy, crash, OOM).  Memory alone would treat it as a new
request and run the model/tools a second time.  In product mode completed
event streams therefore go into the existing SQLite file; ephemeral/demo mode
keeps the bounded in-memory cache only.

Entries are bounded by count and TTL (default 256 / 24 h).  The cache stores
the already-emitted SSE events, not raw prompts or model state.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .db import Database

EventList = List[Tuple[str, Dict[str, Any]]]


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def default_limit() -> int:
    return max(1, _env_int("RAG_IDEMPOTENCY_LIMIT", 256))


def default_ttl_seconds() -> int:
    return max(0, _env_int("RAG_IDEMPOTENCY_TTL", 24 * 3600))


class IdempotencyStore:
    def __init__(
        self,
        db: Optional[Database] = None,
        limit: int = 256,
        ttl_seconds: int = 24 * 3600,
    ) -> None:
        self.db = db
        self.limit = max(1, int(limit))
        self.ttl_seconds = max(0, int(ttl_seconds))
        self._lock = threading.Lock()
        # request_id -> (created_at, events)
        self._memory: "OrderedDict[str, Tuple[float, EventList]]" = OrderedDict()

    @staticmethod
    def _valid_events(raw: Any) -> Optional[EventList]:
        if not isinstance(raw, list):
            return None
        events: EventList = []
        for item in raw:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                return None
            event, data = item
            if not isinstance(event, str) or not isinstance(data, dict):
                return None
            events.append((event, data))
        return events

    def load(self, request_id: str, now: Optional[float] = None) -> Optional[EventList]:
        if not request_id:
            return None
        current = time.time() if now is None else now
        if self.db is not None:
            try:
                row = self.db.query_one(
                    "SELECT events_json, created_at FROM stream_idempotency WHERE request_id=?",
                    (request_id,),
                )
                if row is not None:
                    expired = self.ttl_seconds > 0 and current - float(row["created_at"]) > self.ttl_seconds
                    if expired:
                        self.db.execute(
                            "DELETE FROM stream_idempotency WHERE request_id=?", (request_id,)
                        )
                    else:
                        events = self._valid_events(json.loads(row["events_json"]))
                        if events is not None:
                            return events
            except Exception as exc:  # fall back to memory if the DB is unavailable
                print(
                    f"[knowledge-desk] idempotency load failed: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
        with self._lock:
            cached = self._memory.get(request_id)
            if cached is None:
                return None
            created_at, events = cached
            if self.ttl_seconds > 0 and current - created_at > self.ttl_seconds:
                self._memory.pop(request_id, None)
                return None
            if self.db is None:
                self._memory.move_to_end(request_id)
            return list(events)

    def save(self, request_id: str, events: Sequence[Tuple[str, Dict[str, Any]]], now: Optional[float] = None) -> None:
        if not request_id:
            return
        current = time.time() if now is None else now
        snapshot: EventList = [(str(event), dict(data)) for event, data in events]
        with self._lock:
            self._memory[request_id] = (current, list(snapshot))
            self._memory.move_to_end(request_id)
            while len(self._memory) > self.limit:
                self._memory.popitem(last=False)
            if self.db is None:
                return
            try:
                payload = json.dumps(
                    [[event, data] for event, data in snapshot], ensure_ascii=False
                )
                conn = self.db.connect()
                with conn:
                    conn.execute(
                        "INSERT INTO stream_idempotency(request_id, events_json, created_at) "
                        "VALUES (?,?,?) "
                        "ON CONFLICT(request_id) DO UPDATE SET "
                        "events_json=excluded.events_json, created_at=excluded.created_at",
                        (request_id, payload, current),
                    )
                    if self.ttl_seconds > 0:
                        conn.execute(
                            "DELETE FROM stream_idempotency WHERE created_at < ?",
                            (current - self.ttl_seconds,),
                        )
                    extra = conn.execute(
                        "SELECT request_id FROM stream_idempotency "
                        "ORDER BY created_at DESC LIMIT -1 OFFSET ?",
                        (self.limit,),
                    ).fetchall()
                    if extra:
                        conn.executemany(
                            "DELETE FROM stream_idempotency WHERE request_id=?",
                            [(row[0],) for row in extra],
                        )
            except Exception as exc:
                print(
                    f"[knowledge-desk] idempotency persist failed: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
