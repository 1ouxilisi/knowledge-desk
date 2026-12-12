"""LLM provider layer with streaming.

The pipeline only depends on this interface:

* ``MockProvider`` — offline, deterministic, and *streams by sentence* so the UI
  works before any key is configured.
* ``OpenAICompatProvider`` — any OpenAI-compatible ``/chat/completions``
  endpoint over plain ``urllib``, including ``stream=true`` parsing.

Streaming is implemented on top of a single ``chat_stream`` primitive so the
non-streaming path can never drift from the streaming one.
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from typing import Any, Dict, Iterator, List, Protocol, Sequence


class LLMProvider(Protocol):
    name: str

    def generate(self, question: str, contexts: List[Dict[str, Any]]) -> str: ...

    def generate_stream(
        self, question: str, contexts: List[Dict[str, Any]]
    ) -> Iterator[str]: ...


def build_context_block(contexts: Sequence[Dict[str, Any]]) -> str:
    lines: List[str] = []
    for index, item in enumerate(contexts, start=1):
        label = item.get("title") or item.get("category") or f"passage {index}"
        body = item.get("text") or item.get("answer") or ""
        lines.append(f"[{index}] {label}\n{body}")
    return "\n\n".join(lines)


SYSTEM_PROMPT = (
    "You are a knowledge-base assistant. Answer ONLY from the provided context. "
    "If the context does not contain the answer, say so plainly instead of guessing. "
    "Cite the passages you used as [1], [2] matching their numbers. "
    "Keep the answer short: two to four sentences unless the question needs a list."
)


def _clean_markdown(text: str) -> str:
    """Strip heading marks and bold so the extracted span reads as prose."""
    import re

    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = text.replace("·", "-")
    text = re.sub(r"\s*\n+\s*", " ", text)
    return re.sub(r"\s{2,}", " ", text).strip()


def _best_entry(text: str, question: str) -> str:
    """Extractive fallback: return the sub-section that best matches the query.

    Retrieval already picked the right chunk; this picks the right *part* of it,
    so an offline answer names the answer instead of opening with a document
    title.
    """
    import re

    from .tfidf_retriever import tokenize

    q_tokens = set(tokenize(question))
    entries = [e for e in re.split(r"(?m)^##\s+", text) if e.strip()]
    if len(entries) <= 1:
        entries = [e for e in re.split(r"\n\s*\n", text) if len(e.strip()) > 20]
    if not entries:
        return text

    best, best_score = entries[0], -1.0
    for entry in entries:
        tokens = set(tokenize(entry))
        score = len(q_tokens & tokens) / max(1, len(q_tokens))
        if "Answer:" in entry:
            score += 0.05
        if score > best_score:
            best, best_score = entry, score
    return best


def _truncate_sentence(text: str, limit: int) -> str:
    """Cut at the last sentence end before ``limit`` so the answer never stops mid-word."""
    if len(text) <= limit:
        return text
    window = text[:limit]
    cut = max(window.rfind(". "), window.rfind("。"), window.rfind("! "), window.rfind("? "))
    if cut > limit * 0.4:
        return window[: cut + 1].strip()
    return window.rstrip() + "…"


def _condense(entry: str) -> str:
    """Turn one Q&A block into a direct answer: the answer, then the reason."""
    import re

    answer_match = re.search(r"Answer:\s*(.+?)(?=\s*Why:|$)", entry, re.S)
    why_match = re.search(r"Why:\s*(.+)$", entry, re.S)

    if answer_match:
        answer = _clean_markdown(answer_match.group(1))
        why = _clean_markdown(why_match.group(1)) if why_match else ""
        answer = _truncate_sentence(answer, 200)
        why = _truncate_sentence(why, 160)
        return f"{answer} ({why})" if why else answer

    return _truncate_sentence(_clean_markdown(entry), 280)


# Measured on this corpus (20 seed entries, bge-small-zh, mixed 0.6/0.4):
# questions the corpus covers score 0.546-0.715 on the first stage, questions it
# does not cover score 0.248-0.444. 0.35 separates "unrelated" from "related",
# and deliberately does NOT separate "related topic, missing detail" — a 0.444
# question about retrieval weights is on-topic but unanswered, and no single
# score threshold can tell those two apart.
# Two alternative signals were measured and rejected (23 covered / 6 uncovered
# questions): sentence-level max cosine (covered 0.572-0.950, uncovered
# 0.304-0.672) and top1-top2 margin (covered 0.005-0.263, uncovered
# 0.005-0.049). Both overlap, so any cutoff that drops the 0.444 question also
# drops a real one at 0.572. A cross-encoder (query and passage scored together,
# i.e. the llm_rerank path) is the honest next step; it is untested without a key.
MIN_COVERAGE = 0.35

NO_ANSWER = "知识库里没有找到相关内容。换个问法，或者上传一份覆盖这个问题的文档。"


class MockProvider:
    """Offline provider: extractive answer from the best retrieved passage."""

    name = "mock"

    def generate(self, question: str, contexts: List[Dict[str, Any]]) -> str:
        if not contexts:
            return NO_ANSWER
        top = contexts[0]
        score = top.get("score")
        # Extractive mode cannot tell "this passage states the answer" from
        # "this passage is about the same topic". Without this guard it will
        # confidently quote an adjacent passage, which is worse than saying so.
        if isinstance(score, (int, float)) and score < MIN_COVERAGE:
            return NO_ANSWER
        body = (top.get("text") or top.get("answer") or "").strip()
        title = (top.get("title") or "").strip()
        # Agent tool output is not a retrieved passage. Prefixing it with
        # "资料 [1]" reads like a citation and is simply wrong for a sum.
        if title in ("计算结果", "知识库统计", "文档清单"):
            return body
        span = _condense(_best_entry(body, question))
        extra = ""
        if len(contexts) > 1:
            extra = " 相关资料见 [2]、[3]。"
        return f"根据资料 [1]：{span}。{extra}"

    def generate_stream(
        self, question: str, contexts: List[Dict[str, Any]]
    ) -> Iterator[str]:
        answer = self.generate(question, contexts)
        for piece in _split_for_stream(answer):
            time.sleep(0.02)
            yield piece


def _split_for_stream(text: str) -> List[str]:
    """Split on sentence punctuation while keeping short chunks readable."""
    out: List[str] = []
    buf = ""
    for char in text:
        buf += char
        if char in "。！？.!?\n" and len(buf) >= 6:
            out.append(buf)
            buf = ""
    if buf:
        out.append(buf)
    return out


class OpenAICompatProvider:
    # The planner asks this provider for a JSON plan before any generation.
    can_plan = True
    """Calls an OpenAI-compatible ``/chat/completions`` endpoint."""

    name = "live"

    def __init__(self, base_url: str, api_key: str, model: str, timeout: int = 60):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    # ------------------------------------------------------------- primitives

    def chat(self, messages: List[Dict[str, str]], temperature: float = 0.2) -> str:
        body = json.dumps(
            {"model": self.model, "messages": messages, "temperature": temperature}
        ).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
        return (data["choices"][0]["message"]["content"] or "").strip()

    def chat_stream(
        self, messages: List[Dict[str, str]], temperature: float = 0.2
    ) -> Iterator[str]:
        body = json.dumps(
            {
                "model": self.model,
                "messages": messages,
                "temperature": temperature,
                "stream": True,
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            for raw in response:
                line = raw.decode("utf-8", errors="replace").strip()
                if not line or line.startswith(":"):
                    continue
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    chunk = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                piece = delta.get("content")
                if piece:
                    yield piece

    # ------------------------------------------------------------------ API

    def _messages(
        self, question: str, contexts: List[Dict[str, Any]]
    ) -> List[Dict[str, str]]:
        context_block = build_context_block(contexts)
        return [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"Question: {question}\n\nContext:\n{context_block}",
            },
        ]

    def generate(self, question: str, contexts: List[Dict[str, Any]]) -> str:
        return self.chat(self._messages(question, contexts))

    def generate_stream(
        self, question: str, contexts: List[Dict[str, Any]]
    ) -> Iterator[str]:
        return self.chat_stream(self._messages(question, contexts))


def build_provider() -> LLMProvider:
    api_key = os.environ.get("RAG_API_KEY", "").strip()
    if not api_key:
        return MockProvider()
    base_url = os.environ.get("RAG_BASE_URL", "https://api.openai.com/v1").strip()
    model = os.environ.get("RAG_MODEL", "gpt-4o-mini").strip()
    return OpenAICompatProvider(base_url, api_key, model)


def provider_with_fallback() -> tuple[LLMProvider, MockProvider]:
    return build_provider(), MockProvider()
