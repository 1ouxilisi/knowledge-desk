"""Upgrade path: an existing database must gain new columns, not break.

The customer upgrades by pulling a new image. ``CREATE TABLE IF NOT EXISTS``
would silently skip a table that already exists, so a release that adds a
column would leave that customer's database one column short — and the failure
would surface later as ``no such column`` inside a request, not at boot.
"""

from __future__ import annotations

import sqlite3

from app.db import SCHEMA_VERSION, Database


def test_new_column_is_added_to_an_existing_table(tmp_path):
    """Simulate the customer's database predating a column we now declare."""
    path = tmp_path / "upgrade.db"

    first = Database(path)
    first.execute(
        "INSERT INTO workspaces (id, name, description, created_at) VALUES (?,?,?,?)",
        ("ws1", "旧库", "", 1.0),
    )

    # Drop the column to recreate the shape of an older release's database.
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE documents DROP COLUMN sha256")
    conn.commit()
    conn.close()

    upgraded = Database(path)
    columns = [row[1] for row in upgraded.query("PRAGMA table_info(documents)")]
    assert "sha256" in columns, "升级后应当补回 sha256 列"

    # The point of the upgrade is that it does not cost the customer data.
    names = [row["name"] for row in upgraded.query("SELECT name FROM workspaces")]
    assert names == ["旧库"]


def test_schema_version_is_stamped(tmp_path):
    path = tmp_path / "stamped.db"
    db = Database(path)
    version = db.query_one("PRAGMA user_version")[0]
    assert version == SCHEMA_VERSION


def test_fresh_database_has_every_declared_column(tmp_path):
    """A new install and an upgraded install must end up with the same shape."""
    path = tmp_path / "fresh.db"
    db = Database(path)
    expected = {
        "workspaces": {"id", "name", "description", "created_at"},
        "documents": {
            "id", "workspace_id", "title", "source",
            "chars", "chunk_count", "created_at", "sha256",
        },
        "chunks": {"id", "workspace_id", "doc_id", "idx", "text"},
        "users": {"id", "email", "password_hash", "role", "created_at", "last_login_at", "daily_quota"},
        "sessions": {"token", "user_id", "created_at", "expires_at"},
        "user_daily_usage": {"user_id", "day", "requests", "updated_at"},
        "api_tokens": {
            "id", "name", "token_hash", "prefix", "created_at", "expires_at", "last_used_at",
        },
        "answer_feedback": {
            "id", "created_at", "user_id", "workspace_id", "question",
            "answer_excerpt", "verdict", "note", "mode",
        },
        "retrieval_checks": {
            "id", "workspace_id", "user_id", "created_at", "total",
            "passed", "failed", "elapsed_ms", "details",
        },
        "stream_idempotency": {"request_id", "events_json", "created_at"},
        "workspace_members": {"workspace_id", "user_id", "created_at"},
        "settings": {"key", "value"},
        "agent_tasks": {
            "id", "workspace_id", "request_id", "rerun_of", "question", "generation_question",
            "planner", "status", "stopped", "answer", "contexts_json",
            "pending_index", "error", "audit_anchor", "created_at", "updated_at",
        },
        "agent_steps": {
            "task_id", "idx", "tool", "args_json", "why", "status",
            "attempts", "approved", "approver", "approval_note", "summary",
            "elapsed_ms", "error", "updated_at",
        },
        "agent_notes": {
            "id", "workspace_id", "content", "task_id", "created_at", "updated_at",
        },
        "agent_task_events": {
            "id", "task_id", "at", "event", "detail", "prev_hash", "hash",
        },
    }
    for table, columns in expected.items():
        actual = {row[1] for row in db.query(f"PRAGMA table_info({table})")}
        assert columns <= actual, f"{table} 缺少 {columns - actual}"


def test_upgrade_is_idempotent(tmp_path):
    """Opening the same database twice must not try to re-add columns."""
    path = tmp_path / "twice.db"
    Database(path)
    Database(path)  # 不抛异常即为通过
    db = Database(path)
    columns = [row[1] for row in db.query("PRAGMA table_info(documents)")]
    assert len(columns) == len(set(columns)), "列不应重复添加"

def test_workspace_membership_migration_preserves_existing_member_access(tmp_path):
    from app.auth import create_user
    from app.workspaces import create_workspace, user_can_access_workspace

    path = tmp_path / "acl-upgrade.db"
    db = Database(path)
    member = create_user(db, "old-member@example.com", "member-pass-1", "member")
    admin = create_user(db, "old-admin@example.com", "admin-pass-1", "admin")
    ws = create_workspace(db, "旧成员可见库")
    # Simulate a pre-v11 database: no membership rows yet, schema version 10.
    db.execute("DELETE FROM workspace_members")
    db.execute("PRAGMA user_version=10")

    upgraded = Database(path)
    assert user_can_access_workspace(upgraded, member.id, "member", ws.id) is True
    assert user_can_access_workspace(upgraded, admin.id, "admin", ws.id) is True

    # A workspace created after the upgrade is not implicitly granted.
    fresh = create_workspace(upgraded, "升级后新库")
    assert user_can_access_workspace(upgraded, member.id, "member", fresh.id) is False
    assert upgraded.query_one("PRAGMA user_version")[0] == SCHEMA_VERSION


def test_daily_usage_table_is_added_when_upgrading_from_v11(tmp_path):
    path = tmp_path / "quota-upgrade.db"
    db = Database(path)
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE user_daily_usage")
    conn.execute("PRAGMA user_version=11")
    conn.commit()
    conn.close()

    upgraded = Database(path)
    columns = {row[1] for row in upgraded.query("PRAGMA table_info(user_daily_usage)")}
    assert columns == {"user_id", "day", "requests", "updated_at"}
    assert upgraded.query_one("PRAGMA user_version")[0] == SCHEMA_VERSION


def test_stream_idempotency_table_is_added_when_upgrading_from_v12(tmp_path):
    path = tmp_path / "idem-upgrade.db"
    db = Database(path)
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE stream_idempotency")
    conn.execute("PRAGMA user_version=12")
    conn.commit()
    conn.close()

    upgraded = Database(path)
    columns = {row[1] for row in upgraded.query("PRAGMA table_info(stream_idempotency)")}
    assert columns == {"request_id", "events_json", "created_at"}
    assert upgraded.query_one("PRAGMA user_version")[0] == SCHEMA_VERSION


def test_answer_feedback_table_is_added_when_upgrading_from_v13(tmp_path):
    path = tmp_path / "feedback-upgrade.db"
    Database(path)
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE answer_feedback")
    conn.execute("PRAGMA user_version=13")
    conn.commit()
    conn.close()

    upgraded = Database(path)
    columns = {row[1] for row in upgraded.query("PRAGMA table_info(answer_feedback)")}
    assert columns == {
        "id", "created_at", "user_id", "workspace_id", "question",
        "answer_excerpt", "verdict", "note", "mode",
    }
    assert upgraded.query_one("PRAGMA user_version")[0] == SCHEMA_VERSION


def test_api_tokens_table_is_added_when_upgrading_from_v14(tmp_path):
    path = tmp_path / "tokens-upgrade.db"
    Database(path)
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE api_tokens")
    conn.execute("PRAGMA user_version=14")
    conn.commit()
    conn.close()

    upgraded = Database(path)
    columns = {row[1] for row in upgraded.query("PRAGMA table_info(api_tokens)")}
    assert columns == {
        "id", "name", "token_hash", "prefix", "created_at", "expires_at", "last_used_at",
    }
    assert upgraded.query_one("PRAGMA user_version")[0] == SCHEMA_VERSION


def test_retrieval_checks_table_is_added_when_upgrading_from_v15(tmp_path):
    path = tmp_path / "retrieval-upgrade.db"
    db = Database(path)
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE retrieval_checks")
    conn.execute("PRAGMA user_version=15")
    conn.commit()
    conn.close()

    upgraded = Database(path)
    columns = {row[1] for row in upgraded.query("PRAGMA table_info(retrieval_checks)")}
    assert columns == {
        "id", "workspace_id", "user_id", "created_at", "total",
        "passed", "failed", "elapsed_ms", "details",
    }
    assert upgraded.query_one("PRAGMA user_version")[0] == SCHEMA_VERSION


def test_user_daily_quota_column_is_added_when_upgrading_from_v16(tmp_path):
    path = tmp_path / "quota-override-upgrade.db"
    db = Database(path)
    db.execute(
        "INSERT INTO users(id, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
        ("u1", "old@example.com", "hash", "member", 1.0),
    )
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE users DROP COLUMN daily_quota")
    conn.execute("PRAGMA user_version=16")
    conn.commit()
    conn.close()

    upgraded = Database(path)
    row = upgraded.query_one("SELECT email, daily_quota FROM users WHERE id='u1'")
    assert row["email"] == "old@example.com"
    assert row["daily_quota"] is None
    assert upgraded.query_one("PRAGMA user_version")[0] == SCHEMA_VERSION
