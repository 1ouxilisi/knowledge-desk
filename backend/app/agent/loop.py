"""Agent execution loop: run the plan, collect evidence, never loop forever.

Three guards, each of which exists because of a specific failure mode:

1. **Call cap.** At most ``MAX_CALLS`` tool calls per question. An unbounded
   loop is the classic agent failure and it fails expensively.
2. **Repeat detection.** The same (tool, args) pair twice means the planner is
   not making progress. Stop and say so rather than burn the budget.
3. **Search fallback.** If every step fails, do one plain retrieval. An agent
   that returns nothing is worse than the RAG it replaced.

The loop never generates text. It returns evidence; generation happens in the
caller so the same stream can be reused for both the plain and agent endpoints.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List

from ..store import KnowledgeStore
from .planner import Step, plan
from .tools import ToolError, ToolResult, build_registry, run_tool

MAX_CALLS = 3


@dataclass
class Trace:
    index: int
    tool: str
    args: Dict[str, Any]
    ok: bool
    summary: str
    elapsed_ms: int


@dataclass
class AgentRun:
    traces: List[Trace] = field(default_factory=list)
    contexts: List[Dict[str, Any]] = field(default_factory=list)
    planner: str = "rule"
    stopped: str = "completed"
    steps: List[Step] = field(default_factory=list)


def _result_to_contexts(tool: str, result: ToolResult) -> List[Dict[str, Any]]:
    payload = result.payload or {}
    if tool == "search_knowledge":
        return [
            {
                "title": item.get("title") or "知识库",
                "text": item.get("text", ""),
                "score": item.get("score"),
            }
            for item in payload.get("items", [])
        ]
    if tool == "doc_stats":
        lines = [
            f"文档数 {payload.get('documents')}，片段数 {payload.get('chunks')}，"
            f"字符数 {payload.get('characters')}，向量方式 {payload.get('embedding')}。",
            "文档标题：" + "；".join(payload.get("titles") or []) if payload.get("titles") else "",
        ]
        return [{"title": "知识库统计", "text": "\n".join(line for line in lines if line)}]
    if tool == "list_sources":
        rows = [
            f"- {item.get('title')}（{item.get('chunks')} 段，来源 {item.get('source')}）"
            for item in payload.get("items", [])
        ]
        return [{"title": "文档清单", "text": "\n".join(rows)}]
    if tool == "calc":
        return [{"title": "计算结果", "text": result.summary}]
    if tool == "save_note":
        return [{"title": "已保存笔记", "text": result.summary}]
    if tool == "list_notes":
        rows = [
            f"- {item.get('content', '')}"
            for item in payload.get("items", [])
            if item.get("content")
        ]
        return [{"title": "已保存笔记", "text": "\n".join(rows) or "暂无已保存笔记"}]
    return [{"title": tool, "text": result.summary}]


def run(store: KnowledgeStore, provider, question: str, max_calls: int = MAX_CALLS) -> AgentRun:
    tools = build_registry(store)
    steps, planner_name = plan(provider, question, tools)
    result = AgentRun(planner=planner_name, steps=steps)

    seen: set[str] = set()
    for index, step in enumerate(steps[:max_calls], start=1):
        signature = f"{step.tool}:{json.dumps(step.args, sort_keys=True, ensure_ascii=False)}"
        if signature in seen:
            result.traces.append(
                Trace(index=index, tool=step.tool, args=step.args, ok=False,
                      summary="重复调用同一工具与参数，已中断", elapsed_ms=0)
            )
            result.stopped = "repeat"
            break
        seen.add(signature)

        started = time.perf_counter()
        try:
            tool_result = run_tool(tools, step.tool, step.args)
            elapsed = tool_result.elapsed_ms or int((time.perf_counter() - started) * 1000)
            result.traces.append(
                Trace(index=index, tool=step.tool, args=step.args, ok=True,
                      summary=tool_result.summary, elapsed_ms=elapsed)
            )
            result.contexts.extend(_result_to_contexts(step.tool, tool_result))
        except ToolError as exc:
            elapsed = int((time.perf_counter() - started) * 1000)
            result.traces.append(
                Trace(index=index, tool=step.tool, args=step.args, ok=False,
                      summary=str(exc), elapsed_ms=elapsed)
            )
        except Exception as exc:  # a bug in a tool must not kill the request
            elapsed = int((time.perf_counter() - started) * 1000)
            result.traces.append(
                Trace(index=index, tool=step.tool, args=step.args, ok=False,
                      summary=f"{type(exc).__name__}: {exc}", elapsed_ms=elapsed)
            )

    if not result.contexts:
        # Everything failed. Degrade to the plain path instead of returning an
        # empty answer — this is the agent counterpart of the reranker fallback.
        hits = store.search(question, top_k=4)
        result.contexts.extend(
            {"title": chunk.doc_title, "text": chunk.text} for chunk, _ in hits
        )
        result.stopped = "fallback_search"

    return result
