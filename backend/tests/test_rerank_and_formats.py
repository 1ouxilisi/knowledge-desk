"""Two README claims that had no test behind them.

1. "LLM reranking falls back to the heuristic and reports which method ran."
   The fallback branch existed but nothing exercised it, so a regression there
   would have shipped silently.

2. "Uploads accept .md / .txt / .csv / .json / .pdf." Only the rejection path
   (415 on unknown type) was covered.
"""

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app import rerank as rerank_module
from app.config import settings
from app.main import app
from app.store import Chunk

client = TestClient(app)


def _candidates(count: int = 6):
    return [
        (
            Chunk(
                id=f"c{index}",
                doc_id="doc",
                doc_title="知识库",
                index=index,
                text=f"片段 {index}：关于检索、重排与向量的说明",
            ),
            0.9 - index * 0.05,
        )
        for index in range(count)
    ]


def _live_settings(monkeypatch, *, api_key: str = "test-key") -> None:
    """Settings is a frozen dataclass, so swap the module reference instead."""
    monkeypatch.setattr(rerank_module, "settings", replace(settings, api_key=api_key))


def test_heuristic_fallback_when_llm_raises(monkeypatch) -> None:
    _live_settings(monkeypatch)

    def boom(*args, **kwargs):
        raise RuntimeError("upstream down")

    monkeypatch.setattr(rerank_module, "llm_rerank", boom)

    kept, method = rerank_module.rerank("检索怎么做", _candidates(), keep=3)

    assert method == "heuristic-fallback"
    assert len(kept) == 3, "a rerank outage must still return candidates"


def test_llm_path_reports_llm(monkeypatch) -> None:
    _live_settings(monkeypatch)
    monkeypatch.setattr(
        rerank_module, "llm_rerank", lambda query, cands, keep: list(cands)[:keep]
    )

    kept, method = rerank_module.rerank("检索怎么做", _candidates(), keep=3)

    assert method == "llm"
    assert len(kept) == 3


def test_no_key_uses_heuristic_without_calling_the_model(monkeypatch) -> None:
    _live_settings(monkeypatch, api_key="")

    def fail(*args, **kwargs):
        raise AssertionError("llm_rerank must not be called without a key")

    monkeypatch.setattr(rerank_module, "llm_rerank", fail)

    _, method = rerank_module.rerank("检索怎么做", _candidates(), keep=3)
    assert method == "heuristic"


def test_empty_candidates_report_none() -> None:
    kept, method = rerank_module.rerank("x", [], keep=3)
    assert kept == []
    assert method == "none"


_BODY = "检索负责召回，重排负责精度，两阶段配合才能把噪声挡在上下文之外。" * 6


@pytest.mark.parametrize(
    "name,content,mime",
    [
        ("note.txt", _BODY.encode("utf-8"), "text/plain"),
        ("table.csv", ("问题,答案\n" + "混合检索,0.6 稠密加 0.4 词法\n" * 12).encode("utf-8"), "text/csv"),
        ("faq.json", ('[{"q":"chunk size","a":"' + _BODY + '"}]').encode("utf-8"), "application/json"),
        ("doc.md", ("# Title\n\n" + _BODY).encode("utf-8"), "text/markdown"),
    ],
)
def test_upload_accepts_supported_text_formats(name, content, mime) -> None:
    response = client.post("/api/documents", files={"file": (name, content, mime)})
    assert response.status_code == 200, response.text

    doc = response.json()
    assert doc["chunks"] >= 1
    assert client.delete(f"/api/documents/{doc['id']}").status_code == 200
