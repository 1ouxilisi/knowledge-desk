"""Smoke tests for the ingestion, index and streaming layers."""

import io

import pytest

from app.ingest import UnsupportedFile, parse_upload, split_text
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


def _make_docx(paragraphs, table_rows=None) -> bytes:
    import docx

    document = docx.Document()
    for para in paragraphs:
        document.add_paragraph(para)
    if table_rows:
        table = document.add_table(rows=len(table_rows), cols=len(table_rows[0]))
        for r, row in enumerate(table_rows):
            for c, value in enumerate(row):
                table.cell(r, c).text = value
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def test_parse_docx_reads_paragraphs_and_tables() -> None:
    raw = _make_docx(
        ["仓库出入库管理规定", "第一条 入库后两个小时内完成清点。"],
        [["环节", "时限"], ["入库清点", "2 小时"]],
    )
    text = parse_upload("规定.docx", raw)
    assert "两个小时内完成清点" in text
    # 表格按行转述，列名要跟着值一起进库，否则"2 小时"不知道是什么的时限。
    # 行内用逗号：分号会被回答阶段的切句器当成句边界，把列名和值拆散。
    assert "环节：入库清点，时限：2 小时。" in text


def test_parse_old_doc_points_to_docx() -> None:
    with pytest.raises(UnsupportedFile) as exc:
        parse_upload("旧规定.doc", b"\xd0\xcf\x11\xe0")
    assert ".docx" in str(exc.value)


def test_parse_broken_docx_reports_cleanly() -> None:
    with pytest.raises(UnsupportedFile):
        parse_upload("坏文件.docx", b"this is not a zip")
