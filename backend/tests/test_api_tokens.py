"""Admin API tokens: hashed storage, expiry, admin endpoints and auth path."""

from __future__ import annotations

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import api_admin, api_tokens
from app.auth import create_user
from app.db import Database
from app.persistent import StoreRegistry
from app.rag.embedding import build_embedding_provider


@pytest.fixture()
def admin_client(tmp_path):
    db = Database(tmp_path / "tokens-admin.db")
    registry = StoreRegistry(db, 300, 60, build_embedding_provider())
    create_user(db, "boss@example.com", "admin-pass-1", "admin")
    create_user(db, "staff@example.com", "member-pass-1", "member")
    admin_app = FastAPI()
    api_admin.install(db, registry, 5)
    admin_app.include_router(api_admin.router)
    with TestClient(admin_app) as test_client:
        test_client.db = db
        yield test_client


def login(client, email="boss@example.com", password="admin-pass-1"):
    response = client.post("/api/admin/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text


def test_token_lifecycle_validation_and_expiry(tmp_path) -> None:
    db = Database(tmp_path / "tokens.db")
    for bad_name, bad_days in [("", 0), ("带\n换行", 0), ("ok", -1), ("ok", 366)]:
        with pytest.raises(ValueError):
            api_tokens.create_token(db, bad_name, bad_days)

    created = api_tokens.create_token(db, "CI 脚本", 30, actor_id="admin")
    raw = created["token"]
    assert raw.startswith("kd_") and len(raw) > 30
    assert created["item"]["prefix"] == raw[:12]
    assert created["item"]["active"] is True
    assert created["token"] not in str(created["item"])

    row = db.query_one("SELECT * FROM api_tokens WHERE id=?", (created["item"]["id"],))
    assert row["token_hash"] == api_tokens.hash_token(raw)
    assert row["token_hash"] != raw
    resolved = api_tokens.resolve_token(db, raw)
    assert resolved["id"] == f"token:{created['item']['id']}"
    assert resolved["role"] == "admin" and resolved["api_token"] is True
    assert api_tokens.resolve_token(db, "kd_not-a-real-token") is None
    assert api_tokens.resolve_token(db, "") is None

    expired = api_tokens.create_token(db, "过期令牌", 1)
    db.execute(
        "UPDATE api_tokens SET expires_at=? WHERE id=?",
        (time.time() - 1, expired["item"]["id"]),
    )
    assert api_tokens.resolve_token(db, expired["token"]) is None

    assert api_tokens.revoke_token(db, created["item"]["id"], actor_id="admin") is True
    assert api_tokens.resolve_token(db, raw) is None
    assert api_tokens.revoke_token(db, created["item"]["id"]) is False
    actions = [r["action"] for r in db.query("SELECT action FROM audit_log ORDER BY id")]
    assert "token.create" in actions and "token.revoke" in actions


def test_admin_token_endpoints_and_bearer_auth(admin_client) -> None:
    login(admin_client)
    assert admin_client.get("/api/admin/tokens").json()["items"] == []

    member_denied = admin_client
    member_denied.cookies.clear()
    login(member_denied, "staff@example.com", "member-pass-1")
    assert member_denied.get("/api/admin/tokens").status_code == 403
    assert member_denied.post("/api/admin/tokens", json={"name": "x"}).status_code == 403
    member_denied.cookies.clear()

    login(admin_client)
    created = admin_client.post(
        "/api/admin/tokens", json={"name": "自动化脚本", "expires_in_days": 30}
    )
    assert created.status_code == 200, created.text
    payload = created.json()
    raw = payload["token"]
    token_id = payload["item"]["id"]
    assert raw.startswith("kd_")

    listed = admin_client.get("/api/admin/tokens").json()["items"]
    assert len(listed) == 1
    assert listed[0]["name"] == "自动化脚本" and listed[0]["active"] is True
    assert "token" not in listed[0] and "token_hash" not in listed[0]

    assert admin_client.post(
        "/api/admin/tokens", json={"name": "x", "expires_in_days": 999}
    ).status_code == 400

    admin_client.cookies.clear()
    via_bearer = admin_client.get(
        "/api/admin/me", headers={"Authorization": f"Bearer {raw}"}
    )
    assert via_bearer.status_code == 200, via_bearer.text
    assert via_bearer.json()["role"] == "admin"
    via_x = admin_client.post(
        "/api/admin/workspaces",
        json={"name": "令牌创建库"},
        headers={"X-API-Token": raw},
    )
    assert via_x.status_code == 200, via_x.text

    login(admin_client)
    assert admin_client.delete(f"/api/admin/tokens/{token_id}").status_code == 200
    assert admin_client.delete(f"/api/admin/tokens/{token_id}").status_code == 404
    admin_client.cookies.clear()
    after = admin_client.get("/api/admin/me", headers={"Authorization": f"Bearer {raw}"})
    assert after.status_code == 401
