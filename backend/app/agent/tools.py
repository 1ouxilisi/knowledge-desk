"""Agent tools: deterministic functions the planner can call.

Every tool returns a ``ToolResult`` with a one-line summary the UI can render
and a payload the generator can consume. Tools never call the LLM — that is the
point. The model decides *which* tool to run; the tool decides *what is true*.

Failure policy: a tool raises ``ToolError`` for anything the caller did wrong
(bad args, unknown document). The loop catches it, records it, and either
retries with fewer arguments or stops. Nothing here retries blindly.
"""

from __future__ import annotations

import ast
import operator
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

from ..store import KnowledgeStore


class ToolError(Exception):
    """Raised when a tool cannot fulfil the request. Message is user-visible."""


@dataclass
class ToolResult:
    summary: str
    payload: Dict[str, Any] = field(default_factory=dict)
    elapsed_ms: int = 0


@dataclass
class Tool:
    name: str
    description: str
    args: Dict[str, str]
    run: Callable[..., ToolResult]
    # 写操作不能由 Agent 自己拍板：runtime 看到 requires_approval 会暂停任务，
    # 等人工 approve() 后再继续。只读工具默认允许自动重试一次（幂等）。
    requires_approval: bool = False
    max_retries: int = 0
    # MCP JSON Schema 中这些参数是可选；不列出的参数仍视为必填。
    optional_args: tuple[str, ...] = ()


# --------------------------------------------------------------------- calc

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def _eval_node(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ToolError("表达式里只允许数字")
        return node.value
    if isinstance(node, ast.BinOp):
        op = _BIN_OPS.get(type(node.op))
        if op is None:
            raise ToolError("不支持的运算符")
        left, right = _eval_node(node.left), _eval_node(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 12:
            raise ToolError("指数过大")
        return op(left, right)
    if isinstance(node, ast.UnaryOp):
        op = _UNARY_OPS.get(type(node.op))
        if op is None:
            raise ToolError("不支持的一元运算符")
        return op(_eval_node(node.operand))
    raise ToolError("表达式只支持数字与 + - * / % **")


def calc(expression: str) -> ToolResult:
    """Evaluate a arithmetic expression without eval()."""
    started = time.perf_counter()
    text = (expression or "").strip()
    if not text:
        raise ToolError("表达式为空")
    if len(text) > 120:
        raise ToolError("表达式过长")
    # Full-width punctuation is common when a Chinese keyboard is in use.
    text = text.translate(str.maketrans("（）×÷", "()*/"))
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise ToolError(f"表达式无法解析：{exc.msg}") from exc
    value = _eval_node(tree)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    elapsed = int((time.perf_counter() - started) * 1000)
    return ToolResult(summary=f"{text} = {value}", payload={"expression": text, "value": value}, elapsed_ms=elapsed)


# ------------------------------------------------------------------- search


def make_search_tool(store: KnowledgeStore) -> Tool:
    def run(query: str, top_k: int = 4) -> ToolResult:
        started = time.perf_counter()
        query = (query or "").strip()
        if not query:
            raise ToolError("检索词为空")
        limit = max(1, min(int(top_k or 4), 8))
        hits = store.search(query, top_k=limit)
        if not hits:
            return ToolResult(summary="没有命中任何片段", payload={"query": query, "items": []},
                              elapsed_ms=int((time.perf_counter() - started) * 1000))
        items = [
            {
                "id": chunk.id,
                "title": chunk.doc_title,
                "score": round(score, 3),
                "text": chunk.text[:600],
            }
            for chunk, score in hits
        ]
        elapsed = int((time.perf_counter() - started) * 1000)
        return ToolResult(summary=f"命中 {len(items)} 段，最高分 {items[0]['score']}",
                          payload={"query": query, "items": items}, elapsed_ms=elapsed)

    return Tool(
        name="search_knowledge",
        description="在知识库里做混合检索，返回与问题最相关的片段",
        args={"query": "检索词，尽量保留原问题里的关键名词", "top_k": "返回片段数，默认 4"},
        run=run,
        max_retries=1,
    )


# -------------------------------------------------------------------- stats


def make_stats_tool(store: KnowledgeStore) -> Tool:
    def run() -> ToolResult:
        started = time.perf_counter()
        stats = store.stats()
        docs = store.list_documents()
        payload = {
            "documents": stats.get("documents", 0),
            "chunks": stats.get("chunks", 0),
            "characters": stats.get("characters", 0),
            "embedding": stats.get("embedding", "-"),
            "titles": [d.title for d in docs][:10],
        }
        elapsed = int((time.perf_counter() - started) * 1000)
        return ToolResult(
            summary=f"{payload['documents']} 篇文档 / {payload['chunks']} 个片段 / 向量 {payload['embedding']}",
            payload=payload,
            elapsed_ms=elapsed,
        )

    return Tool(
        name="doc_stats",
        description="查看知识库规模：文档数、片段数、当前向量方式、文档标题",
        args={},
        run=run,
        max_retries=1,
    )


# ------------------------------------------------------------------- sources


def make_sources_tool(store: KnowledgeStore) -> Tool:
    def run(limit: int = 10) -> ToolResult:
        started = time.perf_counter()
        docs = store.list_documents()[: max(1, min(int(limit or 10), 20))]
        items = [
            {"id": d.id, "title": d.title, "source": d.source, "chunks": d.chunk_count}
            for d in docs
        ]
        elapsed = int((time.perf_counter() - started) * 1000)
        return ToolResult(summary=f"列出 {len(items)} 篇文档",
                          payload={"items": items}, elapsed_ms=elapsed)

    return Tool(
        name="list_sources",
        description="列出知识库里有哪些文档及其来源",
        args={"limit": "最多返回几篇，默认 10"},
        run=run,
        max_retries=1,
    )


def make_save_note_tool(save_callback: Callable[[str], str]) -> Tool:
    """写工具：保存一条知识库笔记，必须人工确认后才能执行。

    回调返回笔记 id。把幂等键放在回调实现里（内容 + task + workspace 的哈希），
    即使进程在「工具已执行、步骤状态还没落库」之间崩溃，恢复后也不会写两条。
    """
    def run(content: str = "") -> ToolResult:
        started = time.perf_counter()
        text = (content or "").strip()
        if not text:
            raise ToolError("笔记内容为空")
        if len(text) > 1000:
            raise ToolError("笔记内容超过 1000 字")
        note_id = save_callback(text)
        return ToolResult(
            summary=f"已保存笔记 {note_id}",
            payload={"note_id": note_id, "chars": len(text)},
            elapsed_ms=int((time.perf_counter() - started) * 1000),
        )

    return Tool(
        name="save_note",
        description="把一段内容保存为知识库笔记（写操作，执行前需要人工确认）",
        args={"content": "要保存的笔记内容，最多 1000 字"},
        run=run,
        requires_approval=True,
        max_retries=0,
    )


def make_list_notes_tool(list_callback: Callable[[], List[Dict[str, Any]]]) -> Tool:
    """只读工具：查看已保存的笔记，可按关键词过滤，作为后续任务上下文。"""
    def run(limit: int = 20, query: str = "") -> ToolResult:
        started = time.perf_counter()
        keyword = str(query or "").strip().lower()
        notes = list_callback()
        if keyword:
            notes = [n for n in notes if keyword in str(n.get("content", "")).lower()]
        matched = len(notes)
        notes = notes[: max(1, min(int(limit or 20), 50))]
        items = [
            {
                "id": note.get("id", ""),
                "content": note.get("content", ""),
                "task_id": note.get("task_id", ""),
                "created_at": note.get("created_at", 0),
            }
            for note in notes
        ]
        elapsed = int((time.perf_counter() - started) * 1000)
        summary = (
            f"共 {matched} 条笔记"
            if not keyword
            else f"匹配 {matched} 条笔记"
        )
        return ToolResult(
            summary=summary,
            payload={"items": items, "total": matched},
            elapsed_ms=elapsed,
        )

    return Tool(
        name="list_notes",
        description="列出已保存的知识库笔记（只读），可按关键词过滤，用于回顾之前任务写入的内容",
        args={
            "limit": "最多返回几条，默认 20（上限 50）",
            "query": "可选：按笔记内容关键词过滤",
        },
        run=run,
        max_retries=1,
        optional_args=("limit", "query"),
    )


def make_list_tasks_tool(
    list_callback: Callable[..., List[Dict[str, Any]]],
    count_callback: Optional[Callable[..., int]] = None,
) -> Tool:
    """只读工具：查看持久任务历史，支持状态与关键词过滤（不触发执行）。"""
    allowed = {"running", "awaiting_approval", "completed", "cancelled", "failed"}

    def run(limit: int = 10, status: str = "", query: str = "") -> ToolResult:
        started = time.perf_counter()
        size = max(1, min(int(limit or 10), 50))
        state = str(status or "").strip()
        keyword = str(query or "").strip()
        if state and state not in allowed:
            raise ToolError("status 只能是 running / awaiting_approval / completed / cancelled / failed")
        tasks = list_callback(limit=size, status=state, query=keyword)
        total = (
            int(count_callback(state, keyword))
            if count_callback is not None
            else len(tasks)
        )
        items = [
            {
                "task_id": task.get("task_id", ""),
                "status": task.get("status", ""),
                "question": task.get("question", ""),
                "done_steps": int(task.get("done_steps", 0) or 0),
                "total_steps": int(task.get("total_steps", 0) or 0),
                "pending_tool": task.get("pending_tool", ""),
                "updated_at": task.get("updated_at", 0),
            }
            for task in tasks
        ]
        elapsed = int((time.perf_counter() - started) * 1000)
        return ToolResult(
            summary=f"共 {total} 个任务，返回 {len(items)} 条",
            payload={"items": items, "total": total},
            elapsed_ms=elapsed,
        )

    return Tool(
        name="list_tasks",
        description="只读列出持久任务历史（最近优先），可按状态或问题关键词过滤",
        args={
            "limit": "最多返回几条，默认 10（上限 50）",
            "status": "可选：按状态过滤",
            "query": "可选：按任务问题关键词过滤",
        },
        run=run,
        max_retries=1,
        optional_args=("limit", "status", "query"),
    )


def build_registry(store: KnowledgeStore) -> Dict[str, Tool]:
    tools: Sequence[Tool] = (
        make_search_tool(store),
        make_stats_tool(store),
        make_sources_tool(store),
        Tool(
            name="calc",
            description="计算算式，用于百分比、求和、差值这类问题",
            args={"expression": "只含数字和 + - * / % ** 的表达式"},
            run=calc,
            max_retries=1,
        ),
    )
    return {tool.name: tool for tool in tools}


def describe(tools: Dict[str, Tool]) -> str:
    lines = []
    for tool in tools.values():
        args = ", ".join(f"{k}: {v}" for k, v in tool.args.items()) or "无参数"
        lines.append(f"- {tool.name}（{args}）：{tool.description}")
    return "\n".join(lines)


def run_tool(tools: Dict[str, Tool], name: str, args: Dict[str, Any]) -> ToolResult:
    tool = tools.get(name)
    if tool is None:
        raise ToolError(f"没有名为 {name} 的工具")
    try:
        return tool.run(**args)
    except TypeError as exc:
        raise ToolError(f"参数不匹配：{exc}") from exc
