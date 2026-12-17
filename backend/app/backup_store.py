"""Consistent SQLite backups, manifest v2, rotation and scheduling helpers.

The admin download endpoint streams one archive; the server-side backup store
writes the same archive to ``<db dir>/backups/`` (or ``RAG_BACKUP_DIR``) and
keeps the newest N files.  A manifest records the schema version, table counts
and a SHA-256 of the snapshot so a restore can be checked without guessing.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import settings
from .db import Database

BACKUP_PREFIX = "knowledge-desk-"
BACKUP_SUFFIX = ".zip"
_NAME_RE = re.compile(r"^knowledge-desk-\d{8}-\d{6}(?:-\d+)?\.zip$")


def backup_directory(db: Database) -> Path:
    if settings.backup_dir:
        return Path(settings.backup_dir)
    return Path(db.path).parent / "backups"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _count(db: Database, table: str) -> int:
    try:
        row = db.query_one(f"SELECT COUNT(*) AS n FROM {table}")
        return int(row["n"]) if row else 0
    except Exception:
        return 0


def _snapshot(db: Database) -> tuple[Path, Dict[str, Any]]:
    """Use SQLite's online backup API so a live WAL database stays consistent."""
    parent = Path(db.path).parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp = parent / f".backup-{time.time_ns()}-{secrets.token_hex(3)}.db"
    db.backup_to(tmp)
    manifest: Dict[str, Any] = {
        "product": "Knowledge Desk",
        "manifest_version": 2,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "schema_version": int(db.query_one("PRAGMA user_version")[0]),
        "db_sha256": _sha256_file(tmp),
        "db_bytes": tmp.stat().st_size,
        "workspaces": _count(db, "workspaces"),
        "documents": _count(db, "documents"),
        "chunks": _count(db, "chunks"),
        "users": _count(db, "users"),
        "agent_tasks": _count(db, "agent_tasks"),
        "answer_feedback": _count(db, "answer_feedback"),
    }
    return tmp, manifest


def _write_archive(db: Database, dest: Path) -> Dict[str, Any]:
    tmp_db, manifest = _snapshot(db)
    tmp_dest = dest.with_name(dest.name + ".tmp")
    try:
        with zipfile.ZipFile(tmp_dest, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(tmp_db, "knowledge_desk.db")
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        os.replace(tmp_dest, dest)
    finally:
        tmp_db.unlink(missing_ok=True)
        tmp_dest.unlink(missing_ok=True)
    stat = dest.stat()
    return {
        "name": dest.name,
        "size": stat.st_size,
        "modified_at": stat.st_mtime,
        "manifest": manifest,
    }


def build_backup_bytes(db: Database) -> tuple[bytes, Dict[str, Any]]:
    """Return the same zip as a downloadable byte buffer (no file persisted)."""
    tmp_db, manifest = _snapshot(db)
    try:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(tmp_db, "knowledge_desk.db")
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        return buffer.getvalue(), manifest
    finally:
        tmp_db.unlink(missing_ok=True)


def create_backup_zip(
    db: Database, directory: Path, keep: Optional[int] = None
) -> Dict[str, Any]:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    name = f"{BACKUP_PREFIX}{stamp}{BACKUP_SUFFIX}"
    counter = 1
    while (directory / name).exists():
        name = f"{BACKUP_PREFIX}{stamp}-{counter}{BACKUP_SUFFIX}"
        counter += 1
    info = _write_archive(db, directory / name)
    if keep is not None and keep > 0:
        info["pruned"] = prune_backups(directory, keep)
    else:
        info["pruned"] = []
    return info


def list_backups(directory: Path) -> List[Dict[str, Any]]:
    directory = Path(directory)
    if not directory.is_dir():
        return []
    items: List[Dict[str, Any]] = []
    for path in directory.iterdir():
        if not path.is_file() or not _NAME_RE.match(path.name):
            continue
        stat = path.stat()
        items.append({"name": path.name, "size": stat.st_size, "modified_at": stat.st_mtime})
    items.sort(key=lambda item: (item["modified_at"], item["name"]), reverse=True)
    return items


def prune_backups(directory: Path, keep: int) -> List[str]:
    keep = max(1, int(keep))
    items = list_backups(directory)
    removed: List[str] = []
    for item in items[keep:]:
        path = Path(directory) / item["name"]
        try:
            path.unlink()
            removed.append(item["name"])
        except FileNotFoundError:
            pass
    return removed


def safe_backup_path(directory: Path, name: str) -> Optional[Path]:
    if not _NAME_RE.match(name or ""):
        return None
    path = Path(directory) / name
    try:
        if path.resolve().parent != Path(directory).resolve():
            return None
    except OSError:
        return None
    return path if path.is_file() else None


def delete_backup(directory: Path, name: str) -> bool:
    path = safe_backup_path(directory, name)
    if path is None:
        return False
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False


def backup_if_due(
    db: Database,
    directory: Path,
    interval_hours: int,
    keep: int,
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Create a rotation backup when none exists or the newest is old enough."""
    if interval_hours <= 0:
        return None
    now = time.time() if now is None else now
    existing = list_backups(directory)
    if existing:
        newest = max(float(item["modified_at"]) for item in existing)
        if now - newest < interval_hours * 3600:
            return None
    info = create_backup_zip(db, directory, keep=keep)
    db.audit(None, "backup.auto", info["name"], f"{info['size']} bytes")
    return info
