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


def test_all_answer_paths_share_one_coverage_gate(monkeypatch) -> None:
    """One question, one verdict — across all three doors into the corpus.

    Both the team path and the agent path answered "混合检索的权重怎么定"
    while /api/chat refused it: three entry points, one corpus, two verdicts.
    """
    import dataclasses

    from app import main as main_mod
    from app.agent import team as team_mod
    from app.config import settings
    from app.main import store
    from app.rag.llm import MockProvider

    patched = dataclasses.replace(settings, cross_rerank=True)
    monkeypatch.setattr(main_mod, "settings", patched)
    monkeypatch.setattr(team_mod, "settings", patched)

    def guard_low(question, candidates, top=3):  # noqa: ANN001
        return 0.128

    def guard_high(question, candidates, top=3):  # noqa: ANN001
        return 0.961

    question = "混合检索的权重怎么定"

    for module in (main_mod, team_mod):
        monkeypatch.setattr(module, "cross_score", guard_low)
    team_refused = team_mod.run_team(store, MockProvider(), question)
    assert team_refused.guard == 0.128
    assert team_refused.answer.startswith("知识库里没有找到")
    assert "知识库里没有找到" in client.post("/api/chat", json={"message": question}).text
    assert "知识库里没有找到" in client.post("/api/agent", json={"message": question}).text

    # History must not become evidence: with a two-turn history the retriever
    # once pulled the previous answer, scored 1.0 and answered — while chat
    # refused the same question. Same verdict now, history only feeds the writer.
    with_history = {
        "message": question,
        "history": [
            {"role": "user", "content": "向量检索之外为什么还要加关键词检索？"},
            {"role": "assistant", "content": "根据资料[1]：两路各取 top-k，用 RRF 合并。"},
        ],
    }
    assert "知识库里没有找到" in client.post("/api/team", json=with_history).text

    # The gate overrides the first-stage score, it does not veto everything:
    # the same question passes once the joint score says it is covered.
    for module in (main_mod, team_mod):
        monkeypatch.setattr(module, "cross_score", guard_high)
    team_answered = team_mod.run_team(store, MockProvider(), question)
    assert team_answered.guard == 0.961
    assert team_answered.answer.startswith("根据资料")
    assert "根据资料" in client.post("/api/chat", json={"message": question}).text
    assert "根据资料" in client.post("/api/agent", json={"message": question}).text
