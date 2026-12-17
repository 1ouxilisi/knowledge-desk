"""Persistence, isolation and account tests against a real SQLite file."""

from __future__ import annotations

import os
import tempfile

import pytest

from app.auth import (
    authenticate,
    create_session,
    create_user,
    ensure_bootstrap_admin,
    resolve_session,
    verify_password,
)
from app.db import Database
from app.persistent import PersistentKnowledgeStore, StoreRegistry
from app.rag.embedding import build_embedding_provider
from app.workspaces import (
    create_workspace,
    default_workspace,
    delete_workspace,
    list_workspaces,
    workspace_stats,
)


@pytest.fixture()
def db():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "test.db")
        database = Database(path)
        yield database


def _store(db, ws_id=None):
    if ws_id is None:
        ws_id = create_workspace(db, "测试库").id
    return PersistentKnowledgeStore(db, ws_id, 300, 60, build_embedding_provider())


def test_documents_survive_reload(db) -> None:
    ws = create_workspace(db, "重载库")
    store = _store(db, ws.id)
    store.add_document("测试文档", "混合检索由向量与词法两路打分相加。\n\n重排只对候选集做二次排序。")

    reopened = _store(db, ws.id)
    assert reopened.stats()["documents"] == 1
    hits = reopened.search("混合检索怎么打分", top_k=3)
    assert hits, "重启后应当仍能检索到原文"
    assert "向量" in hits[0][0].text


def test_vectors_persisted_once(db) -> None:
    store = _store(db)
    store.add_document("向量文档", "持久化层把每个分块的向量写进 embeddings 表。")
    rows = db.query("SELECT COUNT(*) AS n FROM embeddings")
    assert rows[0]["n"] == 1


def test_workspace_isolation(db) -> None:
    a = create_workspace(db, "甲库")
    b = create_workspace(db, "乙库")
    sa = PersistentKnowledgeStore(db, a.id, 300, 60, build_embedding_provider())
    sb = PersistentKnowledgeStore(db, b.id, 300, 60, build_embedding_provider())

    sa.add_document("甲的文档", "这份材料只属于甲库，讲的是甲库独有的内容。")
    assert sa.stats()["documents"] == 1
    assert sb.stats()["documents"] == 0
    assert not sb.search("甲库独有的内容", top_k=3)


def test_delete_workspace_cascades(db) -> None:
    ws = create_workspace(db, "临时库")
    store = PersistentKnowledgeStore(db, ws.id, 300, 60, build_embedding_provider())
    store.add_document("文档", "这条内容应该随知识库一起被删除干净。")
    assert workspace_stats(db, ws.id)["documents"] == 1

    delete_workspace(db, ws.id)
    assert workspace_stats(db, ws.id)["documents"] == 0
    assert db.query("SELECT COUNT(*) AS n FROM chunks WHERE workspace_id=?", (ws.id,))[0]["n"] == 0


def test_reconcile_removes_half_written_document(db) -> None:
    ws = create_workspace(db, "崩溃恢复")
    store = PersistentKnowledgeStore(db, ws.id, 300, 60, build_embedding_provider())
    # Simulate a crash between the document insert and the chunk insert.
    db.execute(
        "INSERT INTO documents(id, workspace_id, title, source, chars, chunk_count, created_at, sha256) "
        "VALUES ('broken','%s','半截文档','upload',10,1,0,'x')" % ws.id
    )
    report = store.reconcile()
    assert report["documents"] == 1
    assert store.stats()["documents"] == 0


def test_registry_caches_and_invalidates(db) -> None:
    ws = create_workspace(db, "缓存库")
    registry = StoreRegistry(db, 300, 60, build_embedding_provider())
    first = registry.get(ws.id)
    assert registry.get(ws.id) is first
    registry.invalidate(ws.id)
    assert registry.get(ws.id) is not first


def test_password_hash_roundtrip() -> None:
    stored = __import__("app.auth", fromlist=["hash_password"]).hash_password("s3cret-pass")
    assert verify_password("s3cret-pass", stored)
    assert not verify_password("wrong-pass", stored)
    assert stored.startswith("scrypt$")


def test_login_and_session_ttl(db) -> None:
    user = create_user(db, "Ops@Example.com ", "pass-123456", "admin")
    assert user.email == "ops@example.com"

    ok = authenticate(db, "ops@example.com", "pass-123456")
    assert ok is not None and ok.is_admin
    assert authenticate(db, "ops@example.com", "nope") is None

    token = create_session(db, user.id)
    resolved = resolve_session(db, token)
    assert resolved is not None and resolved.id == user.id
    assert resolve_session(db, "not-a-token") is None


def test_bootstrap_admin_only_once(db) -> None:
    created = ensure_bootstrap_admin(db)
    assert created is not None
    email, password = created
    assert authenticate(db, email, password) is not None
    assert ensure_bootstrap_admin(db) is None


def test_last_admin_cannot_be_deleted(db) -> None:
    user = create_user(db, "only@example.com", "pass-123456", "admin")
    from app.auth import delete_user

    with pytest.raises(ValueError):
        delete_user(db, user.id)


def test_default_workspace_is_created_once(db) -> None:
    ws = default_workspace(db)
    assert ws.id
    assert len(list_workspaces(db)) == 1
    assert default_workspace(db).id == ws.id


def test_backup_copies_file(db, tmp_path) -> None:
    ws = create_workspace(db, "备份库")
    store = PersistentKnowledgeStore(db, ws.id, 300, 60, build_embedding_provider())
    store.add_document("要备份的内容", "备份必须包含这条文档，恢复后才不会丢。")

    dest = tmp_path / "backup.db"
    db.backup_to(dest)
    restored = Database(str(dest))
    assert restored.query_one("SELECT COUNT(*) AS n FROM documents")["n"] == 1