"""Multi-role pipeline: evidence on two paths, one writer, one verifier."""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_team_roles_and_verified_answer() -> None:
    response = client.post("/api/team", json={"message": "文档切分为什么要按结构切"})
    assert response.status_code == 200
    body = response.json()

    roles = [item["role"] for item in body["roles"]]
    assert roles == ["retriever", "analyst", "writer", "verifier"]
    assert body["verifier"]["ok"] is True
    assert body["answer"]
    assert "知识库里没有找到" not in body["answer"]
    # The writer cites by index; the verifier is what guarantees the index exists.
    assert "[1]" in body["answer"]


def test_team_refuses_out_of_corpus_and_says_why() -> None:
    body = client.post("/api/team", json={"message": "Kubernetes 的 Pod 怎么调度"}).json()

    assert body["refused"] is True
    assert body["answer"].startswith("知识库里没有找到")
    assert body["verifier"]["ok"] is True
    assert body["verifier"]["checks"]["refusal_has_no_citations"] is True


class _BadWriter:
    """Cites passage [9] when only one exists — the exact failure to catch."""

    name = "bad-writer"

    def generate(self, question, contexts):  # noqa: ANN001
        return "根据资料 [9]：这里是一段看起来很确定的回答，长度也够了。"


def test_verifier_fails_closed() -> None:
    from app.agent.team import run_team
    from app.main import store

    run = run_team(store, _BadWriter(), "文档切分为什么要按结构切")

    assert run.verifier["ok"] is False
    assert run.verifier["reason"] == "citation out of evidence range"
    assert run.answer.startswith("知识库里没有找到")
    assert run.traces[-1].role == "verifier"
    assert run.traces[-1].ok is False
