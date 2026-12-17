"""Multi-role pipeline: two independent evidence paths, one writer, one checker.

Not a swarm, not autonomous agents talking to each other. Four fixed roles in a
fixed order, because the failure this addresses is specific:

    a single agent writes and grades its own work. If it cites a passage that
    does not exist, nothing in the pipeline notices.

So: Retriever and Analyst gather evidence on separate paths (plain search vs
plan-tools-search), the Writer composes from the union, and the Verifier checks
the output against the evidence. Verification happens **before** any text is
released, which is why this endpoint returns JSON instead of an SSE stream —
streaming would ship an unverified sentence to the user first.

Fail closed: a failed check becomes a refusal, not a caveat.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List

from ..config import settings
from ..rag.llm import NO_ANSWER
from ..rerank import cross_score
from ..store import KnowledgeStore
from . import loop as agent_loop

TOOL_TITLES = ("计算结果", "知识库统计", "文档清单", "已保存笔记")
_CITATION = re.compile(r"\[(\d+)\]")


@dataclass
class RoleTrace:
    role: str
    ok: bool
    summary: str
    elapsed_ms: int


@dataclass
class TeamRun:
    answer: str
    contexts: List[Dict[str, Any]] = field(default_factory=list)
    traces: List[RoleTrace] = field(default_factory=list)
    verifier: Dict[str, Any] = field(default_factory=dict)
    guard: float | None = None


def _merge(primary: List[Dict[str, Any]], secondary: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Union by text prefix: the same passage reached by two paths is one passage."""
    seen: set[str] = set()
    merged: List[Dict[str, Any]] = []
    for item in primary + secondary:
        key = (item.get("text") or "")[:80]
        if key in seen:
            continue
        seen.add(key)
        merged.append(item)
    return merged


def _verify(answer: str, contexts: List[Dict[str, Any]]) -> Dict[str, Any]:
    text = (answer or "").strip()
    is_refusal = text.startswith("知识库里没有找到")

    checks: Dict[str, Any] = {
        "non_empty": bool(text),
        "refusal_has_no_citations": True,
        "citations_in_range": True,
    }
    if not text:
        return {"ok": False, "checks": checks, "reason": "empty answer"}

    indices = [int(match) for match in _CITATION.findall(text)]
    if is_refusal:
        checks["refusal_has_no_citations"] = not indices
        ok = checks["non_empty"] and checks["refusal_has_no_citations"]
        return {"ok": ok, "checks": checks, "reason": "" if ok else "refusal cited a source"}

    title = (contexts[0].get("title") or "") if contexts else ""
    if title in TOOL_TITLES:
        # A tool result (a sum, a count) is not a citation; requiring [1] here
        # would be requiring the writer to invent one.
        return {"ok": True, "checks": checks, "reason": ""}

    checks["citations_in_range"] = bool(indices) and max(indices) <= len(contexts)
    ok = checks["non_empty"] and checks["citations_in_range"]
    return {"ok": ok, "checks": checks, "reason": "" if ok else "citation out of evidence range"}


def run_team(
    store: KnowledgeStore,
    provider,
    question: str,
    generation_question: str | None = None,
) -> TeamRun:
    """Retrieval and the gate see the question; only the writer sees history.

    Folding history into the retrieval query lets a previous answer become the
    top hit, which flips the coverage gate: with a two-turn history, team
    answered "混合检索的权重怎么定" at guard 1.0 while chat still refused it at
    0.128. History belongs in generation, not in evidence selection.
    """
    result = TeamRun(answer="")
    started = time.perf_counter()

    hits = store.search(question, settings.top_k)
    retriever_ctx = [
        {"title": chunk.doc_title, "text": chunk.text, "score": score}
        for chunk, score in hits
    ]
    result.traces.append(
        RoleTrace(
            "retriever",
            bool(retriever_ctx),
            f"召回 {len(retriever_ctx)} 段，最高分 {round(hits[0][1], 3) if hits else 0}",
            int((time.perf_counter() - started) * 1000),
        )
    )

    started = time.perf_counter()
    agent_run = agent_loop.run(store, provider, question)
    result.traces.append(
        RoleTrace(
            "analyst",
            True,
            f"{agent_run.planner} 规划 {len(agent_run.steps)} 步，"
            f"成功 {sum(1 for t in agent_run.traces if t.ok)} 次，"
            f"补 {len(agent_run.contexts)} 段证据",
            int((time.perf_counter() - started) * 1000),
        )
    )

    result.contexts = _merge(retriever_ctx, agent_run.contexts)

    # The same coverage gate the single-agent path applies. A cross encoder
    # judgement on the best candidate replaces the first-stage score, because
    # the two endpoints must not disagree in front of a user: without this,
    # /api/team answered "混合检索的权重怎么定" while /api/chat refused the
    # same question. First-stage scores say "about this topic"; only the
    # cross score was measured to say "answers this question".
    if settings.cross_rerank and hits and result.contexts:
        result.guard = cross_score(question, hits, top=3)
        if result.guard is not None:
            result.contexts[0] = {
                **result.contexts[0],
                "score": round(result.guard, 3),
            }

    started = time.perf_counter()
    draft = provider.generate(generation_question or question, result.contexts)
    result.traces.append(
        RoleTrace("writer", bool(draft.strip()), f"生成 {len(draft)} 字",
                  int((time.perf_counter() - started) * 1000))
    )

    started = time.perf_counter()
    verdict = _verify(draft, result.contexts)
    result.traces.append(
        RoleTrace("verifier", verdict["ok"], verdict["reason"] or "通过",
                  int((time.perf_counter() - started) * 1000))
    )

    # Fail closed: an unverified draft is not shown with a warning label; it is
    # replaced. A wrong answer that admits uncertainty is still a wrong answer.
    result.answer = draft if verdict["ok"] else NO_ANSWER
    result.verifier = verdict
    return result
