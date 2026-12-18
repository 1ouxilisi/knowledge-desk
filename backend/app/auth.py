"""Accounts, sessions and role checks.

Password hashing uses ``hashlib.scrypt`` from the standard library rather than
bcrypt/argon2: those add a C dependency to a package the customer has to build
on their own machine, and scrypt with sane parameters is a legitimate choice for
an on-premise appliance. Parameters below are the ones ``hashlib.scrypt``
documents for interactive logins (n=2**14, r=8, p=1).
"""

from __future__ import annotations

import hmac
import os
import secrets
import time
from dataclasses import dataclass
from typing import Optional

from .db import Database

SESSION_TTL_SECONDS = int(os.environ.get("RAG_SESSION_TTL", 7 * 24 * 3600))
_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1


# ------------------------------------------------------------------ password

def hash_password(password: str) -> str:
    salt = os.urandom(16)
    derived = hashlib_scrypt(password.encode("utf-8"), salt)
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${derived.hex()}"


def hashlib_scrypt(password: bytes, salt: bytes) -> bytes:
    import hashlib

    return hashlib.scrypt(
        password, salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_hex, hash_hex = stored.split("$")
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    import hashlib

    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=bytes.fromhex(salt_hex),
        n=int(n),
        r=int(r),
        p=int(p),
        dklen=len(bytes.fromhex(hash_hex)),
    )
    return hmac.compare_digest(derived.hex(), hash_hex)


# -------------------------------------------------------------------- users

@dataclass
class User:
    id: str
    email: str
    role: str
    created_at: float
    daily_quota: Optional[int] = None
    last_login_at: Optional[float] = None

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def create_user(db: Database, email: str, password: str, role: str = "member") -> User:
    email = email.strip().lower()
    if len(password) < 8:
        raise ValueError("密码至少 8 位")
    user_id = secrets.token_hex(8)
    now = time.time()
    db.execute(
        "INSERT INTO users(id, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
        (user_id, email, hash_password(password), role, now),
    )
    db.audit(user_id, "user.create", email, role)
    return User(id=user_id, email=email, role=role, created_at=now)


def find_user_by_email(db: Database, email: str) -> Optional[dict]:
    row = db.query_one("SELECT * FROM users WHERE email=?", (email.strip().lower(),))
    return dict(row) if row else None


def authenticate(db: Database, email: str, password: str) -> Optional[User]:
    row = find_user_by_email(db, email)
    if row is None or not verify_password(password, row["password_hash"]):
        return None
    now = time.time()
    db.execute("UPDATE users SET last_login_at=? WHERE id=?", (now, row["id"]))
    return User(
        id=row["id"],
        email=row["email"],
        role=row["role"],
        created_at=row["created_at"],
        daily_quota=row["daily_quota"],
        last_login_at=now,
    )


def get_user(db: Database, user_id: str) -> Optional[User]:
    row = db.query_one("SELECT * FROM users WHERE id=?", (user_id,))
    if row is None:
        return None
    return User(
        id=row["id"],
        email=row["email"],
        role=row["role"],
        created_at=row["created_at"],
        daily_quota=row["daily_quota"],
        last_login_at=row["last_login_at"],
    )


def list_users(db: Database) -> list[User]:
    return [
        User(
            id=r["id"],
            email=r["email"],
            role=r["role"],
            created_at=r["created_at"],
            daily_quota=r["daily_quota"],
            last_login_at=r["last_login_at"],
        )
        for r in db.query("SELECT * FROM users ORDER BY created_at")
    ]


def set_user_daily_quota(db: Database, user_id: str, daily_quota: Optional[int]) -> bool:
    """Set a per-user daily request limit; ``None`` restores the global default."""
    row = db.query_one("SELECT id FROM users WHERE id=?", (user_id,))
    if row is None:
        return False
    db.execute("UPDATE users SET daily_quota=? WHERE id=?", (daily_quota, user_id))
    return True


def delete_user(db: Database, user_id: str) -> bool:
    row = db.query_one("SELECT role FROM users WHERE id=?", (user_id,))
    if row is None:
        return False
    admins = db.query_one("SELECT COUNT(*) AS n FROM users WHERE role='admin'")
    if row["role"] == "admin" and admins and admins["n"] <= 1:
        raise ValueError("不能删除最后一个管理员")
    db.execute("DELETE FROM users WHERE id=?", (user_id,))
    db.audit(None, "user.delete", user_id)
    return True


def set_password(db: Database, user_id: str, password: str) -> None:
    if len(password) < 8:
        raise ValueError("密码至少 8 位")
    db.execute(
        "UPDATE users SET password_hash=? WHERE id=?", (hash_password(password), user_id)
    )
    db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))


# ----------------------------------------------------------------- sessions

def create_session(db: Database, user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    db.execute(
        "INSERT INTO sessions(token, user_id, created_at, expires_at) VALUES (?,?,?,?)",
        (token, user_id, now, now + SESSION_TTL_SECONDS),
    )
    return token


def resolve_session(db: Database, token: str) -> Optional[User]:
    if not token:
        return None
    row = db.query_one(
        "SELECT u.*, s.expires_at FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token=?",
        (token,),
    )
    if row is None:
        return None
    if row["expires_at"] < time.time():
        db.execute("DELETE FROM sessions WHERE token=?", (token,))
        return None
    return User(
        id=row["id"],
        email=row["email"],
        role=row["role"],
        created_at=row["created_at"],
        daily_quota=row["daily_quota"],
        last_login_at=row["last_login_at"],
    )


def destroy_session(db: Database, token: str) -> None:
    db.execute("DELETE FROM sessions WHERE token=?", (token,))


def purge_expired(db: Database) -> int:
    cur = db.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))
    return cur.rowcount or 0


# -------------------------------------------------------------- bootstrap

def ensure_bootstrap_admin(db: Database) -> Optional[tuple[str, str]]:
    """Create the first admin on an empty install.

    Returns ``(email, password)`` exactly once, at creation, so the operator can
    note it down. It is printed to the server log and never stored in clear.
    """
    row = db.query_one("SELECT COUNT(*) AS n FROM users")
    if row and row["n"] > 0:
        return None
    email = os.environ.get("RAG_ADMIN_EMAIL", "admin@localhost").strip().lower()
    password = os.environ.get("RAG_ADMIN_PASSWORD") or secrets.token_urlsafe(12)
    create_user(db, email, password, role="admin")
    return email, password