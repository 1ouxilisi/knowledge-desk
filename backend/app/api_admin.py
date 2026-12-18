"""Admin API: login, workspaces, documents, members, usage, backup.

Every route here is mounted under ``/api/admin`` and requires a session cookie
(or a bearer token) except ``/api/admin/login``. The public chat routes stay
where they were; this module only decides who may change what.
"""

from __future__ import annotations

import io
import json
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Cookie, Depends, File, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse, FileResponse
from pydantic import BaseModel, Field

from . import api_tokens as api_tokens_mod
from . import acceptance as acceptance_mod
from . import backup_store
from . import demo_seed
from . import auth as auth_mod
from . import lexicon as lexicon_mod
from . import llm_config
from . import branding as branding_mod
from . import quota as quota_mod
from . import retrieval_check as retrieval_check_mod
from . import feedback as feedback_mod
from .audit_report import render_audit_csv
from .config import settings
from .db import Database
from .ingest import UnsupportedFile, parse_upload
from .limits import LOGIN_GUARD
from .persistent import StoreRegistry
from .workspaces import (
    Workspace,
    add_workspace_member,
    create_workspace,
    delete_workspace,
    get_workspace,
    list_workspace_members,
    list_workspaces,
    list_workspaces_for_user,
    remove_workspace_member,
    rename_workspace,
    user_can_access_workspace,
    workspace_stats,
)

router = APIRouter(prefix="/api/admin", tags=["admin"])

COOKIE_NAME = "kd_session"


# ------------------------------------------------------------------ wiring

class AdminState:
    """Everything the admin routes need, injected once at startup."""

    def __init__(self, db: Database, registry: StoreRegistry, max_upload_mb: int):
        self.db = db
        self.registry = registry
        self.max_upload_mb = max_upload_mb


_state: Optional[AdminState] = None


_llm_runtime_hook = None


def set_llm_runtime_hook(hook) -> None:
    """Registered by app.main so admin edits take effect without a restart."""
    global _llm_runtime_hook
    _llm_runtime_hook = hook


def install(db: Database, registry: StoreRegistry, max_upload_mb: int) -> None:
    global _state
    _state = AdminState(db, registry, max_upload_mb)


def state() -> AdminState:
    if _state is None:
        raise HTTPException(500, "admin api not initialised")
    return _state


# ------------------------------------------------------------------- auth

def current_user(
    kd_session: Optional[str] = Cookie(default=None, alias=COOKIE_NAME),
    authorization: Optional[str] = Header(default=None),
    x_api_token: Optional[str] = Header(default=None, alias="X-API-Token"),
) -> auth_mod.User:
    st = state()
    token = kd_session or ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    for raw in (x_api_token or "", token):
        principal = api_tokens_mod.resolve_token(st.db, raw)
        if principal is not None:
            return auth_mod.User(
                id=principal["id"],
                email=principal["email"],
                role=principal["role"],
                created_at=principal["created_at"],
            )
    user = auth_mod.resolve_session(st.db, token)
    if user is None:
        raise HTTPException(401, "未登录或登录已过期")
    return user


def require_admin(user: auth_mod.User = Depends(current_user)) -> auth_mod.User:
    if not user.is_admin:
        raise HTTPException(403, "需要管理员权限")
    return user


def _require_workspace_access(user: auth_mod.User, ws_id: str) -> None:
    st = state()
    if get_workspace(st.db, ws_id) is None:
        raise HTTPException(404, "知识库不存在")
    if not user_can_access_workspace(st.db, user.id, user.role, ws_id):
        raise HTTPException(403, "无权访问该知识库")


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=1, max_length=200)


@router.post("/login")
def login(req: LoginRequest, response: Response) -> Dict[str, Any]:
    st = state()
    email_key = req.email.strip().lower()
    retry = LOGIN_GUARD.retry_after(email_key)
    if retry:
        raise HTTPException(
            429,
            "登录尝试次数过多，请稍后再试",
            headers={"Retry-After": str(retry)},
        )
    user = auth_mod.authenticate(st.db, req.email, req.password)
    if user is None:
        LOGIN_GUARD.record_failure(email_key)
        st.db.audit(None, "auth.login_failed", req.email)
        raise HTTPException(401, "邮箱或密码不正确")
    LOGIN_GUARD.reset(email_key)
    token = auth_mod.create_session(st.db, user.id)
    response.set_cookie(
        COOKIE_NAME,
        token,
        httponly=True,
        samesite="lax",
        max_age=auth_mod.SESSION_TTL_SECONDS,
        path="/",
    )
    st.db.audit(user.id, "auth.login", user.email)
    return {"id": user.id, "email": user.email, "role": user.role, "token": token}


@router.post("/logout")
def logout(
    response: Response,
    kd_session: Optional[str] = Cookie(default=None, alias=COOKIE_NAME),
    user: auth_mod.User = Depends(current_user),
) -> Dict[str, Any]:
    st = state()
    if kd_session:
        auth_mod.destroy_session(st.db, kd_session)
    response.delete_cookie(COOKIE_NAME, path="/")
    st.db.audit(user.id, "auth.logout", user.email)
    return {"ok": True}


@router.get("/me")
def me(user: auth_mod.User = Depends(current_user)) -> Dict[str, Any]:
    st = state()
    limit = quota_mod.effective_limit(user.daily_quota, settings.user_daily_quota)
    quota = quota_mod.snapshot(st.db, user.id, limit)
    return {
        "id": user.id,
        "email": user.email,
        "role": user.role,
        "quota": {
            "day": quota["day"],
            "limit": quota["limit"],
            "used": quota["used"],
            "remaining": quota["remaining"],
        },
    }


class LexiconUpdate(BaseModel):
    terms: List[str]


@router.get("/lexicon")
def get_lexicon(user: auth_mod.User = Depends(require_admin)) -> Dict[str, Any]:
    return {
        "terms": list(lexicon_mod.current_terms()),
        "max_terms": lexicon_mod.MAX_TERMS,
    }


@router.put("/lexicon")
def put_lexicon(
    req: LexiconUpdate, user: auth_mod.User = Depends(require_admin)
) -> Dict[str, Any]:
    st = state()
    try:
        terms = lexicon_mod.validate_terms(req.terms)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    configured = lexicon_mod.configure_custom_terms(list(terms))
    st.db.execute(
        "INSERT INTO settings(key, value) VALUES ('custom_terms', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (json.dumps(list(configured), ensure_ascii=False),),
    )
    workspaces = list_workspaces(st.db)
    for ws in workspaces:
        st.registry.get(ws.id).rebuild()
    st.db.audit(
        user.id,
        "lexicon.update",
        f"{len(configured)} terms",
        ", ".join(configured)[:300],
    )
    return {
        "terms": list(configured),
        "max_terms": lexicon_mod.MAX_TERMS,
        "rebuilt_workspaces": len(workspaces),
    }


class LlmUpdate(BaseModel):
    base_url: str = Field(min_length=1, max_length=llm_config.MAX_BASE_URL)
    model: str = Field(min_length=1, max_length=llm_config.MAX_MODEL)
    api_key: Optional[str] = Field(default=None, max_length=llm_config.MAX_API_KEY)


@router.get("/llm")
def get_llm_settings(user: auth_mod.User = Depends(require_admin)) -> Dict[str, Any]:
    return llm_config.payload(state().db)


@router.put("/llm")
def put_llm_settings(
    req: LlmUpdate, user: auth_mod.User = Depends(require_admin)
) -> Dict[str, Any]:
    st = state()
    try:
        llm_config.save(st.db, req.base_url, req.model, req.api_key)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if _llm_runtime_hook is not None:
        _llm_runtime_hook()
    st.db.audit(
        user.id,
        "llm.update",
        req.model.strip()[:llm_config.MAX_MODEL],
        f"base_url={req.base_url.strip().rstrip('/')[:llm_config.MAX_BASE_URL]}, key={'updated' if (req.api_key or '').strip() else 'kept'}",
    )
    return llm_config.payload(st.db)


class LlmTestRequest(BaseModel):
    base_url: Optional[str] = Field(default=None, max_length=llm_config.MAX_BASE_URL)
    model: Optional[str] = Field(default=None, max_length=llm_config.MAX_MODEL)
    api_key: Optional[str] = Field(default=None, max_length=llm_config.MAX_API_KEY)


@router.post("/llm/test")
def test_llm_settings(
    req: Optional[LlmTestRequest] = None,
    user: auth_mod.User = Depends(require_admin),
) -> Dict[str, Any]:
    """Test the saved config or draft values without saving anything."""
    st = state()
    data = req or LlmTestRequest()
    try:
        result = llm_config.probe(st.db, data.base_url, data.model, data.api_key)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    st.db.audit(
        user.id,
        "llm.test",
        result["model"][:llm_config.MAX_MODEL],
        f"ok={result['ok']}, {result['latency_ms']}ms",
    )
    return result


@router.delete("/llm")
def reset_llm_settings(user: auth_mod.User = Depends(require_admin)) -> Dict[str, Any]:
    st = state()
    llm_config.reset(st.db)
    if _llm_runtime_hook is not None:
        _llm_runtime_hook()
    st.db.audit(user.id, "llm.reset", "", "")
    return llm_config.payload(st.db)


class BrandUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=branding_mod.MAX_NAME)
    tagline: str = Field(default="", max_length=branding_mod.MAX_TAGLINE)


@router.get("/brand")
def get_brand_settings(user: auth_mod.User = Depends(require_admin)) -> Dict[str, Any]:
    return branding_mod.payload(state().db)


@router.put("/brand")
def put_brand_settings(
    req: BrandUpdate, user: auth_mod.User = Depends(require_admin)
) -> Dict[str, Any]:
    st = state()
    try:
        name, tagline = branding_mod.validate(req.name, req.tagline)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    branding_mod.set_brand(st.db, name, tagline)
    st.db.audit(user.id, "brand.update", name, tagline[:200])
    return branding_mod.payload(st.db)


@router.delete("/brand")
def reset_brand_settings(user: auth_mod.User = Depends(require_admin)) -> Dict[str, Any]:
    st = state()
    branding_mod.reset_brand(st.db)
    st.db.audit(user.id, "brand.reset", "", "")
    return branding_mod.payload(st.db)


@router.post("/brand/logo")
async def upload_brand_logo(
    file: UploadFile = File(...),
    user: auth_mod.User = Depends(require_admin),
) -> Dict[str, Any]:
    st = state()
    raw = await file.read(branding_mod.MAX_LOGO_BYTES + 1)
    if len(raw) > branding_mod.MAX_LOGO_BYTES:
        raise HTTPException(413, f"Logo 不能超过 {branding_mod.MAX_LOGO_BYTES // 1024} KB")
    try:
        branding_mod.set_logo(st.db, raw)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    mime = branding_mod.detect_logo_mime(raw) or ""
    st.db.audit(user.id, "brand.logo_update", file.filename or "logo", f"{mime}, {len(raw)} bytes")
    return branding_mod.payload(st.db)


@router.delete("/brand/logo")
def reset_brand_logo(user: auth_mod.User = Depends(require_admin)) -> Dict[str, Any]:
    st = state()
    branding_mod.clear_logo(st.db)
    st.db.audit(user.id, "brand.logo_reset", "", "")
    return branding_mod.payload(st.db)


class RetrievalCheckRequest(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=64)
    cases: str = Field(min_length=1, max_length=20000)


@router.post("/retrieval-check")
def run_retrieval_check(
    req: RetrievalCheckRequest,
    user: auth_mod.User = Depends(require_admin),
) -> Dict[str, Any]:
    """Retrieval-only smoke test: expected keywords in top-k chunks."""
    st = state()
    ws = get_workspace(st.db, req.workspace_id)
    if ws is None:
        raise HTTPException(404, "知识库不存在")
    store = st.registry.get(ws.id)
    if not store.list_documents():
        raise HTTPException(400, "知识库还没有文档，先上传文档再自测")
    try:
        result = retrieval_check_mod.run(store, req.cases)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    now = time.time()
    cur = st.db.execute(
        "INSERT INTO retrieval_checks(workspace_id, user_id, created_at, total, passed, failed, elapsed_ms, details) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (
            ws.id,
            user.id,
            now,
            result["total"],
            result["passed"],
            result["failed"],
            result["elapsed_ms"],
            json.dumps(result["items"], ensure_ascii=False),
        ),
    )
    run_id = cur.lastrowid
    # Keep the most recent 50 runs per workspace; older rows are just noise.
    st.db.execute(
        "DELETE FROM retrieval_checks WHERE workspace_id=? AND id NOT IN "
        "(SELECT id FROM retrieval_checks WHERE workspace_id=? ORDER BY id DESC LIMIT 50)",
        (ws.id, ws.id),
    )
    st.db.audit(
        user.id,
        "retrieval.check",
        ws.id,
        f"{result['passed']}/{result['total']} passed (run {run_id})",
    )
    return {
        "id": run_id,
        "workspace_id": ws.id,
        "workspace_name": ws.name,
        "created_at": now,
        "created_at_text": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
        **result,
    }


@router.get("/retrieval-checks")
def list_retrieval_checks(
    workspace_id: Optional[str] = Query(default=None),
    limit: int = Query(default=10, ge=1, le=50),
    user: auth_mod.User = Depends(require_admin),
) -> Dict[str, Any]:
    """Recent retrieval self-test runs (newest first), with parsed case details."""
    st = state()
    params: List[Any] = []
    where = ""
    if workspace_id:
        if get_workspace(st.db, workspace_id) is None:
            raise HTTPException(404, "知识库不存在")
        where = " WHERE c.workspace_id=?"
        params.append(workspace_id)
    params.append(limit)
    rows = st.db.query(
        "SELECT c.*, w.name AS workspace_name FROM retrieval_checks c "
        f"LEFT JOIN workspaces w ON w.id = c.workspace_id{where} "
        "ORDER BY c.id DESC LIMIT ?",
        tuple(params),
    )
    items = []
    for row in rows:
        try:
            details = json.loads(row["details"] or "[]")
        except Exception:
            details = []
        items.append(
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
                "items": details if isinstance(details, list) else [],
            }
        )
    return {"items": items}


@router.get("/acceptance")
def acceptance_report(user: auth_mod.User = Depends(require_admin)) -> Dict[str, Any]:
    return acceptance_mod.build_report(state().db)


@router.get("/handover")
def handover_archive(
    customer: str = Query(default="", max_length=100),
    sku: str = Query(default="", max_length=100),
    contact: str = Query(default="", max_length=100),
    delivery_date: str = Query(default="", max_length=100),
    user: auth_mod.User = Depends(require_admin),
) -> Response:
    """Download a zip with confirmation form, acceptance report, workspace list and audit."""
    st = state()
    filename, payload = acceptance_mod.build_handover_zip(
        st.db,
        customer=customer,
        sku=sku,
        contact=contact,
        delivery_date=delivery_date,
    )
    st.db.audit(user.id, "handover.download", filename, f"{len(payload)} bytes")
    return Response(
        content=payload,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/acceptance/report")
def acceptance_report_download(user: auth_mod.User = Depends(require_admin)) -> Response:
    st = state()
    report = acceptance_mod.build_report(st.db)
    st.db.audit(
        user.id,
        "acceptance.report",
        report.get("overall", ""),
        f"{report.get('counts', {}).get('documents', 0)} docs",
    )
    return Response(
        content=acceptance_mod.render_markdown(report),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="knowledge-desk-acceptance.md"'
        },
    )


@router.get("/tokens")
def token_list(user: auth_mod.User = Depends(require_admin)) -> Dict[str, Any]:
    st = state()
    return {"items": api_tokens_mod.list_tokens(st.db)}


class TokenCreate(BaseModel):
    name: str = Field(min_length=1, max_length=api_tokens_mod.MAX_NAME)
    expires_in_days: int = 0


@router.post("/tokens")
def token_create(
    req: TokenCreate, user: auth_mod.User = Depends(require_admin)
) -> Dict[str, Any]:
    st = state()
    try:
        created = api_tokens_mod.create_token(
            st.db, req.name, req.expires_in_days, actor_id=user.id
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return created


@router.delete("/tokens/{token_id}")
def token_revoke(
    token_id: str, user: auth_mod.User = Depends(require_admin)
) -> Dict[str, Any]:
    st = state()
    if not api_tokens_mod.revoke_token(st.db, token_id, actor_id=user.id):
        raise HTTPException(404, "令牌不存在")
    return {"deleted": token_id}


@router.get("/feedback")
def feedback_list(
    verdict: str = "",
    q: str = "",
    limit: int = 50,
    offset: int = 0,
    user: auth_mod.User = Depends(require_admin),
) -> Dict[str, Any]:
    st = state()
    safe_limit = max(1, min(int(limit), 200))
    try:
        result = feedback_mod.query_feedback(
            st.db, verdict=verdict, q=q, limit=safe_limit, offset=max(0, offset)
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    # The public listing stays at 200 rows; export has its own 5000-row cap.
    result["limit"] = safe_limit
    return result


@router.get("/feedback/export.csv")
def feedback_export(
    verdict: str = "",
    q: str = "",
    user: auth_mod.User = Depends(require_admin),
) -> Response:
    st = state()
    try:
        result = feedback_mod.query_feedback(
            st.db, verdict=verdict, q=q, limit=feedback_mod.MAX_EXPORT + 1, offset=0
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    items = result["items"][: feedback_mod.MAX_EXPORT]
    truncated = result["total"] > feedback_mod.MAX_EXPORT
    body = "\ufeff" + feedback_mod.render_feedback_csv(items)
    return Response(
        content=body.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="answer_feedback.csv"',
            "X-Feedback-Count": str(len(items)),
            "X-Feedback-Truncated": "true" if truncated else "false",
        },
    )


@router.get("/quota")
def quota_usage(user: auth_mod.User = Depends(require_admin)) -> Dict[str, Any]:
    st = state()
    return quota_mod.snapshot_all(st.db, settings.user_daily_quota)


# ------------------------------------------------------------- workspaces

class WorkspaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)


class WorkspaceUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: Optional[str] = Field(default=None, max_length=500)


@router.get("/workspaces")
def get_workspaces(user: auth_mod.User = Depends(current_user)) -> Dict[str, Any]:
    st = state()
    items = []
    for ws in list_workspaces_for_user(st.db, user.id, user.role):
        stats = workspace_stats(st.db, ws.id)
        items.append(
            {
                "id": ws.id,
                "name": ws.name,
                "description": ws.description,
                "created_at": ws.created_at,
                **stats,
            }
        )
    return {"items": items}


class WorkspaceMemberAdd(BaseModel):
    user_id: str = Field(min_length=1, max_length=64)


@router.get("/workspaces/{ws_id}/members")
def get_workspace_members(
    ws_id: str, user: auth_mod.User = Depends(require_admin)
) -> Dict[str, Any]:
    st = state()
    if get_workspace(st.db, ws_id) is None:
        raise HTTPException(404, "知识库不存在")
    return {"items": list_workspace_members(st.db, ws_id)}


@router.post("/workspaces/{ws_id}/members")
def post_workspace_member(
    ws_id: str, req: WorkspaceMemberAdd, user: auth_mod.User = Depends(require_admin)
) -> Dict[str, Any]:
    st = state()
    if get_workspace(st.db, ws_id) is None:
        raise HTTPException(404, "知识库不存在")
    target = auth_mod.get_user(st.db, req.user_id)
    if target is None:
        raise HTTPException(404, "用户不存在")
    if target.is_admin:
        raise HTTPException(400, "管理员默认拥有全部知识库访问权")
    added = add_workspace_member(st.db, ws_id, target.id)
    if added:
        st.db.audit(user.id, "workspace.member_add", f"{ws_id}/{target.id}", target.email)
    return {"ok": True, "workspace_id": ws_id, "user_id": target.id, "added": added}


@router.delete("/workspaces/{ws_id}/members/{user_id}")
def delete_workspace_member(
    ws_id: str, user_id: str, user: auth_mod.User = Depends(require_admin)
) -> Dict[str, Any]:
    st = state()
    if get_workspace(st.db, ws_id) is None:
        raise HTTPException(404, "知识库不存在")
    removed = remove_workspace_member(st.db, ws_id, user_id)
    if removed:
        st.db.audit(user.id, "workspace.member_remove", f"{ws_id}/{user_id}")
    return {"ok": True, "removed": removed}


@router.post("/workspaces")
def post_workspace(
    req: WorkspaceCreate, user: auth_mod.User = Depends(require_admin)
) -> Dict[str, Any]:
    st = state()
    try:
        ws = create_workspace(st.db, req.name, req.description)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    st.db.audit(user.id, "workspace.create", ws.id, ws.name)
    return {"id": ws.id, "name": ws.name, "description": ws.description}


@router.patch("/workspaces/{ws_id}")
def patch_workspace(
    ws_id: str, req: WorkspaceUpdate, user: auth_mod.User = Depends(require_admin)
) -> Dict[str, Any]:
    st = state()
    if not rename_workspace(st.db, ws_id, req.name, req.description):
        raise HTTPException(404, "知识库不存在")
    st.db.audit(user.id, "workspace.update", ws_id, req.name)
    return {"ok": True}


@router.delete("/workspaces/{ws_id}")
def remove_workspace(ws_id: str, user: auth_mod.User = Depends(require_admin)) -> Dict[str, Any]:
    st = state()
    if not delete_workspace(st.db, ws_id):
        raise HTTPException(404, "知识库不存在")
    st.registry.invalidate(ws_id)
    st.db.audit(user.id, "workspace.delete", ws_id)
    return {"deleted": ws_id}


# -------------------------------------------------------------- demo data


@router.post("/demo-workspace")
def seed_demo_workspace(user: auth_mod.User = Depends(require_admin)) -> Dict[str, Any]:
    """Create (or reuse) a built-in demo knowledge base for channel demos.

    Idempotent: an existing demo workspace and existing demo documents are kept
    as-is; only missing documents are ingested. Customer workspaces are never
    touched.
    """
    st = state()
    ws, created_ws = demo_seed.find_or_create_demo_workspace(st.db)
    store = st.registry.get(ws.id)
    existing = {doc.title for doc in store.list_documents()}
    added: List[Dict[str, Any]] = []
    skipped: List[str] = []
    for item in demo_seed.DEMO_DOCUMENTS:
        if item.title in existing:
            skipped.append(item.title)
            continue
        doc = store.add_document(item.title, item.text, source=item.filename)
        st.db.audit(user.id, "document.upload", f"{ws.id}/{doc.id}", item.filename)
        added.append({"id": doc.id, "title": doc.title, "chars": doc.chars, "chunks": doc.chunk_count})
    st.db.audit(user.id, "demo.seed", ws.id, f"created={len(added)}, skipped={len(skipped)}")
    return {
        "workspace_id": ws.id,
        "workspace_name": ws.name,
        "workspace_description": ws.description,
        "created_workspace": created_ws,
        "added": added,
        "skipped": skipped,
        "documents": [{"id": d.id, "title": d.title, "chunks": d.chunk_count} for d in store.list_documents()],
        "sample_questions": demo_seed.SAMPLE_QUESTIONS,
    }


# -------------------------------------------------------------- documents

@router.get("/workspaces/{ws_id}/documents")
def list_docs(ws_id: str, user: auth_mod.User = Depends(current_user)) -> Dict[str, Any]:
    st = state()
    _require_workspace_access(user, ws_id)
    rows = st.db.query(
        "SELECT id, title, source, chars, chunk_count, created_at FROM documents "
        "WHERE workspace_id=? ORDER BY created_at DESC",
        (ws_id,),
    )
    return {"items": [dict(r) for r in rows]}


def _ingest_upload(st: AdminState, ws_id: str, user: auth_mod.User, filename: str, raw: bytes) -> Dict[str, Any]:
    if not raw:
        raise HTTPException(400, "文件为空")
    if len(raw) > st.max_upload_mb * 1024 * 1024:
        raise HTTPException(413, f"文件超过 {st.max_upload_mb} MB")
    try:
        text = parse_upload(filename, raw)
    except UnsupportedFile as exc:
        raise HTTPException(415, str(exc)) from exc
    if len(text.strip()) < 20:
        raise HTTPException(422, "文档有效文字太少，无法建索引")

    store = st.registry.get(ws_id)
    title = Path(filename or "upload").stem
    # 同名覆盖：客户改了制度重新上传，库里不该留两篇同名的，
    # 否则问问题时可能命中改之前的旧条款。文档 §12 承诺的就是覆盖。
    for old in [d for d in store.list_documents() if d.title == title]:
        store.remove_document(old.id)
        st.db.audit(user.id, "document.replace", f"{ws_id}/{old.id}", old.title)
    doc = store.add_document(title, text, source=filename or "upload")
    st.db.audit(user.id, "document.upload", f"{ws_id}/{doc.id}", filename or "")
    return {"id": doc.id, "title": doc.title, "chars": doc.chars, "chunks": doc.chunk_count}


@router.post("/workspaces/{ws_id}/documents")
async def upload_doc(
    ws_id: str,
    file: UploadFile = File(...),
    user: auth_mod.User = Depends(require_admin),
) -> Dict[str, Any]:
    st = state()
    if get_workspace(st.db, ws_id) is None:
        raise HTTPException(404, "知识库不存在")
    raw = await file.read()
    return _ingest_upload(st, ws_id, user, file.filename or "", raw)


@router.post("/workspaces/{ws_id}/documents/batch")
async def upload_docs_batch(
    ws_id: str,
    files: List[UploadFile] = File(...),
    user: auth_mod.User = Depends(require_admin),
) -> Dict[str, Any]:
    """Upload several files in one request; per-file results, partial success allowed."""
    st = state()
    if get_workspace(st.db, ws_id) is None:
        raise HTTPException(404, "知识库不存在")
    if not files:
        raise HTTPException(400, "没有选择文件")
    if len(files) > 20:
        raise HTTPException(400, "单次最多上传 20 个文件")

    items: List[Dict[str, Any]] = []
    for upload in files:
        filename = upload.filename or "upload"
        try:
            raw = await upload.read()
            doc = _ingest_upload(st, ws_id, user, filename, raw)
            items.append({"filename": filename, "ok": True, **doc})
        except HTTPException as exc:
            items.append({"filename": filename, "ok": False, "error": str(exc.detail)})
        except Exception:
            items.append({"filename": filename, "ok": False, "error": "处理失败，请检查文件格式"})
    succeeded = sum(1 for item in items if item["ok"])
    failed = len(items) - succeeded
    st.db.audit(user.id, "document.upload_batch", ws_id, f"{succeeded} ok, {failed} failed")
    return {"items": items, "succeeded": succeeded, "failed": failed, "total": len(items)}


@router.get("/workspaces/{ws_id}/documents/{doc_id}/chunks")
def get_document_chunks(
    ws_id: str, doc_id: str, user: auth_mod.User = Depends(current_user)
) -> Dict[str, Any]:
    """Preview how a document was split into retrieval chunks.

    Access follows workspace membership: admins and granted members can inspect
    chunks of documents in their own workspace only.
    """
    st = state()
    _require_workspace_access(user, ws_id)
    store = st.registry.get(ws_id)
    doc = next((d for d in store.list_documents() if d.id == doc_id), None)
    if doc is None:
        raise HTTPException(404, "文档不存在")
    chunks = doc.chunks or []
    items = [
        {"index": chunk.index, "chars": len(chunk.text), "text": chunk.text}
        for chunk in chunks[:200]
    ]
    return {
        "document": {
            "id": doc.id,
            "title": doc.title,
            "source": doc.source,
            "chars": doc.chars,
            "chunk_count": doc.chunk_count,
            "created_at": doc.created_at,
        },
        "items": items,
        "truncated": len(chunks) > len(items),
    }


@router.delete("/documents/{doc_id}")
def delete_doc(
    doc_id: str, user: auth_mod.User = Depends(require_admin)
) -> Dict[str, Any]:
    st = state()
    row = st.db.query_one("SELECT workspace_id FROM documents WHERE id=?", (doc_id,))
    if row is None:
        raise HTTPException(404, "文档不存在")
    store = st.registry.get(row["workspace_id"])
    if not store.remove_document(doc_id):
        raise HTTPException(404, "文档不存在")
    st.db.audit(user.id, "document.delete", doc_id)
    return {"deleted": doc_id}


# ---------------------------------------------------------------- members

class UserCreate(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=8, max_length=200)
    role: str = Field(default="member", pattern="^(admin|member)$")


class PasswordReset(BaseModel):
    password: str = Field(min_length=8, max_length=200)


@router.get("/users")
def get_users(user: auth_mod.User = Depends(require_admin)) -> Dict[str, Any]:
    st = state()
    return {
        "items": [
            {
                "id": u.id,
                "email": u.email,
                "role": u.role,
                "created_at": u.created_at,
                "daily_quota": u.daily_quota,
                "last_login_at": u.last_login_at,
            }
            for u in auth_mod.list_users(st.db)
        ]
    }


@router.post("/users")
def post_user(req: UserCreate, user: auth_mod.User = Depends(require_admin)) -> Dict[str, Any]:
    st = state()
    if auth_mod.find_user_by_email(st.db, req.email):
        raise HTTPException(409, "该邮箱已存在")
    try:
        created = auth_mod.create_user(st.db, req.email, req.password, req.role)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    st.db.audit(user.id, "user.create", created.id, created.email)
    return {"id": created.id, "email": created.email, "role": created.role}


class UserQuotaUpdate(BaseModel):
    daily_quota: Optional[int] = Field(default=None, ge=0, le=100000)


@router.patch("/users/{user_id}/quota")
def update_user_quota(
    user_id: str, req: UserQuotaUpdate, user: auth_mod.User = Depends(require_admin)
) -> Dict[str, Any]:
    st = state()
    if not auth_mod.set_user_daily_quota(st.db, user_id, req.daily_quota):
        raise HTTPException(404, "用户不存在")
    st.db.audit(
        user.id,
        "user.quota_set",
        user_id,
        "inherit" if req.daily_quota is None else str(req.daily_quota),
    )
    return {"user_id": user_id, "daily_quota": req.daily_quota}


@router.delete("/users/{user_id}")
def remove_user(user_id: str, user: auth_mod.User = Depends(require_admin)) -> Dict[str, Any]:
    st = state()
    try:
        ok = auth_mod.delete_user(st.db, user_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not ok:
        raise HTTPException(404, "用户不存在")
    return {"deleted": user_id}


@router.post("/users/{user_id}/password")
def reset_password(
    user_id: str, req: PasswordReset, user: auth_mod.User = Depends(require_admin)
) -> Dict[str, Any]:
    st = state()
    try:
        auth_mod.set_password(st.db, user_id, req.password)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    st.db.audit(user.id, "user.password_reset", user_id)
    return {"ok": True}


@router.post("/me/password")
def change_own_password(
    req: PasswordReset, user: auth_mod.User = Depends(current_user)
) -> Dict[str, Any]:
    st = state()
    try:
        auth_mod.set_password(st.db, user.id, req.password)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    st.db.audit(user.id, "user.password_change", user.id)
    return {"ok": True}


# -------------------------------------------------------------- telemetry

@router.get("/overview")
def overview(user: auth_mod.User = Depends(current_user)) -> Dict[str, Any]:
    st = state()
    docs = st.db.query_one(
        "SELECT COUNT(*) AS docs, COALESCE(SUM(chars),0) AS chars FROM documents"
    )
    chunks = st.db.query_one("SELECT COUNT(*) AS n FROM chunks")
    ws = st.db.query_one("SELECT COUNT(*) AS n FROM workspaces")
    users = st.db.query_one("SELECT COUNT(*) AS n FROM users")
    recent = st.db.query(
        "SELECT at, action, target, detail FROM audit_log ORDER BY at DESC LIMIT 12"
    )
    return {
        "workspaces": ws["n"] if ws else 0,
        "documents": docs["docs"] if docs else 0,
        "characters": docs["chars"] if docs else 0,
        "chunks": chunks["n"] if chunks else 0,
        "users": users["n"] if users else 0,
        "recent": [dict(r) for r in recent],
    }


def _audit_filter(
    q: Optional[str],
    action: Optional[str],
    since: Optional[float],
    until: Optional[float],
) -> tuple[str, list[Any]]:
    clauses: List[str] = []
    params: List[Any] = []
    if action:
        clauses.append("action = ?")
        params.append(action.strip())
    if q and q.strip():
        escaped = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        clauses.append(
            "(action LIKE ? ESCAPE '\\' OR target LIKE ? ESCAPE '\\' "
            "OR detail LIKE ? ESCAPE '\\' OR COALESCE(user_id,'') LIKE ? ESCAPE '\\')"
        )
        params.extend([pattern, pattern, pattern, pattern])
    if since is not None:
        clauses.append("at >= ?")
        params.append(float(since))
    if until is not None:
        clauses.append("at <= ?")
        params.append(float(until))
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), params


@router.get("/audit")
def audit_log(
    limit: int = 100,
    offset: int = 0,
    q: Optional[str] = None,
    action: Optional[str] = None,
    since: Optional[float] = None,
    until: Optional[float] = None,
    user: auth_mod.User = Depends(require_admin),
) -> Dict[str, Any]:
    st = state()
    limit = max(1, min(limit, 500))
    offset = max(0, min(offset, 100000))
    where, params = _audit_filter(q, action, since, until)
    total_row = st.db.query_one(
        f"SELECT COUNT(*) AS n FROM audit_log{where}", tuple(params)
    )
    rows = st.db.query(
        f"SELECT at, user_id, action, target, detail FROM audit_log{where} "
        "ORDER BY at DESC, id DESC LIMIT ? OFFSET ?",
        tuple([*params, limit, offset]),
    )
    actions = [
        r["action"] for r in st.db.query("SELECT DISTINCT action FROM audit_log ORDER BY action")
    ]
    return {
        "items": [dict(r) for r in rows],
        "total": int(total_row["n"]) if total_row else 0,
        "limit": limit,
        "offset": offset,
        "actions": actions,
    }


@router.get("/audit/export.csv")
def export_audit_csv(
    q: Optional[str] = None,
    action: Optional[str] = None,
    since: Optional[float] = None,
    until: Optional[float] = None,
    user: auth_mod.User = Depends(require_admin),
) -> Response:
    st = state()
    where, params = _audit_filter(q, action, since, until)
    total_row = st.db.query_one(
        f"SELECT COUNT(*) AS n FROM audit_log{where}", tuple(params)
    )
    total = int(total_row["n"]) if total_row else 0
    rows = st.db.query(
        f"SELECT at, user_id, action, target, detail FROM audit_log{where} "
        "ORDER BY at DESC, id DESC LIMIT 5000",
        tuple(params),
    )
    stamp = time.strftime("%Y%m%d-%H%M")
    return Response(
        content="\ufeff" + render_audit_csv([dict(r) for r in rows]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="audit-{stamp}.csv"',
            "X-Audit-Count": str(len(rows)),
            "X-Audit-Truncated": "true" if total > len(rows) else "false",
        },
    )


# ----------------------------------------------------------------- backup

@router.get("/backup")
def backup(user: auth_mod.User = Depends(require_admin)) -> Response:
    """One zip: the SQLite file plus a manifest. Restore is unzip + restart."""
    st = state()
    content, _manifest = backup_store.build_backup_bytes(st.db)
    st.db.audit(user.id, "backup.export", "", "")
    stamp = time.strftime("%Y%m%d-%H%M")
    return Response(
        content=content,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="knowledge-desk-{stamp}.zip"'},
    )


@router.get("/backups")
def backups_list(user: auth_mod.User = Depends(require_admin)) -> Dict[str, Any]:
    st = state()
    return {
        "items": backup_store.list_backups(backup_store.backup_directory(st.db)),
        "interval_hours": settings.backup_interval_hours,
        "keep": settings.backup_keep,
    }


@router.post("/backups")
def backups_create(user: auth_mod.User = Depends(require_admin)) -> Dict[str, Any]:
    st = state()
    directory = backup_store.backup_directory(st.db)
    item = backup_store.create_backup_zip(st.db, directory, keep=settings.backup_keep)
    st.db.audit(user.id, "backup.create", item["name"], f"{item['size']} bytes")
    return {"item": {k: item[k] for k in ("name", "size", "modified_at", "pruned")}}


@router.post("/backups/verify")
async def backups_verify_upload(
    file: UploadFile = File(...),
    user: auth_mod.User = Depends(require_admin),
) -> Dict[str, Any]:
    st = state()
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "文件为空")
    if len(raw) > backup_store.MAX_VERIFY_BYTES:
        raise HTTPException(
            413,
            f"文件超过 {backup_store.MAX_VERIFY_BYTES // (1024 * 1024)} MB，无法在线校验",
        )
    result = backup_store.verify_backup_bytes(raw)
    st.db.audit(
        user.id,
        "backup.verify",
        (file.filename or "upload.zip")[:120],
        "ok" if result["ok"] else "; ".join(result["errors"])[:400],
    )
    return result


@router.post("/backups/{name}/verify")
def backups_verify_saved(
    name: str, user: auth_mod.User = Depends(require_admin)
) -> Dict[str, Any]:
    st = state()
    path = backup_store.safe_backup_path(backup_store.backup_directory(st.db), name)
    if path is None:
        raise HTTPException(404, "备份文件不存在")
    if path.stat().st_size > backup_store.MAX_VERIFY_BYTES:
        raise HTTPException(413, "备份文件过大，无法在线校验")
    result = backup_store.verify_backup_bytes(path.read_bytes())
    result["name"] = name
    st.db.audit(
        user.id,
        "backup.verify",
        name,
        "ok" if result["ok"] else "; ".join(result["errors"])[:400],
    )
    return result


@router.get("/backups/{name}")
def backups_download(
    name: str, user: auth_mod.User = Depends(require_admin)
) -> FileResponse:
    st = state()
    path = backup_store.safe_backup_path(backup_store.backup_directory(st.db), name)
    if path is None:
        raise HTTPException(404, "备份文件不存在")
    st.db.audit(user.id, "backup.download", name, f"{path.stat().st_size} bytes")
    return FileResponse(path, media_type="application/zip", filename=name)


@router.delete("/backups/{name}")
def backups_delete(
    name: str, user: auth_mod.User = Depends(require_admin)
) -> Dict[str, Any]:
    st = state()
    if not backup_store.delete_backup(backup_store.backup_directory(st.db), name):
        raise HTTPException(404, "备份文件不存在")
    st.db.audit(user.id, "backup.delete", name, "")
    return {"deleted": name}