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
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import settings
from .db import Database, SCHEMA_VERSION

BACKUP_PREFIX = "knowledge-desk-"
BACKUP_SUFFIX = ".zip"
_NAME_RE = re.compile(r"^knowledge-desk-\d{8}-\d{6}(?:-\d+)?\.zip$")
MAX_VERIFY_BYTES = 200 * 1024 * 1024
_COUNT_KEYS = ("workspaces", "documents", "chunks", "users", "agent_tasks", "answer_feedback")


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


# ----------------------------------------------------------------- verify

def _verify_fail(errors: List[str], **extra: Any) -> Dict[str, Any]:
    return {"ok": False, "errors": errors, "warnings": [], **extra}


def verify_backup_bytes(data: bytes) -> Dict[str, Any]:
    """Pre-flight check for a backup zip before it is trusted for a restore."""
    if not data:
        return _verify_fail(["备份文件为空"], manifest=None, actual=None)
    if len(data) > MAX_VERIFY_BYTES:
        return _verify_fail(
            [f"备份文件超过 {MAX_VERIFY_BYTES // (1024 * 1024)} MB，无法在线校验"],
            manifest=None,
            actual=None,
        )
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return _verify_fail(["不是有效的 zip 文件"], manifest=None, actual=None)

    errors: List[str] = []
    warnings: List[str] = []
    manifest: Optional[Dict[str, Any]] = None
    actual: Dict[str, Any] = {}
    with archive:
        names = set(archive.namelist())
        for required in ("knowledge_desk.db", "manifest.json"):
            if required not in names:
                errors.append(f"压缩包缺少 {required}")
        if errors:
            return {"ok": False, "errors": errors, "warnings": warnings, "manifest": None, "actual": None}

        try:
            if archive.getinfo("manifest.json").file_size > 1024 * 1024:
                return _verify_fail(["manifest.json 异常过大"], manifest=None, actual=None)
            parsed = json.loads(archive.read("manifest.json").decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("manifest 不是 JSON 对象")
            manifest = parsed
        except Exception as exc:
            return _verify_fail([f"manifest.json 无法解析：{exc}"], manifest=None, actual=None)

        db_info = archive.getinfo("knowledge_desk.db")
        if db_info.file_size > MAX_VERIFY_BYTES:
            return _verify_fail(
                [f"数据库文件超过 {MAX_VERIFY_BYTES // (1024 * 1024)} MB，无法在线校验"],
                manifest=manifest,
                actual=None,
            )
        try:
            db_bytes = archive.read("knowledge_desk.db")
        except Exception as exc:
            return _verify_fail([f"无法读取数据库文件：{exc}"], manifest=manifest, actual=None)

    manifest_version = int(manifest.get("manifest_version") or 1)
    actual["sha256"] = hashlib.sha256(db_bytes).hexdigest()
    actual["bytes"] = len(db_bytes)
    expected_sha = str(manifest.get("db_sha256") or "")
    if expected_sha:
        if expected_sha != actual["sha256"]:
            errors.append("数据库 SHA-256 与清单不一致，备份可能被改动或损坏")
    elif manifest_version >= 2:
        errors.append("manifest v2 缺少 db_sha256")
    else:
        warnings.append("旧版清单没有 SHA-256，仅校验数据库完整性与表计数")

    fd, tmp_name = tempfile.mkstemp(suffix=".db")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(db_bytes)
        try:
            conn = sqlite3.connect(f"file:{tmp_name}?mode=ro", uri=True)
        except sqlite3.Error as exc:
            return {"ok": False, "errors": errors + [f"无法打开数据库：{exc}"], "warnings": warnings, "manifest": manifest, "actual": actual}
        try:
            integrity_rows = [row[0] for row in conn.execute("PRAGMA integrity_check").fetchall()]
            actual["integrity"] = "ok" if integrity_rows == ["ok"] else "; ".join(map(str, integrity_rows))
            if integrity_rows != ["ok"]:
                errors.append(f"SQLite integrity_check 失败：{actual['integrity']}")
            fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
            actual["foreign_key_errors"] = len(fk_rows)
            if fk_rows:
                errors.append(f"存在 {len(fk_rows)} 条外键异常")
            schema_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            actual["schema_version"] = schema_version
            if schema_version <= 0:
                errors.append("数据库缺少 schema 版本号")
            if manifest_version >= 2:
                expected_schema = manifest.get("schema_version")
                if expected_schema is not None and int(expected_schema) != schema_version:
                    errors.append(
                        f"schema 版本不一致：清单 {expected_schema}，实际 {schema_version}"
                    )
            elif int(manifest.get("schema_version") or 0) != schema_version:
                warnings.append("旧版清单的 schema_version 字段不可靠，已按实际数据库为准")
            if schema_version > SCHEMA_VERSION:
                errors.append(
                    f"备份 schema v{schema_version} 高于当前程序 v{SCHEMA_VERSION}，请先升级程序再恢复"
                )
            actual_counts: Dict[str, int] = {}
            for table in _COUNT_KEYS:
                try:
                    actual_counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                except sqlite3.Error:
                    continue
            actual["counts"] = actual_counts
            for table, actual_count in actual_counts.items():
                if table in manifest and int(manifest[table]) != actual_count:
                    errors.append(
                        f"{table} 计数不一致：清单 {manifest[table]}，实际 {actual_count}"
                    )
        finally:
            conn.close()
    finally:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "manifest_version": manifest_version,
        "manifest": manifest,
        "actual": actual,
    }


def verify_backup_file(path: Path) -> Dict[str, Any]:
    path = Path(path)
    if not path.is_file():
        return _verify_fail(["备份文件不存在"], manifest=None, actual=None)
    return verify_backup_bytes(path.read_bytes())
