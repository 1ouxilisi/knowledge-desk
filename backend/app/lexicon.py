"""Optional domain dictionary for the lexical retrieval path.

The default tokenizer is character-level for CJK, which is cheap and works
reasonably on general text but under-weights domain phrases ("混合检索",
product codes, internal jargon).  Administrators can configure up to 200 terms
(2–30 chars each); tokenization keeps the character tokens and additionally
emits each configured term as a whole token, so exact phrases get their own
IDF weight without replacing the fallback tokenizer or pulling in jieba.
"""

from __future__ import annotations

import json
import re
import threading
from typing import Any, Iterable, List, Optional, Sequence, Tuple

from .db import Database

MAX_TERMS = 200
MAX_TERM_LEN = 30

_TERM_SPLIT_RE = re.compile(r"[,，;；\n\r]+")
_terms: Tuple[str, ...] = ()
_pattern: Optional[re.Pattern[str]] = None
_lock = threading.Lock()


def validate_terms(values: Any) -> Tuple[str, ...]:
    """Strict validation for the admin API; raises ValueError with a reason."""
    if not isinstance(values, list):
        raise ValueError("terms 必须是字符串列表")
    if len(values) > MAX_TERMS:
        raise ValueError(f"最多配置 {MAX_TERMS} 个词条")
    cleaned: List[str] = []
    seen: set[str] = set()
    for item in values:
        if not isinstance(item, str):
            raise ValueError("每个词条都必须是字符串")
        term = item.strip().lower()
        if len(term) < 2 or len(term) > MAX_TERM_LEN:
            raise ValueError(f"词条「{item}」长度需在 2–{MAX_TERM_LEN} 之间")
        if any(ch.isspace() for ch in term):
            raise ValueError(f"词条「{item}」不能包含空白字符")
        if term not in seen:
            seen.add(term)
            cleaned.append(term)
    return tuple(cleaned)


def parse_env_terms(raw: str) -> Tuple[str, ...]:
    """Lenient parsing for RAG_CUSTOM_TERMS (skip malformed/short items)."""
    values = [part.strip() for part in _TERM_SPLIT_RE.split(raw or "") if part.strip()]
    cleaned: List[str] = []
    seen: set[str] = set()
    for term in values:
        normalized = term.lower()
        if not (2 <= len(normalized) <= MAX_TERM_LEN) or any(ch.isspace() for ch in normalized):
            continue
        if normalized not in seen:
            seen.add(normalized)
            cleaned.append(normalized)
        if len(cleaned) >= MAX_TERMS:
            break
    return tuple(cleaned)


def configure_custom_terms(terms: Sequence[str] | str) -> Tuple[str, ...]:
    global _terms, _pattern
    if isinstance(terms, str):
        normalized = parse_env_terms(terms)
    else:
        try:
            normalized = validate_terms(list(terms))
        except ValueError:
            normalized = parse_env_terms(_TERM_SPLIT_RE.join(str(x) for x in terms))
    with _lock:
        _terms = normalized
        if normalized:
            escaped = "|".join(re.escape(term) for term in sorted(normalized, key=len, reverse=True))
            _pattern = re.compile(escaped, re.IGNORECASE)
        else:
            _pattern = None
    return normalized


def current_terms() -> Tuple[str, ...]:
    with _lock:
        return _terms


def find_terms(text: str) -> List[str]:
    """Return configured terms occurring in ``text`` (non-overlapping, longest first)."""
    with _lock:
        pattern = _pattern
    if pattern is None or not text:
        return []
    return [match.group(0).lower() for match in pattern.finditer(text)]


def load_persisted_terms(db: Database) -> Tuple[str, ...]:
    """Use DB-persisted terms if an admin saved them; otherwise keep env terms."""
    try:
        row = db.query_one("SELECT value FROM settings WHERE key='custom_terms'")
    except Exception:
        return current_terms()
    if row is None:
        return current_terms()
    try:
        parsed = json.loads(row["value"])
    except (TypeError, ValueError):
        return current_terms()
    if not isinstance(parsed, list):
        return current_terms()
    return configure_custom_terms(parsed)


# Startup default from the environment; main.py may override from DB settings.
configure_custom_terms(parse_env_terms(__import__("os").environ.get("RAG_CUSTOM_TERMS", "")))
