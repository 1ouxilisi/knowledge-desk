"""End-to-end streaming test through the HTTP layer."""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health_and_status() -> None:
    assert client.get("/api/health").json() == {"ok": True}

    status = client.get("/api/status").json()
    assert status["documents"] >= 1
    assert status["chunks"] >= 1
    assert "embedding" in status


def test_chat_stream_event_order() -> None:
    events: list[str] = []
    tokens: list[str] = []

    with client.stream(
        "POST", "/api/chat", json={"message": "RAG 的文档切分该怎么选？"}
    ) as response:
        assert response.status_code == 200
        for line in response.iter_lines():
            if line.startswith("event:"):
                events.append(line.split(":", 1)[1].strip())
            elif line.startswith("data:") and events and events[-1] == "token":
                tokens.append(line)

    assert events[0] == "stage"
    assert "sources" in events
    assert events[-1] == "done"
    assert events.index("retrieved") < events.index("sources")
    assert events.index("sources") < events.index("done")
    assert tokens, "stream should emit at least one token"


def test_document_upload_and_delete() -> None:
    content = "知识库上传测试。这段文本用于验证切分与检索链路是否贯通。".encode("utf-8")
    response = client.post(
        "/api/documents",
        files={"file": ("note.md", content, "text/markdown")},
    )
    assert response.status_code == 200, response.text
    doc = response.json()
    assert doc["chunks"] >= 1

    listing = client.get("/api/documents").json()["items"]
    assert any(item["id"] == doc["id"] for item in listing)

    assert client.delete(f"/api/documents/{doc['id']}").status_code == 200


def test_upload_rejects_unknown_type() -> None:
    response = client.post(
        "/api/documents",
        files={"file": ("binary.exe", b"\x00\x01\x02", "application/octet-stream")},
    )
    assert response.status_code == 415
