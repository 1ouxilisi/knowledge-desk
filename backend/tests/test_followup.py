"""Elliptical follow-up rewriting: borrowed context only when clearly needed."""

from __future__ import annotations

from app.followup import is_followup_message, retrieval_query


def test_followup_detection_is_conservative() -> None:
    assert is_followup_message("那它的大小呢？")
    assert is_followup_message("为什么会这样？")
    assert is_followup_message("展开说说")
    assert is_followup_message("那然后呢？")
    assert is_followup_message("这些有什么优缺点")

    # Complete questions, new topics and long messages must pass through.
    assert not is_followup_message("RAG 的文档切分该怎么选？")
    assert not is_followup_message("那 Docker 怎么部署？")
    assert not is_followup_message("FastAPI 为什么适合做 RAG 后端，它和 Flask 比怎么样？")
    assert not is_followup_message("")


def test_retrieval_query_borrows_last_non_followup_user_turn() -> None:
    history = [
        {"role": "user", "content": "向量检索之外为什么还要加关键词检索？"},
        {"role": "assistant", "content": "因为编号和专名靠字面匹配。"},
        {"role": "user", "content": "那它呢？"},
        {"role": "assistant", "content": "你指的是权重吗？"},
    ]
    rewritten = retrieval_query("展开说说", history)
    assert rewritten == "向量检索之外为什么还要加关键词检索？ 展开说说"
    assert "assistant" not in rewritten and "因为编号" not in rewritten

    unchanged = retrieval_query("那 Docker 怎么部署？", history)
    assert unchanged == "那 Docker 怎么部署？"
    assert retrieval_query("为什么", []) == "为什么"
    assert retrieval_query("", history) == ""


def test_chat_endpoint_rewrites_only_elliptical_followup(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from app import main as main_mod

    client = TestClient(main_mod.app)
    seen: list[str] = []
    original = main_mod.store.search

    def spy(query: str, top_k: int = 6, lexical_weight: float = 0.4):
        seen.append(query)
        return original(query, top_k, lexical_weight)

    monkeypatch.setattr(main_mod.store, "search", spy)
    history = [
        {"role": "user", "content": "RAG 的文档切分该怎么选？"},
        {"role": "assistant", "content": "按结构切。"},
    ]
    with client.stream(
        "POST", "/api/chat", json={"message": "那它的大小呢？", "history": history}
    ) as response:
        assert response.status_code == 200
        list(response.iter_lines())
    assert seen[-1] == "RAG 的文档切分该怎么选？ 那它的大小呢？"

    with client.stream(
        "POST", "/api/chat", json={"message": "Docker 怎么部署？", "history": history}
    ) as response:
        assert response.status_code == 200
        list(response.iter_lines())
    assert seen[-1] == "Docker 怎么部署？"
