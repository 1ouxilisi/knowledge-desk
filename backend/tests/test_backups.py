"""Server-side backups: manifest v2, rotation, scheduling helper and safety."""

from __future__ import annotations

import hashlib
import io
import json
import time
import zipfile

from app import backup_store
from app.auth import create_user
from app.db import Database, SCHEMA_VERSION
from app.workspaces import create_workspace


def test_backup_archive_has_v2_manifest_and_restores(tmp_path) -> None:
    db = Database(tmp_path / "main.db")
    create_workspace(db, "备份库")
    create_user(db, "admin@example.com", "admin-pass-1", "admin")

    content, manifest = backup_store.build_backup_bytes(db)
    assert manifest["product"] == "Knowledge Desk"
    assert manifest["manifest_version"] == 2
    assert manifest["schema_version"] == SCHEMA_VERSION
    assert manifest["workspaces"] == 1 and manifest["users"] == 1
    assert manifest["db_bytes"] > 0

    archive = zipfile.ZipFile(io.BytesIO(content))
    assert archive.namelist() == ["knowledge_desk.db", "manifest.json"]
    payload = archive.read("knowledge_desk.db")
    assert hashlib.sha256(payload).hexdigest() == manifest["db_sha256"]
    embedded = json.loads(archive.read("manifest.json"))
    assert embedded["db_sha256"] == manifest["db_sha256"]

    restored_path = tmp_path / "restored.db"
    restored_path.write_bytes(payload)
    restored = Database(restored_path)
    assert restored.query_one("SELECT name FROM workspaces")["name"] == "备份库"


def test_rotation_keeps_newest_and_rejects_unsafe_names(tmp_path) -> None:
    db = Database(tmp_path / "rot.db")
    create_workspace(db, "轮转库")
    directory = tmp_path / "backups"

    names = []
    for _ in range(3):
        info = backup_store.create_backup_zip(db, directory, keep=2)
        names.append(info["name"])
        time.sleep(0.02)

    assert len(set(names)) == 3
    items = backup_store.list_backups(directory)
    assert len(items) == 2
    assert {item["name"] for item in items} == set(names[-2:])
    assert backup_store.list_backups(directory / "missing") == []
    assert all(item["size"] > 0 for item in items)

    assert backup_store.safe_backup_path(directory, "../rot.db") is None
    assert backup_store.safe_backup_path(directory, "evil.zip") is None
    assert backup_store.safe_backup_path(directory, "knowledge-desk-20260101-000000.zip") is None
    assert backup_store.safe_backup_path(directory, names[-1]) is not None
    assert backup_store.delete_backup(directory, names[-1]) is True
    assert backup_store.delete_backup(directory, names[-1]) is False


def test_backup_if_due_respects_interval_and_audits(tmp_path) -> None:
    db = Database(tmp_path / "due.db")
    create_workspace(db, "定时库")
    directory = tmp_path / "backups"

    assert backup_store.backup_if_due(db, directory, 0, 3) is None
    first = backup_store.backup_if_due(db, directory, 24, 3)
    assert first is not None
    assert backup_store.backup_if_due(db, directory, 24, 3) is None

    later = time.time() + 25 * 3600
    second = backup_store.backup_if_due(db, directory, 24, 3, now=later)
    assert second is not None and second["name"] != first["name"]
    actions = db.query("SELECT action FROM audit_log WHERE action='backup.auto'")
    assert len(actions) == 2
