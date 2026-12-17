"""Render a durable task as a human-readable Markdown audit report.

The task detail API is JSON for machines; this renderer is for the human who
needs to attach evidence to a ticket, review an approval, or archive what the
agent did. It contains no secrets: only fields already returned by the task API.
"""

from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

_EVENT_LABEL = {
    "created": "创建",
    "awaiting_approval": "等待审批",
    "approved": "人工批准",
    "rejected": "人工拒绝",
    "cancelled": "取消",
    "retry": "重试",
    "resumed": "恢复",
    "completed": "完成",
    "failed": "失败",
}


def _when(seconds: Any) -> str:
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return "—"
    return datetime.fromtimestamp(value, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _cell(value: Any, limit: int = 240) -> str:
    text = str(value if value is not None else "")
    text = text.replace("\\", "\\\\").replace("|", "\\|")
    text = text.replace("\r", " ").replace("\n", " ").strip()
    if len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text or "—"


def _approval_label(step: Dict[str, Any]) -> str:
    approved = step.get("approved")
    if approved is True:
        return "已批准"
    if approved is False:
        return "已拒绝"
    if step.get("status") == "awaiting_approval":
        return "待审批"
    return "—"


def _quote(text: str) -> List[str]:
    lines = (text or "").splitlines() or [""]
    return [f"> {line}".rstrip() for line in lines]


def _chain_summary(task: Dict[str, Any]) -> str:
    chain = task.get("audit_chain")
    if not isinstance(chain, dict):
        return "未校验"
    if chain.get("valid"):
        text = f"通过（{int(chain.get('count', 0))} 条事件）"
    else:
        broken = chain.get("broken_at")
        reason = chain.get("reason") or "未知原因"
        text = f"失败（第 {broken} 条，{reason}）"
    anchor = chain.get("anchor")
    if isinstance(anchor, dict) and anchor.get("enabled"):
        if anchor.get("valid") is True:
            text += " · 已锚定"
        elif anchor.get("valid") is False:
            text += f" · 锚定失败（{anchor.get('reason') or 'anchor mismatch'}）"
        else:
            text += " · 未锚定"
    return text


def render_task_report(task: Dict[str, Any], generated_at: Optional[float] = None) -> str:
    """Return a self-contained Markdown report for one task."""
    now = generated_at if generated_at is not None else datetime.now(timezone.utc).timestamp()
    steps = task.get("steps") or []
    events = task.get("events") or []
    contexts = task.get("contexts") or []

    lines: List[str] = [
        "# Knowledge Desk 任务审计报告",
        "",
        f"- 任务 ID：`{task.get('task_id', '')}`",
        f"- 工作区：`{task.get('workspace', '') or 'default'}`",
        f"- 请求幂等键：`{task.get('request_id', '') or '—'}`",
        f"- 重跑自：`{task.get('rerun_of', '') or '—'}`",
        "- 重跑子任务：{children}".format(
            children=", ".join(
                f"`{child.get('task_id', '')}` ({child.get('status', '') or '—'})"
                for child in (task.get("rerun_children") or [])
            ) or "—"
        ),
        f"- 规划器：{task.get('planner', '') or '—'}",
        f"- 状态：{task.get('status', '') or '—'}",
        f"- 停止原因：{task.get('stopped', '') or '—'}",
        f"- 创建时间：{_when(task.get('created_at'))}",
        f"- 更新时间：{_when(task.get('updated_at'))}",
        f"- 拒答：{'是' if task.get('refused') else '否'}",
        f"- 审计链校验：{_chain_summary(task)}",
        f"- 错误：{task.get('error', '') or '—'}",
        f"- 报告生成时间：{_when(now)}",
        "",
        "## 问题",
        "",
        str(task.get("question", "") or "—"),
        "",
        "## 结论",
        "",
        str(task.get("answer", "") or "（暂无答案）"),
        "",
        "## 步骤",
        "",
    ]

    if steps:
        lines.extend([
            "| # | 工具 | 状态 | 尝试 | 耗时(ms) | 审批 | 审批人 | 审批意见 | 摘要 |",
            "|---:|---|---|---:|---:|---|---|---|---|",
        ])
        for step in steps:
            lines.append(
                "| {idx} | `{tool}` | {status} | {attempts} | {elapsed} | {approval} | {approver} | {note} | {summary} |".format(
                    idx=int(step.get("index", 0)),
                    tool=_cell(step.get("tool", ""), 60),
                    status=_cell(step.get("status", ""), 40),
                    attempts=int(step.get("attempts", 0) or 0),
                    elapsed=int(step.get("elapsed_ms", 0) or 0),
                    approval=_approval_label(step),
                    approver=_cell(step.get("approver", ""), 80),
                    note=_cell(step.get("approval_note", ""), 160),
                    summary=_cell(step.get("summary", ""), 160),
                )
            )
        lines.extend(["", "### 步骤详情", ""])
        for step in steps:
            args = step.get("args") or {}
            lines.extend([
                f"#### 步骤 {int(step.get('index', 0))} · `{step.get('tool', '')}`",
                "",
                f"- 用途：{_cell(step.get('why', ''), 300)}",
                f"- 参数：`{_cell(args, 500)}`",
                f"- 审批：{_approval_label(step)}",
                f"- 审批人：{step.get('approver', '') or '—'}",
                f"- 审批意见：{step.get('approval_note', '') or '—'}",
                f"- 错误：{step.get('error', '') or '—'}",
                "",
            ])
    else:
        lines.extend(["（没有执行步骤）", ""])

    lines.extend(["## 证据", ""])
    if contexts:
        for index, context in enumerate(contexts, start=1):
            title = context.get("title") or "资料"
            score = context.get("score")
            suffix = f"（score={score}）" if score is not None else ""
            lines.extend([
                f"### {index}. {title}{suffix}",
                "",
                *_quote(str(context.get("text", "") or "")),
                "",
            ])
    else:
        lines.extend(["（没有召回证据）", ""])

    lines.extend(["## 审计时间线", ""])
    if events:
        lines.extend(["| 时间 | 事件 | 详情 | 事件哈希 |", "|---|---|---|---|"])
        for event in events:
            name = str(event.get("event", "") or "")
            lines.append(
                "| {at} | {event} | {detail} | `{hash}` |".format(
                    at=_when(event.get("at")),
                    event=_cell(_EVENT_LABEL.get(name, name), 40),
                    detail=_cell(event.get("detail", ""), 400),
                    hash=str(event.get("hash", "") or "")[:12] or "—",
                )
            )
    else:
        lines.append("（没有审计事件）")
    lines.append("")
    return "\n".join(lines)


def render_audit_overview_report(
    overview: Dict[str, Any], generated_at: Optional[float] = None
) -> str:
    """Render the workspace-wide audit health check as a Markdown record."""
    now = generated_at if generated_at is not None else datetime.now(timezone.utc).timestamp()
    anchor = overview.get("anchor") or {}
    issues = overview.get("issues") or []
    enabled = bool(anchor.get("enabled"))
    if enabled:
        anchor_line = (
            f"已启用 · 已锚定 {int(anchor.get('anchored', 0) or 0)} · "
            f"未锚定 {int(anchor.get('missing', 0) or 0)} · "
            f"锚定异常 {int(anchor.get('broken', 0) or 0)}"
        )
    else:
        anchor_line = "未启用"
    lines: List[str] = [
        "# Knowledge Desk 任务审计体检报告",
        "",
        f"- 工作区：`{overview.get('workspace', '') or 'default'}`",
        f"- 检查时间：{_when(overview.get('checked_at'))}",
        f"- 报告生成时间：{_when(now)}",
        f"- 总体结论：**{'通过' if overview.get('healthy') else '存在异常'}**",
        f"- 任务总数：{int(overview.get('tasks', 0) or 0)}",
        f"- 事件总数：{int(overview.get('events', 0) or 0)}",
        f"- 哈希链通过：{int(overview.get('passed', 0) or 0)} / {int(overview.get('tasks', 0) or 0)}",
        f"- 哈希链异常：{int(overview.get('broken', 0) or 0)}",
        f"- HMAC 锚定：{anchor_line}",
        "",
        "## 异常明细",
        "",
    ]
    if issues:
        lines.extend([
            "| 任务 ID | 状态 | 问题类型 | 原因 | 断点 | 问题 |",
            "|---|---|---|---|---|---|",
        ])
        for issue in issues:
            kind = "锚定" if issue.get("kind") == "anchor" else "哈希链"
            broken_at = issue.get("broken_at")
            position = "—" if broken_at is None else f"第 {int(broken_at) + 1} 条"
            lines.append(
                "| `{task_id}` | {status} | {kind} | {reason} | {position} | {question} |".format(
                    task_id=_cell(issue.get("task_id", ""), 80),
                    status=_cell(issue.get("status", ""), 40),
                    kind=kind,
                    reason=_cell(issue.get("reason", ""), 80),
                    position=position,
                    question=_cell(issue.get("question", ""), 240),
                )
            )
        if overview.get("truncated"):
            lines.extend(["", "（仅列出前 20 条异常任务）"])
    else:
        lines.append("未发现异常任务。")
    lines.append("")
    return "\n".join(lines)


_CSV_COLUMNS = [
    "task_id",
    "workspace",
    "status",
    "question",
    "planner",
    "steps_done",
    "steps_total",
    "pending_tool",
    "rerun_of",
    "created_at",
    "updated_at",
    "answer",
]


def _csv_safe(value: Any) -> str:
    """Keep spreadsheet cells as text even if they start like a formula."""
    text = str(value if value is not None else "").replace("\r\n", "\n").replace("\r", "\n")
    if text[:1] in {"=", "+", "-", "@", "\t"}:
        return "'" + text
    return text


def render_tasks_csv(items: List[Dict[str, Any]]) -> str:
    """Render filtered task summaries as spreadsheet-friendly UTF-8 CSV text."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(_CSV_COLUMNS)
    for item in items:
        writer.writerow([
            _csv_safe(item.get("task_id", "")),
            _csv_safe(item.get("workspace", "")),
            _csv_safe(item.get("status", "")),
            _csv_safe(item.get("question", "")),
            _csv_safe(item.get("planner", "")),
            int(item.get("done_steps", 0) or 0),
            int(item.get("total_steps", 0) or 0),
            _csv_safe(item.get("pending_tool", "")),
            _csv_safe(item.get("rerun_of", "")),
            _csv_safe(_when(item.get("created_at"))),
            _csv_safe(_when(item.get("updated_at"))),
            _csv_safe(item.get("answer", "")),
        ])
    return buffer.getvalue()


_NOTE_CSV_COLUMNS = [
    "note_id",
    "workspace",
    "content",
    "source_task_id",
    "source_question",
    "source_status",
    "created_at",
    "updated_at",
]


def render_notes_csv(items: List[Dict[str, Any]]) -> str:
    """Render saved notes (with source task metadata) as safe CSV text."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(_NOTE_CSV_COLUMNS)
    for item in items:
        writer.writerow([
            _csv_safe(item.get("id", "")),
            _csv_safe(item.get("workspace_id", "") or item.get("workspace", "")),
            _csv_safe(item.get("content", "")),
            _csv_safe(item.get("task_id", "")),
            _csv_safe(item.get("source_question", "") or ""),
            _csv_safe(item.get("source_status", "") or ""),
            _csv_safe(_when(item.get("created_at"))),
            _csv_safe(_when(item.get("updated_at") or item.get("created_at"))),
        ])
    return buffer.getvalue()
