"""The service reporting its own numbers: counters, percentiles, refusal rate."""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_metrics_shape_and_uptime() -> None:
    client.get("/api/health")
    body = client.get("/api/metrics").json()

    for key in (
        "uptime_s",
        "requests",
        "errors",
        "answers",
        "refusals",
        "agent_runs",
        "p50_ms",
        "p95_ms",
        "chat_p50_ms",
        "chat_p95_ms",
    ):
        assert key in body, key

    assert body["uptime_s"] > 0
    assert body["requests"] >= 1
    assert body["p95_ms"] >= body["p50_ms"] >= 0


def test_chat_outcome_is_counted() -> None:
    before = client.get("/api/metrics").json()
    response = client.post("/api/chat", json={"message": "文档切分为什么要按结构切"})
    assert response.status_code == 200

    after = client.get("/api/metrics").json()
    answered = after["answers"] - before["answers"]
    refused = after["refusals"] - before["refusals"]
    assert answered + refused == 1

    if after["answers"] + after["refusals"] > 0:
        assert after["refusal_rate"] is not None
        assert 0.0 <= after["refusal_rate"] <= 1.0
