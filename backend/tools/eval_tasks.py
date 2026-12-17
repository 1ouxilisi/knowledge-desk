"""Durable Agent task reliability evaluation.

Runs a deterministic suite against the real SQLite-backed runtime (offline
MockProvider, temporary databases) and reports pass rate plus per-case latency:

* approval gate: write stays pending until approved, rejection writes nothing
* resume: a restarted process does not re-run completed steps
* crash recovery: a write interrupted mid-flight is resumed exactly once
* retry: transient read-tool failures and failed generation recover
* idempotency: duplicate request_id and duplicate note content do not duplicate work
* cooperative cancel: cancellation stops before the next step
* memory loop: approved notes are readable by a later task
* cleanup: terminal tasks can be deleted while notes survive

Usage:
    python3 tools/eval_tasks.py [--verbose]
"""

from __future__ import annotations

import argparse
import json
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent import runtime as runtime_mod  # noqa: E402
from app.agent.planner import Step  # noqa: E402
from app.agent.runtime import AgentTaskStore, TaskRuntime  # noqa: E402
from app.db import Database  # noqa: E402
from app.rag.llm import MockProvider  # noqa: E402
from app.store import KnowledgeStore  # noqa: E402
from unittest.mock import patch  # noqa: E402


class Env:
    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="kd-eval-tasks-"))
        self.db = Database(self.dir / "tasks.db")
        self.store = AgentTaskStore(self.db)
        self.kb = KnowledgeStore()
        self.kb.add_document(
            "测试制度",
            "混合检索由向量与词法两路打分相加。重排只对候选集做二次排序。",
        )
        self.runtime = TaskRuntime(self.store, MockProvider())

    def close(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)


def run_case(fn: Callable[[Env], None]) -> tuple[bool, str]:
    env = Env()
    try:
        fn(env)
        return True, ""
    except Exception as exc:  # noqa: BLE001 - report the failure, keep evaluating
        return False, f"{type(exc).__name__}: {exc}"
    finally:
        env.close()


def case_read_only_complete(env: Env) -> None:
    task = env.runtime.create(env.kb, "知识库里有多少个片段")
    assert task["status"] == "completed", task
    assert task["steps"][0]["tool"] == "doc_stats"
    assert "片段" in task["answer"]
    assert env.store.get(task["task_id"])["status"] == "completed"


def case_approval_gate(env: Env) -> None:
    task = env.runtime.create(env.kb, "记一条笔记：保留证据优先")
    assert task["status"] == "awaiting_approval", task
    assert task["pending"]["tool"] == "save_note"
    assert env.store.list_notes("") == []
    done = env.runtime.approve(task["task_id"], env.kb, approved=True)
    assert done["status"] == "completed"
    assert len(env.store.list_notes("")) == 1


def case_reject_no_write(env: Env) -> None:
    task = env.runtime.create(env.kb, "记一条笔记：不该写入")
    cancelled = env.runtime.approve(task["task_id"], env.kb, approved=False)
    assert cancelled["status"] == "cancelled"
    assert cancelled["stopped"] == "approval_rejected"
    assert env.store.list_notes("") == []


def case_resume_after_restart(env: Env) -> None:
    calls: List[str] = []
    steps = [
        Step(tool="calc", args={"expression": "1+1"}, why="先算"),
        Step(tool="save_note", args={"content": "结论是 2"}, why="再记"),
    ]
    original = runtime_mod.run_tool

    def counted(tools, name, args):
        calls.append(name)
        return original(tools, name, args)

    with patch.object(runtime_mod, "plan", return_value=(steps, "rule")), patch.object(
        runtime_mod, "run_tool", side_effect=counted
    ):
        task = env.runtime.create(env.kb, "先算再记")
    assert task["status"] == "awaiting_approval"
    restarted = TaskRuntime(AgentTaskStore(env.db), MockProvider())
    with patch.object(runtime_mod, "run_tool", side_effect=counted):
        done = restarted.approve(task["task_id"], env.kb, approved=True)
    assert done["status"] == "completed"
    assert calls == ["calc", "save_note"], calls
    assert done["steps"][0]["attempts"] == 1


def case_crash_mid_write(env: Env) -> None:
    task = env.runtime.create(env.kb, "记一条笔记：崩溃恢复后只写一次")
    task_id = task["task_id"]
    env.db.execute("UPDATE agent_tasks SET status='running' WHERE id=?", (task_id,))
    env.db.execute(
        "UPDATE agent_steps SET status='running', approved=1, attempts=1 WHERE task_id=?",
        (task_id,),
    )
    restarted = TaskRuntime(AgentTaskStore(env.db), MockProvider())
    done = restarted.resume(task_id, env.kb)
    assert done["status"] == "completed"
    assert len(env.store.list_notes("")) == 1


def case_transient_retry(env: Env) -> None:
    attempts = {"n": 0}
    original = runtime_mod.run_tool

    def flaky(tools, name, args):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("transient embedding failure")
        return original(tools, name, args)

    with patch.object(runtime_mod, "run_tool", side_effect=flaky):
        task = env.runtime.create(env.kb, "混合检索权重怎么定")
    assert task["status"] == "completed"
    assert task["steps"][0]["attempts"] == 2


def case_repeat_plan_guard(env: Env) -> None:
    repeated = [
        Step(tool="calc", args={"expression": "1+1"}, why="第一次"),
        Step(tool="calc", args={"expression": "1+1"}, why="重复"),
    ]
    with patch.object(runtime_mod, "plan", return_value=(repeated, "rule")):
        task = env.runtime.create(env.kb, "重复计划")
    assert task["stopped"] == "repeat"
    assert task["steps"][1]["status"] == "failed"
    assert "重复" in task["steps"][1]["summary"]


def case_request_id_idempotent(env: Env) -> None:
    rid = "eval-request-1"
    one = env.runtime.create(env.kb, "知识库里有多少个片段", request_id=rid)
    two = env.runtime.create(env.kb, "知识库里有多少个片段", request_id=rid)
    assert one["task_id"] == two["task_id"]
    assert env.db.query_one("SELECT COUNT(*) AS n FROM agent_tasks")["n"] == 1


def case_cancel_mid_run(env: Env) -> None:
    steps = [
        Step(tool="calc", args={"expression": "2+2"}, why="先算"),
        Step(tool="doc_stats", args={}, why="再统计"),
    ]
    created: Dict[str, str] = {}
    original_create = env.store.create
    calls: List[str] = []
    original = runtime_mod.run_tool

    def capture_create(task_id, *args, **kwargs):
        created["task_id"] = task_id
        return original_create(task_id, *args, **kwargs)

    def cancel_mid(tools, name, args):
        calls.append(name)
        if name == "calc":
            env.runtime.cancel(created["task_id"])
        return original(tools, name, args)

    env.store.create = capture_create  # type: ignore[method-assign]
    with patch.object(runtime_mod, "plan", return_value=(steps, "rule")), patch.object(
        runtime_mod, "run_tool", side_effect=cancel_mid
    ):
        task = env.runtime.create(env.kb, "运行中取消")
    assert calls == ["calc"]
    assert task["status"] == "cancelled"


def case_retry_failed_generation(env: Env) -> None:
    calls = {"generate": 0}

    class FlakyProvider(MockProvider):
        def generate(self, question, contexts):
            calls["generate"] += 1
            if calls["generate"] == 1:
                raise RuntimeError("temporary provider outage")
            return super().generate(question, contexts)

    runtime = TaskRuntime(env.store, FlakyProvider())
    task = runtime.create(env.kb, "知识库里有多少个片段")
    assert task["status"] == "failed"
    retried = runtime.retry(task["task_id"], env.kb)
    assert retried["status"] == "completed"
    assert retried["steps"][0]["attempts"] == 1


def case_note_memory_loop(env: Env) -> None:
    saved = env.runtime.create(env.kb, "记一条笔记：混合检索的权重是 0.6 和 0.4")
    assert env.runtime.approve(saved["task_id"], env.kb, approved=True)["status"] == "completed"
    listed = env.runtime.create(env.kb, "查看已保存的笔记")
    assert listed["status"] == "completed"
    assert listed["steps"][0]["tool"] == "list_notes"
    assert "0.6 和 0.4" in listed["answer"]


def case_delete_keeps_notes(env: Env) -> None:
    task = env.runtime.create(env.kb, "记一条笔记：删除任务后保留笔记")
    task_id = task["task_id"]
    assert env.runtime.approve(task_id, env.kb, approved=True)["status"] == "completed"
    assert env.runtime.delete(task_id)["deleted"] == task_id
    assert env.store.get(task_id) is None
    assert len(env.store.list_notes("")) == 1


CASES: List[tuple[str, Callable[[Env], None]]] = [
    ("read_only_complete", case_read_only_complete),
    ("approval_gate", case_approval_gate),
    ("reject_no_write", case_reject_no_write),
    ("resume_after_restart", case_resume_after_restart),
    ("crash_mid_write", case_crash_mid_write),
    ("transient_retry", case_transient_retry),
    ("repeat_plan_guard", case_repeat_plan_guard),
    ("request_id_idempotent", case_request_id_idempotent),
    ("cancel_mid_run", case_cancel_mid_run),
    ("retry_failed_generation", case_retry_failed_generation),
    ("note_memory_loop", case_note_memory_loop),
    ("delete_keeps_notes", case_delete_keeps_notes),
]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    rows: List[Dict[str, Any]] = []
    for name, fn in CASES:
        started = time.perf_counter()
        ok, error = run_case(fn)
        elapsed = (time.perf_counter() - started) * 1000
        rows.append({"case": name, "ok": ok, "ms": round(elapsed, 1), "error": error})

    if args.json:
        print(json.dumps({"cases": rows}, ensure_ascii=False, indent=2))
    else:
        print(f"{'case':<28}{'结果':<6}{'耗时'}")
        for row in rows:
            print(f"{row['case']:<28}{'✓' if row['ok'] else '✗':<6}{row['ms']:.0f}ms")
            if args.verbose and row["error"]:
                print(f"    {row['error']}")
        passed = sum(1 for row in rows if row["ok"])
        times = [row["ms"] for row in rows]
        print(
            f"\n通过率：{passed}/{len(rows)} = {passed / len(rows):.3f}"
            f"　P50 {statistics.median(times):.0f}ms　"
            f"P95 {sorted(times)[min(len(times) - 1, int(round(0.95 * (len(times) - 1))))]:.0f}ms"
        )
    return 0 if all(row["ok"] for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
