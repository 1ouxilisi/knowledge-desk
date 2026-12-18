"""SQLite persistence layer.

Why SQLite for a product that is delivered to a customer's own machine:

* One file. Backup is ``cp``, restore is ``cp`` back, and a customer's IT
  department can verify it without learning a new tool.
* No daemon. A knowledge-base appliance should not require the customer to run
  and monitor a database server on top of the application.
* Enough concurrency. This serves a single team's documents and questions;
  WAL mode gives concurrent readers with one writer, which is the actual shape
  of the traffic.

The schema is versioned through ``PRAGMA user_version`` so an upgrade can be
applied in place instead of asking the customer to re-import their documents.
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

SCHEMA_VERSION = 17

# A column definition that can be appended to an existing table. Every column
# in _SCHEMA is written in exactly this shape (name, type, optional default),
# which is what makes automatic upgrade possible at all.
_COLUMN_RE = re.compile(
    r"^\s{4}([a-z_][a-z0-9_]*)\s+([A-Z]+(?:\s*\([^)]*\))?[^,]*?),?\s*$",
    re.IGNORECASE,
)
_TABLE_RE = re.compile(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", re.S)


def _parse_schema_columns(schema: str) -> dict[str, list[tuple[str, str]]]:
    """Read (column, definition) pairs out of the CREATE TABLE statements.

    The schema text stays the single source of truth: adding a column there is
    enough for both fresh installs and upgrades of an existing database.
    """
    tables: dict[str, list[tuple[str, str]]] = {}
    for match in _TABLE_RE.finditer(schema):
        table, body = match.group(1), match.group(2)
        columns: list[tuple[str, str]] = []
        for line in body.splitlines():
            stripped = line.strip().rstrip(",")
            if not stripped or stripped.upper().startswith(("PRIMARY KEY", "FOREIGN KEY", "UNIQUE")):
                continue
            parts = stripped.split(None, 1)
            if len(parts) != 2:
                continue
            name, definition = parts[0], parts[1]
            if not re.fullmatch(r"[a-z_][a-z0-9_]*", name, re.IGNORECASE):
                continue
            columns.append((name, definition))
        tables[table] = columns
    return tables

_SCHEMA = """
CREATE TABLE IF NOT EXISTS workspaces (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id           TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    title        TEXT NOT NULL,
    source       TEXT NOT NULL DEFAULT '',
    chars        INTEGER NOT NULL DEFAULT 0,
    chunk_count  INTEGER NOT NULL DEFAULT 0,
    created_at   REAL NOT NULL,
    sha256       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_documents_ws ON documents(workspace_id, created_at DESC);

CREATE TABLE IF NOT EXISTS chunks (
    id           TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    doc_id       TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    idx          INTEGER NOT NULL,
    text         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunks_ws ON chunks(workspace_id, doc_id);

CREATE TABLE IF NOT EXISTS embeddings (
    chunk_id TEXT PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
    vector   BLOB NOT NULL,
    dim      INTEGER NOT NULL,
    model    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id            TEXT PRIMARY KEY,
    email         TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'member',
    created_at    REAL NOT NULL,
    last_login_at REAL,
    daily_quota   INTEGER
);

CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);

CREATE TABLE IF NOT EXISTS user_daily_usage (
    user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    day        TEXT NOT NULL,
    requests   INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL,
    PRIMARY KEY (user_id, day)
);
CREATE INDEX IF NOT EXISTS idx_user_daily_usage_day ON user_daily_usage(day);

CREATE TABLE IF NOT EXISTS stream_idempotency (
    request_id  TEXT PRIMARY KEY,
    events_json TEXT NOT NULL,
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_stream_idempotency_created ON stream_idempotency(created_at);

CREATE TABLE IF NOT EXISTS workspace_members (
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id      TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at   REAL NOT NULL,
    PRIMARY KEY (workspace_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_workspace_members_user ON workspace_members(user_id);

CREATE TABLE IF NOT EXISTS audit_log (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      REAL NOT NULL,
    user_id TEXT,
    action  TEXT NOT NULL,
    target  TEXT NOT NULL DEFAULT '',
    detail  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_audit_at ON audit_log(at DESC);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_tasks (
    id                  TEXT PRIMARY KEY,
    workspace_id        TEXT NOT NULL DEFAULT '',
    request_id          TEXT NOT NULL DEFAULT '',
    rerun_of            TEXT NOT NULL DEFAULT '',
    question            TEXT NOT NULL,
    generation_question TEXT NOT NULL DEFAULT '',
    planner             TEXT NOT NULL DEFAULT 'rule',
    status              TEXT NOT NULL,
    stopped             TEXT NOT NULL DEFAULT '',
    answer              TEXT NOT NULL DEFAULT '',
    contexts_json       TEXT NOT NULL DEFAULT '[]',
    pending_index       INTEGER NOT NULL DEFAULT 0,
    error               TEXT NOT NULL DEFAULT '',
    audit_anchor        TEXT NOT NULL DEFAULT '',
    created_at          REAL NOT NULL,
    updated_at          REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_tasks_status ON agent_tasks(status, updated_at DESC);

CREATE TABLE IF NOT EXISTS agent_steps (
    task_id    TEXT NOT NULL REFERENCES agent_tasks(id) ON DELETE CASCADE,
    idx        INTEGER NOT NULL,
    tool       TEXT NOT NULL,
    args_json  TEXT NOT NULL DEFAULT '{}',
    why        TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'pending',
    attempts   INTEGER NOT NULL DEFAULT 0,
    approved   INTEGER,
    approver   TEXT NOT NULL DEFAULT '',
    approval_note TEXT NOT NULL DEFAULT '',
    summary    TEXT NOT NULL DEFAULT '',
    elapsed_ms INTEGER NOT NULL DEFAULT 0,
    error      TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    PRIMARY KEY (task_id, idx)
);

CREATE TABLE IF NOT EXISTS agent_notes (
    id           TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL DEFAULT '',
    content      TEXT NOT NULL,
    task_id      TEXT NOT NULL DEFAULT '',
    created_at   REAL NOT NULL,
    updated_at   REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_agent_notes_ws ON agent_notes(workspace_id, created_at DESC);

CREATE TABLE IF NOT EXISTS api_tokens (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    token_hash   TEXT NOT NULL UNIQUE,
    prefix       TEXT NOT NULL,
    created_at   REAL NOT NULL,
    expires_at   REAL NOT NULL DEFAULT 0,
    last_used_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_api_tokens_created ON api_tokens(created_at DESC);

CREATE TABLE IF NOT EXISTS answer_feedback (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at     REAL NOT NULL,
    user_id        TEXT NOT NULL DEFAULT '',
    workspace_id   TEXT NOT NULL DEFAULT '',
    question       TEXT NOT NULL DEFAULT '',
    answer_excerpt TEXT NOT NULL DEFAULT '',
    verdict        TEXT NOT NULL DEFAULT 'up',
    note           TEXT NOT NULL DEFAULT '',
    mode           TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_answer_feedback_created ON answer_feedback(created_at DESC);

CREATE TABLE IF NOT EXISTS retrieval_checks (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id TEXT NOT NULL,
    user_id      TEXT NOT NULL DEFAULT '',
    created_at   REAL NOT NULL,
    total        INTEGER NOT NULL,
    passed       INTEGER NOT NULL,
    failed       INTEGER NOT NULL,
    elapsed_ms   INTEGER NOT NULL,
    details      TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_retrieval_checks_ws ON retrieval_checks(workspace_id, id DESC);

CREATE TABLE IF NOT EXISTS agent_task_events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id   TEXT NOT NULL REFERENCES agent_tasks(id) ON DELETE CASCADE,
    at        REAL NOT NULL,
    event     TEXT NOT NULL,
    detail    TEXT NOT NULL DEFAULT '',
    prev_hash TEXT NOT NULL DEFAULT '',
    hash      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_agent_task_events_task ON agent_task_events(task_id, id);
"""


class Database:
    """Thin wrapper: one connection per thread, WAL, foreign keys on."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        self._local = threading.local()
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    # ------------------------------------------------------------ connection

    def connect(self) -> sqlite3.Connection:
        conn: Optional[sqlite3.Connection] = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        conn = sqlite3.connect(self.path, timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=NORMAL")
        self._local.conn = conn
        return conn

    def _init_schema(self) -> None:
        conn = self.connect()
        with conn:
            current = conn.execute("PRAGMA user_version").fetchone()[0]
            conn.executescript(_SCHEMA)
            self._add_missing_columns(conn)
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_tasks_request "
                "ON agent_tasks(workspace_id, request_id) WHERE request_id != ''"
            )
            if current < 11:
                # v11 introduces per-workspace membership. Existing deployments
                # already let members see every workspace, so preserve that on
                # upgrade; new grants after this point are explicit.
                conn.execute(
                    "INSERT OR IGNORE INTO workspace_members(workspace_id, user_id, created_at) "
                    "SELECT w.id, u.id, ? FROM workspaces w CROSS JOIN users u "
                    "WHERE u.role != 'admin'",
                    (time.time(),),
                )
            if current < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    @staticmethod
    def _add_missing_columns(conn: sqlite3.Connection) -> None:
        """Bring an existing table up to the columns declared in ``_SCHEMA``.

        ``CREATE TABLE IF NOT EXISTS`` only ever creates; it does not touch a
        table that already exists. So a release that adds a column would leave
        an upgraded customer's database one column short, and the failure would
        surface later as an opaque ``no such column`` in the middle of a
        request. This closes that gap by reading the declared shape out of
        ``_SCHEMA`` and adding whatever is missing.

        Only additive changes can be handled this way. A column declared NOT
        NULL without a default cannot be added to a table that already has
        rows, and that case raises with the exact statement so the release
        notes can carry a real migration instead of a silent half-upgrade.
        """
        declared = _parse_schema_columns(_SCHEMA)
        for table, columns in declared.items():
            existing = {
                row[1]
                for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
            }
            if not existing:
                continue  # table did not exist and was just created by _SCHEMA
            for name, definition in columns:
                if name in existing:
                    continue
                statement = f"ALTER TABLE {table} ADD COLUMN {name} {definition}"
                try:
                    conn.execute(statement)
                except sqlite3.OperationalError as exc:
                    raise RuntimeError(
                        f"无法自动升级表 {table}：{exc}。需要手写迁移：{statement}"
                    ) from exc

    # ------------------------------------------------------------- helpers

    def execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        conn = self.connect()
        with conn:
            return conn.execute(sql, params)

    def query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        return list(self.connect().execute(sql, params).fetchall())

    def query_one(self, sql: str, params: tuple = ()) -> Optional[sqlite3.Row]:
        row = self.connect().execute(sql, params).fetchone()
        return row

    def audit(self, user_id: Optional[str], action: str, target: str = "", detail: str = "") -> None:
        import time

        self.execute(
            "INSERT INTO audit_log(at, user_id, action, target, detail) VALUES (?,?,?,?,?)",
            (time.time(), user_id, action, target, detail[:500]),
        )

    def backup_to(self, dest: str | Path) -> str:
        """Consistent copy while the service is running (uses SQLite's API)."""
        dest = str(dest)
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        src = self.connect()
        target = sqlite3.connect(dest)
        try:
            with target:
                src.backup(target)
        finally:
            target.close()
        return dest


def default_db_path() -> str:
    return os.environ.get("RAG_DB_PATH", "data/knowledge_desk.db")