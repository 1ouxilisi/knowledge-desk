"""Persistent replay cache: survives restart, respects TTL and entry limit."""

from __future__ import annotations

from app.db import Database
from app.idempotency import IdempotencyStore


def test_idempotency_cache_survives_database_reopen(tmp_path) -> None:
    path = tmp_path / "idem.db"
    events = [
        ("stage", {"stage": "retrieve", "label": "检索知识库"}),
        ("done", {"elapsed_ms": 12, "citations": ["c1"]}),
    ]
    first = IdempotencyStore(Database(path), limit=8, ttl_seconds=3600)
    first.save("req-restart", events)

    reopened = Database(path)
    second = IdempotencyStore(reopened, limit=8, ttl_seconds=3600)
    loaded = second.load("req-restart")
    assert loaded == events, "reopened store must replay byte-identical events"
    assert second.load("missing") is None


def test_idempotency_cache_evicts_by_limit_and_ttl(tmp_path) -> None:
    db = Database(tmp_path / "idem-bounds.db")
    store = IdempotencyStore(db, limit=2, ttl_seconds=60)
    store.save("r1", [("done", {"v": 1})], now=1000.0)
    store.save("r2", [("done", {"v": 2})], now=1000.0)
    store.save("r3", [("done", {"v": 3})], now=1001.0)

    assert store.load("r1", now=1002.0) is None, "oldest entry over limit is evicted"
    assert store.load("r2", now=1002.0) == [("done", {"v": 2})]
    assert store.load("r3", now=1002.0) == [("done", {"v": 3})]

    # After the TTL, both the memory copy and the SQLite row are gone.
    assert store.load("r2", now=2000.0) is None
    assert store.load("r2", now=1002.0) is None
    assert db.query_one(
        "SELECT COUNT(*) AS n FROM stream_idempotency WHERE request_id='r2'"
    )["n"] == 0


def test_ephemeral_store_keeps_memory_only() -> None:
    store = IdempotencyStore(None, limit=2, ttl_seconds=60)
    store.save("mem-1", [("token", {"delta": "hi"})], now=100.0)
    assert store.load("mem-1", now=101.0) == [("token", {"delta": "hi"})]
    assert store.load("mem-1", now=200.0) is None
