"""Smoke tests for the ingestion, index and streaming layers."""

from app.ingest import split_text
from app.store import KnowledgeStore


def test_split_respects_paragraph_boundaries() -> None:
    text = "第一段内容。" * 60 + "\n\n" + "第二段内容。" * 60
    chunks = split_text(text, 300, 40)
    assert len(chunks) >= 2
    # Overlap adds length, but no chunk should be wildly larger than the window.
    assert all(len(chunk) <= 300 + 40 + 10 for chunk in chunks)


def test_split_keeps_short_text_whole() -> None:
    chunks = split_text("只有一句话。", 700, 120)
    assert chunks == ["只有一句话。"]


def test_split_handles_oversized_paragraph() -> None:
    text = "无标点长文" * 400
    chunks = split_text(text, 200, 20)
    assert len(chunks) > 1
    # A chunk is at most the window plus the overlap prepended to it.
    assert all(len(chunk) <= 200 + 20 + 2 for chunk in chunks)


def test_store_add_search_remove() -> None:
    store = KnowledgeStore(chunk_size=300, chunk_overlap=40)
    doc = store.add_document(
        "工程笔记",
        "FastAPI 里的同步调用要丢进线程池，否则会阻塞事件循环。\n\n"
        "SSE 用 fetch 的 ReadableStream 逐块读取，不能用 EventSource。",
    )
    assert store.stats()["documents"] == 1
    assert store.stats()["chunks"] >= 1

    hits = store.search("线程池 阻塞 事件循环", top_k=2)
    assert hits, "expected at least one hit"
    assert "线程池" in hits[0][0].text

    assert store.remove_document(doc.id) is True
    assert store.stats()["documents"] == 0
    assert store.search("线程池", top_k=2) == []


def test_store_rejects_empty_document() -> None:
    store = KnowledgeStore()
    try:
        store.add_document("空", "   \n\n  ")
    except ValueError:
        return
    raise AssertionError("empty document should raise ValueError")
