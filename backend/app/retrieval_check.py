"""Retrieval smoke test for delivery acceptance.

Checks whether each question's top-k retrieved chunks contain the expected
keyword. It exercises retrieval (embedding + lexical hybrid) only and does not
call the LLM, so it can run offline and deterministically before handover.
"""

from __future__ import annotations

import re
import time
from typing import Any, Dict, List

MAX_CASES = 30
MAX_QUESTION = 200
MAX_KEYWORD = 80
TOP_K = 6
_SEPARATORS = re.compile(r"[|｜\t]")


def parse_cases(text: str) -> List[tuple[str, str]]:
    cases: List[tuple[str, str]] = []
    for lineno, raw in enumerate((text or "").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = _SEPARATORS.split(line, maxsplit=1)
        if len(parts) != 2:
            raise ValueError(f"第 {lineno} 行格式应为「问题 | 期望关键词」")
        question, keyword = parts[0].strip(), parts[1].strip()
        if not question or not keyword:
            raise ValueError(f"第 {lineno} 行的问题和期望关键词都不能为空")
        if len(question) > MAX_QUESTION:
            raise ValueError(f"第 {lineno} 行问题不能超过 {MAX_QUESTION} 个字符")
        if len(keyword) > MAX_KEYWORD:
            raise ValueError(f"第 {lineno} 行期望关键词不能超过 {MAX_KEYWORD} 个字符")
        cases.append((question, keyword))
        if len(cases) > MAX_CASES:
            raise ValueError(f"单次最多测试 {MAX_CASES} 条")
    if not cases:
        raise ValueError("请至少填写一条「问题 | 期望关键词」")
    return cases


def _preview(text: str, limit: int = 160) -> str:
    collapsed = re.sub(r"\s+", " ", text or "").strip()
    return collapsed[:limit]


def run(store, text: str, top_k: int = TOP_K) -> Dict[str, Any]:
    cases = parse_cases(text)
    started = time.monotonic()
    items: List[Dict[str, Any]] = []
    passed = 0
    for question, expected in cases:
        case_started = time.monotonic()
        hits = []
        error = ""
        try:
            hits = store.search(question, top_k=max(1, top_k))
        except Exception as exc:  # keep other cases running
            error = f"{type(exc).__name__}: {str(exc)[:160]}"
        needle = expected.lower()
        rank = None
        top_title = ""
        top_preview = ""
        if hits:
            top_chunk, _score = hits[0]
            top_title = top_chunk.doc_title
            top_preview = _preview(top_chunk.text)
            for index, (chunk, _score) in enumerate(hits, start=1):
                haystack = f"{chunk.doc_title}\n{chunk.text}".lower()
                if needle in haystack:
                    rank = index
                    break
        ok = rank is not None
        if ok:
            passed += 1
        items.append(
            {
                "question": question,
                "expected": expected,
                "passed": ok,
                "rank": rank,
                "top_title": top_title,
                "top_preview": top_preview,
                "elapsed_ms": int((time.monotonic() - case_started) * 1000),
                "error": error,
            }
        )
    total = len(items)
    return {
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "items": items,
    }
