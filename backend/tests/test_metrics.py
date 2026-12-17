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


def test_metrics_persist_across_restart(tmp_path) -> None:
    from app.db import Database
    from app.metrics import Metrics

    path = tmp_path / "metrics.db"
    first = Metrics(Database(path))
    first.request("/api/status", 200, 12.0)
    first.request("/api/status", 500, 48.0)
    first.stream("chat", 120.0, False)
    first.stream("agent", 240.0, True)
    first.flush()

    second = Metrics(Database(path))
    before = first.snapshot()
    after = second.snapshot()
    assert after["persisted"] is True
    for key in (
        "requests", "errors", "answers", "refusals", "agent_runs",
        "window", "p50_ms", "p95_ms", "chat_p50_ms", "agent_p95_ms",
    ):
        assert after[key] == before[key], key
    assert after["refusal_rate"] == 0.5


def test_metrics_ignores_corrupt_saved_state(tmp_path) -> None:
    from app.db import Database
    from app.metrics import Metrics

    db = Database(tmp_path / "metrics-corrupt.db")
    db.execute(
        "INSERT INTO settings(key, value) VALUES ('metrics_state', ?)",
        ("{not-json",),
    )
    metrics = Metrics(db)
    body = metrics.snapshot()
    assert body["requests"] == 0 and body["window"] == 0
    assert body["persisted"] is True
