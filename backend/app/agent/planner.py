"""Task planning: turn a question into an ordered list of tool calls.

Two planners, same output shape.

* ``llm_plan`` asks the model to emit JSON. It is the good path: the model can
  tell "which documents do you have" (list_sources) from "what does the doc say
  about chunking" (search_knowledge).
* ``rule_plan`` is the fallback and the default when there is no API key. It is
  deliberately dumb — keyword routing, one step — because a wrong multi-step
  plan is worse than an honest single search.

A plan is capped at ``MAX_STEPS``. Anything longer is a sign the model is
stalling, and a stalled plan costs latency without adding evidence.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .tools import Tool, describe

MAX_STEPS = 3


@dataclass
class Step:
    tool: str
    args: Dict[str, Any] = field(default_factory=dict)
    why: str = ""


_STATS_PATTERN = re.compile(r"(多少|几)\s*(个|篇|条|段|块|文档|片段|资料|内容)|规模|统计|知识库多大|有多大")
# Matching a *shape* ("有什么 X" / "从哪来") generalises better than listing
# sentences. The eval set in data/agent_eval.json is what caught this: "知识库里
# 都有什么资料" and "这些内容都是从哪来的" both missed a literal-substring list.
_SOURCE_PATTERN = re.compile(
    r"(有哪些|有什么|哪些|什么)\s*(资料|文档|内容|东西)"
    r"|列出|目录|清单|来源|哪来|从哪"
)
_CALC_HINTS = ("算一下", "计算", "百分比", "占比", "乘以", "除以", "加", "减", "多少倍")
_CALC_PATTERN = re.compile(r"[-+*/%^×÷]|(\d+\s*[%％])")
_NOTE_PATTERN = re.compile(
    r"^(?:请|帮我)?\s*(?:记一条笔记|记个笔记|保存一条笔记|保存笔记|写入笔记|存成笔记)"
    r"\s*[：:，,\s]*(.*)$"
)
_NOTES_LIST_PATTERN = re.compile(
    r"(?:有哪些|有什么|列出|查看|看看|显示|回顾|多少|几条).{0,8}笔记"
    r"|笔记.{0,6}(?:有哪些|有什么|列表|清单|几条|多少|内容)"
)


def _looks_like_math(question: str) -> bool:
    if any(hint in question for hint in _CALC_HINTS) and re.search(r"\d", question):
        return True
    return bool(_CALC_PATTERN.search(question)) and bool(re.search(r"\d", question))


def rule_plan(question: str) -> List[Step]:
    """Keyword routing. One step only — see the module docstring."""
    text = question.strip()
    note_match = _NOTE_PATTERN.match(text)
    if note_match:
        content = (note_match.group(1).strip() or text)[:1000]
        return [Step(tool="save_note", args={"content": content}, why="用户要求保存笔记")]
    if _NOTES_LIST_PATTERN.search(text):
        return [Step(tool="list_notes", args={"limit": 20}, why="用户想查看已保存的笔记")]
    if _SOURCE_PATTERN.search(text):
        return [Step(tool="list_sources", args={"limit": 10}, why="问题在问有哪些文档")]
    if _STATS_PATTERN.search(text):
        return [Step(tool="doc_stats", args={}, why="问题在问知识库规模")]
    if _looks_like_math(text):
        expression = re.sub(r"[^\d+\-*/%^().（）×÷\s]", "", text).strip()
        # Only route to calc when an operator actually survived the strip.
        # "20 条里有 6 条" strips to "20  6" — that is not a computable
        # expression, and guessing at it would produce a confidently wrong
        # number, which is worse than not answering.
        if expression and re.search(r"[+\-*/%^×÷]", expression):
            return [Step(tool="calc", args={"expression": expression}, why="问题需要算术")]
    return [Step(tool="search_knowledge", args={"query": text, "top_k": 4}, why="默认走知识库检索")]


PLAN_PROMPT = """你是一个任务规划器。根据用户问题，从下面的工具里选 1 到 {max_steps} 个，按执行顺序输出计划。

工具：
{tools}

要求：
1. 只输出 JSON，不要任何解释或代码块标记。
2. 格式：{{"steps":[{{"tool":"工具名","args":{{...}},"why":"一句话理由"}}]}}
3. 如果一个问题只需要查资料，就只用 search_knowledge 一次。
4. 问文档数量或规模用 doc_stats；问有哪些文档用 list_sources；需要算数用 calc。
5. 只有用户明确要求保存、记录一段内容时才用 save_note；它是写操作，会停下来等人工确认。
6. 用户要查看、列出或回顾已保存的笔记时，用 list_notes（只读）。
7. args 必须符合工具签名，不要编造参数名。

用户问题：{question}
"""


def _extract_json(text: str) -> Optional[dict]:
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None


def llm_plan(provider, question: str, tools: Dict[str, Tool]) -> Optional[List[Step]]:
    """Ask the model for a plan. Returns None when the provider cannot chat."""
    chat = getattr(provider, "chat", None)
    if chat is None:
        return None
    prompt = PLAN_PROMPT.format(max_steps=MAX_STEPS, tools=describe(tools), question=question)
    try:
        raw = chat(
            [
                {"role": "system", "content": "你只输出 JSON，不写解释。"},
                {"role": "user", "content": prompt},
            ],
            temperature=0.0,
        )
    except Exception:
        return None
    data = _extract_json(raw or "")
    if not data or not isinstance(data.get("steps"), list):
        return None
    steps: List[Step] = []
    for item in data["steps"][:MAX_STEPS]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("tool", "")).strip()
        if name not in tools:
            continue
        args = item.get("args") if isinstance(item.get("args"), dict) else {}
        steps.append(Step(tool=name, args=args, why=str(item.get("why", ""))[:80]))
    return steps or None


def plan(provider, question: str, tools: Dict[str, Tool]) -> tuple[List[Step], str]:
    """Return (steps, planner_name)."""
    if getattr(provider, "can_plan", False):
        steps = llm_plan(provider, question, tools)
        if steps:
            return steps, "llm"
    return rule_plan(question), "rule"
