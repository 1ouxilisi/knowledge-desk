"""Agent planning evaluation.

Two numbers, and they are different questions:

* **tool accuracy** — did the planner pick the tool the question needs?
* **execution success** — did the chosen tool actually produce a result?

A plan can be right and its execution wrong (``320 的 15%`` routes to ``calc``
correctly, but ``320  15%`` is not a parseable expression). Reporting only one
number hides that, so both are printed per case.

Usage:
    python3 tools/eval_agent.py                 # rule planner
    python3 tools/eval_agent.py --verbose       # plus every miss
    python3 tools/eval_agent.py --planner llm   # needs RAG_API_KEY
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent import loop as agent_loop  # noqa: E402
from app.agent.planner import llm_plan, rule_plan  # noqa: E402
from app.agent.tools import build_registry  # noqa: E402
from app.main import provider, store  # noqa: E402

DATA = Path(__file__).resolve().parents[1] / "data" / "agent_eval.json"


def load_cases() -> List[Dict[str, Any]]:
    return json.loads(DATA.read_text(encoding="utf-8"))


def plan_for(name: str, question: str, tools) -> List[Any]:
    if name == "llm":
        return llm_plan(provider, question, tools) or []
    return rule_plan(question)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--planner", choices=["rule", "llm", "both"], default="rule")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    planners = ["rule", "llm"] if args.planner == "both" else [args.planner]
    tools = build_registry(store)
    cases = load_cases()

    for planner_name in planners:
        if planner_name == "llm" and not getattr(provider, "can_plan", False):
            print(f"\n[{planner_name}] 跳过：当前 provider 是 {provider.name}，没有 chat 能力")
            continue

        rows: List[Dict[str, Any]] = []
        for case in cases:
            steps = plan_for(planner_name, case["question"], tools)
            first = steps[0].tool if steps else "-"
            picked_right = first in case["expect"]

            run = agent_loop.run(store, provider, case["question"])
            executed = bool(run.traces) and run.traces[0].ok

            rows.append(
                {
                    "id": case["id"],
                    "kind": case["kind"],
                    "question": case["question"],
                    "expect": "/".join(case["expect"]),
                    "picked": first,
                    "ok": picked_right,
                    "executed": executed,
                    "stopped": run.stopped,
                }
            )

        total = len(rows)
        correct = sum(1 for r in rows if r["ok"])
        executed_n = sum(1 for r in rows if r["executed"])

        by_kind: Dict[str, Counter] = defaultdict(Counter)
        for r in rows:
            by_kind[r["kind"]]["total"] += 1
            by_kind[r["kind"]]["ok"] += int(r["ok"])

        print(f"\n=== 规划器：{planner_name} ===")
        print(f"{'id':<5}{'类型':<10}{'期望':<18}{'实选':<18}{'选对':<6}{'执行':<6}{'收尾'}")
        for r in rows:
            print(
                f"{r['id']:<5}{r['kind']:<10}{r['expect']:<18}{r['picked']:<18}"
                f"{'✓' if r['ok'] else '✗':<6}{'✓' if r['executed'] else '✗':<6}{r['stopped']}"
            )

        print(
            f"\n工具选择准确率：{correct}/{total} = {correct / total:.3f}"
            f"　执行成功：{executed_n}/{total} = {executed_n / total:.3f}"
        )
        for kind in ["stats", "sources", "calc", "search", "english"]:
            counter = by_kind.get(kind)
            if counter:
                print(f"  {kind:<8}{counter['ok']}/{counter['total']}")

        if args.verbose:
            misses = [r for r in rows if not r["ok"]]
            if misses:
                print("\n--- 选错的 case ---")
                for r in misses:
                    print(f"{r['id']} {r['question']}\n    期望 {r['expect']}，实选 {r['picked']}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
