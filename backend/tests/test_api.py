"""End-to-end streaming test through the HTTP layer."""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health_and_status() -> None:
    assert client.get("/api/health").json() == {"ok": True}
    assert client.get("/api/brand").json() == {
        "name": "Knowledge Desk",
        "tagline": "企业知识库 · 登录后使用",
        "has_logo": False,
        "logo_url": "",
    }
    assert client.get("/api/brand/logo").status_code == 404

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


def _read_chat(payload: dict) -> tuple[list[str], dict]:
    lines: list[str] = []
    with client.stream("POST", "/api/chat", json=payload) as response:
        assert response.status_code == 200
        headers = dict(response.headers)
        for line in response.iter_lines():
            if line:
                lines.append(line)
    return lines, headers


def test_seed_chunks_align_with_entries() -> None:
    """One Q&A entry per chunk: a character window used to cut answers in half."""
    from app.main import store

    chunks = store._chunks
    assert len(chunks) == 20
    for expected, chunk in enumerate(chunks, start=1):
        assert chunk.text.startswith(f"## {expected} ·")


def test_chat_replays_recorded_stream_for_same_request_id() -> None:
    payload = {"message": "Agent 怎么防止陷入死循环？", "request_id": "idem-case-1"}

    first, first_headers = _read_chat(payload)
    assert "x-idempotent-replay" not in {k.lower() for k in first_headers}

    second, second_headers = _read_chat(payload)
    assert second_headers.get("x-idempotent-replay") == "true"
    assert second == first, "replay must reproduce the original event stream byte for byte"


def test_chat_without_request_id_is_not_cached() -> None:
    payload = {"message": "缓存该放在哪一层？"}
    first, first_headers = _read_chat(payload)
    second, second_headers = _read_chat(payload)

    assert "x-idempotent-replay" not in {k.lower() for k in first_headers}
    assert "x-idempotent-replay" not in {k.lower() for k in second_headers}
    assert second, "stream should still produce events"
