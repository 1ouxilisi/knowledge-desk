"""Durable agent tasks: approval gate, resume, retry, and idempotent writes."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from app.agent import runtime as runtime_mod
from app.agent.planner import Step
from app.agent.runtime import (
    AgentTaskStore,
    TaskConflict,
    TaskError,
    TaskRuntime,
    recover_running_tasks,
)
from app.agent.task_report import (
    render_audit_overview_report,
    render_notes_csv,
    render_task_report,
    render_tasks_csv,
)
from app.db import Database
from app.main import app
from app.rag.llm import MockProvider
from app.store import KnowledgeStore


def _runtime(tmp_path):
    db = Database(tmp_path / "tasks.db")
    store = AgentTaskStore(db)
    kb = KnowledgeStore()
    kb.add_document(
        "测试制度",
        "混合检索由向量与词法两路打分相加。重排只对候选集做二次排序。",
    )
    return db, store, kb, TaskRuntime(store, MockProvider())


def test_task_completes_and_persists_answer(tmp_path) -> None:
    db, store, kb, runtime = _runtime(tmp_path)
    task = runtime.create(kb, "知识库里有多少个片段")

    assert task["status"] == "completed"
    assert task["stopped"] == "completed"
    assert task["steps"][0]["tool"] == "doc_stats"
    assert task["steps"][0]["status"] == "done"
    assert "片段" in task["answer"]

    # A second read is from SQLite, not from the in-flight object.
    reloaded = store.get(task["task_id"])
    assert reloaded is not None and reloaded["status"] == "completed"
    assert db.query_one("SELECT COUNT(*) AS n FROM agent_tasks")["n"] == 1


def test_write_tool_pauses_for_approval_then_resumes_once(tmp_path) -> None:
    db, store, kb, runtime = _runtime(tmp_path)
    task = runtime.create(kb, "记一条笔记：保留证据优先")

    assert task["status"] == "awaiting_approval"
    assert task["pending"] is not None
    assert task["pending"]["tool"] == "save_note"
    assert store.list_notes("") == []
    assert db.query_one("SELECT COUNT(*) AS n FROM agent_notes")["n"] == 0

    done = runtime.approve(task["task_id"], kb, approved=True)
    assert done["status"] == "completed"
    assert done["steps"][0]["attempts"] == 1
    assert "已保存笔记" in done["answer"]

    notes = store.list_notes("")
    assert len(notes) == 1
    assert notes[0]["content"] == "保留证据优先"

    with pytest.raises(TaskConflict):
        runtime.approve(task["task_id"], kb, approved=True)


def test_rejection_cancels_without_writing(tmp_path) -> None:
    _db, store, kb, runtime = _runtime(tmp_path)
    task = runtime.create(kb, "记一条笔记：这条不应该被保存")
    cancelled = runtime.approve(task["task_id"], kb, approved=False)

    assert cancelled["status"] == "cancelled"
    assert cancelled["stopped"] == "approval_rejected"
    assert cancelled["steps"][0]["status"] == "rejected"
    assert store.list_notes("") == []


def test_resume_does_not_rerun_completed_step(tmp_path, monkeypatch) -> None:
    db, store, kb, runtime = _runtime(tmp_path)
    monkeypatch.setattr(
        runtime_mod, "plan",
        lambda *_: (
            [
                Step(tool="calc", args={"expression": "1+1"}, why="先算"),
                Step(tool="save_note", args={"content": "结论是 2"}, why="再记"),
            ],
            "rule",
        ),
    )
    calls: list[str] = []
    original_run_tool = runtime_mod.run_tool

    def counted_run(tools, name, args):
        calls.append(name)
        return original_run_tool(tools, name, args)

    monkeypatch.setattr(runtime_mod, "run_tool", counted_run)

    task = runtime.create(kb, "先算 1+1 再记下来")
    assert task["status"] == "awaiting_approval"
    assert calls == ["calc"]
    assert task["steps"][0]["status"] == "done"
    assert task["steps"][0]["attempts"] == 1

    # New store/runtime objects simulate a process restart between sessions.
    restarted_store = AgentTaskStore(db)
    restarted = TaskRuntime(restarted_store, MockProvider())
    done = restarted.approve(task["task_id"], kb, approved=True)
    assert done["status"] == "completed"
    assert calls == ["calc", "save_note"], "已完成的 calc 不能在恢复时重跑"
    assert done["steps"][0]["attempts"] == 1
    assert len(restarted_store.list_notes("")) == 1


def test_transient_error_retries_read_tool_once(tmp_path, monkeypatch) -> None:
    _db, _store, kb, runtime = _runtime(tmp_path)
    original_run_tool = runtime_mod.run_tool
    attempts = {"n": 0}

    def flaky(tools, name, args):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("temporary upstream hiccup")
        return original_run_tool(tools, name, args)

    monkeypatch.setattr(runtime_mod, "run_tool", flaky)

    task = runtime.create(kb, "知识库里有多少个片段")
    assert task["status"] == "completed"
    assert task["steps"][0]["attempts"] == 2
    assert task["steps"][0]["status"] == "done"
    assert "片段" in task["answer"]


def test_note_write_is_idempotent(tmp_path) -> None:
    db, store, _kb, _task_runtime = _runtime(tmp_path)
    first = store.save_note("task-1", "ws", "同一条笔记")
    second = store.save_note("task-1", "ws", "同一条笔记")
    assert first == second
    assert db.query_one("SELECT COUNT(*) AS n FROM agent_notes")["n"] == 1


def test_task_api_approval_and_cancel_flow() -> None:
    client = TestClient(app)
    message = f"记一条笔记：API 审批测试 {time.time_ns()}"
    before_metrics = client.get("/api/metrics").json()["agent_tasks"]

    created = client.post("/api/agent/tasks", json={"message": message})
    assert created.status_code == 200, created.text
    task = created.json()
    assert task["status"] == "awaiting_approval"
    assert task["pending"]["tool"] == "save_note"
    awaiting_metrics = client.get("/api/metrics").json()["agent_tasks"]
    assert awaiting_metrics["awaiting_approval"] == before_metrics["awaiting_approval"] + 1

    fetched = client.get(f"/api/agent/tasks/{task['task_id']}")
    assert fetched.status_code == 200
    assert fetched.json()["status"] == "awaiting_approval"

    approved = client.post(
        f"/api/agent/tasks/{task['task_id']}/approve", json={"approved": True}
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "completed"
    done_metrics = client.get("/api/metrics").json()["agent_tasks"]
    assert done_metrics["completed"] == awaiting_metrics["completed"] + 1
    assert done_metrics["awaiting_approval"] == before_metrics["awaiting_approval"]

    notes = client.get("/api/agent/notes").json()["items"]
    assert any(item["content"] == message.split("：", 1)[1] for item in notes)

    again = client.post(
        f"/api/agent/tasks/{task['task_id']}/approve", json={"approved": True}
    )
    assert again.status_code == 409

    second = client.post("/api/agent/tasks", json={"message": f"{message}-拒绝"}).json()
    rejected = client.post(
        f"/api/agent/tasks/{second['task_id']}/approve", json={"approved": False}
    )
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "cancelled"

    assert client.post("/api/agent/tasks/not-a-task/approve", json={}).status_code == 404
    assert client.get("/api/agent/tasks/not-a-task").status_code == 404
    assert client.post(f"/api/agent/tasks/{task['task_id']}/cancel").status_code == 409

def test_resume_running_task_recovers_after_crash(tmp_path) -> None:
    db, store, kb, runtime = _runtime(tmp_path)
    task = runtime.create(kb, "记一条笔记：崩溃恢复后只写一次")
    task_id = task["task_id"]
    assert task["status"] == "awaiting_approval"
    # Simulate a crash while the approved write tool was running.
    db.execute(
        "UPDATE agent_tasks SET status='running' WHERE id=?", (task_id,)
    )
    db.execute(
        "UPDATE agent_steps SET status='running', approved=1, attempts=1 "
        "WHERE task_id=?", (task_id,)
    )

    restarted = TaskRuntime(AgentTaskStore(db), MockProvider())
    done = restarted.resume(task_id, kb)

    assert done["status"] == "completed"
    assert len(store.list_notes("")) == 1
    assert store.list_notes("")[0]["content"] == "崩溃恢复后只写一次"
    with pytest.raises(TaskConflict):
        restarted.resume(task_id, kb)


def test_task_list_endpoint_returns_recent_tasks() -> None:
    client = TestClient(app)
    message = f"记一条笔记：列表接口测试 {time.time_ns()}"
    created = client.post("/api/agent/tasks", json={"message": message}).json()
    task_id = created["task_id"]

    listing = client.get("/api/agent/tasks", params={"limit": 10})
    assert listing.status_code == 200
    items = listing.json()["items"]
    row = next(item for item in items if item["task_id"] == task_id)
    assert row["question"] == message
    assert row["status"] == "awaiting_approval"
    assert row["total_steps"] == 1
    assert row["done_steps"] == 0
    assert row["pending_tool"] == "save_note"

    assert client.get("/api/agent/tasks", params={"limit": 0}).status_code == 422
    assert client.get("/api/agent/tasks", params={"limit": 101}).status_code == 422
    assert client.get("/api/agent/tasks", params={"status": "bogus"}).status_code == 422

    token = message.split("测试", 1)[1].strip()
    searched = client.get("/api/agent/tasks", params={"q": token}).json()["items"]
    assert [item["task_id"] for item in searched] == [task_id]
    awaiting = client.get(
        "/api/agent/tasks", params={"status": "awaiting_approval", "q": token}
    ).json()["items"]
    assert [item["task_id"] for item in awaiting] == [task_id]
    assert client.get(
        "/api/agent/tasks", params={"status": "cancelled", "q": token}
    ).json()["items"] == []


def test_task_create_is_idempotent_by_request_id() -> None:
    client = TestClient(app)
    rid = f"req-{time.time_ns()}"
    first = client.post(
        "/api/agent/tasks",
        json={"message": "记一条笔记：幂等创建", "request_id": rid},
    )
    assert first.status_code == 200
    one = first.json()
    second = client.post(
        "/api/agent/tasks",
        json={"message": "记一条笔记：幂等创建", "request_id": rid},
    )
    assert second.status_code == 200
    two = second.json()
    assert one["task_id"] == two["task_id"]
    rows = client.get("/api/agent/tasks", params={"limit": 100}).json()["items"]
    assert sum(1 for item in rows if item["task_id"] == one["task_id"]) == 1
    other = client.post(
        "/api/agent/tasks",
        json={"message": "记一条笔记：幂等创建", "request_id": rid + "-2"},
    ).json()
    assert other["task_id"] != one["task_id"]


def test_cancel_while_running_stops_before_next_step(tmp_path, monkeypatch) -> None:
    _db, store, kb, runtime = _runtime(tmp_path)
    monkeypatch.setattr(
        runtime_mod, "plan",
        lambda *_: (
            [
                Step(tool="calc", args={"expression": "2+2"}, why="先算"),
                Step(tool="doc_stats", args={}, why="再统计"),
            ],
            "rule",
        ),
    )
    created: dict[str, str] = {}
    original_create = store.create

    def capture_create(task_id, *args, **kwargs):
        created["task_id"] = task_id
        return original_create(task_id, *args, **kwargs)

    monkeypatch.setattr(store, "create", capture_create)
    calls: list[str] = []
    original_run_tool = runtime_mod.run_tool

    def cancel_mid_run(tools, name, args):
        calls.append(name)
        if name == "calc":
            runtime.cancel(created["task_id"])
        return original_run_tool(tools, name, args)

    monkeypatch.setattr(runtime_mod, "run_tool", cancel_mid_run)

    task = runtime.create(kb, "先算 2+2 再统计")
    assert calls == ["calc"], "取消后不应继续执行后续步骤"
    assert task["status"] == "cancelled"
    assert task["steps"][0]["status"] == "done"
    assert task["steps"][1]["status"] == "pending"


def test_retry_failed_task_only_reruns_failed_generation(tmp_path) -> None:
    db, store, kb, _runtime_obj = _runtime(tmp_path)
    calls = {"generate": 0}

    class FlakyProvider(MockProvider):
        def generate(self, question, contexts):
            calls["generate"] += 1
            if calls["generate"] == 1:
                raise RuntimeError("temporary provider outage")
            return super().generate(question, contexts)

    runtime = TaskRuntime(store, FlakyProvider())
    task = runtime.create(kb, "知识库里有多少个片段")
    assert task["status"] == "failed"
    assert "temporary provider outage" in task["error"]
    assert task["steps"][0]["status"] == "done"

    retried = runtime.retry(task["task_id"], kb)
    assert retried["status"] == "completed"
    assert retried["steps"][0]["attempts"] == 1, "已完成步骤不应重跑"
    assert calls["generate"] == 2


def test_retry_and_delete_task_api_guards() -> None:
    client = TestClient(app)
    awaiting_task = client.post(
        "/api/agent/tasks",
        json={"message": "记一条笔记：重试与删除保护"},
    ).json()
    task_id = awaiting_task["task_id"]

    assert client.post(f"/api/agent/tasks/{task_id}/retry").status_code == 409
    assert client.delete(f"/api/agent/tasks/{task_id}").status_code == 409

    completed = client.post(
        f"/api/agent/tasks/{task_id}/approve", json={"approved": True}
    ).json()
    assert completed["status"] == "completed"
    assert client.post(f"/api/agent/tasks/{task_id}/retry").status_code == 409
    deleted = client.delete(f"/api/agent/tasks/{task_id}")
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] == task_id
    assert client.get(f"/api/agent/tasks/{task_id}").status_code == 404
    assert client.delete(f"/api/agent/tasks/{task_id}").status_code == 404


def test_saved_notes_are_readable_as_agent_memory(tmp_path) -> None:
    _db, store, kb, runtime = _runtime(tmp_path)
    saved = runtime.create(kb, "记一条笔记：混合检索的权重是 0.6 和 0.4")
    assert saved["status"] == "awaiting_approval"
    assert runtime.approve(saved["task_id"], kb, approved=True)["status"] == "completed"

    listed = runtime.create(kb, "查看已保存的笔记")
    assert listed["status"] == "completed"
    assert listed["planner"] == "rule"
    assert listed["steps"][0]["tool"] == "list_notes"
    assert "0.6 和 0.4" in listed["answer"]
    assert len(store.list_notes("")) == 1


def test_task_events_record_lifecycle_and_cascade(tmp_path) -> None:
    _db, store, kb, runtime = _runtime(tmp_path)
    task = runtime.create(kb, "记一条笔记：审计事件验证")
    task_id = task["task_id"]
    assert [e["event"] for e in task["events"]] == ["created", "awaiting_approval"]

    done = runtime.approve(task_id, kb, approved=True)
    assert [e["event"] for e in done["events"]] == [
        "created", "awaiting_approval", "approved", "completed",
    ]
    assert done["events"][1]["detail"] == "save_note @step 0"

    cancelled = runtime.create(kb, "记一条笔记：取消事件验证")
    rejected = runtime.approve(cancelled["task_id"], kb, approved=False)
    assert rejected["events"][-1]["event"] == "rejected"

    assert store.delete(task_id) is None  # delete() returns None; API wraps it
    assert store.events(task_id) == []


def test_approval_comment_persists_in_step_event_and_api(tmp_path) -> None:
    _db, _store, kb, runtime = _runtime(tmp_path)
    task = runtime.create(kb, "记一条笔记：审批意见留档")
    done = runtime.approve(
        task["task_id"], kb, approved=True, comment="  已核对内容与来源  ",
    )
    assert done["status"] == "completed"
    assert done["steps"][0]["approval_note"] == "已核对内容与来源"
    assert done["events"][2]["event"] == "approved"
    assert done["events"][2]["detail"] == "save_note @step 0 · 已核对内容与来源"

    rejected_task = runtime.create(kb, "记一条笔记：拒绝意见留档")
    rejected = runtime.approve(
        rejected_task["task_id"], kb, approved=False, comment="表述不准确，退回归档",
    )
    assert rejected["steps"][0]["approval_note"] == "表述不准确，退回归档"
    assert rejected["events"][-1]["detail"] == (
        "save_note @step 0 · 表述不准确，退回归档"
    )
    with pytest.raises(runtime_mod.TaskError):
        runtime.approve(rejected_task["task_id"], kb, approved=False)

    client = TestClient(app)
    api_task = client.post(
        "/api/agent/tasks", json={"message": "记一条笔记：API 意见校验"}
    ).json()
    too_long = client.post(
        f"/api/agent/tasks/{api_task['task_id']}/approve",
        json={"approved": True, "comment": "x" * 501},
    )
    assert too_long.status_code == 422
    approved = client.post(
        f"/api/agent/tasks/{api_task['task_id']}/approve",
        json={"approved": True, "comment": "通过接口批准"},
    )
    assert approved.status_code == 200
    body = approved.json()
    assert body["steps"][0]["approval_note"] == "通过接口批准"
    assert body["events"][2]["detail"].endswith("· 通过接口批准")


def test_task_report_contains_steps_approval_evidence_and_events(tmp_path) -> None:
    _db, _store, kb, runtime = _runtime(tmp_path)
    task = runtime.create(kb, "知识库里有多少个文档和片段")
    assert task["status"] == "completed"
    report = render_task_report(task, generated_at=1700000000)
    assert report.startswith("# Knowledge Desk 任务审计报告")
    assert task["task_id"] in report
    assert "## 步骤" in report
    assert "`doc_stats`" in report
    assert "## 证据" in report
    assert "## 审计时间线" in report
    assert "| 创建 |" in report
    assert "| 完成 |" in report
    assert "1970-01-01" not in report  # timestamp is UTC formatted, current epoch is 2023

    saved = runtime.create(kb, "记一条笔记：导出报告测试")
    pending_report = render_task_report(saved)
    assert "待审批" in pending_report
    assert "（暂无答案）" in pending_report

    done = runtime.approve(
        saved["task_id"], kb, approved=True, comment="内容已核对，同意入库",
    )
    done_report = render_task_report(done, generated_at=1700000000)
    assert "已批准" in done_report
    assert "内容已核对，同意入库" in done_report
    assert "2023-11-14" in done_report
    assert "save_note @step 0 · 内容已核对，同意入库" in done_report
    assert "| 人工批准 |" in done_report


def test_task_report_api_returns_markdown_attachment() -> None:
    client = TestClient(app)
    created = client.post(
        "/api/agent/tasks", json={"message": "记一条笔记：报告下载接口"}
    ).json()
    task_id = created["task_id"]
    approved = client.post(
        f"/api/agent/tasks/{task_id}/approve",
        json={"approved": True, "comment": "接口审批通过"},
    )
    assert approved.status_code == 200

    response = client.get(f"/api/agent/tasks/{task_id}/report")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    assert "attachment" in response.headers["content-disposition"]
    assert f"knowledge-desk-task-{task_id}.md" in response.headers["content-disposition"]
    assert f"`{task_id}`" in response.text
    assert "接口审批通过" in response.text
    assert "## 审计时间线" in response.text
    assert client.get("/api/agent/tasks/not-a-task/report").status_code == 404


def test_note_deletion_respects_workspace_and_keeps_task_audit(tmp_path) -> None:
    _db, store, kb, runtime = _runtime(tmp_path)
    saved = runtime.create(kb, "记一条笔记：可删除的笔记")
    assert runtime.approve(saved["task_id"], kb, approved=True)["status"] == "completed"
    note = store.list_notes("")[0]
    assert store.delete_note(note["id"], "another-workspace") is False
    assert len(store.list_notes("")) == 1
    assert store.delete_note(note["id"], "") is True
    assert store.list_notes("") == []
    assert store.delete_note(note["id"], "") is False
    assert store.get(saved["task_id"])["status"] == "completed"
    assert [e["event"] for e in store.events(saved["task_id"])][-1] == "completed"

    client = TestClient(app)
    created = client.post(
        "/api/agent/tasks", json={"message": "记一条笔记：接口删除笔记"}
    ).json()
    approved = client.post(
        f"/api/agent/tasks/{created['task_id']}/approve",
        json={"approved": True},
    )
    assert approved.status_code == 200
    notes = client.get("/api/agent/notes").json()["items"]
    target = next(n for n in notes if n["content"] == "接口删除笔记")
    assert client.delete(f"/api/agent/notes/{target['id']}?workspace=wrong").status_code == 404
    deleted = client.delete(f"/api/agent/notes/{target['id']}")
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] == target["id"]
    remaining_ids = {n["id"] for n in client.get("/api/agent/notes").json()["items"]}
    assert target["id"] not in remaining_ids
    assert client.delete(f"/api/agent/notes/{target['id']}").status_code == 404
    assert client.get(f"/api/agent/tasks/{created['task_id']}").status_code == 200


def test_audit_hash_chain_detects_tampering(tmp_path) -> None:
    db, _store, kb, runtime = _runtime(tmp_path)
    task = runtime.create(kb, "记一条笔记：哈希链防篡改")
    done = runtime.approve(
        task["task_id"], kb, approved=True, comment="链上审批",
    )
    assert done["audit_chain"] == {
        "valid": True, "count": 4, "broken_at": None, "reason": "",
    }
    assert len(done["events"]) == 4
    assert done["events"][0]["prev_hash"] == ""
    assert len(done["events"][0]["hash"]) == 64
    assert done["events"][1]["prev_hash"] == done["events"][0]["hash"]
    assert "审计链校验：通过（4 条事件）" in render_task_report(done)

    db.execute(
        "UPDATE agent_task_events SET detail='tampered' "
        "WHERE task_id=? AND event='approved'",
        (task["task_id"],),
    )
    result = runtime.store.verify_events(task["task_id"])
    assert result["valid"] is False
    assert result["broken_at"] == 2
    assert result["reason"] == "hash mismatch"
    tampered = runtime.store.get(task["task_id"])
    assert tampered is not None
    assert tampered["audit_chain"]["valid"] is False
    assert "审计链校验：失败（第 2 条，hash mismatch）" in render_task_report(tampered)


def test_legacy_audit_events_without_hash_are_backfilled(tmp_path) -> None:
    db, store, kb, runtime = _runtime(tmp_path)
    task = runtime.create(kb, "知识库里有多少个文档和片段")
    task_id = task["task_id"]
    assert store.verify_events(task_id)["valid"] is True

    db.execute(
        "UPDATE agent_task_events SET prev_hash='', hash='' WHERE task_id=?",
        (task_id,),
    )
    assert store.verify_events(task_id)["valid"] is False

    restarted = AgentTaskStore(db)
    chain = restarted.verify_events(task_id)
    assert chain == {"valid": True, "count": 2, "broken_at": None, "reason": ""}
    restored = restarted.get(task_id)
    assert restored is not None and restored["audit_chain"]["valid"] is True


def test_audit_verify_api_and_report_chain() -> None:
    client = TestClient(app)
    created = client.post(
        "/api/agent/tasks", json={"message": "记一条笔记：审计链接口验证"}
    ).json()
    approved = client.post(
        f"/api/agent/tasks/{created['task_id']}/approve",
        json={"approved": True, "comment": "接口链验证"},
    )
    assert approved.status_code == 200
    assert approved.json()["audit_chain"]["valid"] is True

    response = client.get(f"/api/agent/tasks/{created['task_id']}/audit/verify")
    assert response.status_code == 200
    assert response.json() == {
        "valid": True, "count": 4, "broken_at": None, "reason": "",
    }
    report = client.get(f"/api/agent/tasks/{created['task_id']}/report").text
    assert "审计链校验：通过（4 条事件）" in report
    assert "| 事件哈希 |" in report
    assert client.get("/api/agent/tasks/not-a-task/audit/verify").status_code == 404


def test_recover_running_tasks_on_startup_resumes_crashed_and_skips_pending(tmp_path) -> None:
    db, store, kb, runtime = _runtime(tmp_path)
    crashed = runtime.create(kb, "记一条笔记：启动自动恢复只写一次")
    pending = runtime.create(kb, "记一条笔记：等待审批不应被自动恢复")
    assert pending["status"] == "awaiting_approval"
    db.execute("UPDATE agent_tasks SET status='running' WHERE id=?", (crashed["task_id"],))
    db.execute(
        "UPDATE agent_steps SET status='running', approved=1, attempts=1 WHERE task_id=?",
        (crashed["task_id"],),
    )

    restarted_store = AgentTaskStore(db)
    restarted = TaskRuntime(restarted_store, MockProvider())
    results = recover_running_tasks(restarted_store, restarted, lambda _ws: kb)
    assert results == [{"task_id": crashed["task_id"], "status": "completed", "error": ""}]
    done = restarted_store.get(crashed["task_id"])
    assert done is not None and done["status"] == "completed"
    assert len(restarted_store.list_notes("")) == 1
    resumed = [e for e in done["events"] if e["event"] == "resumed"]
    assert resumed and resumed[0]["detail"] == "automatic startup recovery"
    assert restarted_store.get(pending["task_id"])["status"] == "awaiting_approval"
    assert recover_running_tasks(restarted_store, restarted, lambda _ws: kb) == []


def test_recover_running_tasks_isolates_workspace_errors(tmp_path) -> None:
    db, store, kb, runtime = _runtime(tmp_path)
    task = runtime.create(kb, "记一条笔记：恢复失败隔离")
    db.execute("UPDATE agent_tasks SET status='running' WHERE id=?", (task["task_id"],))

    restarted = TaskRuntime(AgentTaskStore(db), MockProvider())

    def broken_resolver(_workspace: str):
        raise RuntimeError("workspace missing")

    results = recover_running_tasks(restarted.store, restarted, broken_resolver)
    assert results == [{
        "task_id": task["task_id"],
        "status": "error",
        "error": "RuntimeError: workspace missing",
    }]
    assert restarted.store.get(task["task_id"])["status"] == "running"


def test_approval_approver_persists_in_step_event_report_and_api(tmp_path) -> None:
    _db, _store, kb, runtime = _runtime(tmp_path)
    task = runtime.create(kb, "记一条笔记：审批人留档")
    done = runtime.approve(
        task["task_id"], kb, approved=True,
        comment="核验通过", approver=" 欧西 ",
    )
    assert done["steps"][0]["approver"] == "欧西"
    assert done["events"][2]["detail"] == (
        "save_note @step 0 · 核验通过 · 审批人：欧西"
    )
    report = render_task_report(done)
    assert "| 欧西 |" in report
    assert "- 审批人：欧西" in report

    rejected_task = runtime.create(kb, "记一条笔记：拒绝审批人留档")
    rejected = runtime.approve(
        rejected_task["task_id"], kb, approved=False,
        approver="张审核", comment="不合规",
    )
    assert rejected["steps"][0]["approver"] == "张审核"
    assert rejected["events"][-1]["detail"].endswith(
        "不合规 · 审批人：张审核"
    )

    client = TestClient(app)
    api_task = client.post(
        "/api/agent/tasks", json={"message": "记一条笔记：审批人接口校验"}
    ).json()
    too_long = client.post(
        f"/api/agent/tasks/{api_task['task_id']}/approve",
        json={"approved": True, "approver": "人" * 81},
    )
    assert too_long.status_code == 422
    approved = client.post(
        f"/api/agent/tasks/{api_task['task_id']}/approve",
        json={"approved": True, "comment": "通过", "approver": "接口审核员"},
    )
    assert approved.status_code == 200
    body = approved.json()
    assert body["steps"][0]["approver"] == "接口审核员"
    assert body["events"][2]["detail"].endswith("审批人：接口审核员")


def test_rerun_creates_new_task_with_lineage(tmp_path) -> None:
    _db, store, kb, runtime = _runtime(tmp_path)
    source = runtime.create(kb, "知识库里有多少个文档和片段")
    assert source["status"] == "completed"
    rerun = runtime.rerun(source["task_id"], kb)
    assert rerun["task_id"] != source["task_id"]
    assert rerun["rerun_of"] == source["task_id"]
    assert rerun["question"] == source["question"]
    assert rerun["status"] == "completed"
    assert rerun["events"][0]["event"] == "created"
    assert f"rerun_of={source['task_id']}" in rerun["events"][0]["detail"]
    assert "重跑自" in render_task_report(rerun)
    assert store.get(source["task_id"])["status"] == "completed"

    pending = runtime.create(kb, "记一条笔记：待审批不能再次运行")
    with pytest.raises(TaskConflict):
        runtime.rerun(pending["task_id"], kb)
    rejected = runtime.approve(pending["task_id"], kb, approved=False)
    assert rejected["status"] == "cancelled"
    retry = runtime.rerun(pending["task_id"], kb)
    assert retry["status"] == "awaiting_approval"
    assert retry["rerun_of"] == pending["task_id"]


def test_rerun_task_api_and_conflict_guard() -> None:
    client = TestClient(app)
    created = client.post(
        "/api/agent/tasks", json={"message": "知识库里有多少个文档和片段"}
    ).json()
    assert created["status"] == "completed"
    response = client.post(f"/api/agent/tasks/{created['task_id']}/rerun")
    assert response.status_code == 200
    body = response.json()
    assert body["task_id"] != created["task_id"]
    assert body["rerun_of"] == created["task_id"]
    assert body["status"] == "completed"

    awaiting = client.post(
        "/api/agent/tasks", json={"message": "记一条笔记：重跑冲突保护"}
    ).json()
    assert client.post(f"/api/agent/tasks/{awaiting['task_id']}/rerun").status_code == 409
    assert client.post("/api/agent/tasks/not-a-task/rerun").status_code == 404


def test_note_editing_persists_and_respects_workspace(tmp_path) -> None:
    _db, store, kb, runtime = _runtime(tmp_path)
    saved = runtime.create(kb, "记一条笔记：待编辑笔记")
    assert runtime.approve(saved["task_id"], kb, approved=True)["status"] == "completed"
    note = store.list_notes("")[0]
    assert note["updated_at"] >= note["created_at"] > 0

    assert store.update_note(note["id"], "wrong", "不能跨区编辑") is None
    updated = store.update_note(note["id"], "", "  编辑后的笔记内容  ")
    assert updated is not None
    assert updated["content"] == "  编辑后的笔记内容  "
    assert updated["updated_at"] >= note["updated_at"]
    assert store.list_notes("")[0]["content"] == "  编辑后的笔记内容  "
    assert store.get(saved["task_id"])["status"] == "completed"

    client = TestClient(app)
    created = client.post(
        "/api/agent/tasks", json={"message": "记一条笔记：接口编辑笔记"}
    ).json()
    assert client.post(
        f"/api/agent/tasks/{created['task_id']}/approve", json={"approved": True}
    ).status_code == 200
    notes = client.get("/api/agent/notes").json()["items"]
    target = next(n for n in notes if n["content"] == "接口编辑笔记")
    assert client.patch(
        f"/api/agent/notes/{target['id']}?workspace=wrong",
        json={"content": "越权修改"},
    ).status_code == 404
    assert client.patch(
        f"/api/agent/notes/{target['id']}", json={"content": "   "}
    ).status_code == 422
    assert client.patch(
        f"/api/agent/notes/{target['id']}", json={"content": "x" * 1001}
    ).status_code == 422
    edited = client.patch(
        f"/api/agent/notes/{target['id']}",
        json={"content": "  接口编辑后的笔记  "},
    )
    assert edited.status_code == 200
    body = edited.json()
    assert body["id"] == target["id"]
    assert body["content"] == "接口编辑后的笔记"
    listed = client.get("/api/agent/notes").json()["items"]
    assert next(n for n in listed if n["id"] == target["id"])["content"] == "接口编辑后的笔记"
    assert client.patch(
        "/api/agent/notes/not-a-note", json={"content": "无"}
    ).status_code == 404


def test_task_list_offset_pagination_and_filtered_total() -> None:
    client = TestClient(app)
    token = f"分页{int(time.time() * 1000)}"
    ids = []
    for index in range(3):
        response = client.post(
            "/api/agent/tasks",
            json={"message": f"记一条笔记：{token} {index}"},
        )
        assert response.status_code == 200
        ids.append(response.json()["task_id"])
    first = client.get(
        "/api/agent/tasks", params={"q": token, "limit": 2, "offset": 0}
    ).json()
    assert first["total"] == 3
    assert first["limit"] == 2 and first["offset"] == 0
    assert len(first["items"]) == 2
    assert first["items"][0]["task_id"] == ids[-1]
    second = client.get(
        "/api/agent/tasks", params={"q": token, "limit": 2, "offset": 2}
    ).json()
    assert second["total"] == 3
    assert [item["task_id"] for item in second["items"]] == [ids[0]]
    empty = client.get(
        "/api/agent/tasks", params={"q": token, "limit": 2, "offset": 3}
    ).json()
    assert empty["items"] == [] and empty["total"] == 3
    filtered = client.get(
        "/api/agent/tasks",
        params={"q": token, "status": "awaiting_approval", "limit": 1, "offset": 0},
    ).json()
    assert filtered["total"] == 3 and len(filtered["items"]) == 1
    cancelled = client.get(
        "/api/agent/tasks", params={"q": token, "status": "cancelled"}
    ).json()
    assert cancelled["total"] == 0 and cancelled["items"] == []
    assert client.get(
        "/api/agent/tasks", params={"offset": -1}
    ).status_code == 422
    assert client.get(
        "/api/agent/tasks", params={"offset": 10001}
    ).status_code == 422


def test_task_csv_export_escapes_formulas_and_respects_filters() -> None:
    import csv
    import io

    client = TestClient(app)
    token = f"导出{int(time.time() * 1000)}"
    done = client.post(
        "/api/agent/tasks", json={"message": f"记一条笔记：{token} 完成"}
    ).json()
    assert client.post(
        f"/api/agent/tasks/{done['task_id']}/approve", json={"approved": True}
    ).status_code == 200
    pending = client.post(
        "/api/agent/tasks", json={"message": f"记一条笔记：{token} 待审批"}
    ).json()
    response = client.get("/api/agent/tasks/export.csv", params={"q": token})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    assert response.headers["x-task-count"] == "2"
    assert response.headers["x-task-truncated"] == "false"
    assert response.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert [row["task_id"] for row in rows] == [pending["task_id"], done["task_id"]]
    assert rows[0]["status"] == "awaiting_approval"
    assert rows[0]["pending_tool"] == "save_note"
    assert rows[1]["status"] == "completed" and rows[1]["steps_done"] == rows[1]["steps_total"]
    assert rows[1]["question"].endswith("完成")
    assert "UTC" in rows[1]["created_at"]
    only_pending = client.get(
        "/api/agent/tasks/export.csv",
        params={"q": token, "status": "awaiting_approval"},
    )
    assert only_pending.headers["x-task-count"] == "1"
    filtered_rows = list(csv.DictReader(io.StringIO(only_pending.content.decode("utf-8-sig"))))
    assert [row["task_id"] for row in filtered_rows] == [pending["task_id"]]
    empty = client.get("/api/agent/tasks/export.csv", params={"q": token, "status": "cancelled"})
    assert empty.headers["x-task-count"] == "0"
    assert len(list(csv.DictReader(io.StringIO(empty.content.decode("utf-8-sig"))))) == 0
    assert client.get("/api/agent/tasks/export.csv", params={"q": "x" * 101}).status_code == 422
    assert client.get("/api/agent/tasks/export.csv", params={"status": "bogus"}).status_code == 422


def test_task_csv_export_neutralizes_spreadsheet_formulas() -> None:
    import csv
    import io

    text = render_tasks_csv([{
        "task_id": "t-1",
        "workspace": "default",
        "status": "completed",
        "question": "=HYPERLINK(\"http://evil\",\"点我\")",
        "planner": "rule",
        "done_steps": 1,
        "total_steps": 1,
        "pending_tool": "",
        "rerun_of": "",
        "created_at": 1700000000,
        "updated_at": 1700000001,
        "answer": "+SUM(1,1) 与\n第二行",
    }])
    rows = list(csv.DictReader(io.StringIO(text)))
    assert rows[0]["question"].startswith("'=HYPERLINK")
    assert rows[0]["answer"].startswith("'+SUM")
    assert "\n第二行" in rows[0]["answer"]
    assert rows[0]["created_at"] == "2023-11-14 22:13:20 UTC"


def test_note_list_search_pagination_and_workspace_isolation(tmp_path) -> None:
    db = Database(tmp_path / "notes.db")
    store = AgentTaskStore(db)
    for index in range(5):
        store.save_note(f"t-{index}", "ws-a", f"项目笔记 {index} 验收")
    store.save_note("t-other", "ws-b", "项目笔记 其他工作区")
    store.save_note("t-special", "ws-a", "唯一关键词的目标记录")
    store.save_note("t-pct", "ws-a", "包含 100% 完成率 的笔记")
    first = store.list_notes("ws-a", limit=2, offset=0)
    assert len(first) == 2
    assert store.count_notes("ws-a") == 7
    second = store.list_notes("ws-a", limit=2, offset=2)
    assert len(second) == 2
    assert {item["id"] for item in first}.isdisjoint({item["id"] for item in second})
    filtered = store.list_notes("ws-a", limit=10, offset=0, query="目标记录")
    assert len(filtered) == 1 and "目标记录" in filtered[0]["content"]
    assert store.count_notes("ws-a", "目标记录") == 1
    assert store.count_notes("ws-a", "项目笔记") == 5
    assert store.count_notes("ws-b", "项目笔记") == 1
    assert store.list_notes("ws-a", query="其他工作区") == []
    assert len(store.list_notes("ws-a", query="100%")) == 1
    assert store.list_notes("ws-a", query="%") != []  # literal percent matches only real percent
    assert all("100%" in item["content"] for item in store.list_notes("ws-a", query="%"))
    assert len(store.list_notes("ws-a")) == 7  # legacy call without limit still returns all


def test_note_list_api_filters_and_pagination() -> None:
    import time

    client = TestClient(app)
    token = f"笔记分页{int(time.time() * 1000)}"
    ids = []
    for index in range(3):
        created = client.post(
            "/api/agent/tasks",
            json={"message": f"记一条笔记：{token} 条目 {index}"},
        ).json()
        approved = client.post(
            f"/api/agent/tasks/{created['task_id']}/approve",
            json={"approved": True},
        )
        assert approved.status_code == 200
        ids.append(created["task_id"])
    page1 = client.get(
        "/api/agent/notes", params={"q": token, "limit": 2, "offset": 0}
    )
    assert page1.status_code == 200
    body1 = page1.json()
    assert body1["total"] == 3 and body1["limit"] == 2 and body1["offset"] == 0
    assert len(body1["items"]) == 2
    page2 = client.get(
        "/api/agent/notes", params={"q": token, "limit": 2, "offset": 2}
    ).json()
    assert page2["total"] == 3 and len(page2["items"]) == 1
    seen = {item["id"] for item in body1["items"]} | {item["id"] for item in page2["items"]}
    assert len(seen) == 3
    assert all(token in item["content"] for item in body1["items"])
    miss = client.get("/api/agent/notes", params={"q": token, "workspace": "other"}).json()
    assert miss["items"] == [] and miss["total"] == 0
    assert client.get("/api/agent/notes", params={"q": "x" * 101}).status_code == 422
    assert client.get("/api/agent/notes", params={"offset": -1}).status_code == 422
    assert client.get("/api/agent/notes", params={"limit": 101}).status_code == 422


def test_note_rows_include_source_task_metadata(tmp_path) -> None:
    db, store, kb, runtime = _runtime(tmp_path)
    task = runtime.create(kb, "记一条笔记：可追溯的来源任务")
    assert task["status"] == "awaiting_approval"
    done = runtime.approve(task["task_id"], kb, approved=True)
    assert done["status"] == "completed"
    note = store.list_notes("")[0]
    assert note["task_id"] == task["task_id"]
    assert note["source_question"] == "记一条笔记：可追溯的来源任务"
    assert note["source_status"] == "completed"
    edited = store.update_note(note["id"], "", "可追溯的来源任务（已改）")
    assert edited is not None
    assert edited["source_question"] == "记一条笔记：可追溯的来源任务"
    assert edited["source_status"] == "completed"
    store.delete(task["task_id"])
    orphan = store.list_notes("")[0]
    assert orphan["task_id"] == task["task_id"]
    assert not orphan["source_question"]
    assert not orphan["source_status"]


def test_task_detail_lists_rerun_children_and_report(tmp_path) -> None:
    db, store, kb, runtime = _runtime(tmp_path)
    source = runtime.create(kb, "知识库里有多少个片段")
    assert source["rerun_children"] == []
    child_a = runtime.rerun(source["task_id"], kb)
    child_b = runtime.rerun(source["task_id"], kb)
    loaded = store.get(source["task_id"])
    child_ids = {child["task_id"] for child in loaded["rerun_children"]}
    assert child_ids == {child_a["task_id"], child_b["task_id"]}
    assert all(child["status"] == "completed" for child in loaded["rerun_children"])
    report = render_task_report(loaded)
    assert "重跑子任务：" in report
    assert child_a["task_id"] in report and child_b["task_id"] in report
    store.delete(child_a["task_id"])
    remaining = store.get(source["task_id"])["rerun_children"]
    assert [child["task_id"] for child in remaining] == [child_b["task_id"]]
    assert "重跑子任务：—" in render_task_report(source)


def test_task_search_matches_answer_and_id_with_status_counts() -> None:
    client = TestClient(app)
    token = f"计数检索{int(time.time() * 1000)}"
    done = client.post(
        "/api/agent/tasks", json={"message": f"记一条笔记：{token} 已完成"}
    ).json()
    assert client.post(
        f"/api/agent/tasks/{done['task_id']}/approve", json={"approved": True}
    ).status_code == 200
    pending = client.post(
        "/api/agent/tasks", json={"message": f"记一条笔记：{token} 待审批"}
    ).json()
    cancelled = client.post(
        "/api/agent/tasks", json={"message": f"记一条笔记：{token} 已取消"}
    ).json()
    assert client.post(f"/api/agent/tasks/{cancelled['task_id']}/cancel").status_code == 200
    listed = client.get("/api/agent/tasks", params={"q": token, "limit": 2}).json()
    assert listed["total"] == 3 and len(listed["items"]) == 2
    assert listed["counts"]["all"] == 3
    assert listed["counts"]["completed"] == 1
    assert listed["counts"]["awaiting_approval"] == 1
    assert listed["counts"]["cancelled"] == 1
    only_pending = client.get(
        "/api/agent/tasks", params={"q": token, "status": "awaiting_approval"}
    ).json()
    assert only_pending["total"] == 1
    assert only_pending["counts"]["all"] == 3  # counts ignore the status filter
    assert only_pending["counts"]["completed"] == 1
    by_id = client.get("/api/agent/tasks", params={"q": done["task_id"]}).json()
    assert [item["task_id"] for item in by_id["items"]] == [done["task_id"]]
    assert by_id["total"] == 1
    # Search also reaches the saved answer, not only the question text.
    detail = client.get(f"/api/agent/tasks/{done['task_id']}").json()
    answer_fragment = detail["answer"].strip().splitlines()[0][:8]
    assert answer_fragment
    by_answer = client.get("/api/agent/tasks", params={"q": answer_fragment}).json()
    assert done["task_id"] in [item["task_id"] for item in by_answer["items"]]
    missing = client.get("/api/agent/tasks", params={"q": f"不存在{token}"}).json()
    assert missing["total"] == 0
    assert missing["counts"]["all"] == 0 and missing["counts"]["completed"] == 0
    global_counts = client.get("/api/metrics").json()["agent_tasks"]
    assert "all" in global_counts and global_counts["all"] >= 3


def test_notes_csv_export_respects_query_and_includes_source() -> None:
    import csv
    import io

    client = TestClient(app)
    token = f"笔记导出{int(time.time() * 1000)}"
    created = client.post(
        "/api/agent/tasks", json={"message": f"记一条笔记：{token} 核验"}
    ).json()
    assert client.post(
        f"/api/agent/tasks/{created['task_id']}/approve", json={"approved": True}
    ).status_code == 200
    other = client.post(
        "/api/agent/tasks", json={"message": "记一条笔记：其他搜索词"}
    ).json()
    assert client.post(
        f"/api/agent/tasks/{other['task_id']}/approve", json={"approved": True}
    ).status_code == 200
    response = client.get("/api/agent/notes/export.csv", params={"q": token})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    assert response.headers["x-note-count"] == "1"
    assert response.headers["x-note-truncated"] == "false"
    assert response.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert len(rows) == 1
    row = rows[0]
    assert row["content"].endswith("核验")
    assert row["source_task_id"] == created["task_id"]
    assert row["source_question"] == f"记一条笔记：{token} 核验"
    assert row["source_status"] == "completed"
    assert row["workspace"] == "default"
    assert "UTC" in row["created_at"]
    assert client.get("/api/agent/notes/export.csv", params={"q": "x" * 101}).status_code == 422
    missing = client.get("/api/agent/notes/export.csv", params={"q": token, "workspace": "other"})
    assert missing.headers["x-note-count"] == "0"
    assert len(list(csv.DictReader(io.StringIO(missing.content.decode("utf-8-sig"))))) == 0


def test_notes_csv_export_neutralizes_formulas_and_handles_orphans() -> None:
    import csv
    import io

    text = render_notes_csv([{
        "id": "note-1",
        "workspace_id": "ws-a",
        "content": "=CMD(\"打开\")\n第二行",
        "task_id": "task-gone",
        "source_question": "",
        "source_status": None,
        "created_at": 1700000000,
        "updated_at": 1700000001,
    }])
    rows = list(csv.DictReader(io.StringIO(text)))
    assert rows[0]["content"].startswith("'=CMD")
    assert "\n第二行" in rows[0]["content"]
    assert rows[0]["source_task_id"] == "task-gone"
    assert rows[0]["source_question"] == ""
    assert rows[0]["source_status"] == ""
    assert rows[0]["updated_at"] == "2023-11-14 22:13:21 UTC"


def test_audit_anchor_hmac_detects_full_chain_rewrite(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("RAG_AUDIT_ANCHOR_KEY", "deployment-secret")
    db, store, kb, runtime = _runtime(tmp_path)
    task = runtime.create(kb, "记一条笔记：审计锚定验证")
    done = runtime.approve(task["task_id"], kb, approved=True)
    task_id = task["task_id"]
    chain = done["audit_chain"]
    assert chain["valid"] is True
    assert chain["anchor"] == {
        "enabled": True, "anchored": True, "valid": True, "reason": "",
    }
    assert len(store.db.query_one("SELECT audit_anchor FROM agent_tasks WHERE id=?", (task_id,))[0]) == 64
    assert "审计链校验：通过（4 条事件） · 已锚定" in render_task_report(done)

    # Simulate a DB-level attacker rewriting one event and recomputing the whole
    # hash chain. The HMAC anchor lives under a key outside the database.
    rows = store.events(task_id)
    rows[1]["detail"] = "rewritten event"
    prev = ""
    for row in rows:
        digest = store._event_hash(
            task_id, row["at"], row["event"], row["detail"], prev
        )
        store.db.execute(
            "UPDATE agent_task_events SET detail=?, prev_hash=?, hash=? "
            "WHERE task_id=? AND at=? AND event=?",
            (row["detail"], prev, digest, task_id, row["at"], row["event"]),
        )
        prev = digest
    assert store._verify_event_list(task_id, store.events(task_id))[
        "anchor"
    ]["valid"] is False
    result = store.verify_events(task_id)
    assert result["valid"] is False
    assert result["reason"] == "anchor mismatch"
    assert result["anchor"]["valid"] is False
    fresh = store.get(task_id)
    assert fresh is not None
    assert "锚定失败（anchor mismatch）" in render_task_report(fresh)


def test_audit_anchor_missing_and_disabled_states(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("RAG_AUDIT_ANCHOR_KEY", raising=False)
    db, store, kb, runtime = _runtime(tmp_path)
    task = runtime.create(kb, "记一条笔记：未启用锚定")
    runtime.approve(task["task_id"], kb, approved=True)
    plain = store.verify_events(task["task_id"])
    assert "anchor" not in plain and plain["valid"] is True

    monkeypatch.setenv("RAG_AUDIT_ANCHOR_KEY", "new-deployment-secret")
    unanchored = store.verify_events(task["task_id"])
    assert unanchored["valid"] is True
    assert unanchored["anchor"] == {
        "enabled": True, "anchored": False, "valid": None, "reason": "anchor missing",
    }
    fresh = store.get(task["task_id"])
    assert fresh is not None
    assert "未锚定" in render_task_report(fresh)

    anchored = runtime.create(kb, "记一条笔记：启用锚定后的新任务")
    runtime.approve(anchored["task_id"], kb, approved=True)
    assert store.verify_events(anchored["task_id"])["anchor"]["valid"] is True

    # Turning the key off clears the anchor on the next append instead of
    # leaving a stale signature that would later look like tampering.
    monkeypatch.delenv("RAG_AUDIT_ANCHOR_KEY", raising=False)
    store.add_event(anchored["task_id"], "note", "manual")
    row = db.query_one("SELECT audit_anchor FROM agent_tasks WHERE id=?", (anchored["task_id"],))
    assert row["audit_anchor"] == ""
    assert "anchor" not in store.verify_events(anchored["task_id"])


def test_cleanup_finished_tasks_is_scoped_and_preserves_notes(tmp_path) -> None:
    db, store, kb, runtime = _runtime(tmp_path)
    done = runtime.create(kb, "记一条笔记：清理时保留这个笔记")
    runtime.approve(done["task_id"], kb, approved=True)
    pending = runtime.create(kb, "记一条笔记：待审批保留")
    cancelled = runtime.create(kb, "记一条笔记：取消后等待清理")
    runtime.cancel(cancelled["task_id"])
    running = runtime.create(kb, "知识库里有多少个片段")
    db.execute("UPDATE agent_tasks SET status='running' WHERE id=?", (running["task_id"],))
    other = runtime.create(kb, "记一条笔记：其他工作区", workspace_id="ws-other")
    runtime.approve(other["task_id"], kb, approved=True)

    deleted = store.delete_finished("")
    assert deleted == 2
    assert store.get(done["task_id"]) is None
    assert store.get(cancelled["task_id"]) is None
    assert store.get(pending["task_id"])["status"] == "awaiting_approval"
    assert store.get(running["task_id"])["status"] == "running"
    assert store.get(other["task_id"])["status"] == "completed"
    notes = store.list_notes("")
    assert len(notes) == 1 and "清理时保留这个笔记" in notes[0]["content"]
    assert not notes[0]["source_question"]
    with pytest.raises(TaskError):
        store.delete_finished("", status="running")
    assert store.delete_finished("ws-other", status="completed") == 1
    assert store.delete_finished("") == 0


def test_cleanup_tasks_api_respects_status_and_keyword() -> None:
    client = TestClient(app)
    workspace = f"cleanup-{int(time.time() * 1000)}"
    token = f"清理接口{int(time.time() * 1000)}"
    done = client.post(
        "/api/agent/tasks",
        json={"message": f"记一条笔记：{token} 已完成", "workspace": workspace},
    ).json()
    assert client.post(
        f"/api/agent/tasks/{done['task_id']}/approve",
        params={"workspace": workspace},
        json={"approved": True},
    ).status_code == 200
    cancelled = client.post(
        "/api/agent/tasks",
        json={"message": f"记一条笔记：{token} 已取消", "workspace": workspace},
    ).json()
    assert client.post(
        f"/api/agent/tasks/{cancelled['task_id']}/cancel"
    ).status_code == 200
    waiting = client.post(
        "/api/agent/tasks",
        json={"message": f"记一条笔记：{token} 待审批", "workspace": workspace},
    ).json()
    unrelated = client.post(
        "/api/agent/tasks",
        json={"message": "记一条笔记：另一个关键词", "workspace": workspace},
    ).json()
    assert client.post(
        f"/api/agent/tasks/{unrelated['task_id']}/cancel"
    ).status_code == 200
    only_completed = client.post(
        "/api/agent/tasks/cleanup",
        params={"workspace": workspace, "status": "completed", "q": token},
    )
    assert only_completed.status_code == 200
    assert only_completed.json() == {"deleted": 1, "workspace": workspace}
    rest = client.get("/api/agent/tasks", params={"workspace": workspace, "q": token}).json()
    assert {item["task_id"] for item in rest["items"]} == {
        cancelled["task_id"], waiting["task_id"]
    }
    assert client.post(
        "/api/agent/tasks/cleanup", params={"workspace": workspace, "status": "running"}
    ).status_code == 422
    rest_all = client.get("/api/agent/tasks", params={"workspace": workspace, "q": token}).json()
    assert rest_all["total"] == 2
    remaining_cleanup = client.post(
        "/api/agent/tasks/cleanup", params={"workspace": workspace, "q": token}
    )
    assert remaining_cleanup.json()["deleted"] == 1
    after = client.get("/api/agent/tasks", params={"workspace": workspace, "q": token}).json()
    assert [item["task_id"] for item in after["items"]] == [waiting["task_id"]]
    unrelated_list = client.get(
        "/api/agent/tasks", params={"workspace": workspace, "q": "另一个关键词"}
    ).json()
    assert unrelated_list["total"] == 1
    assert client.get("/api/agent/notes", params={"workspace": workspace}).json()["total"] >= 1


def test_audit_overview_summarizes_chain_and_anchor_states(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("RAG_AUDIT_ANCHOR_KEY", raising=False)
    db, store, kb, runtime = _runtime(tmp_path)
    done = runtime.create(kb, "记一条笔记：体检异常样本")
    runtime.approve(done["task_id"], kb, approved=True)
    runtime.create(kb, "知识库里有多少个片段")

    clean = store.audit_overview("")
    assert clean["tasks"] == 2 and clean["passed"] == 2 and clean["broken"] == 0
    assert clean["healthy"] is True and clean["issues"] == [] and clean["truncated"] is False
    assert clean["events"] == sum(len(store.events(t["task_id"])) for t in store.list_tasks(""))
    assert clean["anchor"] == {
        "enabled": False, "anchored": 0, "missing": 0, "broken": 0,
    }

    # Rewrite one event without fixing the chain; the overview pinpoints it.
    db.execute(
        "UPDATE agent_task_events SET detail='rewritten' WHERE task_id=? AND event='created'",
        (done["task_id"],),
    )
    damaged = store.audit_overview("")
    assert damaged["healthy"] is False
    assert damaged["passed"] == 1 and damaged["broken"] == 1
    assert len(damaged["issues"]) == 1
    issue = damaged["issues"][0]
    assert issue["task_id"] == done["task_id"]
    assert issue["kind"] == "chain" and issue["reason"] == "hash mismatch"
    assert issue["broken_at"] == 0

    # Turning on HMAC makes older valid tasks show up as unanchored, while a
    # newly approved one verifies. A whole-chain rewrite is caught by the anchor.
    monkeypatch.setenv("RAG_AUDIT_ANCHOR_KEY", "overview-secret")
    anchored_task = runtime.create(kb, "记一条笔记：体检锚定样本")
    runtime.approve(anchored_task["task_id"], kb, approved=True)
    anchored_view = store.audit_overview("")
    assert anchored_view["anchor"] == {
        "enabled": True, "anchored": 1, "missing": 1, "broken": 0,
    }
    assert anchored_view["healthy"] is False
    kinds = {(item["kind"], item["reason"]) for item in anchored_view["issues"]}
    assert kinds == {("chain", "hash mismatch"), ("anchor", "anchor missing")}

    target = anchored_task["task_id"]
    rows = store.events(target)
    rows[1]["detail"] = "full rewrite"
    prev = ""
    for row in rows:
        digest = store._event_hash(target, row["at"], row["event"], row["detail"], prev)
        db.execute(
            "UPDATE agent_task_events SET detail=?, prev_hash=?, hash=? "
            "WHERE task_id=? AND at=? AND event=?",
            (row["detail"], prev, digest, target, row["at"], row["event"]),
        )
        prev = digest
    rewritten = store.audit_overview("")
    assert rewritten["broken"] == 2 and rewritten["passed"] == 1
    assert rewritten["anchor"]["broken"] == 1
    assert rewritten["anchor"]["anchored"] == 0
    assert rewritten["anchor"]["missing"] == 1
    assert any(
        item["kind"] == "anchor" and item["reason"] == "anchor mismatch"
        and item["task_id"] == target
        for item in rewritten["issues"]
    )


def test_audit_overview_api_is_workspace_scoped() -> None:
    client = TestClient(app)
    workspace = f"overview-{int(time.time() * 1000)}"
    other = f"overview-other-{int(time.time() * 1000)}"
    done = client.post(
        "/api/agent/tasks",
        json={"message": "知识库里有多少个片段", "workspace": workspace},
    ).json()
    pending = client.post(
        "/api/agent/tasks",
        json={"message": "记一条笔记：体检接口待审批", "workspace": workspace},
    ).json()
    client.post(
        "/api/agent/tasks",
        json={"message": "知识库里有多少个片段", "workspace": other},
    )
    response = client.get("/api/agent/audit/overview", params={"workspace": workspace})
    assert response.status_code == 200
    overview = response.json()
    assert overview["workspace"] == workspace
    assert overview["tasks"] == 2 and overview["passed"] == 2 and overview["broken"] == 0
    assert overview["events"] >= 2 and overview["healthy"] is True
    assert overview["issues"] == [] and overview["truncated"] is False
    assert done["task_id"] and pending["status"] == "awaiting_approval"
    other_view = client.get("/api/agent/audit/overview", params={"workspace": other}).json()
    assert other_view["tasks"] == 1 and other_view["passed"] == 1
    assert client.get(
        "/api/agent/audit/overview", params={"workspace": f"missing-{workspace}"}
    ).json()["tasks"] == 0


def test_audit_overview_report_lists_health_and_issues() -> None:
    overview = {
        "workspace": "ws-a",
        "tasks": 3,
        "events": 11,
        "passed": 1,
        "broken": 2,
        "anchor": {"enabled": True, "anchored": 0, "missing": 1, "broken": 1},
        "healthy": False,
        "issues": [
            {
                "kind": "chain", "task_id": "task-1", "question": "被改写的任务",
                "status": "completed", "reason": "hash mismatch", "broken_at": 0,
            },
            {
                "kind": "anchor", "task_id": "task-2", "question": "未锚定的任务",
                "status": "awaiting_approval", "reason": "anchor missing", "broken_at": None,
            },
        ],
        "truncated": True,
        "checked_at": 1700000000,
    }
    report = render_audit_overview_report(overview, generated_at=1700000100)
    assert report.startswith("# Knowledge Desk 任务审计体检报告")
    assert "- 工作区：`ws-a`" in report
    assert "- 总体结论：**存在异常**" in report
    assert "- 任务总数：3" in report and "- 事件总数：11" in report
    assert "- 哈希链通过：1 / 3" in report and "- 哈希链异常：2" in report
    assert "已启用 · 已锚定 0 · 未锚定 1 · 锚定异常 1" in report
    assert "| `task-1` | completed | 哈希链 | hash mismatch | 第 1 条 | 被改写的任务 |" in report
    assert "| `task-2` | awaiting_approval | 锚定 | anchor missing | — | 未锚定的任务 |" in report
    assert "仅列出前 20 条异常任务" in report
    healthy = render_audit_overview_report({
        "workspace": "ws-b", "tasks": 0, "events": 0, "passed": 0, "broken": 0,
        "anchor": {"enabled": False, "anchored": 0, "missing": 0, "broken": 0},
        "healthy": True, "issues": [], "truncated": False, "checked_at": 1700000000,
    })
    assert "- 总体结论：**通过**" in healthy
    assert "- HMAC 锚定：未启用" in healthy
    assert "未发现异常任务。" in healthy


def test_audit_overview_report_endpoint_returns_markdown() -> None:
    client = TestClient(app)
    workspace = f"audit-report-{int(time.time() * 1000)}"
    client.post(
        "/api/agent/tasks",
        json={"message": "知识库里有多少个片段", "workspace": workspace},
    )
    client.post(
        "/api/agent/tasks",
        json={"message": "记一条笔记：体检报告待审批", "workspace": workspace},
    )
    response = client.get(
        "/api/agent/audit/overview/report", params={"workspace": workspace}
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    assert "attachment" in response.headers["content-disposition"]
    assert 'filename="knowledge-desk-audit-health.md"' in response.headers["content-disposition"]
    body = response.text
    assert body.startswith("# Knowledge Desk 任务审计体检报告")
    assert "- 工作区：`" + workspace + "`" in body
    assert "- 总体结论：**通过**" in body
    assert "- 任务总数：2" in body and "- 哈希链异常：0" in body
    assert "未发现异常任务。" in body
    empty = client.get(
        "/api/agent/audit/overview/report", params={"workspace": f"none-{workspace}"}
    )
    assert empty.status_code == 200 and "- 任务总数：0" in empty.text
