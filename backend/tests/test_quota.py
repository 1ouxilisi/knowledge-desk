"""Per-user daily quota accounting: atomic limit, rollover, unlimited mode."""

from __future__ import annotations

from datetime import datetime

from app.auth import create_user
from app.db import Database
from app.auth import set_user_daily_quota
from app.quota import consume, effective_limit, snapshot, snapshot_all


def test_daily_quota_enforces_limit_and_rolls_over_next_day(tmp_path) -> None:
    db = Database(tmp_path / "quota.db")
    user = create_user(db, "quota@example.com", "quota-pass-1", "member")
    noon = datetime(2026, 12, 17, 12, 0, 0).timestamp()

    first = consume(db, user.id, 2, now=noon)
    assert first["allowed"] is True and first["used"] == 1 and first["remaining"] == 1
    second = consume(db, user.id, 2, now=noon)
    assert second["allowed"] is True and second["used"] == 2 and second["remaining"] == 0

    blocked = consume(db, user.id, 2, now=noon)
    assert blocked["allowed"] is False
    assert blocked["used"] == 2 and blocked["remaining"] == 0
    assert blocked["retry_after_s"] > 0

    snap = snapshot(db, user.id, 2, now=noon)
    assert snap["used"] == 2 and snap["remaining"] == 0 and snap["limit"] == 2
    overview = snapshot_all(db, 2, now=noon)
    row = next(item for item in overview["items"] if item["user_id"] == user.id)
    assert row["used"] == 2 and row["remaining"] == 0

    tomorrow = consume(db, user.id, 2, now=noon + 86400)
    assert tomorrow["allowed"] is True
    assert tomorrow["day"] != first["day"]
    assert tomorrow["used"] == 1 and tomorrow["remaining"] == 1


def test_zero_limit_means_unlimited_and_does_not_count(tmp_path) -> None:
    db = Database(tmp_path / "unlimited.db")
    user = create_user(db, "free@example.com", "free-pass-1", "member")
    result = consume(db, user.id, 0)
    assert result["allowed"] is True
    assert result["limit"] == 0 and result["remaining"] is None
    assert snapshot(db, user.id, 0)["used"] == 0


def test_per_user_quota_override_and_global_default(tmp_path) -> None:
    db = Database(tmp_path / "quota-override.db")
    alice = create_user(db, "alice@example.com", "alice-pass-1", "member")
    bob = create_user(db, "bob@example.com", "bob-pass-1", "member")
    assert effective_limit(None, 200) == 200
    assert effective_limit(0, 200) == 0
    assert effective_limit(7, 200) == 7

    assert set_user_daily_quota(db, alice.id, 3) is True
    assert set_user_daily_quota(db, bob.id, 0) is True
    assert set_user_daily_quota(db, "missing", 3) is False
    now = datetime(2026, 12, 17, 12, 0, 0).timestamp()
    consume(db, alice.id, 3, now=now)
    overview = snapshot_all(db, 10, now=now)
    rows = {item["email"]: item for item in overview["items"]}
    assert overview["limit"] == 10
    assert rows["alice@example.com"]["daily_quota"] == 3
    assert rows["alice@example.com"]["limit"] == 3
    assert rows["alice@example.com"]["used"] == 1
    assert rows["alice@example.com"]["remaining"] == 2
    assert rows["bob@example.com"]["daily_quota"] == 0
    assert rows["bob@example.com"]["limit"] == 0
    assert rows["bob@example.com"]["remaining"] is None
    # Restoring None falls back to the global default.
    set_user_daily_quota(db, alice.id, None)
    row = next(i for i in snapshot_all(db, 10, now=now)["items"] if i["email"] == "alice@example.com")
    assert row["daily_quota"] is None and row["limit"] == 10 and row["remaining"] == 9
