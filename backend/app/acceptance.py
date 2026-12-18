"""Delivery acceptance self-check and Markdown report.

Used by channel partners before handing the deployment to a customer. It only
reads local state; no secrets (API keys, password hashes) are included.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any, Dict, List

from . import backup_store
from . import branding
from .auth import list_users
from .config import settings
from .db import Database, SCHEMA_VERSION
from .metrics import Metrics
from .workspaces import list_workspaces


def _check(key: str, label: str, status: str, detail: str) -> Dict[str, Any]:
    return {"key": key, "label": label, "status": status, "detail": detail}


def _safe(value: str) -> str:
    return (value or "").replace("|", "\\|").replace("\n", " ").strip()


def build_report(db: Database) -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []

    # ---- database ---------------------------------------------------------
    try:
        row = db.query_one("PRAGMA quick_check")
        quick = str(row[0]) if row is not None else "unknown"
    except Exception as exc:
        quick = f"error: {exc}"
    db_size = 0
    try:
        db_size = os.path.getsize(db.path)
    except OSError:
        pass
    checks.append(
        _check(
            "db_quick_check",
            "SQLite 数据库完整性",
            "pass" if quick == "ok" else "fail",
            f"PRAGMA quick_check = {quick}；数据库 {db_size} 字节",
        )
    )

    try:
        row = db.query_one("PRAGMA user_version")
        schema = int(row[0]) if row is not None else 0
    except Exception:
        schema = 0
    checks.append(
        _check(
            "schema_version",
            "数据库结构版本",
            "pass" if schema == SCHEMA_VERSION else "fail",
            f"当前 v{schema}，期望 v{SCHEMA_VERSION}",
        )
    )

    # ---- referential and index integrity ---------------------------------
    try:
        fk_rows = db.query("PRAGMA foreign_key_check")
        fk_violations = len(fk_rows)
    except Exception as exc:
        fk_violations = -1
        fk_rows = []
        fk_error = str(exc)
    checks.append(
        _check(
            "foreign_key_check",
            "外键完整性",
            "pass" if fk_violations == 0 else "fail",
            "PRAGMA foreign_key_check 通过"
            if fk_violations == 0
            else f"发现 {fk_violations} 条外键违规"
            + (f"：{fk_error}" if fk_violations < 0 else ""),
        )
    )

    declared_row = db.query_one(
        "SELECT COALESCE(SUM(chunk_count),0) AS declared FROM documents"
    )
    declared_chunks = int(declared_row["declared"]) if declared_row else 0
    actual_row = db.query_one("SELECT COUNT(*) AS n FROM chunks")
    actual_chunks = int(actual_row["n"]) if actual_row else 0
    embed_row = db.query_one("SELECT COUNT(*) AS n FROM embeddings")
    embeddings_count = int(embed_row["n"]) if embed_row else 0
    orphan_row = db.query_one(
        "SELECT COUNT(*) AS n FROM chunks c LEFT JOIN documents d ON d.id=c.doc_id "
        "WHERE d.id IS NULL"
    )
    orphan_chunks = int(orphan_row["n"]) if orphan_row else 0
    missing_embed_row = db.query_one(
        "SELECT COUNT(*) AS n FROM chunks c LEFT JOIN embeddings e ON e.chunk_id=c.id "
        "WHERE e.chunk_id IS NULL"
    )
    missing_embeddings = int(missing_embed_row["n"]) if missing_embed_row else 0
    mismatch_rows = db.query(
        "SELECT d.title, d.chunk_count AS declared, COUNT(c.id) AS actual "
        "FROM documents d LEFT JOIN chunks c ON c.doc_id=d.id "
        "GROUP BY d.id HAVING declared != actual ORDER BY d.created_at"
    )
    index_ok = (
        declared_chunks == actual_chunks == embeddings_count
        and not mismatch_rows
        and orphan_chunks == 0
        and missing_embeddings == 0
    )
    mismatch_detail = ""
    if mismatch_rows:
        previews = [
            f"{row['title']}（声明 {row['declared']} / 实际 {row['actual']}）"
            for row in mismatch_rows[:3]
        ]
        more = f" 等 {len(mismatch_rows)} 篇" if len(mismatch_rows) > 3 else ""
        mismatch_detail = "；不一致：" + "、".join(previews) + more
    checks.append(
        _check(
            "index_consistency",
            "文档与索引一致性",
            "pass" if index_ok else "fail",
            f"文档声明 {declared_chunks} 段，实际 {actual_chunks} 段，向量 {embeddings_count} 条；"
            f"孤立片段 {orphan_chunks}，缺向量 {missing_embeddings}{mismatch_detail}",
        )
    )

    # ---- accounts ---------------------------------------------------------
    users = list_users(db)
    admins = [u for u in users if u.role == "admin"]
    members = [u for u in users if u.role != "admin"]
    checks.append(
        _check(
            "admin_account",
            "管理员账号",
            "pass" if admins else "fail",
            f"管理员 {len(admins)} 个，普通成员 {len(members)} 个",
        )
    )

    # ---- workspaces and documents ----------------------------------------
    workspaces = list_workspaces(db)
    rows: List[Dict[str, Any]] = []
    total_docs = 0
    total_chunks = 0
    total_chars = 0
    for ws in workspaces:
        doc_row = db.query_one(
            "SELECT COUNT(*) AS docs, COALESCE(SUM(chunk_count),0) AS chunks, "
            "COALESCE(SUM(chars),0) AS chars FROM documents WHERE workspace_id=?",
            (ws.id,),
        )
        chunk_row = db.query_one(
            "SELECT COUNT(*) AS n FROM chunks WHERE workspace_id=?", (ws.id,)
        )
        docs = int(doc_row["docs"]) if doc_row else 0
        chunks = int(chunk_row["n"]) if chunk_row else 0
        chars = int(doc_row["chars"]) if doc_row else 0
        total_docs += docs
        total_chunks += chunks
        total_chars += chars
        rows.append(
            {
                "id": ws.id,
                "name": ws.name,
                "documents": docs,
                "chunks": chunks,
                "characters": chars,
            }
        )
    checks.append(
        _check(
            "workspace_docs",
            "知识库与文档",
            "pass" if total_docs > 0 else "warn",
            f"{len(workspaces)} 个知识库，{total_docs} 篇文档，{total_chunks} 个片段"
            + ("" if total_docs > 0 else "；尚未导入业务文档"),
        )
    )

    # ---- model configuration ---------------------------------------------
    if settings.live_llm:
        model_detail = f"已配置在线模型：{settings.model}"
        model_status = "pass"
    else:
        model_detail = "未配置在线模型，当前走离线抽取式回答"
        model_status = "warn"
    checks.append(_check("llm_config", "问答模型", model_status, model_detail))

    # ---- backup -----------------------------------------------------------
    directory = backup_store.backup_directory(db)
    backups = backup_store.list_backups(directory)
    backup_info: Dict[str, Any] = {
        "directory": str(directory),
        "count": len(backups),
        "latest": backups[0] if backups else None,
        "verified": None,
        "errors": [],
    }
    if not backups:
        checks.append(
            _check("backup", "服务器备份", "warn", "尚无服务器备份；验收前建议手动创建一份")
        )
    else:
        latest = backups[0]
        path = directory / latest["name"]
        if path.stat().st_size > backup_store.MAX_VERIFY_BYTES:
            backup_info["verified"] = None
            checks.append(
                _check(
                    "backup",
                    "服务器备份",
                    "warn",
                    f"最新备份 {latest['name']} 超过 200 MB，未在线校验",
                )
            )
        else:
            result = backup_store.verify_backup_file(path)
            backup_info["verified"] = bool(result.get("ok"))
            backup_info["errors"] = list(result.get("errors") or [])
            checks.append(
                _check(
                    "backup",
                    "服务器备份",
                    "pass" if result.get("ok") else "fail",
                    f"最新备份 {latest['name']} 校验"
                    + ("通过" if result.get("ok") else "失败：" + "; ".join(result.get("errors") or [])),
                )
            )

    # ---- retrieval self-test ---------------------------------------------
    check_rows = db.query(
        "SELECT c.id, c.workspace_id, c.created_at, c.total, c.passed, c.failed, "
        "c.elapsed_ms, c.details, w.name AS workspace_name "
        "FROM retrieval_checks c LEFT JOIN workspaces w ON w.id = c.workspace_id "
        "ORDER BY c.id DESC LIMIT 5"
    )
    retrieval_recent: List[Dict[str, Any]] = []
    for row in check_rows:
        failed_items: List[Dict[str, Any]] = []
        try:
            details = json.loads(row["details"] or "[]")
        except Exception:
            details = []
        if isinstance(details, list):
            for item in details:
                if not isinstance(item, dict) or item.get("passed"):
                    continue
                failed_items.append(
                    {
                        "question": str(item.get("question", ""))[:120],
                        "expected": str(item.get("expected", ""))[:80],
                        "rank": item.get("rank"),
                        "error": str(item.get("error", ""))[:160],
                    }
                )
        retrieval_recent.append(
            {
                "id": row["id"],
                "workspace_id": row["workspace_id"],
                "workspace_name": row["workspace_name"] or "（已删除知识库）",
                "created_at": row["created_at"],
                "created_at_text": time.strftime(
                    "%Y-%m-%d %H:%M:%S", time.localtime(row["created_at"])
                ),
                "total": row["total"],
                "passed": row["passed"],
                "failed": row["failed"],
                "elapsed_ms": row["elapsed_ms"],
                "failed_items": failed_items[:10],
            }
        )
    retrieval_latest = retrieval_recent[0] if retrieval_recent else None
    if retrieval_latest is None:
        checks.append(
            _check(
                "retrieval_check",
                "检索命中自测",
                "warn",
                "尚未运行检索命中自测；验收前建议用 2–3 条真实问题测一次",
            )
        )
    else:
        summary = (
            f"最近一次 {retrieval_latest['passed']}/{retrieval_latest['total']} 通过，"
            f"{retrieval_latest['failed']} 条未命中"
            f"（{retrieval_latest['created_at_text']}，知识库：{retrieval_latest['workspace_name']}）"
        )
        checks.append(
            _check(
                "retrieval_check",
                "检索命中自测",
                "pass" if retrieval_latest["failed"] == 0 else "fail",
                summary,
            )
        )

    # ---- usage summary ---------------------------------------------------
    try:
        metrics_snapshot = Metrics(db).snapshot()
        metrics_summary = {
            key: metrics_snapshot.get(key)
            for key in (
                "requests",
                "errors",
                "answers",
                "refusals",
                "refusal_rate",
                "agent_runs",
                "window",
                "p50_ms",
                "p95_ms",
                "chat_p50_ms",
                "chat_p95_ms",
                "agent_p50_ms",
                "agent_p95_ms",
            )
        }
    except Exception:
        metrics_summary = None
    feedback_counts = {"up": 0, "down": 0}
    for row in db.query("SELECT verdict, COUNT(*) AS n FROM answer_feedback GROUP BY verdict"):
        if row["verdict"] in feedback_counts:
            feedback_counts[row["verdict"]] = int(row["n"])
    feedback_total = feedback_counts["up"] + feedback_counts["down"]
    feedback_summary = {
        "total": feedback_total,
        "up": feedback_counts["up"],
        "down": feedback_counts["down"],
        "down_rate": round(feedback_counts["down"] / feedback_total, 3)
        if feedback_total
        else None,
    }

    warnings = sum(1 for item in checks if item["status"] == "warn")
    failures = sum(1 for item in checks if item["status"] == "fail")
    overall = "fail" if failures else ("pass_with_warnings" if warnings else "pass")
    brand = {
        **branding.get_brand(db),
        "has_logo": branding.get_logo(db) is not None,
    }
    generated_at = time.time()

    return {
        "generated_at": generated_at,
        "generated_at_text": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(generated_at)),
        "overall": overall,
        "ok": overall != "fail",
        "brand": brand,
        "system": {
            "schema_version": schema,
            "expected_schema_version": SCHEMA_VERSION,
            "db_path": os.path.basename(db.path),
            "db_size_bytes": db_size,
            "llm_configured": bool(settings.live_llm),
            "model": settings.model if settings.live_llm else "offline-composer",
            "embedding": "api" if settings.live_embedding else "local-or-hash",
        },
        "counts": {
            "workspaces": len(workspaces),
            "documents": total_docs,
            "chunks": total_chunks,
            "characters": total_chars,
            "users": len(users),
            "admins": len(admins),
            "members": len(members),
        },
        "workspaces": rows,
        "backup": backup_info,
        "data_quality": {
            "foreign_key_violations": fk_violations,
            "declared_chunks": declared_chunks,
            "actual_chunks": actual_chunks,
            "embeddings": embeddings_count,
            "orphan_chunks": orphan_chunks,
            "missing_embeddings": missing_embeddings,
            "mismatched_documents": len(mismatch_rows),
        },
        "retrieval": {
            "latest": retrieval_latest,
            "recent": retrieval_recent,
        },
        "usage": {
            "metrics": metrics_summary,
            "feedback": feedback_summary,
        },
        "checks": checks,
    }


def render_markdown(report: Dict[str, Any]) -> str:
    overall_label = {
        "pass": "通过",
        "pass_with_warnings": "通过（有警告）",
        "fail": "未通过",
    }.get(report.get("overall", ""), "未知")
    brand = report.get("brand") or {}
    system = report.get("system") or {}
    counts = report.get("counts") or {}
    lines = [
        f"# {brand.get('name', 'Knowledge Desk')} 验收自检报告",
        "",
        f"- 生成时间：{report.get('generated_at_text', '')}",
        f"- 品牌：{brand.get('name', '')} — {brand.get('tagline', '')}",
        f"- 白标 Logo：{'已配置' if brand.get('has_logo') else '未配置'}",
        f"- 结论：**{overall_label}**",
        "",
        "## 一、环境与数据",
        "",
        "| 项目 | 值 |",
        "|---|---|",
        f"| 数据库结构版本 | v{system.get('schema_version', 0)}（期望 v{system.get('expected_schema_version', 0)}） |",
        f"| 数据库文件 | {_safe(system.get('db_path', ''))}（{system.get('db_size_bytes', 0)} 字节） |",
        f"| 问答模型 | {_safe(system.get('model', ''))}{'（在线）' if system.get('llm_configured') else '（离线抽取式）'} |",
        f"| 知识库 / 文档 / 片段 | {counts.get('workspaces', 0)} / {counts.get('documents', 0)} / {counts.get('chunks', 0)} |",
        f"| 字符数 | {counts.get('characters', 0)} |",
        f"| 用户 | 共 {counts.get('users', 0)} 人（管理员 {counts.get('admins', 0)}，成员 {counts.get('members', 0)}） |",
        "",
        "## 二、检查项",
        "",
        "| 检查项 | 结果 | 说明 |",
        "|---|---|---|",
    ]
    status_label = {"pass": "通过", "warn": "警告", "fail": "未通过"}
    for item in report.get("checks") or []:
        lines.append(
            f"| {_safe(item.get('label', ''))} | {status_label.get(item.get('status', ''), item.get('status', ''))} | {_safe(item.get('detail', ''))} |"
        )

    lines += ["", "## 三、知识库明细", ""]
    workspaces = report.get("workspaces") or []
    if workspaces:
        lines += ["| 知识库 | 文档 | 片段 | 字符数 |", "|---|---:|---:|---:|"]
        for ws in workspaces:
            lines.append(
                f"| {_safe(ws.get('name', ''))} | {ws.get('documents', 0)} | {ws.get('chunks', 0)} | {ws.get('characters', 0)} |"
            )
    else:
        lines.append("（尚无知识库）")

    lines += ["", "## 四、检索自测", ""]
    retrieval = report.get("retrieval") or {}
    latest_check = retrieval.get("latest")
    if not latest_check:
        lines.append("尚未运行检索命中自测。建议验收前在「设置 → 验收」用 2–3 条真实问题测一次。")
    else:
        lines.append(
            f"- 最近一次：{_safe(latest_check.get('created_at_text', ''))}，知识库：{_safe(latest_check.get('workspace_name', ''))}，"
            f"通过 {latest_check.get('passed', 0)}/{latest_check.get('total', 0)}，"
            f"失败 {latest_check.get('failed', 0)}，耗时 {latest_check.get('elapsed_ms', 0)} ms"
        )
        failed_items = latest_check.get("failed_items") or []
        if failed_items:
            lines += ["", "| 未命中问题 | 期望关键词 | 结果 | 错误 |", "|---|---|---|---|"]
            for item in failed_items:
                rank = item.get("rank")
                result = f"第 {rank} 位" if rank else "未命中"
                lines.append(
                    f"| {_safe(str(item.get('question', '')))} | {_safe(str(item.get('expected', '')))} | {result} | {_safe(str(item.get('error', '')) or '—')} |"
                )
        else:
            lines.append("- 最近一次全部通过。")
        recent = retrieval.get("recent") or []
        if len(recent) > 1:
            lines += ["", "最近 5 次记录：", "", "| 时间 | 知识库 | 通过/总数 | 耗时 ms |", "|---|---|---:|---:|"]
            for item in recent:
                lines.append(
                    f"| {_safe(item.get('created_at_text', ''))} | {_safe(item.get('workspace_name', ''))} | {item.get('passed', 0)}/{item.get('total', 0)} | {item.get('elapsed_ms', 0)} |"
                )

    lines += ["", "## 五、运行与反馈", ""]
    usage = report.get("usage") or {}
    metrics = usage.get("metrics")
    if metrics:
        refusal_rate = metrics.get("refusal_rate")
        refusal_text = "—" if refusal_rate is None else f"{round(float(refusal_rate) * 100, 1)}%"
        lines += [
            "- 请求/错误："
            f"{metrics.get('requests', 0)} / {metrics.get('errors', 0)}",
            "- 回答/拒答："
            f"{metrics.get('answers', 0)} / {metrics.get('refusals', 0)}（拒答率 {refusal_text}）",
            "- 延迟 P50 / P95："
            f"{metrics.get('p50_ms', 0)} / {metrics.get('p95_ms', 0)} ms"
            f"（chat P95 {metrics.get('chat_p95_ms', 0)} ms，agent P95 {metrics.get('agent_p95_ms', 0)} ms）",
            f"- 延迟样本数：{metrics.get('window', 0)}；Agent 运行：{metrics.get('agent_runs', 0)} 次",
        ]
    else:
        lines.append("- 运行指标：读取失败或尚无数据")
    feedback = usage.get("feedback") or {}
    if feedback.get("total", 0) > 0:
        down_rate = feedback.get("down_rate")
        down_text = "—" if down_rate is None else f"{round(float(down_rate) * 100, 1)}%"
        lines.append(
            f"- 回答反馈：共 {feedback.get('total', 0)} 条，有帮助 {feedback.get('up', 0)}，"
            f"没帮助 {feedback.get('down', 0)}（差评率 {down_text}）"
        )
    else:
        lines.append("- 回答反馈：尚无反馈")

    lines += ["", "## 六、备份", ""]
    backup = report.get("backup") or {}
    lines.append(f"- 备份目录：{_safe(backup.get('directory', ''))}")
    lines.append(f"- 备份数量：{backup.get('count', 0)}")
    latest = backup.get("latest")
    if latest:
        lines.append(f"- 最新备份：{_safe(latest.get('name', ''))}")
        lines.append(
            "- 最新备份校验："
            + ("通过" if backup.get("verified") else ("未校验" if backup.get("verified") is None else "失败"))
        )
    else:
        lines.append("- 最新备份：无")
    lines += [
        "",
        "---",
        "本报告由 Knowledge Desk 自动生成，只读取本机状态，不包含 API Key 或密码。",
        "验收前请管理员人工复核：业务问答是否带引用、超纲是否拒答、成员权限是否生效、备份是否已拷到另一台机器。",
        "",
    ]
    return "\n".join(lines)


def report_json(report: Dict[str, Any]) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2)

def _csv_cell(value: Any) -> str:
    text = str(value if value is not None else "").replace("\r\n", "\n").replace("\r", "\n")
    return "'" + text if text[:1] in {"=", "+", "-", "@", "\t"} else text


def _render_confirmation(
    report: Dict[str, Any],
    *,
    customer: str = "",
    sku: str = "",
    contact: str = "",
    delivery_date: str = "",
) -> str:
    brand = report.get("brand") or {}
    system = report.get("system") or {}
    counts = report.get("counts") or {}
    backup = report.get("backup") or {}
    retrieval = (report.get("retrieval") or {}).get("latest")
    overall_label = {
        "pass": "通过",
        "pass_with_warnings": "通过（有警告）",
        "fail": "未通过",
    }.get(report.get("overall", ""), "未知")
    date_text = delivery_date.strip() or report.get("generated_at_text", "")[:10]
    lines = [
        f"# {brand.get('name', 'Knowledge Desk')} 交付验收确认单",
        "",
        f"- 客户名称：{_safe(customer) or '（待填写）'}",
        f"- 交付版本：{_safe(sku) or 'Knowledge Desk 3.0'}",
        f"- 交付日期：{_safe(date_text)}",
        f"- 对接人：{_safe(contact) or '（待填写）'}",
        f"- 验收结论：**{overall_label}**",
        f"- 生成时间：{report.get('generated_at_text', '')}",
        "",
        "## 一、交付摘要",
        "",
        "| 项目 | 内容 |",
        "|---|---|",
        f"| 知识库 / 文档 / 片段 | {counts.get('workspaces', 0)} / {counts.get('documents', 0)} / {counts.get('chunks', 0)} |",
        f"| 字符数 | {counts.get('characters', 0)} |",
        f"| 用户 | 共 {counts.get('users', 0)} 人（管理员 {counts.get('admins', 0)}，成员 {counts.get('members', 0)}） |",
        f"| 问答模型 | {_safe(system.get('model', ''))}{'（在线）' if system.get('llm_configured') else '（离线抽取式）'} |",
    ]
    if retrieval:
        lines.append(
            f"| 检索命中自测 | 最近一次 {retrieval.get('passed', 0)}/{retrieval.get('total', 0)} 通过"
            f"（{_safe(retrieval.get('workspace_name', ''))}，{_safe(retrieval.get('created_at_text', ''))}） |"
        )
    else:
        lines.append("| 检索命中自测 | 尚未运行 |")
    lines.append(
        f"| 服务器备份 | {backup.get('count', 0)} 份；最新：{_safe((backup.get('latest') or {}).get('name', '无'))} |"
    )
    lines += [
        "",
        "## 二、验收确认项",
        "",
        "- [ ] 管理员已登录并修改初始密码；成员账号已按约定创建。",
        "- [ ] 已确认知识库范围、成员访问权限与每日配额设置。",
        "- [ ] 抽查业务问题回答带原文引用；知识库未覆盖的问题明确拒答。",
        "- [ ] 已完成检索命中自测，未命中项已说明原因或补录文档。",
        "- [ ] 已下载数据库备份，并把备份文件复制到另一台机器保存。",
        "- [ ] 已归档《验收报告.md》《交付归档包》及本合同/验收单。",
        "",
        "> 详细检查项、索引一致性与运行指标见同包《验收报告.md》与《系统信息.json》。",
        "",
        "## 三、签署",
        "",
        "客户验收人（签字）：____________________　　日期：________________",
        "",
        "交付负责人（签字）：____________________　　日期：________________",
        "",
    ]
    return "\n".join(lines)


def build_handover_zip(
    db,
    *,
    customer: str = "",
    sku: str = "",
    contact: str = "",
    delivery_date: str = "",
) -> tuple[str, bytes]:
    """Build a handover archive from acceptance data, workspace list and audit."""
    import csv
    import io
    import zipfile

    from .audit_report import render_audit_csv

    report = build_report(db)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(report["generated_at"]))

    workspaces = report.get("workspaces") or []
    ws_buffer = io.StringIO()
    ws_writer = csv.writer(ws_buffer, lineterminator="\r\n")
    ws_writer.writerow(["知识库", "文档数", "片段数", "字符数"])
    for ws in workspaces:
        ws_writer.writerow(
            [
                _csv_cell(ws.get("name", "")),
                ws.get("documents", 0),
                ws.get("chunks", 0),
                ws.get("characters", 0),
            ]
        )

    total_audit_row = db.query_one("SELECT COUNT(*) AS n FROM audit_log")
    total_audit = int(total_audit_row["n"]) if total_audit_row else 0
    audit_rows = db.query(
        "SELECT at, user_id, action, target, detail FROM audit_log "
        "ORDER BY at DESC, id DESC LIMIT 2000"
    )
    check_rows = db.query(
        "SELECT c.created_at, c.total, c.passed, c.failed, c.elapsed_ms, w.name AS workspace_name "
        "FROM retrieval_checks c LEFT JOIN workspaces w ON w.id = c.workspace_id "
        "ORDER BY c.id DESC LIMIT 50"
    )
    check_buffer = io.StringIO()
    check_writer = csv.writer(check_buffer, lineterminator="\r\n")
    check_writer.writerow(["时间", "知识库", "通过", "总数", "失败", "耗时ms"])
    for row in check_rows:
        check_writer.writerow(
            [
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(row["created_at"])),
                _csv_cell(row["workspace_name"] or "（已删除知识库）"),
                row["passed"],
                row["total"],
                row["failed"],
                row["elapsed_ms"],
            ]
        )

    audit_csv = "\ufeff" + render_audit_csv([dict(row) for row in audit_rows])
    audit_name = "审计记录_最近2000条.csv"
    trunc_note = (
        f"审计记录共 {total_audit} 条，本包包含最近 {len(audit_rows)} 条。"
        if total_audit > len(audit_rows)
        else f"审计记录共 {total_audit} 条，已全部包含。"
    )

    brand = report.get("brand") or {}
    overall = report.get("overall", "")
    guide = "\n".join(
        [
            f"{brand.get('name', 'Knowledge Desk')} 交付归档说明",
            "",
            f"生成时间：{report.get('generated_at_text', '')}",
            f"验收结论：{overall}",
            "这是安装、自检和验收归档材料，不包含 API Key、密码或文档正文。",
            "",
            "包内文件：",
            "1. 交付验收确认单.md — 客户名称、交付版本与验收签署栏（可手填/打印签字）",
            "2. 验收报告.md — 数据库、账号、配置、检索自测与备份校验结论",
            "3. 系统信息.json — 与验收报告同源的机器可读信息",
            "4. 工作区清单.csv — 各知识库的文档数、片段数、字符数",
            f"5. {audit_name} — 最近操作审计记录（{trunc_note}）",
            f"6. 检索自测记录.csv — 最近 {len(check_rows)} 次检索命中自测汇总",
            "",
            "建议：交付前由管理员登录「设置 → 验收」刷新自检并下载本归档包，",
            "与合同、验收单一起保存；另请把最近一份数据库备份 zip 拷到另一台机器。",
            "",
        ]
    )

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "交付验收确认单.md",
            _render_confirmation(
                report,
                customer=customer,
                sku=sku,
                contact=contact,
                delivery_date=delivery_date,
            ),
        )
        zf.writestr("验收报告.md", render_markdown(report))
        zf.writestr("系统信息.json", report_json(report))
        zf.writestr("工作区清单.csv", "\ufeff" + ws_buffer.getvalue())
        zf.writestr(audit_name, audit_csv)
        zf.writestr("检索自测记录.csv", "\ufeff" + check_buffer.getvalue())
        zf.writestr("交付说明.txt", guide)
    filename = f"knowledge-desk-handover-{stamp}.zip"
    return filename, buffer.getvalue()
