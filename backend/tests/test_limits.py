"""Guards in front of the public endpoints: token first, then a per-IP window."""

import pytest
from fastapi.testclient import TestClient

from app.limits import LIMITER
from app.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def _reset_limiter():
    limit_before = LIMITER.per_minute
    LIMITER.per_minute = 0
    LIMITER.reset()
    yield
    LIMITER.per_minute = limit_before
    LIMITER.reset()


def test_rate_limit_window() -> None:
    LIMITER.per_minute = 2

    assert client.get("/api/status").status_code == 200
    assert client.get("/api/status").status_code == 200
    blocked = client.get("/api/status")
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"]
    assert blocked.json()["detail"] == "rate limited"

    # A different X-Forwarded-For is a different bucket (platform proxies put
    # every real user behind one IP, so the first hop is the usable key).
    other = client.get("/api/status", headers={"X-Forwarded-For": "203.0.113.9, 10.0.0.1"})
    assert other.status_code == 200

    # The probe must never be limited, or the platform kills the container.
    assert client.get("/api/health").status_code == 200


def test_optional_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAG_API_TOKEN", "s3cret")

    assert client.get("/api/status").status_code == 401

    ok = client.get("/api/status", headers={"Authorization": "Bearer s3cret"})
    assert ok.status_code == 200

    ok = client.get("/api/status", headers={"X-API-Token": "s3cret"})
    assert ok.status_code == 200

    assert client.get("/api/health").status_code == 200
