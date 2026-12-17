"""Workspace (knowledge base) management.

A workspace is the unit of isolation: its own documents, its own index, its own
embedding config. One customer deployment usually wants a few of them — one per
department or per project — and never wants a question asked in one to be
answered from another's documents.
"""

from __future__ import annotations

import re
import secrets
import time
from dataclasses import dataclass

from .db import Database

_SLUG = re.compile(r"[^a-z0-9]+")


@dataclass
class Workspace:
    id: str
    name: str
    description: str
    created_at: float


def _row_to_workspace(row) -> Workspace:
    return Workspace(
        id=row["id"],
        name=row["name"],
        description=row["description"],
        created_at=row["created_at"],
    )


def slugify(name: str) -> str:
    ascii_part = _SLUG.sub("-", name.lower()).strip("-")
    return ascii_part or f"kb-{secrets.token_hex(3)}"


def create_workspace(db: Database, name: str, description: str = "") -> Workspace:
    name = name.strip()
    if not name:
        raise ValueError("知识库名称不能为空")
    ws_id = secrets.token_hex(8)
    now = time.time()
    db.execute(
        "INSERT INTO workspaces(id, name, description, created_at) VALUES (?,?,?,?)",
        (ws_id, name, description.strip(), now),
    )
    db.audit(None, "workspace.create", ws_id, name)
    return Workspace(id=ws_id, name=name, description=description.strip(), created_at=now)


def list_workspaces(db: Database) -> list[Workspace]:
    rows = db.query(
        "SELECT w.*, (SELECT COUNT(*) FROM documents d WHERE d.workspace_id=w.id) AS docs "
        "FROM workspaces w ORDER BY w.created_at"
    )
    result = []
    for row in rows:
        ws = _row_to_workspace(row)
        result.append(ws)
    return result


def list_workspaces_for_user(db: Database, user_id: str, role: str) -> list[Workspace]:
    """Global admins see every workspace; members only explicitly granted ones."""
    if role == "admin":
        return list_workspaces(db)
    rows = db.query(
        "SELECT w.*, (SELECT COUNT(*) FROM documents d WHERE d.workspace_id=w.id) AS docs "
        "FROM workspaces w JOIN workspace_members m ON m.workspace_id=w.id "
        "WHERE m.user_id=? ORDER BY w.created_at",
        (user_id,),
    )
    return [_row_to_workspace(row) for row in rows]


def user_can_access_workspace(
    db: Database, user_id: str, role: str, ws_id: str
) -> bool:
    if role == "admin":
        return True
    row = db.query_one(
        "SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?",
        (ws_id, user_id),
    )
    return row is not None


def add_workspace_member(db: Database, ws_id: str, user_id: str) -> bool:
    cur = db.execute(
        "INSERT OR IGNORE INTO workspace_members(workspace_id, user_id, created_at) "
        "VALUES (?,?,?)",
        (ws_id, user_id, time.time()),
    )
    return (cur.rowcount or 0) > 0


def remove_workspace_member(db: Database, ws_id: str, user_id: str) -> bool:
    cur = db.execute(
        "DELETE FROM workspace_members WHERE workspace_id=? AND user_id=?",
        (ws_id, user_id),
    )
    return (cur.rowcount or 0) > 0


def list_workspace_members(db: Database, ws_id: str) -> list[dict]:
    rows = db.query(
        "SELECT m.user_id, u.email, m.created_at FROM workspace_members m "
        "JOIN users u ON u.id = m.user_id WHERE m.workspace_id=? "
        "ORDER BY u.email",
        (ws_id,),
    )
    return [
        {"user_id": row["user_id"], "email": row["email"], "created_at": row["created_at"]}
        for row in rows
    ]


def get_workspace(db: Database, ws_id: str) -> Workspace | None:
    row = db.query_one("SELECT * FROM workspaces WHERE id=?", (ws_id,))
    return _row_to_workspace(row) if row else None


def default_workspace(db: Database) -> Workspace:
    row = db.query_one("SELECT * FROM workspaces ORDER BY created_at LIMIT 1")
    if row:
        return _row_to_workspace(row)
    return create_workspace(db, "默认知识库", "首次启动自动创建")


def rename_workspace(db: Database, ws_id: str, name: str, description: str | None = None) -> bool:
    if description is None:
        cur = db.execute("UPDATE workspaces SET name=? WHERE id=?", (name.strip(), ws_id))
    else:
        cur = db.execute(
            "UPDATE workspaces SET name=?, description=? WHERE id=?",
            (name.strip(), description.strip(), ws_id),
        )
    db.audit(None, "workspace.update", ws_id, name)
    return (cur.rowcount or 0) > 0


def delete_workspace(db: Database, ws_id: str) -> bool:
    cur = db.execute("DELETE FROM workspaces WHERE id=?", (ws_id,))
    db.audit(None, "workspace.delete", ws_id)
    return (cur.rowcount or 0) > 0


def workspace_stats(db: Database, ws_id: str) -> dict:
    doc = db.query_one(
        "SELECT COUNT(*) AS docs, COALESCE(SUM(chars),0) AS chars FROM documents WHERE workspace_id=?",
        (ws_id,),
    )
    chunk = db.query_one(
        "SELECT COUNT(*) AS chunks FROM chunks WHERE workspace_id=?", (ws_id,)
    )
    return {
        "documents": doc["docs"] if doc else 0,
        "characters": doc["chars"] if doc else 0,
        "chunks": chunk["chunks"] if chunk else 0,
    }