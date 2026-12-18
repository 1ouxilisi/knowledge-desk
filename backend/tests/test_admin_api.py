"""Admin API end-to-end: login, workspaces, upload, members, backup.

The router is mounted on a bare FastAPI app so the test does not depend on the
product-mode globals in ``app.main`` (which the other tests deliberately run in
ephemeral mode).
"""

from __future__ import annotations

import io
import json
import os
import tempfile
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import api_admin
from app.auth import create_user
from app.db import Database
from app.persistent import StoreRegistry
from app.rag.embedding import build_embedding_provider
from app.workspaces import create_workspace


@pytest.fixture()
def client():
    tmp = tempfile.mkdtemp()
    db = Database(os.path.join(tmp, "admin.db"))
    registry = StoreRegistry(db, 300, 60, build_embedding_provider())
    create_user(db, "boss@example.com", "admin-pass-1", "admin")
    create_user(db, "staff@example.com", "member-pass-1", "member")

    app = FastAPI()
    api_admin.install(db, registry, 5)
    app.include_router(api_admin.router)
    with TestClient(app) as test_client:
        test_client.db = db
        test_client.registry = registry
        yield test_client


def login(client, email="boss@example.com", password="admin-pass-1"):
    response = client.post("/api/admin/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return response.cookies.get("kd_session")


def test_unauthenticated_is_rejected(client) -> None:
    assert client.get("/api/admin/workspaces").status_code == 401
    assert client.get("/api/admin/me").status_code == 401


def test_login_me_logout(client) -> None:
    response = client.post(
        "/api/admin/login", json={"email": "boss@example.com", "password": "wrong-pass"}
    )
    assert response.status_code == 401

    token = login(client)
    assert token
    me = client.get("/api/admin/me").json()
    assert me["email"] == "boss@example.com"
    assert me["role"] == "admin"

    assert client.post("/api/admin/logout").status_code == 200
    client.cookies.clear()
    assert client.get("/api/admin/me").status_code == 401


def test_bearer_header_authenticates(client) -> None:
    """Bearer 头必须和 session cookie 等效。

    回归用：``current_user`` 里的 ``authorization`` 曾经只是普通参数而不是
    ``Header(...)``，FastAPI 永远不会填它，于是脚本集成一律 401，而浏览器
    走 cookie 一切正常——这种"只在 API 客户端出现"的故障最难被发现。
    """
    token = client.post(
        "/api/admin/login",
        json={"email": "boss@example.com", "password": "admin-pass-1"},
    ).json()["token"]
    client.cookies.clear()  # 排除 cookie 干扰，只验证请求头这条路

    header = {"Authorization": f"Bearer {token}"}
    me = client.get("/api/admin/me", headers=header)
    assert me.status_code == 200
    assert me.json()["email"] == "boss@example.com"

    created = client.post("/api/admin/workspaces", json={"name": "靠头建的库"}, headers=header)
    assert created.status_code == 200

    assert client.get("/api/admin/me", headers={"Authorization": "Bearer nonsense"}).status_code == 401
    assert client.get("/api/admin/me", headers={"Authorization": "Basic abc"}).status_code == 401


def test_member_cannot_create_workspace(client) -> None:
    login(client, "staff@example.com", "member-pass-1")
    response = client.post("/api/admin/workspaces", json={"name": "越权库"})
    assert response.status_code == 403


def test_member_cannot_delete_document(client) -> None:
    """删文档是管理员的权限，成员只能提问。

    回归用：``delete_doc`` 曾经写成 ``Depends(current_user)``，任何登录账号
    都能删掉任何库里的文档。实测时一个 member 账号把演示库唯一那篇文档删了，
    库里直接变空——而说明书 §6 写的是"上传删除文档"归管理员。
    """
    login(client)
    ws_id = client.post("/api/admin/workspaces", json={"name": "删除权限库"}).json()["id"]
    upload = client.post(
        f"/api/admin/workspaces/{ws_id}/documents",
        files={"file": ("制度.md", "仓库入库规定：供应商送货到达后，仓管员应在两个小时内完成清点并核对单据。".encode(), "text/markdown")},
    )
    assert upload.status_code == 200, upload.text
    doc_id = upload.json()["id"]

    client.cookies.clear()
    login(client, "staff@example.com", "member-pass-1")
    assert client.delete(f"/api/admin/documents/{doc_id}").status_code == 403

    # 文档还在
    client.cookies.clear()
    login(client)
    items = client.get(f"/api/admin/workspaces/{ws_id}/documents").json()["items"]
    assert len(items) == 1


def test_member_cannot_upload_document(client) -> None:
    login(client)
    ws_id = client.post("/api/admin/workspaces", json={"name": "上传权限库"}).json()["id"]

    client.cookies.clear()
    login(client, "staff@example.com", "member-pass-1")
    response = client.post(
        f"/api/admin/workspaces/{ws_id}/documents",
        files={"file": ("越权.md", "仓库入库规定：成员账号不该能上传这份文档到任何知识库。".encode(), "text/markdown")},
    )
    assert response.status_code == 403


def test_workspace_upload_and_stats(client) -> None:
    login(client)
    created = client.post(
        "/api/admin/workspaces", json={"name": "研发知识库", "description": "内部文档"}
    )
    assert created.status_code == 200, created.text
    ws_id = created.json()["id"]

    content = "混合检索把向量相似度和词法相似度加权相加。\n\n重排只对候选集做二次排序，不改变召回。".encode()
    upload = client.post(
        f"/api/admin/workspaces/{ws_id}/documents",
        files={"file": ("retrieval.md", content, "text/markdown")},
    )
    assert upload.status_code == 200, upload.text
    body = upload.json()
    assert body["chunks"] >= 1

    listing = client.get(f"/api/admin/workspaces/{ws_id}/documents").json()
    assert len(listing["items"]) == 1

    workspaces = client.get("/api/admin/workspaces").json()["items"]
    target = next(item for item in workspaces if item["id"] == ws_id)
    assert target["documents"] == 1
    assert target["chunks"] >= 1

    deleted = client.delete(f"/api/admin/documents/{body['id']}")
    assert deleted.status_code == 200
    assert client.get(f"/api/admin/workspaces/{ws_id}/documents").json()["items"] == []


def test_rejects_unsupported_and_empty_upload(client) -> None:
    login(client)
    ws_id = client.post("/api/admin/workspaces", json={"name": "边界库"}).json()["id"]

    bad = client.post(
        f"/api/admin/workspaces/{ws_id}/documents",
        files={"file": ("image.png", b"\x89PNG\r\n\x1a\n", "image/png")},
    )
    assert bad.status_code == 415

    short = client.post(
        f"/api/admin/workspaces/{ws_id}/documents",
        files={"file": ("t.md", "太短".encode(), "text/markdown")},
    )
    assert short.status_code == 422


def test_member_management(client) -> None:
    login(client)
    created = client.post(
        "/api/admin/users",
        json={"email": "new@example.com", "password": "new-pass-123", "role": "member"},
    )
    assert created.status_code == 200, created.text
    user_id = created.json()["id"]

    duplicate = client.post(
        "/api/admin/users",
        json={"email": "new@example.com", "password": "new-pass-123", "role": "member"},
    )
    assert duplicate.status_code == 409

    reset = client.post(f"/api/admin/users/{user_id}/password", json={"password": "reset-12345"})
    assert reset.status_code == 200

    assert client.delete(f"/api/admin/users/{user_id}").status_code == 200
    assert client.delete("/api/admin/users/does-not-exist").status_code == 404


def test_overview_and_audit(client) -> None:
    login(client)
    client.post("/api/admin/workspaces", json={"name": "计数库"})

    overview = client.get("/api/admin/overview").json()
    assert overview["workspaces"] >= 1
    assert overview["users"] == 2
    assert isinstance(overview["recent"], list)

    audit = client.get("/api/admin/audit?limit=10").json()
    assert audit["items"], "登录与建库都应留下审计记录"


def test_backup_is_a_restorable_zip(client) -> None:
    login(client)
    ws_id = client.post("/api/admin/workspaces", json={"name": "备份库"}).json()["id"]
    client.post(
        f"/api/admin/workspaces/{ws_id}/documents",
        files={"file": ("b.md", "备份需要包含这份内容。".encode() * 3, "text/markdown")},
    )

    response = client.get("/api/admin/backup")
    assert response.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    names = archive.namelist()
    assert "knowledge_desk.db" in names
    assert "manifest.json" in names

    payload = archive.read("knowledge_desk.db")
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as handle:
        handle.write(payload)
        path = handle.name
    restored = Database(path)
    assert restored.query_one("SELECT COUNT(*) AS n FROM documents")["n"] == 1


def test_upload_same_name_replaces_old(client) -> None:
    """改了制度重新上传，库里应该只有一篇，而不是新旧两份并排。"""
    login(client)
    ws = client.post("/api/admin/workspaces", json={"name": "制度库"}).json()

    def upload(text: str):
        return client.post(
            f"/api/admin/workspaces/{ws['id']}/documents",
            files={"file": ("考勤规定.md", text.encode("utf-8"), "text/markdown")},
        )

    first = upload("第一条 上班时间为早上九点整，迟到扣半天工资。\n\n第二条 每周五下午开例会。")
    assert first.status_code == 200, first.text
    old_id = first.json()["id"]

    second = upload("第一条 上班时间改为早上八点半，迟到扣一天工资。\n\n第二条 每周四下午开例会。")
    assert second.status_code == 200, second.text
    assert second.json()["id"] != old_id

    store = client.registry.get(ws["id"])
    assert [d.title for d in store.list_documents()] == ["考勤规定"]
    assert any("八点半" in chunk.text for chunk, _ in store.search("八点半", top_k=5))
    # 旧版本必须真的删掉，否则问「几点上班」可能命中改之前的条款。
    assert not any("九点整" in chunk.text for chunk, _ in store.search("九点整", top_k=5))

def test_batch_upload_partial_success_and_audit(client) -> None:
    """批量上传允许部分成功：坏文件给出逐条原因，好文件照常入库。"""
    login(client)
    ws_id = client.post("/api/admin/workspaces", json={"name": "批量上传库"}).json()["id"]
    good_a = "报销制度：员工出差住宿标准为每晚四百元，超标部分需提前申请。".encode()
    good_b = "请假流程：事假需提前一天在系统提交，连续超过三天由部门负责人审批。".encode()
    response = client.post(
        f"/api/admin/workspaces/{ws_id}/documents/batch",
        files=[
            ("files", ("报销制度.md", good_a, "text/markdown")),
            ("files", ("请假流程.txt", good_b, "text/plain")),
            ("files", ("picture.png", b"\x89PNG\r\n\x1a\n", "image/png")),
            ("files", ("太短.md", "太短".encode(), "text/markdown")),
        ],
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 4
    assert body["succeeded"] == 2
    assert body["failed"] == 2
    assert [item["filename"] for item in body["items"]] == [
        "报销制度.md", "请假流程.txt", "picture.png", "太短.md"
    ]
    assert body["items"][0]["ok"] is True and body["items"][0]["chunks"] >= 1
    assert body["items"][1]["ok"] is True
    assert body["items"][2]["ok"] is False and ".png" in body["items"][2]["error"]
    assert body["items"][3]["ok"] is False and "太少" in body["items"][3]["error"]

    docs = client.get(f"/api/admin/workspaces/{ws_id}/documents").json()["items"]
    assert sorted(item["title"] for item in docs) == ["报销制度", "请假流程"]
    audit = client.db.query_one(
        "SELECT COUNT(*) AS n FROM audit_log WHERE action = 'document.upload_batch'"
    )
    assert audit["n"] == 1


def test_batch_upload_limits_and_permissions(client) -> None:
    login(client)
    ws_id = client.post("/api/admin/workspaces", json={"name": "批量边界库"}).json()["id"]
    payload = [("files", (f"f{i}.md", b"x", "text/markdown")) for i in range(21)]
    too_many = client.post(f"/api/admin/workspaces/{ws_id}/documents/batch", files=payload)
    assert too_many.status_code == 400
    assert "20" in too_many.json()["detail"]

    client.cookies.clear()
    login(client, "staff@example.com", "member-pass-1")
    denied = client.post(
        f"/api/admin/workspaces/{ws_id}/documents/batch",
        files=[("files", ("a.md", "成员账号尝试批量上传应当被拒绝，不能写入任何文档。".encode(), "text/markdown"))],
    )
    assert denied.status_code == 403


def test_member_only_sees_granted_workspaces(client) -> None:
    login(client)
    ws_a = client.post("/api/admin/workspaces", json={"name": "研发库"}).json()["id"]
    ws_b = client.post("/api/admin/workspaces", json={"name": "财务库"}).json()["id"]
    users = client.get("/api/admin/users").json()["items"]
    staff_id = next(u["id"] for u in users if u["email"] == "staff@example.com")
    admin_id = next(u["id"] for u in users if u["email"] == "boss@example.com")

    client.cookies.clear()
    login(client, "staff@example.com", "member-pass-1")
    assert client.get("/api/admin/workspaces").json()["items"] == []
    assert client.get(f"/api/admin/workspaces/{ws_a}/documents").status_code == 403

    client.cookies.clear()
    login(client)
    granted = client.post(f"/api/admin/workspaces/{ws_a}/members", json={"user_id": staff_id})
    assert granted.status_code == 200 and granted.json()["added"] is True
    again = client.post(f"/api/admin/workspaces/{ws_a}/members", json={"user_id": staff_id})
    assert again.status_code == 200 and again.json()["added"] is False
    assert client.post(
        f"/api/admin/workspaces/{ws_a}/members", json={"user_id": admin_id}
    ).status_code == 400
    assert client.post(
        f"/api/admin/workspaces/{ws_a}/members", json={"user_id": "missing"}
    ).status_code == 404
    assert client.post(
        "/api/admin/workspaces/missing/members", json={"user_id": staff_id}
    ).status_code == 404
    members = client.get(f"/api/admin/workspaces/{ws_a}/members").json()["items"]
    assert [m["user_id"] for m in members] == [staff_id]
    assert members[0]["email"] == "staff@example.com"

    client.cookies.clear()
    login(client, "staff@example.com", "member-pass-1")
    visible = client.get("/api/admin/workspaces").json()["items"]
    assert [item["id"] for item in visible] == [ws_a]
    assert client.get(f"/api/admin/workspaces/{ws_a}/documents").status_code == 200
    assert client.get(f"/api/admin/workspaces/{ws_b}/documents").status_code == 403
    upload = client.post(
        f"/api/admin/workspaces/{ws_a}/documents",
        files={"file": ("越权.md", "成员虽然能看这个库，但仍然不能上传文档。".encode(), "text/markdown")},
    )
    assert upload.status_code == 403

    client.cookies.clear()
    login(client)
    removed = client.delete(f"/api/admin/workspaces/{ws_a}/members/{staff_id}")
    assert removed.status_code == 200 and removed.json()["removed"] is True
    assert client.get(f"/api/admin/workspaces/{ws_a}/members").json()["items"] == []

    client.cookies.clear()
    login(client, "staff@example.com", "member-pass-1")
    assert client.get("/api/admin/workspaces").json()["items"] == []
    assert client.get(f"/api/admin/workspaces/{ws_a}/documents").status_code == 403


def test_login_lockout_after_repeated_failures(client, monkeypatch) -> None:
    from app.limits import LoginGuard

    monkeypatch.setattr(api_admin, "LOGIN_GUARD", LoginGuard(max_failures=3, lock_seconds=60))
    for _ in range(3):
        response = client.post(
            "/api/admin/login",
            json={"email": "boss@example.com", "password": "wrong-pass"},
        )
        assert response.status_code == 401

    blocked = client.post(
        "/api/admin/login",
        json={"email": "boss@example.com", "password": "admin-pass-1"},
    )
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"]
    assert "尝试次数过多" in blocked.json()["detail"]

    # Locking one account must not block another account.
    assert login(client, "staff@example.com", "member-pass-1")


def test_admin_quota_overview_and_self_snapshot(client, monkeypatch) -> None:
    from types import SimpleNamespace

    from app.quota import consume

    monkeypatch.setattr(api_admin, "settings", SimpleNamespace(user_daily_quota=2))
    login(client)
    me = client.get("/api/admin/me").json()
    assert me["quota"]["limit"] == 2 and me["quota"]["used"] == 0

    consume(client.db, me["id"], 2)
    consume(client.db, me["id"], 2)
    me_after = client.get("/api/admin/me").json()
    assert me_after["quota"]["used"] == 2 and me_after["quota"]["remaining"] == 0

    overview = client.get("/api/admin/quota").json()
    assert overview["limit"] == 2 and overview["day"] == me["quota"]["day"]
    row = next(item for item in overview["items"] if item["user_id"] == me["id"])
    assert row["used"] == 2 and row["remaining"] == 0

    client.cookies.clear()
    login(client, "staff@example.com", "member-pass-1")
    assert client.get("/api/admin/quota").status_code == 403


def test_audit_filter_pagination_and_csv_export(client) -> None:
    import csv
    import io

    login(client)
    client.post("/api/admin/workspaces", json={"name": "审计筛选库"})
    client.db.audit(None, "formula.test", "审计筛选库", "=1+1")

    filtered = client.get("/api/admin/audit", params={"action": "workspace.create"}).json()
    assert filtered["total"] >= 1
    assert all(item["action"] == "workspace.create" for item in filtered["items"])
    assert "workspace.create" in filtered["actions"]
    assert filtered["limit"] == 100 and filtered["offset"] == 0

    searched = client.get("/api/admin/audit", params={"q": "审计筛选库"}).json()
    assert searched["total"] >= 2
    assert all(
        "审计筛选库" in f"{item['target']} {item['detail']}" for item in searched["items"]
    )

    page1 = client.get("/api/admin/audit", params={"limit": 1, "offset": 0}).json()
    page2 = client.get("/api/admin/audit", params={"limit": 1, "offset": 1}).json()
    assert len(page1["items"]) == 1 and len(page2["items"]) == 1
    assert page1["total"] == page2["total"] >= 2
    assert page1["items"][0] != page2["items"][0]

    exported = client.get("/api/admin/audit/export.csv", params={"q": "formula.test"})
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("text/csv")
    assert exported.headers["x-audit-count"] == "1"
    assert exported.headers["x-audit-truncated"] == "false"
    assert exported.text.startswith("\ufeff")
    rows = list(csv.reader(io.StringIO(exported.text.lstrip("\ufeff"))))
    assert rows[0] == ["at", "user_id", "action", "target", "detail"]
    assert rows[1][2] == "formula.test"
    assert rows[1][4] == "'=1+1", "CSV export must neutralize formula prefixes"

    by_action = client.get("/api/admin/audit/export.csv", params={"action": "workspace.create"})
    rows = list(csv.reader(io.StringIO(by_action.text.lstrip("\ufeff"))))
    assert len(rows) >= 2 and all(row[2] == "workspace.create" for row in rows[1:])


def test_audit_endpoints_require_admin(client) -> None:
    login(client, "staff@example.com", "member-pass-1")
    assert client.get("/api/admin/audit").status_code == 403
    assert client.get("/api/admin/audit/export.csv").status_code == 403


def test_admin_lexicon_update_persists_and_rebuilds(client) -> None:
    from app import lexicon

    previous = lexicon.current_terms()
    try:
        login(client)
        ws = client.post("/api/admin/workspaces", json={"name": "词典库"}).json()
        store = client.registry.get(ws["id"])
        store.add_document("故障排查", "研发团队使用混合检索排查工单。")
        assert "混合检索" not in store._df

        response = client.put("/api/admin/lexicon", json={"terms": [" 混合检索 ", "FastAPI"]})
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["terms"] == ["混合检索", "fastapi"]
        assert payload["rebuilt_workspaces"] >= 1
        assert "混合检索" in client.registry.get(ws["id"])._df

        current = client.get("/api/admin/lexicon").json()
        assert current["terms"] == ["混合检索", "fastapi"]
        assert current["max_terms"] == 200
        row = client.db.query_one("SELECT value FROM settings WHERE key='custom_terms'")
        assert "混合检索" in row["value"]
        audit = client.get("/api/admin/audit", params={"action": "lexicon.update"}).json()
        assert audit["total"] == 1

        bad = client.put("/api/admin/lexicon", json={"terms": ["a"]})
        assert bad.status_code == 400

        client.cookies.clear()
        login(client, "staff@example.com", "member-pass-1")
        assert client.get("/api/admin/lexicon").status_code == 403
        assert client.put("/api/admin/lexicon", json={"terms": []}).status_code == 403
    finally:
        lexicon.configure_custom_terms(list(previous))


def test_server_side_backups_api_and_permissions(client) -> None:
    login(client)
    client.post("/api/admin/workspaces", json={"name": "服务器备份库"})

    created = client.post("/api/admin/backups")
    assert created.status_code == 200, created.text
    item = created.json()["item"]
    name = item["name"]
    assert name.endswith(".zip") and item["size"] > 0

    listing = client.get("/api/admin/backups").json()
    assert listing["interval_hours"] == 24 and listing["keep"] == 7
    assert any(row["name"] == name for row in listing["items"])

    downloaded = client.get(f"/api/admin/backups/{name}")
    assert downloaded.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(downloaded.content))
    manifest = json.loads(archive.read("manifest.json"))
    assert manifest["manifest_version"] == 2 and manifest["schema_version"] >= 14

    assert client.get("/api/admin/backups/evil.zip").status_code == 404
    assert client.post("/api/admin/backups").status_code == 200

    deleted = client.delete(f"/api/admin/backups/{name}")
    assert deleted.status_code == 200 and deleted.json()["deleted"] == name
    assert client.delete(f"/api/admin/backups/{name}").status_code == 404

    client.cookies.clear()
    login(client, "staff@example.com", "member-pass-1")
    assert client.get("/api/admin/backups").status_code == 403
    assert client.post("/api/admin/backups").status_code == 403
    assert client.delete(f"/api/admin/backups/{name}").status_code == 403


def test_backup_verify_endpoints(client) -> None:
    login(client)
    client.post("/api/admin/workspaces", json={"name": "校验接口库"})
    name = client.post("/api/admin/backups").json()["item"]["name"]

    saved = client.post(f"/api/admin/backups/{name}/verify")
    assert saved.status_code == 200, saved.text
    assert saved.json()["ok"] is True and saved.json()["name"] == name

    download = client.get("/api/admin/backup")
    uploaded = client.post(
        "/api/admin/backups/verify",
        files={"file": ("manual-backup.zip", download.content, "application/zip")},
    )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["ok"] is True

    bad = client.post(
        "/api/admin/backups/verify",
        files={"file": ("broken.zip", b"not-a-zip", "application/zip")},
    )
    assert bad.status_code == 200 and bad.json()["ok"] is False
    assert client.post("/api/admin/backups/evil.zip/verify").status_code == 404

    audit = client.get("/api/admin/audit", params={"action": "backup.verify"}).json()
    assert audit["total"] >= 3

    client.cookies.clear()
    login(client, "staff@example.com", "member-pass-1")
    assert client.post("/api/admin/backups/verify").status_code in (403, 422)
    assert client.post(f"/api/admin/backups/{name}/verify").status_code == 403


def test_admin_brand_settings_persist_and_reset(client) -> None:
    from app import branding

    login(client)
    initial = client.get("/api/admin/brand")
    assert initial.status_code == 200
    assert initial.json()["name"] == "Knowledge Desk"

    saved = client.put(
        "/api/admin/brand",
        json={"name": "云岭知识台", "tagline": "企业私有化 AI 知识库"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["name"] == "云岭知识台"
    assert saved.json()["tagline"] == "企业私有化 AI 知识库"
    assert branding.get_brand(client.db) == {
        "name": "云岭知识台",
        "tagline": "企业私有化 AI 知识库",
    }

    invalid = client.put("/api/admin/brand", json={"name": "   ", "tagline": "x"})
    assert invalid.status_code == 400

    reset = client.delete("/api/admin/brand")
    assert reset.status_code == 200
    assert reset.json()["name"] == "Knowledge Desk"
    assert branding.get_brand(client.db)["name"] == "Knowledge Desk"

    client.cookies.clear()
    login(client, "staff@example.com", "member-pass-1")
    assert client.get("/api/admin/brand").status_code == 403
    assert client.put("/api/admin/brand", json={"name": "x"}).status_code == 403


def test_admin_brand_logo_upload_serve_reset_and_validation(client) -> None:
    import base64

    from app import branding

    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
        "+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    login(client)
    uploaded = client.post(
        "/api/admin/brand/logo",
        files={"file": ("partner-logo.png", png, "image/png")},
    )
    assert uploaded.status_code == 200, uploaded.text
    body = uploaded.json()
    assert body["has_logo"] is True
    assert body["logo_url"] == "/api/brand/logo"
    assert body["max_logo_kb"] == 512
    assert branding.get_logo(client.db) == ("image/png", png)
    public = branding.public_payload(client.db)
    assert public["has_logo"] is True
    assert public["logo_url"] == "/api/brand/logo"

    # Brand name/tagline save must not wipe the logo.
    saved = client.put(
        "/api/admin/brand",
        json={"name": "云岭知识台", "tagline": "伙伴方案"},
    )
    assert saved.json()["has_logo"] is True

    # SVG (XSS vector) and plain text are rejected.
    bad_svg = client.post(
        "/api/admin/brand/logo",
        files={"file": ("x.svg", b"<svg onload=alert(1)>", "image/svg+xml")},
    )
    assert bad_svg.status_code == 400
    bad_text = client.post(
        "/api/admin/brand/logo",
        files={"file": ("x.png", b"not an image", "image/png")},
    )
    assert bad_text.status_code == 400
    too_big = client.post(
        "/api/admin/brand/logo",
        files={"file": ("big.png", png[:8] + b"0" * (512 * 1024), "image/png")},
    )
    assert too_big.status_code == 413
    assert branding.get_logo(client.db) == ("image/png", png)

    removed = client.delete("/api/admin/brand/logo")
    assert removed.status_code == 200
    assert removed.json()["has_logo"] is False
    assert branding.get_logo(client.db) is None

    # Reset brand clears both text and logo.
    assert client.post(
        "/api/admin/brand/logo",
        files={"file": ("partner-logo.png", png, "image/png")},
    ).status_code == 200
    reset = client.delete("/api/admin/brand")
    assert reset.status_code == 200
    assert reset.json()["has_logo"] is False
    assert branding.get_logo(client.db) is None

    client.cookies.clear()
    login(client, "staff@example.com", "member-pass-1")
    assert client.post(
        "/api/admin/brand/logo",
        files={"file": ("partner-logo.png", png, "image/png")},
    ).status_code == 403
    assert client.delete("/api/admin/brand/logo").status_code == 403


def test_acceptance_report_checks_and_download(client) -> None:
    login(client)
    ws_id = client.post("/api/admin/workspaces", json={"name": "验收库"}).json()["id"]
    upload = client.post(
        f"/api/admin/workspaces/{ws_id}/documents",
        files={"file": ("制度.md", "仓库入库规定：供应商送货到达后，仓管员应在两个小时内完成清点。".encode(), "text/markdown")},
    )
    assert upload.status_code == 200, upload.text
    created = client.post("/api/admin/backups")
    assert created.status_code == 200, created.text

    report = client.get("/api/admin/acceptance")
    assert report.status_code == 200, report.text
    body = report.json()
    assert body["brand"]["name"] == "Knowledge Desk"
    assert body["system"]["schema_version"] == body["system"]["expected_schema_version"]
    assert body["counts"]["documents"] == 1
    assert body["backup"]["count"] == 1
    assert body["backup"]["verified"] is True
    assert body["overall"] in {"pass", "pass_with_warnings"}
    checks = {item["key"]: item for item in body["checks"]}
    assert checks["db_quick_check"]["status"] == "pass"
    assert checks["backup"]["status"] == "pass"
    assert checks["workspace_docs"]["status"] == "pass"
    assert checks["retrieval_check"]["status"] == "warn"
    assert body["retrieval"]["latest"] is None

    check = client.post(
        "/api/admin/retrieval-check",
        json={"workspace_id": ws_id, "cases": "送货到达后多久完成清点？ | 两个小时"},
    )
    assert check.status_code == 200, check.text
    body = client.get("/api/admin/acceptance").json()
    checks = {item["key"]: item for item in body["checks"]}
    assert checks["retrieval_check"]["status"] == "pass"
    assert body["retrieval"]["latest"]["passed"] == 1
    assert body["retrieval"]["latest"]["workspace_name"] == "验收库"
    assert body["retrieval"]["latest"]["failed_items"] == []

    download = client.get("/api/admin/acceptance/report")
    assert download.status_code == 200
    assert "验收自检报告" in download.text
    assert "仓库入库规定" not in download.text  # report only exposes counts/names, not document bodies
    assert "## 四、检索自测" in download.text
    assert "验收库" in download.text and "1/1" in download.text
    assert "attachment" in download.headers.get("content-disposition", "")

    client.cookies.clear()
    login(client, "staff@example.com", "member-pass-1")
    assert client.get("/api/admin/acceptance").status_code == 403
    assert client.get("/api/admin/acceptance/report").status_code == 403


def test_demo_workspace_seed_is_idempotent_and_admin_only(client) -> None:
    login(client)
    create = client.post("/api/admin/demo-workspace")
    assert create.status_code == 200, create.text
    data = create.json()
    assert data["created_workspace"] is True
    assert data["workspace_name"] == "演示知识库"
    assert len(data["added"]) == 3
    assert data["skipped"] == []
    assert len(data["documents"]) == 3
    assert len(data["sample_questions"]) >= 3
    ws_id = data["workspace_id"]

    again = client.post("/api/admin/demo-workspace")
    assert again.status_code == 200
    second = again.json()
    assert second["created_workspace"] is False
    assert second["workspace_id"] == ws_id
    assert second["added"] == []
    assert len(second["skipped"]) == 3

    listed = client.get("/api/admin/workspaces").json()["items"]
    demo = [w for w in listed if w["id"] == ws_id]
    assert len(demo) == 1
    assert demo[0]["documents"] == 3
    titles = {d["title"] for d in client.get(f"/api/admin/workspaces/{ws_id}/documents").json()["items"]}
    assert titles == {"员工手册（演示版）", "差旅报销制度（演示版）", "IT 安全规范（演示版）"}

    # A normal customer workspace must be untouched.
    other = client.post("/api/admin/workspaces", json={"name": "客户库", "description": "正式"}).json()
    assert client.get(f"/api/admin/workspaces/{other['id']}/documents").json()["items"] == []

    client.cookies.clear()
    login(client, "staff@example.com", "member-pass-1")
    assert client.post("/api/admin/demo-workspace").status_code == 403


def test_admin_llm_settings_persist_mask_and_apply(client) -> None:
    from app import llm_config
    from app.config import settings
    from app.rag.llm import build_provider

    login(client)
    initial = client.get("/api/admin/llm")
    assert initial.status_code == 200
    baseline = initial.json()
    assert baseline["model"] == "gpt-4o-mini"
    assert baseline["configured"] == baseline["default_has_api_key"]
    assert baseline["customized"] is False
    assert "api_key" not in baseline

    secret = "sk-test-secret-9876"
    try:
        saved = client.put(
            "/api/admin/llm",
            json={
                "base_url": "https://api.example.com/v1/",
                "model": "qwen-max",
                "api_key": secret,
            },
        )
        assert saved.status_code == 200, saved.text
        body = saved.json()
        assert body["base_url"] == "https://api.example.com/v1"
        assert body["model"] == "qwen-max"
        assert body["configured"] is True
        assert body["has_api_key"] is True
        assert body["key_source"] == "database"
        assert body["customized"] is True
        assert body["api_key_masked"].endswith("9876")
        assert secret not in saved.text
        assert llm_config.effective(client.db)["api_key"] == secret

        # Blank key on a later save keeps the stored key.
        kept = client.put(
            "/api/admin/llm",
            json={"base_url": "https://api.example.com/v1", "model": "qwen-plus", "api_key": ""},
        )
        assert kept.status_code == 200
        assert kept.json()["model"] == "qwen-plus"
        assert llm_config.effective(client.db)["api_key"] == secret

        assert client.put(
            "/api/admin/llm",
            json={"base_url": "ftp://example.com", "model": "x"},
        ).status_code == 400
        assert client.put(
            "/api/admin/llm",
            json={"base_url": "https://api.example.com/v1", "model": "   "},
        ).status_code == 400

        previous = (settings.api_key, settings.base_url, settings.model)
        try:
            llm_config.apply_overrides(client.db)
            assert settings.live_llm is True
            assert settings.model == "qwen-plus"
            assert settings.base_url == "https://api.example.com/v1"
            assert settings.api_key == secret
            assert build_provider().name == "live"
        finally:
            reset = client.delete("/api/admin/llm")
            assert reset.status_code == 200
            after = reset.json()
            assert after["customized"] is False
            assert after["configured"] == baseline["default_has_api_key"]
            assert after["model"] == "gpt-4o-mini"
            assert after["base_url"] == baseline["default_base_url"]
            llm_config.apply_overrides(client.db)
            assert (settings.api_key, settings.base_url, settings.model) == previous

        client.cookies.clear()
        login(client, "staff@example.com", "member-pass-1")
        assert client.get("/api/admin/llm").status_code == 403
        assert client.put(
            "/api/admin/llm",
            json={"base_url": "https://api.example.com/v1", "model": "x"},
        ).status_code == 403
        assert client.delete("/api/admin/llm").status_code == 403
    finally:
        # Never leak runtime settings into other tests even if an assertion fails.
        llm_config.reset(client.db)
        llm_config.apply_overrides(client.db)


def test_admin_llm_settings_trigger_runtime_reload_hook(client) -> None:
    calls: list[str] = []

    def hook() -> None:
        calls.append("reload")

    api_admin.set_llm_runtime_hook(hook)
    try:
        login(client)
        saved = client.put(
            "/api/admin/llm",
            json={"base_url": "https://api.example.com/v1", "model": "hot-model", "api_key": "sk-12345678"},
        )
        assert saved.status_code == 200
        assert calls == ["reload"]
        reset = client.delete("/api/admin/llm")
        assert reset.status_code == 200
        assert calls == ["reload", "reload"]
        # Invalid input must not reload the provider.
        bad = client.put(
            "/api/admin/llm",
            json={"base_url": "not-a-url", "model": "x"},
        )
        assert bad.status_code == 400
        assert calls == ["reload", "reload"]
    finally:
        api_admin.set_llm_runtime_hook(None)


def test_admin_llm_connection_probe_uses_draft_and_saved_key(client, monkeypatch) -> None:
    from app import llm_config
    from app.rag import llm as llm_mod

    calls: list[dict] = []

    def fake_chat(self, messages, temperature=0.2):
        calls.append({"base_url": self.base_url, "model": self.model, "key": self.api_key})
        return "OK"

    monkeypatch.setattr(llm_mod.OpenAICompatProvider, "chat", fake_chat)
    login(client)

    # Offline mode: no key -> not an exception, a structured result.
    offline = client.post("/api/admin/llm/test", json={})
    assert offline.status_code == 200
    assert offline.json()["ok"] is False
    assert offline.json()["configured"] is False

    saved = client.put(
        "/api/admin/llm",
        json={
            "base_url": "https://api.example.com/v1",
            "model": "saved-model",
            "api_key": "sk-saved-probe-key",
        },
    )
    assert saved.status_code == 200
    try:
        # Draft URL/model with blank key falls back to the saved key.
        result = client.post(
            "/api/admin/llm/test",
            json={"base_url": "https://draft.example.com/v1/", "model": "draft-model", "api_key": ""},
        ).json()
        assert result["ok"] is True
        assert result["configured"] is True
        assert result["model"] == "draft-model"
        assert result["base_url"] == "https://draft.example.com/v1"
        assert result["reply_preview"] == "OK"
        assert result["latency_ms"] >= 0
        assert calls[-1] == {
            "base_url": "https://draft.example.com/v1",
            "model": "draft-model",
            "key": "sk-saved-probe-key",
        }

        # Draft API key overrides the saved one for this test only.
        assert client.post(
            "/api/admin/llm/test",
            json={"model": "draft-model", "api_key": "sk-draft-key"},
        ).json()["ok"] is True
        assert calls[-1]["key"] == "sk-draft-key"
        assert llm_config.effective(client.db)["api_key"] == "sk-saved-probe-key"

        bad = client.post("/api/admin/llm/test", json={"base_url": "ftp://bad"})
        assert bad.status_code == 400

        client.cookies.clear()
        login(client, "staff@example.com", "member-pass-1")
        assert client.post("/api/admin/llm/test", json={}).status_code == 403
    finally:
        llm_config.reset(client.db)


def test_admin_retrieval_check_scores_cases_and_validates(client) -> None:
    login(client)
    demo = client.post("/api/admin/demo-workspace").json()
    ws_id = demo["workspace_id"]
    cases = "\n".join(
        [
            "员工入职满一年有几天年假？ | 5 天",
            "经理出差去上海住宿标准是多少？ | 450 元",
            "公司电脑密码最少几位？ | 12 位",
            "完全不存在的问题 | 不存在的关键词",
        ]
    )
    response = client.post(
        "/api/admin/retrieval-check",
        json={"workspace_id": ws_id, "cases": cases},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["workspace_name"] == "演示知识库"
    assert data["total"] == 4
    assert data["passed"] == 3
    assert data["failed"] == 1
    assert data["elapsed_ms"] >= 0
    items = data["items"]
    assert [item["passed"] for item in items] == [True, True, True, False]
    assert all(item["rank"] and 1 <= item["rank"] <= 6 for item in items[:3])
    assert items[0]["top_title"] == "员工手册（演示版）"
    assert "年假" in items[0]["top_preview"]
    assert items[3]["rank"] is None and items[3]["top_preview"]
    assert data["id"] >= 1 and data["created_at_text"]
    assert data["workspace_name"] == "演示知识库"

    history = client.get(f"/api/admin/retrieval-checks?workspace_id={ws_id}&limit=5")
    assert history.status_code == 200, history.text
    runs = history.json()["items"]
    assert len(runs) == 1
    assert runs[0]["id"] == data["id"]
    assert runs[0]["passed"] == 3 and runs[0]["total"] == 4
    assert runs[0]["items"][0]["question"] == "员工入职满一年有几天年假？"
    assert client.get(
        "/api/admin/retrieval-checks?workspace_id=missing"
    ).status_code == 404

    # Bad input is rejected before scoring.
    bad = client.post(
        "/api/admin/retrieval-check",
        json={"workspace_id": ws_id, "cases": "这一行没有分隔符"},
    )
    assert bad.status_code == 400
    assert "第 1 行" in bad.json()["detail"]

    empty_ws = client.post("/api/admin/workspaces", json={"name": "空库"}).json()["id"]
    no_docs = client.post(
        "/api/admin/retrieval-check",
        json={"workspace_id": empty_ws, "cases": "问题 | 关键词"},
    )
    assert no_docs.status_code == 400
    assert client.post(
        "/api/admin/retrieval-check",
        json={"workspace_id": "missing", "cases": "问题 | 关键词"},
    ).status_code == 404

    client.cookies.clear()
    login(client, "staff@example.com", "member-pass-1")
    assert client.post(
        "/api/admin/retrieval-check",
        json={"workspace_id": ws_id, "cases": "问题 | 关键词"},
    ).status_code == 403
    assert client.get("/api/admin/retrieval-checks").status_code == 403


def test_admin_handover_zip_contains_reports_and_audit(client) -> None:
    import zipfile

    login(client)
    assert client.post("/api/admin/demo-workspace").status_code == 200
    assert client.post(
        "/api/admin/workspaces", json={"name": "客户正式库", "description": "交付"}
    ).status_code == 200
    demo_id = client.get("/api/admin/workspaces").json()["items"][0]["id"]
    assert client.post(
        "/api/admin/retrieval-check",
        json={"workspace_id": demo_id, "cases": "员工入职满一年有几天年假？ | 5 天"},
    ).status_code == 200

    response = client.get("/api/admin/handover")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/zip")
    assert "knowledge-desk-handover-" in response.headers["content-disposition"]
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    names = set(archive.namelist())
    assert {
        "验收报告.md",
        "系统信息.json",
        "工作区清单.csv",
        "审计记录_最近2000条.csv",
        "检索自测记录.csv",
        "交付说明.txt",
    } <= names

    report_md = archive.read("验收报告.md").decode("utf-8")
    assert "验收自检报告" in report_md
    assert "## 四、检索自测" in report_md and "演示知识库" in report_md
    info = json.loads(archive.read("系统信息.json").decode("utf-8"))
    assert info["counts"]["workspaces"] == 2
    assert info["counts"]["documents"] == 3
    assert "model" in info["system"]
    assert info["retrieval"]["latest"]["passed"] == 1
    assert info["retrieval"]["latest"]["failed"] == 0
    assert any(c["key"] == "retrieval_check" and c["status"] == "pass" for c in info["checks"])
    workspaces_csv = archive.read("工作区清单.csv").decode("utf-8-sig")
    assert "演示知识库" in workspaces_csv and "客户正式库" in workspaces_csv
    assert workspaces_csv.splitlines()[0] == "知识库,文档数,片段数,字符数"
    audit_csv = archive.read("审计记录_最近2000条.csv").decode("utf-8-sig")
    assert "demo.seed" in audit_csv
    checks_csv = archive.read("检索自测记录.csv").decode("utf-8-sig")
    assert checks_csv.splitlines()[0] == "时间,知识库,通过,总数,失败,耗时ms"
    assert "演示知识库" in checks_csv
    guide = archive.read("交付说明.txt").decode("utf-8")
    assert "不包含 API Key、密码或文档正文" in guide

    # No secret values leaked into any archive member.
    all_text = "".join(
        archive.read(name).decode("utf-8", errors="ignore") for name in names
    )
    assert "admin-pass-1" not in all_text
    assert "member-pass-1" not in all_text

    logs = client.get("/api/admin/audit?limit=10").json()["items"]
    assert any(item["action"] == "handover.download" for item in logs)

    client.cookies.clear()
    login(client, "staff@example.com", "member-pass-1")
    assert client.get("/api/admin/handover").status_code == 403


def test_document_chunks_preview_respects_workspace_access(client) -> None:
    login(client)
    demo = client.post("/api/admin/demo-workspace").json()
    ws_id = demo["workspace_id"]
    doc = next(d for d in demo["documents"] if d["title"] == "员工手册（演示版）")
    doc_id = doc["id"]
    detail = client.get(f"/api/admin/workspaces/{ws_id}/documents/{doc_id}/chunks")
    assert detail.status_code == 200, detail.text
    data = detail.json()
    assert data["document"]["id"] == doc_id
    assert data["document"]["title"] == "员工手册（演示版）"
    assert data["document"]["chunk_count"] >= 1
    assert data["items"] and data["items"][0]["index"] == 0
    assert "年假" in "".join(item["text"] for item in data["items"])
    assert data["truncated"] is False

    assert client.get(
        f"/api/admin/workspaces/{ws_id}/documents/missing/chunks"
    ).status_code == 404

    # A granted member can preview; an ungranted member is rejected.
    user_id = client.post(
        "/api/admin/users",
        json={"email": "reader@example.com", "password": "reader-pass-1", "role": "member"},
    ).json()["id"]
    client.cookies.clear()
    login(client, "reader@example.com", "reader-pass-1")
    assert client.get(
        f"/api/admin/workspaces/{ws_id}/documents/{doc_id}/chunks"
    ).status_code == 403

    client.cookies.clear()
    login(client)
    assert client.post(
        f"/api/admin/workspaces/{ws_id}/members", json={"user_id": user_id}
    ).status_code == 200
    client.cookies.clear()
    login(client, "reader@example.com", "reader-pass-1")
    allowed = client.get(f"/api/admin/workspaces/{ws_id}/documents/{doc_id}/chunks")
    assert allowed.status_code == 200
    assert allowed.json()["items"][0]["text"]


def test_acceptance_report_surfaces_failed_retrieval_cases(client) -> None:
    login(client)
    demo = client.post("/api/admin/demo-workspace").json()
    ws_id = demo["workspace_id"]
    bad = client.post(
        "/api/admin/retrieval-check",
        json={"workspace_id": ws_id, "cases": "完全无关的问题？ | 不存在的关键词XYZ"},
    )
    assert bad.status_code == 200, bad.text
    body = client.get("/api/admin/acceptance").json()
    check = next(c for c in body["checks"] if c["key"] == "retrieval_check")
    assert check["status"] == "fail"
    latest = body["retrieval"]["latest"]
    assert latest["passed"] == 0 and latest["failed"] == 1
    assert latest["failed_items"][0]["question"] == "完全无关的问题？"
    assert latest["failed_items"][0]["expected"] == "不存在的关键词XYZ"
    md = client.get("/api/admin/acceptance/report").text
    assert "未命中问题" in md and "不存在的关键词XYZ" in md


def test_delete_workspace_api_is_admin_only_and_cascades(client) -> None:
    login(client)
    ws_id = client.post("/api/admin/workspaces", json={"name": "待删库"}).json()["id"]
    upload = client.post(
        f"/api/admin/workspaces/{ws_id}/documents",
        files={"file": ("待删.md", "仓库入库规定：供应商送货到达后，仓管员应在两个小时内完成清点，核对数量与送货单一致后签字入库，发现差异当天上报采购与仓库主管处理。".encode(), "text/markdown")},
    )
    assert upload.status_code == 200, upload.text
    assert client.get(f"/api/admin/workspaces/{ws_id}/documents").status_code == 200

    client.cookies.clear()
    login(client, "staff@example.com", "member-pass-1")
    assert client.delete(f"/api/admin/workspaces/{ws_id}").status_code == 403

    client.cookies.clear()
    login(client)
    removed = client.delete(f"/api/admin/workspaces/{ws_id}")
    assert removed.status_code == 200, removed.text
    assert removed.json() == {"deleted": ws_id}
    assert client.get(f"/api/admin/workspaces/{ws_id}/documents").status_code == 404
    assert client.delete(f"/api/admin/workspaces/{ws_id}").status_code == 404
    logs = client.get("/api/admin/audit?limit=20").json()["items"]
    assert any(item["action"] == "workspace.delete" and item["target"] == ws_id for item in logs)


def test_member_daily_quota_override_api(client, monkeypatch) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(api_admin, "settings", SimpleNamespace(user_daily_quota=5))
    login(client)
    members = client.get("/api/admin/users").json()["items"]
    staff = next(m for m in members if m["email"] == "staff@example.com")
    assert staff["daily_quota"] is None

    updated = client.patch(f"/api/admin/users/{staff['id']}/quota", json={"daily_quota": 1})
    assert updated.status_code == 200, updated.text
    assert updated.json() == {"user_id": staff["id"], "daily_quota": 1}

    overview = client.get("/api/admin/quota").json()
    row = next(item for item in overview["items"] if item["user_id"] == staff["id"])
    assert overview["limit"] == 5
    assert row["daily_quota"] == 1 and row["limit"] == 1 and row["remaining"] == 1
    logs = client.get("/api/admin/audit?limit=20").json()["items"]
    assert any(l["action"] == "user.quota_set" and l["detail"] == "1" for l in logs)

    # The member's own /me reflects the override; 0 means unlimited.
    client.cookies.clear()
    login(client, "staff@example.com", "member-pass-1")
    assert client.get("/api/admin/me").json()["quota"]["limit"] == 1
    assert client.patch(f"/api/admin/users/{staff['id']}/quota", json={"daily_quota": 2}).status_code == 403

    client.cookies.clear()
    login(client)
    unlimited = client.patch(f"/api/admin/users/{staff['id']}/quota", json={"daily_quota": 0})
    assert unlimited.status_code == 200
    row = next(i for i in client.get("/api/admin/quota").json()["items"] if i["user_id"] == staff["id"])
    assert row["limit"] == 0 and row["remaining"] is None
    inherited = client.patch(f"/api/admin/users/{staff['id']}/quota", json={"daily_quota": None})
    assert inherited.status_code == 200
    row = next(i for i in client.get("/api/admin/quota").json()["items"] if i["user_id"] == staff["id"])
    assert row["daily_quota"] is None and row["limit"] == 5

    assert client.patch("/api/admin/users/missing/quota", json={"daily_quota": 2}).status_code == 404
    assert client.patch(f"/api/admin/users/{staff['id']}/quota", json={"daily_quota": -1}).status_code == 422


def test_acceptance_report_checks_index_consistency_and_usage_summary(client) -> None:
    import time as _time

    login(client)
    demo = client.post("/api/admin/demo-workspace").json()
    ws_id = demo["workspace_id"]
    body = client.get("/api/admin/acceptance").json()
    checks = {c["key"]: c for c in body["checks"]}
    assert checks["foreign_key_check"]["status"] == "pass"
    assert checks["index_consistency"]["status"] == "pass"
    assert body["data_quality"]["foreign_key_violations"] == 0
    assert body["data_quality"]["declared_chunks"] == body["data_quality"]["actual_chunks"]
    assert body["data_quality"]["actual_chunks"] == body["data_quality"]["embeddings"]
    assert body["usage"]["feedback"] == {"total": 0, "up": 0, "down": 0, "down_rate": None}
    assert body["usage"]["metrics"]["requests"] == 0

    client.db.execute(
        "INSERT INTO answer_feedback(created_at, user_id, workspace_id, question, answer_excerpt, verdict, note, mode) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (_time.time(), "u1", ws_id, "测试问题", "测试回答", "down", "没答对", "chat"),
    )
    body = client.get("/api/admin/acceptance").json()
    assert body["usage"]["feedback"]["total"] == 1
    assert body["usage"]["feedback"]["down"] == 1
    md = client.get("/api/admin/acceptance/report").text
    assert "## 五、运行与反馈" in md and "差评率 100.0%" in md and "## 六、备份" in md

    # Break the documents.chunk_count ↔ chunks/embeddings invariant.
    doc_id = client.db.query_one("SELECT id FROM documents WHERE workspace_id=? LIMIT 1", (ws_id,))["id"]
    client.db.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
    body = client.get("/api/admin/acceptance").json()
    checks = {c["key"]: c for c in body["checks"]}
    assert checks["index_consistency"]["status"] == "fail"
    assert body["overall"] == "fail" and body["ok"] is False
    assert body["data_quality"]["mismatched_documents"] == 1
    assert body["data_quality"]["declared_chunks"] > body["data_quality"]["actual_chunks"]


def test_workspace_rename_preserves_description_and_requires_admin(client) -> None:
    login(client)
    created = client.post(
        "/api/admin/workspaces", json={"name": "旧名称", "description": "保留说明"}
    ).json()
    ws_id = created["id"]
    patched = client.patch(f"/api/admin/workspaces/{ws_id}", json={"name": "新名称"})
    assert patched.status_code == 200 and patched.json() == {"ok": True}
    ws = next(w for w in client.get("/api/admin/workspaces").json()["items"] if w["id"] == ws_id)
    assert ws["name"] == "新名称" and ws["description"] == "保留说明"
    logs = client.get("/api/admin/audit?limit=20").json()["items"]
    assert any(l["action"] == "workspace.update" and l["target"] == ws_id for l in logs)

    client.cookies.clear()
    login(client, "staff@example.com", "member-pass-1")
    assert client.patch(f"/api/admin/workspaces/{ws_id}", json={"name": "越权"}).status_code == 403
    client.cookies.clear()
    login(client)
    assert client.patch("/api/admin/workspaces/missing", json={"name": "x"}).status_code == 404


def test_member_last_login_and_password_reset_invalidates_old_session(client) -> None:
    login(client)
    created = client.post(
        "/api/admin/users",
        json={"email": "login-meta@example.com", "password": "old-pass-123", "role": "member"},
    ).json()
    user_id = created["id"]
    row = next(m for m in client.get("/api/admin/users").json()["items"] if m["id"] == user_id)
    assert row["last_login_at"] is None

    client.cookies.clear()
    old_session = login(client, "login-meta@example.com", "old-pass-123")
    assert client.get("/api/admin/me").status_code == 200

    client.cookies.clear()
    login(client)
    row = next(m for m in client.get("/api/admin/users").json()["items"] if m["id"] == user_id)
    assert isinstance(row["last_login_at"], float) and row["last_login_at"] > 0

    assert client.post(
        f"/api/admin/users/{user_id}/password", json={"password": "new-pass-456"}
    ).status_code == 200
    # Old session token stops working immediately after reset.
    assert client.get(
        "/api/admin/me", headers={"Authorization": f"Bearer {old_session}"}
    ).status_code == 401
    client.cookies.clear()
    assert client.post(
        "/api/admin/login",
        json={"email": "login-meta@example.com", "password": "old-pass-123"},
    ).status_code == 401
    login(client, "login-meta@example.com", "new-pass-456")
    assert client.get("/api/admin/me").status_code == 200


def test_handover_confirmation_form_includes_customer_fields_and_retrieval(client) -> None:
    login(client)
    demo = client.post("/api/admin/demo-workspace").json()
    assert client.post(
        "/api/admin/retrieval-check",
        json={"workspace_id": demo["workspace_id"], "cases": "员工入职满一年有几天年假？ | 5 天"},
    ).status_code == 200
    response = client.get(
        "/api/admin/handover",
        params={
            "customer": "艾克斯|贸易",
            "sku": "B 标准远程交付版",
            "contact": "王经理",
            "delivery_date": "2026-12-18",
        },
    )
    assert response.status_code == 200, response.text
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    names = set(archive.namelist())
    assert "交付验收确认单.md" in names
    form = archive.read("交付验收确认单.md").decode("utf-8")
    assert "# Knowledge Desk 交付验收确认单" in form
    assert "艾克斯\\|贸易" in form
    assert "B 标准远程交付版" in form and "王经理" in form and "2026-12-18" in form
    assert "1/1 通过" in form and "演示知识库" in form
    assert "客户验收人（签字）" in form and "交付负责人（签字）" in form
    guide = archive.read("交付说明.txt").decode("utf-8")
    assert "交付验收确认单.md" in guide

    client.cookies.clear()
    login(client, "staff@example.com", "member-pass-1")
    assert client.get("/api/admin/handover").status_code == 403
