"""Domain dictionary: extra whole-term tokens on top of character tokens."""

from __future__ import annotations

import pytest

from app import lexicon
from app.store import KnowledgeStore
from app.rag.tfidf_retriever import tokenize


class _ConstantEmbedding:
    name = "constant"

    def embed(self, texts):
        return [[1.0, 0.0] for _ in texts]


@pytest.fixture(autouse=True)
def _restore_lexicon():
    previous = lexicon.current_terms()
    yield
    lexicon.configure_custom_terms(list(previous))


def test_tokenize_adds_configured_terms_and_keeps_character_tokens() -> None:
    lexicon.configure_custom_terms(["混合检索", "FastAPI"])
    tokens = tokenize("混合检索用 FastAPI 落地")
    assert "混合检索" in tokens
    assert "fastapi" in tokens
    assert "混" in tokens and "合" in tokens, "character fallback tokens must stay"
    assert tokens.count("混合检索") == 1


def test_dictionary_term_boosts_exact_phrase_ranking() -> None:
    store = KnowledgeStore(chunk_size=200, chunk_overlap=0, embedding_provider=_ConstantEmbedding())
    exact = store.add_document("精确", "研发团队使用混合检索方案处理工单。")
    fuzzy = store.add_document("泛词", "我们把混合原料放进检索池里做实验。")

    def scores():
        return {chunk.doc_id: score for chunk, score in store.search("混合检索", top_k=5, lexical_weight=1.0)}

    before = scores()
    lexicon.configure_custom_terms(["混合检索"])
    store.rebuild()
    after = scores()
    assert after[exact.id] > before[exact.id]
    assert after[exact.id] > after[fuzzy.id]
    assert lexicon.find_terms("这里没有词条") == []


def test_validate_terms_rejects_short_duplicate_or_whitespace() -> None:
    assert lexicon.validate_terms([" 混合检索 ", "混合检索", "FastAPI"]) == ("混合检索", "fastapi")
    with pytest.raises(ValueError):
        lexicon.validate_terms(["a"])
    with pytest.raises(ValueError):
        lexicon.validate_terms(["带 空格"])
    with pytest.raises(ValueError):
        lexicon.validate_terms("混合检索")
