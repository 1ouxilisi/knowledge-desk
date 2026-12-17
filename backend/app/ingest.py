"""Document parsing and chunking.

Two stages, kept separate on purpose:

1. ``parse_upload`` turns bytes into plain text. Only the extension decides the
   path, never the declared MIME type, because browsers send inconsistent MIME
   values for the same file.
2. ``split_text`` cuts text into overlapping chunks on paragraph boundaries
   first, falling back to hard cuts only when a single paragraph is longer than
   the window. Overlap keeps a sentence that straddles a boundary retrievable
   from both sides.
"""

from __future__ import annotations

import io
import re
from typing import List

TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".csv", ".log", ".json", ".yaml", ".yml"}
_PARA_SPLIT = re.compile(r"\n\s*\n+")


class UnsupportedFile(Exception):
    pass


def parse_upload(filename: str, raw: bytes) -> str:
    """Return plain text for a supported upload, else raise ``UnsupportedFile``."""
    name = (filename or "").lower()
    suffix = name[name.rfind(".") :] if "." in name else ""

    if suffix == ".pdf":
        return _parse_pdf(raw)
    if suffix == ".docx":
        return _parse_docx(raw)
    if suffix == ".doc":
        raise UnsupportedFile("旧版 .doc 不支持，请在 Word 里另存为 .docx 或 PDF")
    if suffix in TEXT_SUFFIXES or suffix == "":
        return _decode(raw)
    raise UnsupportedFile(f"unsupported file type: {suffix or '(none)'}")


def _decode(raw: bytes) -> str:
    for encoding in ("utf-8", "utf-8-sig", "gb18030", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def _parse_pdf(raw: bytes) -> str:
    try:
        from pypdf import PdfReader  # optional dependency
    except ImportError as exc:  # pragma: no cover - depends on install
        raise UnsupportedFile("PDF support needs `pip install pypdf`") from exc

    reader = PdfReader(io.BytesIO(raw))
    pages = [(page.extract_text() or "").strip() for page in reader.pages]
    text = "\n\n".join(p for p in pages if p)
    if not text:
        raise UnsupportedFile("PDF contains no extractable text (scanned image?)")
    return text


def _parse_docx(raw: bytes) -> str:
    try:
        import docx  # python-docx, optional dependency
    except ImportError as exc:  # pragma: no cover - depends on install
        raise UnsupportedFile("Word (.docx) support needs `pip install python-docx`") from exc

    try:
        document = docx.Document(io.BytesIO(raw))
    except Exception as exc:
        raise UnsupportedFile(f"Word 文档打不开（可能已损坏或设了密码）：{exc}") from exc

    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    # 必须按 body 顺序走：document.paragraphs 只给段落、document.tables 只给表格，
    # 两次分开取会把所有表格堆到文末，表格就丢了它所在的章节。
    # 实测差旅管理办法里表格属于"一、交通与住宿标准"，堆到末尾后被归到
    # "三、审批权限"这一节，问"经理住宿标准"时"标准"二字匹配不上那一行，
    # 答案选到表头的"按下表标准执行"，数字答不出来。
    def _iter_blocks():
        for child in document.element.body.iterchildren():
            if child.tag == qn("w:p"):
                yield Paragraph(child, document)
            elif child.tag == qn("w:tbl"):
                yield Table(child, document)

    parts: List[str] = []
    # 规章制度多把条款放在表格里，只读段落会整段丢失。
    # 每行转成"列名：值，列名：值"，而不是把整表拼成一行——拼成一行时
    # 全表挤进同一个片段，问"P6-P7 住宿标准"会被整表复述一遍而不是给出数字。
    for block in _iter_blocks():
        if isinstance(block, Paragraph):
            text = block.text.strip()
            if text:
                parts.append(text)
            continue
        rows = [[c.text.strip() for c in row.cells] for row in block.rows]
        if not rows:
            continue
        header, body = rows[0], rows[1:]
        if not body:
            parts.append(" | ".join(cell for cell in header if cell))
            continue
        for row in body:
            cells = [f"{h}：{v}" for h, v in zip(header, row) if h and v]
            if cells:
                # 用逗号连接、句号收尾：提问用的是整句切分（按。！？；切），
                # 行内若用分号，"职级：P6-P7" 会和 "住宿标准：600" 被切成两句，
                # 问"P6-P7 住宿标准"时只命中后者，答案会串成其他职级的数字。
                parts.append("，".join(cells) + "。")

    text = "\n\n".join(p for p in parts if p)
    if not text:
        raise UnsupportedFile("Word 文档里没有可提取的文字")
    return text


def normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def split_text(text: str, size: int = 700, overlap: int = 120) -> List[str]:
    """Split on paragraph boundaries, then merge/split to respect ``size``."""
    text = normalize(text)
    if not text:
        return []

    size = max(200, size)
    overlap = max(0, min(overlap, size // 2))

    paragraphs = [p.strip() for p in _PARA_SPLIT.split(text) if p.strip()]
    chunks: List[str] = []
    buf = ""

    for para in paragraphs:
        if len(para) > size:
            # Flush what we have, then hard-cut the oversized paragraph.
            if buf:
                chunks.append(buf)
                buf = ""
            chunks.extend(_hard_cut(para, size, overlap))
            continue
        if not buf:
            buf = para
        elif len(buf) + 2 + len(para) <= size:
            buf = f"{buf}\n\n{para}"
        else:
            chunks.append(buf)
            buf = para

    if buf:
        chunks.append(buf)

    return _add_overlap(chunks, overlap)


def _hard_cut(para: str, size: int, overlap: int) -> List[str]:
    step = max(1, size - overlap)
    return [para[i : i + size] for i in range(0, len(para), step) if para[i : i + size].strip()]


def _add_overlap(chunks: List[str], overlap: int) -> List[str]:
    """Prepend the tail of the previous chunk so boundary sentences stay whole."""
    if overlap <= 0 or len(chunks) < 2:
        return chunks

    out = [chunks[0]]
    for prev, cur in zip(chunks, chunks[1:]):
        tail = prev[-overlap:]
        # Start at a word boundary when possible.
        space = tail.find(" ")
        if space != -1:
            tail = tail[space + 1 :]
        out.append(f"{tail}\n\n{cur}" if tail else cur)
    return out
