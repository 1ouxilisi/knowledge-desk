"""Answer feedback: reader verdicts attached to a generated answer.

Feedback is deliberately small and admin-only to read: a verdict (up/down),
an optional note, the question, and an excerpt of the answer (capped at 1200
characters so the database does not grow by one full prompt/answer pair per
click).  It closes the loop for a product deployment where the people who use
the knowledge base are not the people who maintain it.
"""

from __future__ import annotations

import csv
import io
from typing import Any, Dict, List, Optional

from .audit_report import _csv_safe, _when

MAX_QUESTION = 1000
MAX_ANSWER = 8000
MAX_NOTE = 500
MAX_EXCERPT = 1200
MAX_EXPORT = 5000


def validate_feedback(
    verdict: Any, question: Any, answer: Any, note: Any = ""
) -> Dict[str, str]:
    if verdict not in {"up", "down"}:
        raise ValueError("verdict 只能是 up 或 down")
    q = str(question or "").strip()
    a = str(answer or "").strip()
    n = str(note or "").strip()
    if not q:
        raise ValueError("question 不能为空")
    if not a:
        raise ValueError("answer 不能为空")
    if len(q) > MAX_QUESTION:
        raise ValueError(f"question 最长 {MAX_QUESTION} 字")
    if len(a) > MAX_ANSWER:
        raise ValueError(f"answer 最长 {MAX_ANSWER} 字")
    if len(n) > MAX_NOTE:
        raise ValueError(f"note 最长 {MAX_NOTE} 字")
    return {"question": q, "answer_excerpt": a[:MAX_EXCERPT], "note": n, "verdict": verdict}


def create_feedback(
    db,
    *,
    user_id: str,
    workspace_id: str = "",
    question: str,
    answer: str,
    verdict: str,
    note: str = "",
    mode: str = "",
) -> Dict[str, Any]:
    cleaned = validate_feedback(verdict, question, answer, note)
    cursor = db.execute(
        "INSERT INTO answer_feedback(created_at, user_id, workspace_id, question, "
        "answer_excerpt, verdict, note, mode) VALUES (?,?,?,?,?,?,?,?)",
        (
            __import__("time").time(),
            user_id or "",
            workspace_id or "",
            cleaned["question"],
            cleaned["answer_excerpt"],
            cleaned["verdict"],
            cleaned["note"],
            str(mode or "")[:30],
        ),
    )
    return {"id": cursor.lastrowid, "ok": True}


def _row_to_item(row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "at": row["created_at"],
        "user_id": row["user_id"],
        "workspace_id": row["workspace_id"],
        "question": row["question"],
        "answer_excerpt": row["answer_excerpt"],
        "verdict": row["verdict"],
        "note": row["note"],
        "mode": row["mode"],
    }


def query_feedback(
    db,
    *,
    verdict: str = "",
    q: str = "",
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    if verdict not in {"", "up", "down"}:
        raise ValueError("verdict 只能是 up、down 或留空")
    limit = max(1, min(int(limit), MAX_EXPORT + 1))
    offset = max(0, int(offset))
    clauses: List[str] = []
    params: List[Any] = []
    if verdict:
        clauses.append("verdict=?")
        params.append(verdict)
    if q.strip():
        needle = f"%{q.strip()}%"
        clauses.append(
            "(question LIKE ? OR answer_excerpt LIKE ? OR note LIKE ? OR workspace_id LIKE ?)"
        )
        params.extend([needle, needle, needle, needle])
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    total = db.query_one(f"SELECT COUNT(*) AS n FROM answer_feedback{where}", tuple(params))["n"]
    rows = db.query(
        f"SELECT * FROM answer_feedback{where} ORDER BY id DESC LIMIT ? OFFSET ?",
        tuple(params) + (limit, offset),
    )
    counts = {"up": 0, "down": 0}
    for row in db.query("SELECT verdict, COUNT(*) AS n FROM answer_feedback GROUP BY verdict"):
        if row["verdict"] in counts:
            counts[row["verdict"]] = row["n"]
    return {
        "items": [_row_to_item(row) for row in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
        "counts": counts,
    }


def render_feedback_csv(items: List[Dict[str, Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow([
        "at", "verdict", "question", "answer_excerpt", "note",
        "user_id", "workspace_id", "mode",
    ])
    for item in items:
        writer.writerow([
            _csv_safe(_when(item.get("at"))),
            _csv_safe(item.get("verdict") or ""),
            _csv_safe(item.get("question") or ""),
            _csv_safe(item.get("answer_excerpt") or ""),
            _csv_safe(item.get("note") or ""),
            _csv_safe(item.get("user_id") or ""),
            _csv_safe(item.get("workspace_id") or ""),
            _csv_safe(item.get("mode") or ""),
        ])
    return buffer.getvalue()
