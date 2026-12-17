"""Conservative retrieval-query rewriting for elliptical follow-up questions.

The failure mode this avoids: folding the whole conversation into the retrieval
query lets the previous topic outvote a genuinely new question.  So rewriting
only happens when *all* of these hold:

* there is prior user history;
* the current message is short (<= 24 chars) and clearly referential or bare
  continuation (``它 / 这个 / 上述 / 为什么 / 展开说说``);
* a recent non-follow-up user question exists to borrow from.

Only the previous user question is prepended; assistant answers never enter
the retrieval query.  Complete questions and new topics pass through untouched.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

_PUNCTUATION = re.compile(r"[\s，。？！?!,.、；;：:]+")
_PRONOUN_MARKERS = (
    "它们", "它", "这个", "那个", "这些", "那些", "这种", "那种",
    "这样", "那样", "前者", "后者", "上述", "其中",
    "该方案", "该工具", "该模型", "该文档", "该功能",
)
_BARE_CONTINUATIONS = {
    "为什么", "为啥", "怎么", "如何", "多久", "多大", "多少",
    "详细点", "详细一点", "再详细点", "展开", "展开说说", "继续",
    "举个例子", "比如", "比如呢", "有什么区别", "什么区别", "优缺点",
    "结果", "然后", "还有", "具体", "具体点",
}
_MAX_FOLLOWUP_CHARS = 24


def _clean(text: str) -> str:
    return _PUNCTUATION.sub("", text or "")


def is_followup_message(message: str) -> bool:
    """True only for short, clearly elliptical / referential messages."""
    clean = _clean(message)
    if not clean or len(clean) > _MAX_FOLLOWUP_CHARS:
        return False
    if any(marker in clean for marker in _PRONOUN_MARKERS):
        return True
    core = clean
    for prefix in ("那么", "那"):
        if core.startswith(prefix) and len(core) > len(prefix):
            core = core[len(prefix):]
            break
    for suffix in ("呢", "吗"):
        if core.endswith(suffix) and len(core) > len(suffix):
            core = core[:-len(suffix)]
            break
    return core in _BARE_CONTINUATIONS


def retrieval_query(message: str, history: List[Dict[str, Any]]) -> str:
    """Return the query to retrieve/rerank with; original message by default."""
    text = (message or "").strip()
    if not text or not history or not is_followup_message(text):
        return text
    for turn in reversed(history):
        if not isinstance(turn, dict) or turn.get("role", "user") != "user":
            continue
        content = str(turn.get("content") or "").strip()
        if not content or is_followup_message(content):
            continue
        return f"{content[:200]} {text}"
    return text
