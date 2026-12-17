"""Durable agent task runtime: plan → checkpoint → (approval) → resume → answer.

The original ``/api/agent`` stream is intentionally single-pass: if the browser
drops the connection, the tool calls and evidence are gone. This module adds the
production shape that Agent job descriptions actually mean by "state / memory /
tool calling / human approval":

* every step and its args are persisted in SQLite before execution;
* a step that requires human approval pauses the task with
  ``awaiting_approval`` and survives a process restart;
* approving resumes from the pending step — completed steps are never re-run;
* read-only tools retry once on transient exceptions; ``ToolError`` (bad args)
  fails fast;
* write tools use a content/task-derived primary key, so a crash between the
  write and the step commit cannot create a duplicate note.

The runtime deliberately keeps the same safety boundaries as ``loop.py``:
a hard cap on tool calls (via the planner), duplicate-call detection, and a
plain-retrieval fallback when every tool failed.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from ..db import Database
from ..rag.llm import NO_ANSWER
from ..store import KnowledgeStore
from . import loop as agent_loop
from .loop import _result_to_contexts
from .planner import Step, plan
from .tools import (
    Tool,
    ToolError,
    build_registry,
    make_list_notes_tool,
    make_save_note_tool,
    run_tool,
)

TERMINAL_STATUSES = {"completed", "cancelled", "failed"}


class TaskError(ValueError):
    """Base error for task API callers."""


class TaskNotFound(TaskError):
    """No task with this id."""


class TaskConflict(TaskError):
    """Task state does not allow the requested transition."""


def _now() -> float:
    return round(time.time(), 3)


def _json_load(raw: str, default: Any) -> Any:
    try:
        value = json.loads(raw or "")
        return value if isinstance(value, type(default)) else default
    except (TypeError, ValueError):
        return default


def _signature(tool: str, args: Dict[str, Any]) -> str:
    return f"{tool}:{json.dumps(args or {}, sort_keys=True, ensure_ascii=False)}"


def _step_view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "index": row["idx"],
        "tool": row["tool"],
        "args": _json_load(row["args_json"], {}),
        "why": row["why"],
        "status": row["status"],
        "attempts": row["attempts"],
        "approved": None if row["approved"] is None else bool(row["approved"]),
        "approver": row["approver"] or "",
        "approval_note": row["approval_note"] or "",
        "summary": row["summary"],
        "elapsed_ms": row["elapsed_ms"],
        "error": row["error"],
    }


class AgentTaskStore:
    """SQLite persistence for tasks, steps and approved notes."""

    _TASK_FIELDS = {
        "status", "stopped", "answer", "contexts_json",
        "pending_index", "error", "updated_at",
    }
    _STEP_FIELDS = {
        "status", "attempts", "approved", "approver", "approval_note", "summary",
        "elapsed_ms", "error", "updated_at",
    }

    def __init__(self, db: Database):
        self.db = db
        self._event_lock = threading.Lock()
        self._backfill_event_hashes()

    # ------------------------------------------------------------- create

    def create(
        self,
        task_id: str,
        workspace_id: str,
        question: str,
        generation_question: str,
        planner: str,
        steps: List[Step],
        request_id: str = "",
        rerun_of: str = "",
    ) -> None:
        now = _now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO agent_tasks("
                "id, workspace_id, request_id, rerun_of, question, generation_question, planner, status, stopped, "
                "answer, contexts_json, pending_index, error, created_at, updated_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    task_id, workspace_id, request_id, rerun_of, question, generation_question, planner,
                    "running", "", "", "[]", 0, "", now, now,
                ),
            )
            conn.executemany(
                "INSERT INTO agent_steps("
                "task_id, idx, tool, args_json, why, status, attempts, approved, "
                "summary, elapsed_ms, error, updated_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        task_id, index, step.tool,
                        json.dumps(step.args or {}, ensure_ascii=False),
                        step.why, "pending", 0, None, "", 0, "", now,
                    )
                    for index, step in enumerate(steps)
                ],
            )

    # -------------------------------------------------------------- read

    def _task_row(self, task_id: str) -> Optional[Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM agent_tasks WHERE id=?", (task_id,))
        return dict(row) if row is not None else None

    def _steps(self, task_id: str) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM agent_steps WHERE task_id=? ORDER BY idx", (task_id,)
        )
        return [dict(row) for row in rows]

    def get(self, task_id: str) -> Optional[Dict[str, Any]]:
        task = self._task_row(task_id)
        if task is None:
            return None
        steps = [_step_view(row) for row in self._steps(task_id)]
        contexts = _json_load(task["contexts_json"], [])
        pending = next((step for step in steps if step["status"] == "awaiting_approval"), None)
        events = self.events(task_id)
        return {
            "task_id": task["id"],
            "workspace": task["workspace_id"],
            "request_id": task["request_id"],
            "rerun_of": task["rerun_of"],
            "question": task["question"],
            "planner": task["planner"],
            "status": task["status"],
            "stopped": task["stopped"],
            "answer": task["answer"],
            "refused": bool(task["answer"].strip().startswith(NO_ANSWER)),
            "contexts": contexts,
            "steps": steps,
            "pending": pending,
            "events": events,
            "audit_chain": self._verify_event_list(task_id, events),
            "rerun_children": [
                {
                    "task_id": row["id"],
                    "status": row["status"],
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                }
                for row in self.db.query(
                    "SELECT id, status, created_at, updated_at FROM agent_tasks "
                    "WHERE rerun_of=? ORDER BY created_at DESC, id DESC",
                    (task_id,),
                )
            ],
            "error": task["error"],
            "created_at": task["created_at"],
            "updated_at": task["updated_at"],
        }

    @staticmethod
    def _task_filter(
        workspace_id: Optional[str], status: str = "", query: str = ""
    ) -> tuple[str, List[Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if workspace_id is not None:
            clauses.append("t.workspace_id=?")
            params.append(workspace_id)
        if status:
            clauses.append("t.status=?")
            params.append(status)
        if query.strip():
            escaped = (
                query.strip()
                .replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            pattern = f"%{escaped}%"
            clauses.append(
                "(t.question LIKE ? ESCAPE '\\' OR t.answer LIKE ? ESCAPE '\\' "
                "OR t.id LIKE ? ESCAPE '\\')"
            )
            params.extend([pattern, pattern, pattern])
        clause = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        return clause, params

    def count_tasks(
        self, workspace_id: str, status: str = "", query: str = ""
    ) -> int:
        clause, params = self._task_filter(workspace_id, status, query)
        row = self.db.query_one(
            f"SELECT COUNT(*) AS n FROM agent_tasks t{clause}", tuple(params)
        )
        return int(row["n"]) if row is not None else 0

    def list_tasks(
        self,
        workspace_id: str,
        limit: int = 20,
        status: str = "",
        query: str = "",
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        clause, params = self._task_filter(workspace_id, status, query)
        sql = (
            "SELECT t.id, t.workspace_id, t.rerun_of, t.question, t.planner, t.status, t.stopped, "
            "t.answer, t.created_at, t.updated_at, "
            "(SELECT COUNT(*) FROM agent_steps s WHERE s.task_id=t.id) AS total_steps, "
            "(SELECT COUNT(*) FROM agent_steps s WHERE s.task_id=t.id AND s.status='done') AS done_steps, "
            "(SELECT tool FROM agent_steps s WHERE s.task_id=t.id AND s.status='awaiting_approval' LIMIT 1) AS pending_tool "
            f"FROM agent_tasks t{clause} ORDER BY t.updated_at DESC, t.created_at DESC "
            "LIMIT ? OFFSET ?"
        )
        params.extend([limit, offset])
        rows = self.db.query(sql, tuple(params))
        return [
            {
                "task_id": row["id"],
                "workspace": row["workspace_id"],
                "rerun_of": row["rerun_of"],
                "question": row["question"],
                "planner": row["planner"],
                "status": row["status"],
                "stopped": row["stopped"],
                "answer": row["answer"],
                "total_steps": row["total_steps"],
                "done_steps": row["done_steps"],
                "pending_tool": row["pending_tool"] or "",
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]

    def status_counts(
        self, workspace_id: Optional[str] = None, query: str = ""
    ) -> Dict[str, int]:
        counts = {
            "all": 0, "running": 0, "awaiting_approval": 0,
            "completed": 0, "cancelled": 0, "failed": 0,
        }
        clause, params = self._task_filter(workspace_id, "", query)
        rows = self.db.query(
            f"SELECT t.status, COUNT(*) AS n FROM agent_tasks t{clause} GROUP BY t.status",
            tuple(params),
        )
        for row in rows:
            count = int(row["n"])
            counts[str(row["status"])] = count
            counts["all"] += count
        return counts

    def list_running_tasks(self) -> List[Dict[str, str]]:
        """Tasks left running by a crashed process, oldest first."""
        rows = self.db.query(
            "SELECT id, workspace_id FROM agent_tasks "
            "WHERE status='running' ORDER BY updated_at, created_at"
        )
        return [
            {"task_id": str(row["id"]), "workspace_id": str(row["workspace_id"] or "")}
            for row in rows
        ]

    def delete(self, task_id: str) -> None:
        self.db.execute("DELETE FROM agent_tasks WHERE id=?", (task_id,))

    def delete_finished(
        self,
        workspace_id: str,
        status: str = "",
        query: str = "",
    ) -> int:
        """Delete finished tasks in one workspace, optionally narrowed by status
        and keyword. Notes are preserved; active tasks are never touched."""
        terminal = ("completed", "cancelled", "failed")
        if status and status not in terminal:
            raise TaskError("只能清理已结束任务")
        clause, params = self._task_filter(workspace_id, "", query)
        if status:
            clause += " AND t.status=?"
            params.append(status)
        else:
            clause += " AND t.status IN (?,?,?)"
            params.extend(terminal)
        cur = self.db.execute(
            f"DELETE FROM agent_tasks WHERE id IN (SELECT t.id FROM agent_tasks t{clause})",
            tuple(params),
        )
        return int(cur.rowcount or 0)

    @staticmethod
    def _event_hash(
        task_id: str, at: float, event: str, detail: str, prev_hash: str
    ) -> str:
        raw = f"{task_id}\n{float(at):.3f}\n{event}\n{detail}\n{prev_hash}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _backfill_event_hashes(self) -> None:
        """Upgrade pre-v6 audit events into a hash chain without losing rows."""
        with self._event_lock:
            task_rows = self.db.query(
                "SELECT DISTINCT task_id FROM agent_task_events WHERE hash=''"
            )
            for task_row in task_rows:
                task_id = str(task_row["task_id"])
                rows = self.db.query(
                    "SELECT id, at, event, detail FROM agent_task_events "
                    "WHERE task_id=? ORDER BY id",
                    (task_id,),
                )
                prev = ""
                for row in rows:
                    digest = self._event_hash(
                        task_id, row["at"], row["event"], row["detail"], prev
                    )
                    self.db.execute(
                        "UPDATE agent_task_events SET prev_hash=?, hash=? WHERE id=?",
                        (prev, digest, row["id"]),
                    )
                    prev = digest

    @staticmethod
    def _anchor_secret() -> str:
        return os.environ.get("RAG_AUDIT_ANCHOR_KEY", "").strip()

    @staticmethod
    def _anchor_mac(secret: str, task_id: str, count: int, head_hash: str) -> str:
        raw = f"{task_id}\n{int(count)}\n{head_hash}"
        return hmac.new(secret.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()

    def add_event(self, task_id: str, event: str, detail: str = "") -> None:
        event = event[:60]
        detail = detail[:500]
        at = _now()
        with self._event_lock:
            previous = self.db.query_one(
                "SELECT hash FROM agent_task_events WHERE task_id=? ORDER BY id DESC LIMIT 1",
                (task_id,),
            )
            prev_hash = str(previous["hash"]) if previous is not None else ""
            digest = self._event_hash(task_id, at, event, detail, prev_hash)
            self.db.execute(
                "INSERT INTO agent_task_events("
                "task_id, at, event, detail, prev_hash, hash"
                ") VALUES (?,?,?,?,?,?)",
                (task_id, at, event, detail, prev_hash, digest),
            )
            secret = self._anchor_secret()
            if secret:
                count_row = self.db.query_one(
                    "SELECT COUNT(*) AS n FROM agent_task_events WHERE task_id=?",
                    (task_id,),
                )
                anchor = self._anchor_mac(
                    secret, task_id, int(count_row["n"]), digest
                )
                self.db.execute(
                    "UPDATE agent_tasks SET audit_anchor=? WHERE id=?",
                    (anchor, task_id),
                )
            else:
                # A stale anchor from an earlier key would look like tampering;
                # clear it when new events are appended without a configured key.
                self.db.execute(
                    "UPDATE agent_tasks SET audit_anchor='' WHERE id=?",
                    (task_id,),
                )

    def events(self, task_id: str) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT at, event, detail, prev_hash, hash FROM agent_task_events "
            "WHERE task_id=? ORDER BY id",
            (task_id,),
        )
        return [dict(row) for row in rows]

    def _verify_event_list(
        self, task_id: str, events: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        secret = self._anchor_secret()
        stored_anchor = ""
        if secret:
            anchor_row = self.db.query_one(
                "SELECT audit_anchor FROM agent_tasks WHERE id=?", (task_id,)
            )
            stored_anchor = str(anchor_row["audit_anchor"] or "") if anchor_row else ""
        anchor_meta = {
            "enabled": bool(secret),
            "anchored": bool(secret and stored_anchor and events),
            "valid": None,
            "reason": "",
        } if secret else None

        prev = ""
        for index, event in enumerate(events):
            expected = self._event_hash(
                task_id, event["at"], event["event"], event["detail"], prev
            )
            if event.get("prev_hash", "") != prev or event.get("hash", "") != expected:
                reason = "prev_hash mismatch" if event.get("prev_hash", "") != prev else "hash mismatch"
                result: Dict[str, Any] = {
                    "valid": False,
                    "count": len(events),
                    "broken_at": index,
                    "reason": reason,
                }
                if anchor_meta is not None:
                    if stored_anchor:
                        anchor_meta["valid"] = False
                        anchor_meta["reason"] = "chain broken"
                    result["anchor"] = anchor_meta
                return result
            prev = expected

        result = {
            "valid": True,
            "count": len(events),
            "broken_at": None,
            "reason": "",
        }
        if anchor_meta is not None:
            if events and stored_anchor:
                expected_anchor = self._anchor_mac(secret, task_id, len(events), prev)
                if hmac.compare_digest(stored_anchor, expected_anchor):
                    anchor_meta["valid"] = True
                else:
                    anchor_meta["valid"] = False
                    anchor_meta["reason"] = "anchor mismatch"
                    result = {
                        "valid": False,
                        "count": len(events),
                        "broken_at": len(events) - 1,
                        "reason": "anchor mismatch",
                    }
            elif events and not stored_anchor:
                anchor_meta["reason"] = "anchor missing"
            result["anchor"] = anchor_meta
        return result

    def verify_events(self, task_id: str) -> Dict[str, Any]:
        """Recompute the per-task hash chain and report the first broken entry."""
        return self._verify_event_list(task_id, self.events(task_id))

    def audit_overview(self, workspace_id: str) -> Dict[str, Any]:
        """Workspace-wide integrity summary: recompute every task's hash chain
        and, when configured, verify its HMAC anchor."""
        rows = self.db.query(
            "SELECT id, question, status FROM agent_tasks WHERE workspace_id=? "
            "ORDER BY updated_at DESC, created_at DESC",
            (workspace_id,),
        )
        anchor_enabled = bool(self._anchor_secret())
        events_total = 0
        passed = 0
        broken = 0
        anchored = 0
        missing = 0
        anchor_broken = 0
        issues: List[Dict[str, Any]] = []
        for row in rows:
            task_id = str(row["id"])
            events = self.events(task_id)
            events_total += len(events)
            result = self._verify_event_list(task_id, events)
            anchor = result.get("anchor") or {}
            base_issue = {
                "task_id": task_id,
                "question": str(row["question"]),
                "status": str(row["status"]),
            }
            if result["valid"]:
                passed += 1
                if anchor_enabled:
                    if anchor.get("valid") is True:
                        anchored += 1
                    elif anchor.get("valid") is False:
                        anchor_broken += 1
                        issues.append({
                            **base_issue,
                            "kind": "anchor",
                            "reason": "anchor mismatch",
                            "broken_at": result.get("broken_at"),
                        })
                    else:
                        missing += 1
                        issues.append({
                            **base_issue,
                            "kind": "anchor",
                            "reason": anchor.get("reason") or "anchor missing",
                            "broken_at": None,
                        })
            else:
                broken += 1
                reason = str(result.get("reason") or "invalid")
                if anchor_enabled and reason == "anchor mismatch":
                    anchor_broken += 1
                issues.append({
                    **base_issue,
                    "kind": "anchor" if reason == "anchor mismatch" else "chain",
                    "reason": reason,
                    "broken_at": result.get("broken_at"),
                })
        return {
            "workspace": workspace_id,
            "tasks": len(rows),
            "events": events_total,
            "passed": passed,
            "broken": broken,
            "anchor": {
                "enabled": anchor_enabled,
                "anchored": anchored,
                "missing": missing,
                "broken": anchor_broken,
            },
            "healthy": broken == 0 and missing == 0 and anchor_broken == 0,
            "issues": issues[:20],
            "truncated": len(issues) > 20,
            "checked_at": _now(),
        }

    def find_by_request_id(self, workspace_id: str, request_id: str) -> Optional[str]:
        if not request_id:
            return None
        row = self.db.query_one(
            "SELECT id FROM agent_tasks WHERE workspace_id=? AND request_id=? LIMIT 1",
            (workspace_id, request_id),
        )
        return str(row["id"]) if row is not None else None

    def generation_question(self, task_id: str) -> str:
        row = self.db.query_one(
            "SELECT generation_question FROM agent_tasks WHERE id=?", (task_id,)
        )
        return str(row["generation_question"]) if row is not None else ""

    # ------------------------------------------------------------- update

    def update_task(self, task_id: str, **fields: Any) -> None:
        values = {key: value for key, value in fields.items() if key in self._TASK_FIELDS}
        values["updated_at"] = _now()
        assignments = ", ".join(f"{key}=?" for key in values)
        self.db.execute(
            f"UPDATE agent_tasks SET {assignments} WHERE id=?",
            (*values.values(), task_id),
        )

    def update_step(self, task_id: str, idx: int, **fields: Any) -> None:
        values = {key: value for key, value in fields.items() if key in self._STEP_FIELDS}
        values["updated_at"] = _now()
        assignments = ", ".join(f"{key}=?" for key in values)
        self.db.execute(
            f"UPDATE agent_steps SET {assignments} WHERE task_id=? AND idx=?",
            (*values.values(), task_id, idx),
        )

    # -------------------------------------------------------------- notes

    def save_note(self, task_id: str, workspace_id: str, content: str) -> str:
        """Idempotent write: same task + workspace + content always maps to one id."""
        digest = hashlib.sha256(f"{workspace_id}|{task_id}|{content}".encode("utf-8")).hexdigest()
        note_id = f"note-{digest[:12]}"
        now = _now()
        self.db.execute(
            "INSERT OR IGNORE INTO agent_notes("
            "id, workspace_id, content, task_id, created_at, updated_at"
            ") VALUES (?,?,?,?,?,?)",
            (note_id, workspace_id, content, task_id, now, now),
        )
        return note_id

    _NOTE_SELECT = (
        "SELECT n.id, n.workspace_id, n.content, n.task_id, n.created_at, n.updated_at, "
        "t.question AS source_question, t.status AS source_status "
        "FROM agent_notes n "
        "LEFT JOIN agent_tasks t ON t.id=n.task_id AND t.workspace_id=n.workspace_id"
    )

    @staticmethod
    def _note_filter(workspace_id: str, query: str = "") -> tuple[str, List[Any]]:
        clause = " WHERE n.workspace_id=?"
        params: List[Any] = [workspace_id]
        if query.strip():
            escaped = (
                query.strip()
                .replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            clause += " AND n.content LIKE ? ESCAPE '\\'"
            params.append(f"%{escaped}%")
        return clause, params

    def count_notes(self, workspace_id: str, query: str = "") -> int:
        clause, params = self._note_filter(workspace_id, query)
        row = self.db.query_one(
            f"SELECT COUNT(*) AS n FROM agent_notes n{clause}", tuple(params)
        )
        return int(row["n"]) if row is not None else 0

    def list_notes(
        self,
        workspace_id: str,
        limit: Optional[int] = None,
        offset: int = 0,
        query: str = "",
    ) -> List[Dict[str, Any]]:
        clause, params = self._note_filter(workspace_id, query)
        sql = f"{self._NOTE_SELECT}{clause} ORDER BY n.updated_at DESC, n.created_at DESC"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])
        rows = self.db.query(sql, tuple(params))
        return [dict(row) for row in rows]

    def update_note(
        self, note_id: str, workspace_id: str, content: str
    ) -> Optional[Dict[str, Any]]:
        """Edit note content inside its workspace; task/audit stays untouched."""
        row = self.db.query_one(
            "SELECT id FROM agent_notes WHERE id=? AND workspace_id=?",
            (note_id, workspace_id),
        )
        if row is None:
            return None
        self.db.execute(
            "UPDATE agent_notes SET content=?, updated_at=? WHERE id=? AND workspace_id=?",
            (content, _now(), note_id, workspace_id),
        )
        saved = self.db.query_one(
            f"{self._NOTE_SELECT} WHERE n.id=? AND n.workspace_id=?",
            (note_id, workspace_id),
        )
        return dict(saved) if saved is not None else None

    def delete_note(self, note_id: str, workspace_id: str) -> bool:
        """Delete one note inside its workspace; tasks and audit events stay."""
        row = self.db.query_one(
            "SELECT id FROM agent_notes WHERE id=? AND workspace_id=?",
            (note_id, workspace_id),
        )
        if row is None:
            return False
        self.db.execute(
            "DELETE FROM agent_notes WHERE id=? AND workspace_id=?",
            (note_id, workspace_id),
        )
        return True


class TaskRuntime:
    """Execute a plan step by step, checkpointing after every transition."""

    def __init__(self, task_store: AgentTaskStore, provider):
        self.store = task_store
        self.provider = provider
        self._locks_guard = threading.Lock()
        self._locks: Dict[str, threading.RLock] = {}
        self._create_lock = threading.Lock()

    def _lock_for(self, task_id: str) -> threading.RLock:
        with self._locks_guard:
            lock = self._locks.get(task_id)
            if lock is None:
                lock = threading.RLock()
                self._locks[task_id] = lock
            return lock

    def _tools(self, kb: KnowledgeStore, task_id: str, workspace_id: str) -> Dict[str, Tool]:
        tools = build_registry(kb)
        tools["save_note"] = make_save_note_tool(
            lambda content: self.store.save_note(task_id, workspace_id, content)
        )
        tools["list_notes"] = make_list_notes_tool(
            lambda: self.store.list_notes(workspace_id)
        )
        return tools

    # ------------------------------------------------------------- create

    def create(
        self,
        kb: KnowledgeStore,
        question: str,
        workspace_id: str = "",
        generation_question: str = "",
        request_id: str = "",
        rerun_of: str = "",
    ) -> Dict[str, Any]:
        question = (question or "").strip()
        if not question:
            raise TaskError("问题不能为空")
        with self._create_lock:
            existing_id = self.store.find_by_request_id(workspace_id, request_id)
            if existing_id is not None:
                return self.store.get(existing_id)  # type: ignore[return-value]
            task_id = uuid.uuid4().hex[:16]
            tools = self._tools(kb, task_id, workspace_id)
            steps, planner_name = plan(self.provider, question, tools)
            with self._lock_for(task_id):
                self.store.create(
                    task_id, workspace_id, question,
                    generation_question or question, planner_name, steps,
                    request_id=request_id, rerun_of=rerun_of,
                )
                created_detail = f"planner={planner_name}; steps={len(steps)}"
                if rerun_of:
                    created_detail += f"; rerun_of={rerun_of}"
                self.store.add_event(task_id, "created", created_detail)
                return self._advance_locked(task_id, kb)

    # ------------------------------------------------------------- resume

    def advance(self, task_id: str, kb: KnowledgeStore) -> Dict[str, Any]:
        with self._lock_for(task_id):
            return self._advance_locked(task_id, kb)

    def resume(
        self, task_id: str, kb: KnowledgeStore, reason: str = "process restart recovery"
    ) -> Dict[str, Any]:
        """Resume a running task after a process restart; terminal states conflict."""
        with self._lock_for(task_id):
            task = self.store.get(task_id)
            if task is None:
                raise TaskNotFound("任务不存在")
            if task["status"] == "awaiting_approval":
                raise TaskConflict("任务在等待审批，请调用 approve")
            if task["status"] in TERMINAL_STATUSES:
                raise TaskConflict(f"任务已结束：{task['status']}")
            self.store.add_event(task_id, "resumed", reason)
            return self._advance_locked(task_id, kb)

    def approve(
        self,
        task_id: str,
        kb: KnowledgeStore,
        approved: bool = True,
        comment: str = "",
        approver: str = "",
    ) -> Dict[str, Any]:
        with self._lock_for(task_id):
            task = self.store.get(task_id)
            if task is None:
                raise TaskNotFound("任务不存在")
            if task["status"] != "awaiting_approval":
                raise TaskConflict(f"任务当前状态是 {task['status']}，不在等待审批")
            pending = task["pending"]
            if pending is None:
                raise TaskConflict("没有待审批步骤")
            note = (comment or "").strip()
            reviewer = (approver or "").strip()
            if len(note) > 500:
                raise TaskError("审批意见不能超过 500 字")
            if len(reviewer) > 80:
                raise TaskError("审批人不能超过 80 字")
            idx = pending["index"]
            detail = f"{pending['tool']} @step {idx}"
            if note:
                detail += f" · {note}"
            if reviewer:
                detail += f" · 审批人：{reviewer}"
            if approved:
                self.store.update_step(
                    task_id, idx, approved=1, status="pending",
                    approver=reviewer, approval_note=note,
                    summary="已批准，继续执行", error="",
                )
                self.store.update_task(task_id, status="running")
                self.store.add_event(task_id, "approved", detail)
                return self._advance_locked(task_id, kb)
            self.store.update_step(
                task_id, idx, approved=0, status="rejected",
                approver=reviewer, approval_note=note,
                summary="人工拒绝，已取消", error="",
            )
            self.store.update_task(
                task_id, status="cancelled", stopped="approval_rejected", pending_index=idx,
            )
            self.store.add_event(task_id, "rejected", detail)
            return self.store.get(task_id)  # type: ignore[return-value]

    def retry(self, task_id: str, kb: KnowledgeStore) -> Dict[str, Any]:
        """Re-run a failed task, resetting only its failed steps."""
        with self._lock_for(task_id):
            task = self.store.get(task_id)
            if task is None:
                raise TaskNotFound("任务不存在")
            if task["status"] != "failed":
                raise TaskConflict(f"只有失败任务可以重试，当前状态是 {task['status']}")
            for row in self.store._steps(task_id):
                if row["status"] in {"failed", "retrying"}:
                    self.store.update_step(
                        task_id, row["idx"], status="pending", attempts=0,
                        summary="等待重试", error="",
                    )
            self.store.update_task(task_id, status="running", stopped="", error="")
            self.store.add_event(task_id, "retry", "failed steps reset")
            return self._advance_locked(task_id, kb)

    def rerun(self, task_id: str, kb: KnowledgeStore) -> Dict[str, Any]:
        """Start a fresh task with the same question, keeping lineage to the old one."""
        with self._lock_for(task_id):
            source = self.store.get(task_id)
            if source is None:
                raise TaskNotFound("任务不存在")
            if source["status"] not in TERMINAL_STATUSES:
                raise TaskConflict(
                    f"只有已结束任务可以再次运行，当前状态是 {source['status']}"
                )
            generation_question = (
                self.store.generation_question(task_id) or source["question"]
            )
            return self.create(
                kb,
                source["question"],
                workspace_id=source["workspace"],
                generation_question=generation_question,
                rerun_of=task_id,
            )

    def delete(self, task_id: str) -> Dict[str, Any]:
        """Delete a terminal task; steps cascade, saved notes are kept."""
        with self._lock_for(task_id):
            task = self.store.get(task_id)
            if task is None:
                raise TaskNotFound("任务不存在")
            if task["status"] not in TERMINAL_STATUSES:
                raise TaskConflict(f"任务尚未结束：{task['status']}")
            self.store.delete(task_id)
            return {"deleted": task_id}

    def cancel(self, task_id: str) -> Dict[str, Any]:
        with self._lock_for(task_id):
            task = self.store.get(task_id)
            if task is None:
                raise TaskNotFound("任务不存在")
            if task["status"] in TERMINAL_STATUSES:
                raise TaskConflict(f"任务已结束：{task['status']}")
            self.store.update_task(task_id, status="cancelled", stopped="cancelled")
            self.store.add_event(task_id, "cancelled", "cancelled by user")
            return self.store.get(task_id)  # type: ignore[return-value]

    # ------------------------------------------------------------ internal

    def _execute_step(
        self,
        task_id: str,
        idx: int,
        tools: Dict[str, Tool],
        step: Dict[str, Any],
        contexts: List[Dict[str, Any]],
    ) -> bool:
        tool = tools.get(step["tool"])
        if tool is None:
            self.store.update_step(
                task_id, idx, status="failed", error=f"未知工具：{step['tool']}",
                summary=f"没有名为 {step['tool']} 的工具",
            )
            return False

        max_attempts = 1 + max(0, int(tool.max_retries))
        attempts = int(step.get("attempts") or 0)
        if step["status"] == "done":
            return True

        while attempts < max_attempts:
            attempts += 1
            self.store.update_step(
                task_id, idx, attempts=attempts, status="running", error="",
            )
            started = time.perf_counter()
            try:
                result = run_tool(tools, step["tool"], step["args"])
                elapsed = result.elapsed_ms or int((time.perf_counter() - started) * 1000)
                self.store.update_step(
                    task_id, idx, status="done", summary=result.summary,
                    elapsed_ms=elapsed, error="",
                )
                contexts.extend(_result_to_contexts(step["tool"], result))
                self.store.update_task(
                    task_id, contexts_json=json.dumps(contexts, ensure_ascii=False)
                )
                return True
            except ToolError as exc:
                elapsed = int((time.perf_counter() - started) * 1000)
                self.store.update_step(
                    task_id, idx, status="failed", summary=str(exc),
                    elapsed_ms=elapsed, error=str(exc),
                )
                return False
            except Exception as exc:  # transient bug/provider error: retry idempotent read tools
                elapsed = int((time.perf_counter() - started) * 1000)
                message = f"{type(exc).__name__}: {exc}"
                if attempts < max_attempts:
                    self.store.update_step(
                        task_id, idx, status="retrying", summary=message,
                        elapsed_ms=elapsed, error=message,
                    )
                    time.sleep(0.05 * attempts)
                    continue
                self.store.update_step(
                    task_id, idx, status="failed", summary=message,
                    elapsed_ms=elapsed, error=message,
                )
                return False
        return False

    def _advance_locked(self, task_id: str, kb: KnowledgeStore) -> Dict[str, Any]:
        task = self.store.get(task_id)
        if task is None:
            raise TaskNotFound("任务不存在")
        if task["status"] in TERMINAL_STATUSES:
            return task

        tools = self._tools(kb, task_id, task["workspace"])
        contexts: List[Dict[str, Any]] = list(task["contexts"])
        steps = self.store._steps(task_id)
        seen: set[str] = set()
        stopped = task["stopped"]

        for row in steps:
            fresh = self.store.get(task_id)
            if fresh is None:
                raise TaskNotFound("任务不存在")
            if fresh["status"] in TERMINAL_STATUSES:
                return fresh
            idx = row["idx"]
            step = _step_view(row)
            if step["status"] == "done":
                seen.add(_signature(step["tool"], step["args"]))
                continue
            if step["status"] in {"failed", "rejected"}:
                continue
            if step["status"] == "running":
                # Process died mid-execution. Reset the attempt budget so the
                # idempotent write can be safely re-run on resume.
                self.store.update_step(
                    task_id, idx, status="pending", attempts=0,
                    summary="上次执行中断，重新执行", error="",
                )
                step.update(status="pending", attempts=0, summary="上次执行中断，重新执行", error="")

            signature = _signature(step["tool"], step["args"])
            if signature in seen:
                self.store.update_step(
                    task_id, idx, status="failed",
                    summary="重复调用同一工具与参数，已中断", error="repeat",
                )
                self.store.update_task(task_id, stopped="repeat", pending_index=idx)
                stopped = "repeat"
                break
            seen.add(signature)

            tool = tools.get(step["tool"])
            if tool is None:
                self._execute_step(task_id, idx, tools, step, contexts)
                continue

            if tool.requires_approval and step["approved"] is None:
                self.store.update_step(
                    task_id, idx, status="awaiting_approval",
                    summary="等待人工确认",
                )
                self.store.update_task(
                    task_id, status="awaiting_approval",
                    pending_index=idx, stopped=stopped,
                )
                self.store.add_event(
                    task_id, "awaiting_approval", f"{step['tool']} @step {idx}",
                )
                return self.store.get(task_id)  # type: ignore[return-value]

            if step["approved"] is False and tool.requires_approval:
                self.store.update_step(
                    task_id, idx, status="rejected", summary="人工拒绝，已取消",
                )
                self.store.update_task(
                    task_id, status="cancelled", stopped="approval_rejected",
                    pending_index=idx,
                )
                return self.store.get(task_id)  # type: ignore[return-value]

            ok = self._execute_step(task_id, idx, tools, step, contexts)
            if not ok:
                continue
            fresh = self.store.get(task_id)
            if fresh is not None and fresh["status"] in TERMINAL_STATUSES:
                return fresh
            self.store.update_task(task_id, pending_index=idx + 1)

        task = self.store.get(task_id)
        if task is None:
            raise TaskNotFound("任务不存在")
        if task["status"] in TERMINAL_STATUSES:
            return task

        contexts = list(task["contexts"])
        if not contexts:
            # Same contract as /api/agent: an agent that returns nothing is
            # worse than the RAG it replaced. Degrade to one plain retrieval.
            hits = kb.search(task["question"], top_k=4)
            contexts = [
                {"title": chunk.doc_title, "text": chunk.text, "score": round(score, 3)}
                for chunk, score in hits
            ]
            stopped = "fallback_search"
            self.store.update_task(
                task_id, contexts_json=json.dumps(contexts, ensure_ascii=False)
            )

        gen_q = self.store.generation_question(task_id) or task["question"]
        try:
            answer = self.provider.generate(gen_q, contexts)
        except Exception as exc:  # keep the task inspectable instead of 500
            self.store.update_task(
                task_id, status="failed", stopped=stopped or "failed",
                error=f"{type(exc).__name__}: {exc}",
            )
            self.store.add_event(
                task_id, "failed", f"{type(exc).__name__}: {exc}",
            )
            return self.store.get(task_id)  # type: ignore[return-value]

        fresh = self.store.get(task_id)
        if fresh is None:
            raise TaskNotFound("任务不存在")
        if fresh["status"] in TERMINAL_STATUSES:
            return fresh
        final_stopped = stopped if stopped in {"repeat", "fallback_search"} else "completed"
        self.store.update_task(
            task_id, status="completed",
            stopped=final_stopped,
            answer=answer, contexts_json=json.dumps(contexts, ensure_ascii=False),
            pending_index=len(steps), error="",
        )
        self.store.add_event(task_id, "completed", f"stopped={final_stopped}")
        return self.store.get(task_id)  # type: ignore[return-value]


def recover_running_tasks(
    task_store: AgentTaskStore,
    runtime: TaskRuntime,
    resolve_store,
) -> List[Dict[str, Any]]:
    """Recover tasks left in ``running`` by a previous process.

    Called automatically on service startup. A bad workspace or a race with a
    manual resume must not stop the rest of the recovery pass, so each task is
    isolated and reported in the returned list.
    """
    results: List[Dict[str, Any]] = []
    for row in task_store.list_running_tasks():
        task_id = row["task_id"]
        workspace_id = row["workspace_id"]
        try:
            kb = resolve_store(workspace_id)
            task = runtime.resume(task_id, kb, reason="automatic startup recovery")
            results.append({
                "task_id": task_id,
                "status": task["status"],
                "error": "",
            })
        except TaskConflict:
            task = task_store.get(task_id)
            results.append({
                "task_id": task_id,
                "status": task["status"] if task is not None else "missing",
                "error": "",
            })
        except Exception as exc:  # one broken task must not block startup
            results.append({
                "task_id": task_id,
                "status": "error",
                "error": f"{type(exc).__name__}: {exc}",
            })
    return results
