"""Per-user daily request quota, persisted in SQLite.

The counter lives in the same database file as everything else so it survives
restarts and is carried along by the existing backup/restore flow.  It is a
single-process appliance quota, not a distributed billing meter: multiple
instances writing to separate databases would each keep their own count.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from .db import Database


def effective_limit(override: Optional[int], default_limit: int) -> int:
    """Resolve a user's limit: explicit override wins, including 0 (unlimited)."""
    return max(0, int(default_limit)) if override is None else max(0, int(override))


def day_key(now: Optional[float] = None) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(time.time() if now is None else now))


def seconds_until_reset(now: Optional[float] = None) -> int:
    current = time.time() if now is None else now
    tomorrow = (datetime.fromtimestamp(current) + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return max(1, int((tomorrow - datetime.fromtimestamp(current)).total_seconds()) + 1)


def _used(db: Database, user_id: str, day: str) -> int:
    row = db.query_one(
        "SELECT requests FROM user_daily_usage WHERE user_id=? AND day=?",
        (user_id, day),
    )
    return int(row["requests"]) if row else 0


def snapshot(db: Database, user_id: str, limit: int, now: Optional[float] = None) -> Dict[str, Any]:
    current = time.time() if now is None else now
    day = day_key(current)
    used = _used(db, user_id, day)
    if limit <= 0:
        remaining: Optional[int] = None
    else:
        remaining = max(0, limit - used)
    return {
        "day": day,
        "limit": max(0, int(limit)),
        "used": used,
        "remaining": remaining,
        "retry_after_s": 0 if limit <= 0 or remaining else seconds_until_reset(current),
    }


def consume(
    db: Database, user_id: str, limit: int, now: Optional[float] = None
) -> Dict[str, Any]:
    """Atomically consume one request.  ``limit <= 0`` means unlimited."""
    current = time.time() if now is None else now
    day = day_key(current)
    limit = max(0, int(limit))
    if limit <= 0:
        return {**snapshot(db, user_id, 0, current), "allowed": True}

    cursor = db.execute(
        "INSERT INTO user_daily_usage(user_id, day, requests, updated_at) "
        "VALUES (?,?,1,?) "
        "ON CONFLICT(user_id, day) DO UPDATE SET "
        "requests = requests + 1, updated_at = excluded.updated_at "
        "WHERE requests < ?",
        (user_id, day, current, limit),
    )
    allowed = bool(cursor.rowcount)
    used = _used(db, user_id, day)
    remaining = max(0, limit - used)
    return {
        "allowed": allowed,
        "day": day,
        "limit": limit,
        "used": used,
        "remaining": remaining,
        "retry_after_s": 0 if allowed else seconds_until_reset(current),
    }


def snapshot_all(db: Database, limit: int, now: Optional[float] = None) -> Dict[str, Any]:
    current = time.time() if now is None else now
    day = day_key(current)
    default_limit = max(0, int(limit))
    rows = db.query(
        "SELECT u.id AS user_id, u.email AS email, u.role AS role, "
        "u.daily_quota AS daily_quota, COALESCE(us.requests, 0) AS used "
        "FROM users u LEFT JOIN user_daily_usage us "
        "ON us.user_id = u.id AND us.day = ? "
        "ORDER BY u.created_at, u.id",
        (day,),
    )
    items: List[Dict[str, Any]] = []
    for row in rows:
        used = int(row["used"])
        member_limit = effective_limit(row["daily_quota"], default_limit)
        items.append(
            {
                "user_id": row["user_id"],
                "email": row["email"],
                "role": row["role"],
                "daily_quota": row["daily_quota"],
                "limit": member_limit,
                "used": used,
                "remaining": max(0, member_limit - used) if member_limit > 0 else None,
            }
        )
    return {"day": day, "limit": default_limit, "items": items}
