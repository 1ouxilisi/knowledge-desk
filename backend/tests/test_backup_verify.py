"""Backup verification: checksum, schema, counts, legacy manifest and safety."""

from __future__ import annotations

import io
import json
import zipfile

from app import backup_store
from app.db import Database, SCHEMA_VERSION
from app.workspaces import create_workspace


def _zip_bytes(db_payload: bytes, manifest: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("knowledge_desk.db", db_payload)
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
    return buffer.getvalue()


def test_verify_valid_v2_backup(tmp_path) -> None:
    db = Database(tmp_path / "verify.db")
    create_workspace(db, "校验库")
    content, manifest = backup_store.build_backup_bytes(db)

    result = backup_store.verify_backup_bytes(content)
    assert result["ok"] is True, result
    assert result["errors"] == [] and result["warnings"] == []
    assert result["manifest_version"] == 2
    assert result["actual"]["integrity"] == "ok"
    assert result["actual"]["schema_version"] == SCHEMA_VERSION
    assert result["actual"]["counts"]["workspaces"] == manifest["workspaces"] == 1
    assert result["actual"]["sha256"] == manifest["db_sha256"]


def test_verify_detects_tampering_count_mismatch_and_legacy(tmp_path) -> None:
    db = Database(tmp_path / "tamper.db")
    create_workspace(db, "被改库")
    content, manifest = backup_store.build_backup_bytes(db)
    archive = zipfile.ZipFile(io.BytesIO(content))
    db_payload = archive.read("knowledge_desk.db")

    tampered_db = bytearray(db_payload)
    tampered_db[len(tampered_db) // 2] ^= 0xFF
    changed = backup_store.verify_backup_bytes(_zip_bytes(bytes(tampered_db), manifest))
    assert changed["ok"] is False
    assert any("SHA-256" in err for err in changed["errors"])

    wrong_counts = dict(manifest)
    wrong_counts["documents"] = int(wrong_counts["documents"]) + 5
    count_result = backup_store.verify_backup_bytes(_zip_bytes(db_payload, wrong_counts))
    assert count_result["ok"] is False
    assert any("documents 计数不一致" in err for err in count_result["errors"])

    legacy = {
        "product": "Knowledge Desk",
        "created_at": "2026-01-01T00:00:00+0800",
        "schema_version": 1,
        "documents": manifest["documents"],
        "chunks": manifest["chunks"],
        "workspaces": manifest["workspaces"],
    }
    legacy_result = backup_store.verify_backup_bytes(_zip_bytes(db_payload, legacy))
    assert legacy_result["ok"] is True, legacy_result
    assert legacy_result["warnings"], "旧版清单没有 SHA-256 应给出提示"
    assert legacy_result["manifest_version"] == 1

    assert backup_store.verify_backup_bytes(b"not a zip")["ok"] is False
    assert backup_store.verify_backup_bytes(b"")["ok"] is False
    missing = io.BytesIO()
    with zipfile.ZipFile(missing, "w") as zf:
        zf.writestr("manifest.json", "{}")
    assert backup_store.verify_backup_bytes(missing.getvalue())["ok"] is False
