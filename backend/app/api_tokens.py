"""Admin API tokens: named, expiring, revocable bearer credentials.

The single ``RAG_API_TOKEN`` environment variable is fine for one automation
script, but a team needs to tell scripts apart and revoke one without breaking
the others.  Only a SHA-256 hash of each token is stored; the plaintext is
returned once at creation and never again.  Tokens are admin-scoped on purpose
— there is no per-workspace scoping here, so keep them out of untrusted hands.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from typing import Any, Dict, List, Optional

from .db import Database

TOKEN_PREFIX = "kd_"
MAX_NAME = 60
MAX_DAYS = 365


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _public_row(row) -> Dict[str, Any]:
    now = time.time()
    expires_at = float(row["expires_at"] or 0)
    return {
        "id": row["id"],
        "name": row["name"],
        "prefix": row["prefix"],
        "created_at": row["created_at"],
        "expires_at": expires_at,
        "last_used_at": row["last_used_at"],
        "active": expires_at == 0 or expires_at > now,
    }


def create_token(
    db: Database,
    name: str,
    expires_in_days: int = 0,
    actor_id: str = "",
) -> Dict[str, Any]:
    cleaned = str(name or "").strip()
    if not (1 <= len(cleaned) <= MAX_NAME):
        raise ValueError(f"令牌名称长度需在 1–{MAX_NAME} 之间")
    if any(ch in cleaned for ch in "\r\n\t"):
        raise ValueError("令牌名称不能包含换行或制表符")
    try:
        days = int(expires_in_days or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError("expires_in_days 必须是整数") from exc
    if days < 0 or days > MAX_DAYS:
        raise ValueError(f"有效期需为 0（永久）或 1–{MAX_DAYS} 天")
    now = time.time()
    raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
    token_id = secrets.token_hex(6)
    expires_at = 0.0 if days == 0 else now + days * 86400
    db.execute(
        "INSERT INTO api_tokens(id, name, token_hash, prefix, created_at, expires_at, last_used_at) "
        "VALUES (?,?,?,?,?,?,0)",
        (token_id, cleaned, hash_token(raw), raw[:12], now, expires_at),
    )
    db.audit(actor_id, "token.create", cleaned, f"{raw[:12]}… expires_in_days={days}")
    row = db.query_one("SELECT * FROM api_tokens WHERE id=?", (token_id,))
    return {"token": raw, "item": _public_row(row)}


def list_tokens(db: Database) -> List[Dict[str, Any]]:
    rows = db.query("SELECT * FROM api_tokens ORDER BY created_at DESC")
    return [_public_row(row) for row in rows]


def revoke_token(db: Database, token_id: str, actor_id: str = "") -> bool:
    row = db.query_one("SELECT id, name, prefix FROM api_tokens WHERE id=?", (token_id,))
    if row is None:
        return False
    db.execute("DELETE FROM api_tokens WHERE id=?", (token_id,))
    db.audit(actor_id, "token.revoke", row["name"], f"{row['prefix']}…")
    return True


def resolve_token(db: Database, raw: str) -> Optional[Dict[str, Any]]:
    """Return an admin principal for a valid, unexpired token, else None."""
    if not raw or len(raw) > 200 or not raw.startswith(TOKEN_PREFIX):
        return None
    row = db.query_one("SELECT * FROM api_tokens WHERE token_hash=?", (hash_token(raw),))
    if row is None:
        return None
    now = time.time()
    expires_at = float(row["expires_at"] or 0)
    if expires_at and expires_at <= now:
        return None
    try:
        # Avoid a SQLite write on every single API request; a minute of
        # resolution is plenty for the "last used" column.
        if not row["last_used_at"] or now - float(row["last_used_at"]) > 60:
            db.execute("UPDATE api_tokens SET last_used_at=? WHERE id=?", (now, row["id"]))
    except Exception:
        pass
    return {
        "id": f"token:{row['id']}",
        "email": f"{row['name']}@api-token",
        "role": "admin",
        "created_at": row["created_at"],
        "api_token": True,
    }
