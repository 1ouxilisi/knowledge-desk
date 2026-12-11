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
