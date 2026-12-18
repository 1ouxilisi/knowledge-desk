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

    lines += ["", "## 四、备份", ""]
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