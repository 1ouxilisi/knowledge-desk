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


import re as _re


def _is_title_only(section: str) -> bool:
    """True when a section is a bare title line with no clause under it."""
    body = _clean_markdown(section)
    return len(body) < 20 and not _re.search(r"[。！？!?；;]", body)


def _select_span(text: str, question: str) -> tuple[str, float]:
    """Extractive selection: the answering span, plus how much it covers.

    Two different shapes of input land here and they need different surgery:

    * **The bundled Q&A corpus** is one ``##`` section per question/answer pair.
      Picking the section is the whole job, and the existing token-overlap score
      does it well. Those sections are hand-written per question, so section
      selection counts as full coverage.
    * **An uploaded policy document** is one paragraph per clause, often with a
      heading line. Choosing the paragraph is *not* enough: a question about a
      deposit matches the heading "Scope of application" through the document's
      own subject words, and the answer comes back as a table of contents. The
      clause that carries the fact is a sentence, so selection has to reach
      sentence level.

    The coverage number is what lets extractive mode say "no". One chunk holds
    the whole policy file, so the chunk-level score cannot separate "the deposit
    clause" from "a question this document never addresses" — both are about the
    same document. Coverage is the share of the question's content characters
    the chosen clause actually contains.
    """
    from .tfidf_retriever import tokenize

    raw_tokens = set(tokenize(question))
    sections = [s for s in _re.split(r"(?m)^##\s+", text) if s.strip()]
    if len(sections) > 1:
        # A markdown file usually opens with a title line ("# 员工手册") ahead of
        # its first "##" section, so splitting on "##" leaves that title as a
        # section of its own. The title repeats the document name the customer
        # just typed, so it outscores every real clause and comes back as the
        # answer — a table-of-contents entry answered as if it were the fact.
        candidates = [s for s in sections if not _is_title_only(s)] or sections
        best, best_score, best_is_qa = candidates[0], -1.0, False
        for section in candidates:
            tokens = set(tokenize(section))
            score = len(raw_tokens & tokens) / max(1, len(raw_tokens))
            is_qa = "Answer:" in section
            if is_qa:
                score += 0.05
            if score > best_score:
                best, best_score, best_is_qa = section, score, is_qa
        if best_is_qa:
            # The bundled corpus holds one hand-written Q&A per section: picking
            # the section already picks the answer, so coverage is full.
            return best, 1.0
        # An uploaded policy file packs several clauses into one section.
        # Returning the whole section reads like a contents page, and claiming
        # full coverage unconditionally let an unrelated question ("where is the
        # annual party") come back with whichever clause ranked first. Drop to
        # sentence level and let the clause coverage decide.
        content = {t for t in raw_tokens if t not in _STOP_CHARS} or raw_tokens
        # Splitting on "^##\s+" eats the marker, which would leave the section's
        # title line looking like body text and let it be glued onto the first
        # clause. Put the marker back so the title stays a heading.
        return _best_clause("## " + best, question, content)

    if "Answer:" in text:
        # One hand-written Q&A per chunk (the bundled corpus after seeding).
        # _condense() pulls the Answer:/Why: parts apart; reaching sentence
        # level here would cut those markers up and hand back the Why
        # paragraph — the reasoning — as the answer.
        return text, 1.0

    content = {t for t in raw_tokens if t not in _STOP_CHARS} or raw_tokens
    return _best_clause(text, question, content)


def _best_entry(text: str, question: str) -> str:
    """The answering span alone, for callers that do not judge coverage."""
    return _select_span(text, question)[0]


def _best_entry_with_coverage(text: str, question: str) -> tuple[str, float]:
    """``_best_entry`` plus how much of the question the chosen span covers."""
    return _select_span(text, question)


_CLOCK = _re.compile(
    r"何时|什么时候|多久|期限|时限|几天|几个工作日|多少个工作日|有效期|截止|到期|退还"
)
_QUANTITY = _re.compile(
    r"多少|几|多大|百分之|比例|金额|费用|价格|单价|总额|上限|下限|标准"
)

# A number in Chinese text: arabic digits, or a quantity word followed by any
# unit ("五毫米", "三十日", "八十元"). Unit list is open-ended on purpose —
# narrowing it to 元/天 would miss "五毫米".
_NUMBER = _re.compile(
    r"[0-9０-９]|[一二三四五六七八九十百千万两]+(?:元|块|天|日|年|月|个|米|毫米|厘米|公里|克|吨|人|次|小时|分钟|%|％)"
)
_DURATION = _re.compile(
    r"[0-9０-９]\s*(?:个)?\s*(?:工作日|自然日|日|天|月|年|小时)"
    r"|[一二三四五六七八九十]+\s*(?:个)?\s*(?:工作日|自然日|日|天|月|年|小时)"
)

# A Word table row that ingest.py flattened to "列名：值，列名：值，…".
_RECORD_ROW = _re.compile(r"^[^，。；]{2,14}：")
_ROW_HEAD = _re.compile(r"^[^，。；]{2,14}：([^，。；]+)")


def _row_head(sentence: str) -> str:
    """The first value of a flattened table row — the thing the row is about."""
    match = _ROW_HEAD.match(sentence)
    return match.group(1).strip() if match else ""


def _is_record_row(sentence: str) -> bool:
    """True for one flattened table row (several ``列名：值`` pairs in one sentence).

    Rows in a table are alternatives, not one continuous answer: the row above
    "职级：经理" is "职级：总监及以上". Concatenating them hands the reader two
    numbers and no way to tell which one is theirs.
    """
    return sentence.count("：") >= 2 and bool(_RECORD_ROW.match(sentence))


def _sentences_with_heading(text: str):
    """Yield ``(heading, sentence)`` pairs, tracking the clause heading above.

    Headings and their bodies are paired *while scanning*. Collecting the body
    first and splitting it afterwards leaves every sentence carrying the last
    heading in the document — the bug this function exists to avoid.
    """
    blocks: list[tuple[str, str]] = []
    heading = ""
    current: list[str] = []

    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        is_heading = bool(
            _re.match(r"^#{1,6}\s+", line)
            or _re.match(
                r"^(?:第[一二三四五六七八九十百零\d]+[章节篇]"
                r"|[一二三四五六七八九十百]+[、.]|\d+[、.])\s*\S",
                line,
            )
        ) and len(line) <= 40 and not _re.search(r"[。；;]", line)
        # A real heading is short and carries no sentence punctuation. A PDF of
        # a manual quotes markdown in its prose ("# 文档名 这一行是文档名"), and
        # that extracted line starts with "#" too — treating it as a heading
        # pushed a whole paragraph into the prefix and produced answers like
        # "不会把「员：工手册」四个字" with the heading spliced mid-word.
        if is_heading:
            if current:
                blocks.append((heading, "\n".join(current)))
                current = []
            heading = _re.sub(r"^#{1,6}\s+", "", line).strip()
            continue
        current.append(line)
    if current:
        blocks.append((heading, "\n".join(current)))

    for block_heading, block in blocks:
        # 分号不切：它是并列枚举内部的分隔，不是句末。"年假五天；七
        # 天；十天；十五天" 是一句话在列四档年假，按分号切开后问"年假有几天"
        # 只答得回其中两档，剩下的档位凭空消失。原先按分号切是为了让表格行
        # 不串档，现在表格行由 ingest.py 用逗号连接、并在拼接阶段单独拦下
        # （见 _is_record_row），不再需要这一步。
        for raw in _re.split(r"(?<=[。！？!?])", block):
            sentence = raw.strip()
            if len(sentence) >= 6:
                yield block_heading, sentence


# Function words that every Chinese sentence carries. Tokenisation here is
# per-character, so without this filter "how much is it" contributes as many
# matches as "unit price", and the score stops meaning "the sentence is about
# what was asked".
_STOP_CHARS = set(
    "的了在是和与或要有为对把被从到等这那其之也都就而及以于个多少怎么吗呢吧请问如何将"
    "我你他她它我们你们他们请问一下可以能会还需是否哪些哪个"
)


def _content_tokens(question: str) -> set:
    """The question's meaning-carrying characters, function words removed."""
    from .tfidf_retriever import tokenize

    tokens = set(tokenize(question))
    return {token for token in tokens if token not in _STOP_CHARS} or tokens


def _best_clause(text: str, question: str, q_tokens: set) -> tuple[str, float]:
    """Pick the sentence that answers the question, plus how well it covers it.

    The coverage number is what lets extractive mode say "no". A single-chunk
    document scores well against any question that mentions its subject, so the
    chunk-level score cannot tell "the deposit clause" from "a question this
    document never addresses". Coverage is the share of the question's content
    characters that the chosen clause actually contains.
    """
    import math

    from .tfidf_retriever import tokenize

    pairs = list(_sentences_with_heading(text))
    if not pairs:
        return text
    if len(pairs) == 1:
        heading, sentence = pairs[0]
        answer = f"{heading}：{sentence}" if heading else sentence
        return answer, _coverage(q_tokens, heading, sentence, tokenize)

    content_tokens = {token for token in q_tokens if token not in _STOP_CHARS}
    if content_tokens:
        q_tokens = content_tokens

    # The heading is part of the clause's meaning: "审批要几天" is answered by
    # the clause titled 审批时限 whose body never repeats the word 审批. Score
    # heading and sentence together; words a heading shares with every other
    # heading get a low idf and cannot dominate.
    token_sets = [set(tokenize(f"{h} {t}")) for h, t in pairs]
    total = len(pairs)
    df: dict[str, int] = {}
    for tokens in token_sets:
        for token in tokens:
            df[token] = df.get(token, 0) + 1

    wants_quantity = bool(_QUANTITY.search(question))
    wants_clock = bool(_CLOCK.search(question))

    scores: list[float] = []
    for (_, sentence), tokens in zip(pairs, token_sets):
        matched = 0.0
        for token in q_tokens:
            if token in tokens:
                matched += math.log((total + 1) / (df.get(token, 0) + 1)) + 1.0
        score = matched / max(1.0, len(q_tokens))

        # The intent bonus is deliberately smaller than one extra matched
        # content character. "How thick is the surface" and "how much is the
        # deposit" both ask for a number; only the second one also shares its
        # words with the deposit clause, and that has to win.
        if wants_quantity and _NUMBER.search(sentence):
            score += 0.3
        if wants_clock and _DURATION.search(sentence):
            score += 0.25
        # "经理住宿标准" against three rows: every row contains 经 (经济舱) and
        # 住宿, so single-character overlap cannot tell them apart and the first
        # row wins — the reader gets the 总监 number for a 经理 question. Naming
        # the row out loud is a much stronger signal than sharing a character.
        row_head = _row_head(sentence) if _is_record_row(sentence) else ""
        if len(row_head) >= 2 and row_head in question:
            score += 1.0
        # Longer sentences cover more, but a 200-character paragraph should not
        # beat a precise clause just by having more words in it.
        score /= 1.0 + len(sentence) / 160.0
        scores.append(score)

    best_index = max(range(len(scores)), key=lambda i: scores[i])
    heading, sentence = pairs[best_index]

    # Two adjacent sentences under the same clause are one answer: "how is it
    # calculated, and when is it refunded" is a single question with two facts
    # sitting side by side. Only join when the neighbour scores comparably,
    # otherwise a clause is padded with whatever happened to follow it.
    joined = [sentence]
    for neighbour in (best_index + 1, best_index - 1):
        if 0 <= neighbour < len(pairs) and len(joined) < 2:
            # Table rows are one fact each and sit next to their alternatives.
            # Joining them answers "经理住宿标准" with the 总监 row first, and the
            # reader has to hunt for the number that applies to them.
            if _is_record_row(sentence) or _is_record_row(pairs[neighbour][1]):
                continue
            same_heading = pairs[neighbour][0] == heading
            comparable = scores[neighbour] >= scores[best_index] * 0.75
            # "How much, and when is it refunded" asks two things of one clause.
            # The refund sentence rarely matches the money words, so score alone
            # would drop it; being asked about timing and stating a duration under
            # the same heading is enough.
            answers_timing = wants_clock and bool(_DURATION.search(pairs[neighbour][1]))
            if same_heading and (comparable or answers_timing):
                # Keep document order: a neighbour that comes earlier has to be
                # prepended, or the answer reads backwards ("apply five days
                # ahead. Fifteen days a year.").
                if neighbour < best_index:
                    joined.insert(0, pairs[neighbour][1])
                else:
                    joined.append(pairs[neighbour][1])
    sentence = "".join(joined)

    answer = f"{heading}：{sentence}" if heading else sentence
    return answer, _coverage(q_tokens, heading, sentence, tokenize)


def _coverage(q_tokens: set, heading: str, sentence: str, tokenize) -> float:
    """Share of the question's content characters present in the chosen clause."""
    if not q_tokens:
        return 1.0
    have = set(tokenize(f"{heading} {sentence}"))
    return len(q_tokens & have) / len(q_tokens)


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
# question about retrieval weights is on-topic but unanswered.
# Two cheap attempts at that second split were measured and rejected (23 covered
# / 6 uncovered): sentence-level max cosine (0.572-0.950 vs 0.304-0.672) and the
# top1-top2 margin (0.005-0.263 vs 0.005-0.049) both overlap. A local cross
# encoder does split it — 22 covered 0.406-1.000, 14 uncovered 0.000-0.421,
# AUC 0.99, with one boundary case at 0.421 still slipping through. When
# RAG_CROSS_RERANK is on, that score arrives in the same "score" field, so this
# single threshold covers both paths.
MIN_COVERAGE = 0.35

# Share of a question's content characters the chosen clause must contain.
# Measured on the policy fixture in tests/test_clause_selection.py: questions the
# document answers land at 0.50-1.00, questions it does not land at 0.20-0.33.
# Kept below 0.5 because a legitimate paraphrase ("多久出决定" against "三个
# 工作日出具许可决定") loses characters it never repeats.
CLAUSE_COVERAGE = 0.38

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
        if title in ("计算结果", "知识库统计", "文档清单", "已保存笔记"):
            return body
        # Coverage of the chosen clause, computed before condensation so the
        # number reflects the source text rather than a trimmed excerpt.
        chosen, coverage = _best_entry_with_coverage(body, question)
        # Naming the document ("员工手册里年假几天") is not a demand that the
        # answer repeat the document name. Count the title's own characters out
        # of the ratio instead of refusing a question that is really about the
        # clause underneath it.
        if coverage < CLAUSE_COVERAGE and title:
            from .tfidf_retriever import tokenize

            stripped = _content_tokens(question) - set(tokenize(title))
            if stripped:
                coverage = max(
                    coverage, len(stripped & set(tokenize(chosen))) / len(stripped)
                )
        # The chunk-level threshold above measures "is this document on topic".
        # It cannot measure "does this document answer this question" when one
        # chunk holds the whole file: a question about a warranty clause scores
        # as well as one about the deposit clause. This second gate measures the
        # clause itself. A rewrite that shares no characters with the clause is
        # refused rather than answered with whatever paragraph ranked first.
        if coverage < CLAUSE_COVERAGE:
            return NO_ANSWER
        span = _condense(chosen)
        extra = ""
        if len(contexts) > 1:
            extra = " 相关资料见 [2]、[3]。"
        period = "" if span.endswith(("。", "！", "？", ".", "!", "?")) else "。"
        return f"根据资料 [1]：{span}{period}{extra}"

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
