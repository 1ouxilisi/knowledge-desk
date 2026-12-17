"""Answer feedback: storage validation, main API, admin filters and CSV export."""

from __future__ import annotations

import csv
import io

import pytest
from fastapi.testclient import TestClient

from app import api_admin, feedback
from app.auth import create_user
from app.db import Database
from app.main import app
from app.persistent import StoreRegistry
from app.rag.embedding import build_embedding_provider

client = TestClient(app)


@pytest.fixture()
def admin_client(tmp_path):
    db = Database(tmp_path / "feedback-admin.db")
    registry = StoreRegistry(db, 300, 60, build_embedding_provider())
    create_user(db, "boss@example.com", "admin-pass-1", "admin")
    create_user(db, "staff@example.com", "member-pass-1", "member")
    from fastapi import FastAPI

    admin_app = FastAPI()
    api_admin.install(db, registry, 5)
    admin_app.include_router(api_admin.router)
    with TestClient(admin_app) as test_client:
        test_client.db = db
        yield test_client


def test_feedback_validation_and_csv_safety() -> None:
    cleaned = feedback.validate_feedback("down", " 问什么 ", " 回答内容 " * 5, " 不对 ")
    assert cleaned["verdict"] == "down"
    assert cleaned["question"] == "问什么"
    assert len(cleaned["answer_excerpt"]) <= feedback.MAX_EXCERPT
    for bad in (
        ("maybe", "q", "a", ""),
        ("up", "", "a", ""),
        ("up", "q", "", ""),
        ("up", "q", "a", "x" * 501),
    ):
        with pytest.raises(ValueError):
            feedback.validate_feedback(*bad)

    body = feedback.render_feedback_csv([
        {
            "at": 1.0,
            "verdict": "down",
            "question": "=SUM(A1:A2)",
            "answer_excerpt": "+cmd",
            "note": "@note",
            "user_id": "u1",
            "workspace_id": "ws1",
            "mode": "team",
        }
    ])
    rows = list(csv.reader(io.StringIO(body)))
    assert rows[0][0:3] == ["at", "verdict", "question"]
    assert rows[1][2:5] == ["'=SUM(A1:A2)", "'+cmd", "'@note"]


def test_public_feedback_endpoint_stores_answer_excerpt() -> None:
    from app.main import _task_database

    response = client.post(
        "/api/feedback",
        json={
            "question": "混合检索权重怎么定？",
            "answer": "回答正文" * 500,
            "verdict": "up",
            "mode": "fast",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True
    row = _task_database.query_one(
        "SELECT * FROM answer_feedback WHERE question=?", ("混合检索权重怎么定？",)
    )
    assert row is not None
    assert row["verdict"] == "up"
    assert len(row["answer_excerpt"]) == feedback.MAX_EXCERPT

    assert client.post("/api/feedback", json={"question": "q", "answer": "a", "verdict": "x"}).status_code == 400
    assert client.post("/api/feedback", json={"question": "", "answer": "a", "verdict": "up"}).status_code == 400


def test_admin_feedback_filters_pagination_and_export(admin_client) -> None:
    from tests.test_admin_api import login

    for question, verdict, note in [
        ("=向量检索为什么加词法", "up", ""),
        ("+拒答阈值怎么定", "down", "答偏了"),
        ("审批要几个工作日", "down", ""),
    ]:
        feedback.create_feedback(
            admin_client.db,
            user_id="u1",
            workspace_id="ws1",
            question=question,
            answer="答" * 1500,
            verdict=verdict,
            note=note,
            mode="fast",
        )

    login(admin_client)
    all_rows = admin_client.get("/api/admin/feedback").json()
    assert all_rows["total"] == 3
    assert all_rows["counts"] == {"up": 1, "down": 2}
    assert len(all_rows["items"][0]["answer_excerpt"]) == 1200

    downs = admin_client.get("/api/admin/feedback", params={"verdict": "down"}).json()
    assert downs["total"] == 2
    assert all(item["verdict"] == "down" for item in downs["items"])

    searched = admin_client.get("/api/admin/feedback", params={"q": "拒答阈值"}).json()
    assert searched["total"] == 1
    assert searched["items"][0]["note"] == "答偏了"

    page1 = admin_client.get("/api/admin/feedback", params={"limit": 1, "offset": 0}).json()
    page2 = admin_client.get("/api/admin/feedback", params={"limit": 1, "offset": 1}).json()
    assert len(page1["items"]) == 1 and len(page2["items"]) == 1
    assert page1["items"][0]["id"] != page2["items"][0]["id"]
    assert admin_client.get("/api/admin/feedback", params={"verdict": "sideways"}).status_code == 400
    capped = admin_client.get("/api/admin/feedback", params={"limit": 1000}).json()
    assert capped["limit"] == 200 and len(capped["items"]) == 3

    exported = admin_client.get("/api/admin/feedback/export.csv")
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("text/csv")
    assert exported.headers["x-feedback-count"] == "3"
    assert exported.headers["x-feedback-truncated"] == "false"
    assert exported.text.startswith("\ufeff")
    rows = list(csv.reader(io.StringIO(exported.text.lstrip("\ufeff"))))
    assert rows[0][:5] == ["at", "verdict", "question", "answer_excerpt", "note"]
    assert any(row[2] == "'=向量检索为什么加词法" for row in rows[1:])
    assert any(row[2] == "'+拒答阈值怎么定" for row in rows[1:])

    admin_client.cookies.clear()
    login(admin_client, "staff@example.com", "member-pass-1")
    assert admin_client.get("/api/admin/feedback").status_code == 403
    assert admin_client.get("/api/admin/feedback/export.csv").status_code == 403
