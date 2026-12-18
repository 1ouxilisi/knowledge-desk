"""FastAPI service: document ingestion, hybrid retrieval, reranking, SSE chat.

Streaming contract (this is what the frontend renders):

    event: stage    {"stage": "retrieve"|"rerank"|"generate", "label": str}
    event: retrieved{"count": int, "elapsed_ms": int}
    event: sources  {"method": str, "items": [{id,title,score,preview}]}
    event: token    {"delta": str}
    event: done     {"elapsed_ms": int, "mode": str, "citations": [id...]}
    event: error    {"message": str}

The whole pipeline runs in a worker thread and pushes events into an asyncio
queue, because embedding and the upstream LLM call are blocking I/O. Doing that
in the event loop would serialise every request behind the slowest one.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import api_admin
from . import backup_store
from .agent import loop as agent_loop
from .agent import team as agent_team
from .agent.runtime import (
    AgentTaskStore,
    TaskConflict,
    TaskError,
    TaskNotFound,
    TaskRuntime,
    recover_running_tasks,
)
from .agent.task_report import (
    render_audit_overview_report,
    render_notes_csv,
    render_task_report,
    render_tasks_csv,
)
from .auth import ensure_bootstrap_admin, resolve_session
from . import api_tokens
from . import branding
from .config import settings
from .db import Database, default_db_path
from .followup import retrieval_query as rewrite_followup_query
from .idempotency import IdempotencyStore, default_limit, default_ttl_seconds
from . import feedback as feedback_mod
from . import lexicon
from . import llm_config
from .ingest import UnsupportedFile, parse_upload
from .limits import LIMITER, client_key, token_from_env
from .metrics import METRICS
from .persistent import PersistentKnowledgeStore, StoreRegistry
from .quota import consume as consume_daily_quota
from .rag.embedding import build_embedding_provider
from .rag.llm import build_provider
from .rerank import cross_score, rerank as rerank_candidates
from .seed import load_seed_pieces
from .store import KnowledgeStore
from .workspaces import default_workspace, user_can_access_workspace

BASE_DIR = Path(__file__).resolve().parent          # backend/app
BACKEND_DIR = BASE_DIR.parent                        # backend
SERVICE_DIR = BACKEND_DIR.parent                     # rag-agent-service
FRONTEND_DIST = SERVICE_DIR / "frontend" / "dist"

SEED_CANDIDATES = [
    (BACKEND_DIR / "data" / "kb.json", "AI 应用工程知识库"),
    (BACKEND_DIR / "data" / "knowledge.json", "Safety & Task Basics"),
]

# Two storage modes. Persistent is the product default: a customer's documents
# must survive a restart. RAG_EPHEMERAL=1 is for tests and for the public demo
# Space, where an empty database every boot is the desired behaviour.
EPHEMERAL = os.environ.get("RAG_EPHEMERAL", "").strip() in {"1", "true", "yes"}

_store_registry: StoreRegistry | None = None
_database: Database | None = None
_default_workspace_id = "default"

if EPHEMERAL:
    store = KnowledgeStore(settings.chunk_size, settings.chunk_overlap)
else:
    _database = Database(default_db_path())
    llm_config.apply_overrides(_database)
    lexicon.load_persisted_terms(_database)
    METRICS.attach(_database)
    _bootstrap_ws = default_workspace(_database)
    _default_workspace_id = _bootstrap_ws.id
    _store_registry = StoreRegistry(
        _database,
        settings.chunk_size,
        settings.chunk_overlap,
        build_embedding_provider(),
    )
    store = _store_registry.get(_default_workspace_id)
    for ws in __import__("app.workspaces", fromlist=["list_workspaces"]).list_workspaces(_database):
        _store_registry.get(ws.id).reconcile()
    _bootstrap = ensure_bootstrap_admin(_database)
    if _bootstrap:
        print(
            f"[knowledge-desk] 已创建管理员账号 {_bootstrap[0]}，初始密码：{_bootstrap[1]}\n"
            "[knowledge-desk] 请登录后立刻修改密码。该密码只显示这一次。",
            flush=True,
        )

# Durable agent tasks live in the same SQLite file as the knowledge base in
# product mode, so the existing backup/restore script carries them along. The
# ephemeral demo/tests use a per-process temp database instead.
if EPHEMERAL:
    _task_database = Database(
        os.path.join(tempfile.gettempdir(), f"knowledge-desk-tasks-{os.getpid()}.db")
    )
else:
    _task_database = _database

TASK_STORE = AgentTaskStore(_task_database)
provider = build_provider()
AGENT_TASKS = TaskRuntime(TASK_STORE, provider)


def _reload_llm_runtime() -> None:
    """Apply saved LLM settings and swap the live provider in place."""
    global provider
    llm_config.apply_overrides(None if EPHEMERAL else _database)
    provider = build_provider()
    AGENT_TASKS.provider = provider


api_admin.set_llm_runtime_hook(_reload_llm_runtime)

def _backup_worker(application: FastAPI) -> None:
    """Create one due backup at boot and then check every five minutes."""
    stop_event = getattr(application.state, "backup_stop", None)
    while True:
        try:
            if _database is not None:
                backup_store.backup_if_due(
                    _database,
                    backup_store.backup_directory(_database),
                    settings.backup_interval_hours,
                    settings.backup_keep,
                )
        except Exception as exc:  # a backup failure must never stop the service
            print(f"[knowledge-desk] backup failed: {exc}", file=sys.stderr, flush=True)
        if stop_event is None or stop_event.wait(300):
            break


def _recover_tasks_worker(application: FastAPI) -> None:
    results = recover_running_tasks(TASK_STORE, AGENT_TASKS, pick_store)
    application.state.task_recovery = results
    for item in results:
        if item.get("error"):
            print(
                f"[knowledge-desk] task recovery failed {item['task_id']}: {item['error']}",
                file=sys.stderr,
                flush=True,
            )


@asynccontextmanager
async def _lifespan(application: FastAPI):
    """Resume tasks left ``running`` by a crashed process without blocking boot."""
    application.state.backup_stop = threading.Event()
    threading.Thread(
        target=_recover_tasks_worker,
        args=(application,),
        daemon=True,
        name="task-recovery",
    ).start()
    if not EPHEMERAL and _database is not None and settings.backup_interval_hours > 0:
        threading.Thread(
            target=_backup_worker,
            args=(application,),
            daemon=True,
            name="backup-rotation",
        ).start()
    try:
        yield
    finally:
        stop_event = getattr(application.state, "backup_stop", None)
        if stop_event is not None:
            stop_event.set()
        METRICS.flush()


app = FastAPI(title="Knowledge Desk", version="3.0.0", lifespan=_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def _request_principal(request: Request) -> Optional[Dict[str, str]]:
    """Resolve the caller: demo/admin API token, session cookie or bearer session."""
    if EPHEMERAL or _database is None:
        return {"id": "demo", "role": "admin", "email": "demo@local"}
    env_token = token_from_env()
    supplied = request.headers.get("authorization", "")
    if env_token and (
        supplied == f"Bearer {env_token}"
        or request.headers.get("x-api-token", "") == env_token
    ):
        return {"id": "api-token", "role": "admin", "email": "api-token", "api_token": True}
    bearer = supplied[7:].strip() if supplied.lower().startswith("bearer ") else ""
    x_token = request.headers.get("x-api-token", "").strip()
    for raw in (bearer, x_token):
        if raw:
            token_principal = api_tokens.resolve_token(_database, raw)
            if token_principal is not None:
                return token_principal
    token = request.cookies.get("kd_session", "") or bearer
    if not token:
        return None
    user = resolve_session(_database, token)
    if user is None:
        return None
    return {
        "id": user.id,
        "role": user.role,
        "email": user.email,
        "daily_quota": user.daily_quota,
    }


def _ensure_workspace(request: Request, workspace_id: str) -> None:
    if EPHEMERAL or _database is None:
        return
    principal = getattr(request.state, "principal", None)
    if not principal:
        raise HTTPException(401, "unauthorized")
    if principal.get("role") == "admin":
        return
    if not user_can_access_workspace(
        _database, principal["id"], principal["role"], workspace_id
    ):
        raise HTTPException(403, "无权访问该知识库")


def _ensure_admin(request: Request) -> None:
    if EPHEMERAL or _database is None:
        return
    principal = getattr(request.state, "principal", None)
    if not principal:
        raise HTTPException(401, "unauthorized")
    if principal.get("role") != "admin":
        raise HTTPException(403, "需要管理员权限")


# Endpoints that start a model/tool workload count against the caller's daily
# quota.  Admin writes, reads and uploads do not.
QUOTA_PATHS = {"/api/chat", "/api/agent", "/api/team", "/api/agent/tasks"}


@app.middleware("http")
async def _guard(request, call_next):
    """Optional bearer token, per-IP window, then per-user daily quota.

    /api/health stays open: the platform's own probe must never be rate limited.
    In product mode every non-admin data API also requires a valid login; demo
    mode (RAG_EPHEMERAL=1) stays open by design.  Per-user quota is persisted in
    SQLite and applies to the four generation entry points in product mode.
    """
    path = request.url.path
    if path.startswith("/api/") and path not in {"/api/health", "/api/brand", "/api/brand/logo"}:
        token = token_from_env()
        principal = _request_principal(request)
        request.state.principal = principal
        if token:
            supplied = request.headers.get("authorization", "")
            env_ok = (
                supplied == f"Bearer {token}"
                or request.headers.get("x-api-token", "") == token
            )
            if not env_ok and not (principal and principal.get("api_token")):
                return JSONResponse({"detail": "unauthorized"}, status_code=401)
        if (
            not EPHEMERAL
            and _database is not None
            and not path.startswith("/api/admin/")
            and principal is None
        ):
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
        client = client_key(
            request.client.host if request.client else "-",
            request.headers.get("x-forwarded-for", ""),
        )
        allowed, retry = LIMITER.check(client)
        if not allowed:
            return JSONResponse(
                {"detail": "rate limited", "retry_after_s": retry},
                status_code=429,
                headers={"Retry-After": str(retry)},
            )
        quota_limit = settings.user_daily_quota
        if principal is not None and principal.get("daily_quota") is not None:
            quota_limit = int(principal["daily_quota"])
        if (
            not EPHEMERAL
            and _database is not None
            and principal is not None
            and not principal.get("api_token")
            and request.method == "POST"
            and path in QUOTA_PATHS
            and quota_limit > 0
        ):
            decision = consume_daily_quota(
                _database, principal["id"], quota_limit
            )
            if not decision["allowed"]:
                headers = {
                    "Retry-After": str(decision["retry_after_s"]),
                    "X-Quota-Limit": str(decision["limit"]),
                    "X-Quota-Used": str(decision["used"]),
                    "X-Quota-Remaining": "0",
                }
                return JSONResponse(
                    {
                        "detail": "今日请求额度已用完，请明天再试或联系管理员",
                        "quota": decision,
                    },
                    status_code=429,
                    headers=headers,
                )
            request.state.quota = decision
    response = await call_next(request)
    quota = getattr(request.state, "quota", None)
    if quota:
        response.headers["X-Quota-Limit"] = str(quota["limit"])
        response.headers["X-Quota-Used"] = str(quota["used"])
        response.headers["X-Quota-Remaining"] = str(quota["remaining"])
    return response


@app.middleware("http")
async def _record_request(request, call_next):
    """Every request, its status and its wall time. Cheap enough to always on."""
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        METRICS.request(request.url.path, 500, (time.perf_counter() - started) * 1000)
        raise
    METRICS.request(
        request.url.path, response.status_code, (time.perf_counter() - started) * 1000
    )
    return response


# --------------------------------------------------------------------- seed

def seed_from_items() -> None:
    """Load the bundled Q&A corpus as one document, one chunk per entry.

    The corpus is already structured: each JSON object is a self-contained
    question/answer pair. Splitting it with a character window afterwards would
    cut answers in half — an earlier build did exactly that, and chunk 1 began
    with the tail of entry 1's explanation. Structure-aware chunking here means
    "respect the structure you were given", not "guess the structure".
    """
    if store.stats()["documents"] > 0:
        return

    for path, title in SEED_CANDIDATES:
        if not path.is_file():
            continue
        pieces = load_seed_pieces(path)
        store.add_document(title, "\n\n".join(pieces), source=f"seed:{path.name}", pieces=pieces)
        return


# 种子语料只在 demo 模式下灌。产品交付时装完就该是空库——客户第一眼看到
# 20 条关于 RAG 技术的自问自答，会以为这是作者没清干净的示例，而不是自己的
# 知识库。要演示效果时用 RAG_SEED_DEMO=1 临时打开。
if EPHEMERAL or os.environ.get("RAG_SEED_DEMO", "").strip() in {"1", "true", "yes"}:
    seed_from_items()


def warm_up() -> None:
    """Pay the model load at boot, not on the first visitor's question.

    Without this, the first request after every restart waits ~7.8 s while
    bge-small-zh and the cross encoder load from disk; with it, that cost lands
    here, before the port is advertised. Best effort by design: a failed warm-up
    must never stop the service from starting.
    """
    try:
        hits = store.search("预热", 1)
        if settings.cross_rerank:
            cross_score("预热", hits, top=1)
    except Exception:  # noqa: BLE001 - warm-up is an optimisation, not a gate
        pass


warm_up()


# ------------------------------------------------------------------ schemas

class FeedbackRequest(BaseModel):
    question: str = ""
    answer: str = ""
    verdict: str = ""
    note: str = ""
    workspace: Optional[str] = None
    mode: str = ""


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    history: List[Dict[str, str]] = Field(default_factory=list)
    # Client-generated idempotency key. Retrying with the same id replays the
    # original event stream instead of billing a second LLM round trip.
    request_id: Optional[str] = Field(default=None, max_length=64)
    # Which knowledge base to answer from. Omitted means the default one, which
    # keeps the public demo and the tests working unchanged.
    workspace: Optional[str] = Field(default=None, max_length=64)


class TaskApprovalRequest(BaseModel):
    approved: bool = True
    comment: str = Field(default="", max_length=500)
    approver: str = Field(default="", max_length=80)


class NoteUpdateRequest(BaseModel):
    content: str = Field(min_length=1, max_length=1000)


def pick_store(workspace_id: Optional[str] = None):
    """Resolve a request's knowledge base to its store.

    In ephemeral mode there is exactly one store and ``workspace_id`` is
    ignored, so the public demo cannot be pointed at a different corpus by a
    query string.
    """
    if _store_registry is None:
        return store
    if workspace_id:
        from .workspaces import get_workspace

        if _database is not None and get_workspace(_database, workspace_id) is None:
            raise HTTPException(404, "知识库不存在")
        return _store_registry.get(workspace_id)
    return store


# Completed streams are cached in memory and, in product mode, in SQLite so a
# retry after a process restart still replays instead of re-running the model.
_IDEM_LOCK = threading.Lock()
_idem_inflight: Dict[str, threading.Event] = {}
IDEMPOTENCY = IdempotencyStore(
    None if EPHEMERAL else _database,
    limit=default_limit(),
    ttl_seconds=default_ttl_seconds(),
)


async def _claim_request(request_id: str) -> Optional[StreamingResponse]:
    """Decide who runs this request.

    Returns ``None`` when the caller owns the id and must execute the work.
    Returns a response when the id already has a recorded stream to replay —
    including when the first attempt is still running, in which case this waits
    for it rather than racing it.

    Shared by both streaming endpoints so their idempotency semantics cannot
    drift apart.
    """
    if not request_id:
        return None

    def replay(events):
        return StreamingResponse(
            _replay_events(events),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Idempotent-Replay": "true"},
        )

    with _IDEM_LOCK:
        cached = IDEMPOTENCY.load(request_id)
        if cached is not None:
            return replay(cached)
        waiter = _idem_inflight.get(request_id)
        owns_key = waiter is None
        if owns_key:
            waiter = threading.Event()
            _idem_inflight[request_id] = waiter

    if owns_key:
        return None

    await asyncio.to_thread(waiter.wait, 60)
    with _IDEM_LOCK:
        cached = IDEMPOTENCY.load(request_id)
        if cached is not None:
            return replay(cached)
        # First attempt died without recording; take the key over.
        _idem_inflight[request_id] = threading.Event()
    return None


def _replay_events(events: List[Tuple[str, Dict[str, Any]]]):
    for event, data in events:
        yield sse(event, data)


def sse(event: str, data: Dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# -------------------------------------------------------------------- routes

@app.get("/api/health")
def health() -> Dict[str, Any]:
    return {"ok": True}


@app.get("/api/brand")
def brand() -> Dict[str, Any]:
    """Public white-label config, needed before the login screen."""
    return branding.public_payload(None if EPHEMERAL else _database)


@app.get("/api/brand/logo")
def brand_logo() -> Response:
    """Public white-label logo bytes; safe for the pre-login screen."""
    logo = branding.get_logo(None if EPHEMERAL else _database) if not EPHEMERAL else None
    if logo is None:
        raise HTTPException(404, "未配置 Logo")
    mime, data = logo
    return Response(
        content=data,
        media_type=mime,
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/api/metrics")
def metrics(request: Request) -> Dict[str, Any]:
    """Self-reported numbers: request count, error count, refusal rate, P50/P95.

    In product mode only admins may read this endpoint. Counters and the
    500-sample window persist in SQLite; uptime_s still resets each boot.
    """
    _ensure_admin(request)
    METRICS.flush()
    payload = METRICS.snapshot()
    payload["agent_tasks"] = TASK_STORE.status_counts()
    return payload


@app.get("/api/status")
def status() -> Dict[str, Any]:
    stats = store.stats()
    return {
        **stats,
        "llm": provider.name,
        "live_llm": settings.live_llm,
        "model": settings.model if settings.live_llm else "offline-composer",
        "top_k": settings.top_k,
        "rerank_k": settings.rerank_k,
        "chunk_size": settings.chunk_size,
        "chunk_overlap": settings.chunk_overlap,
        "rate_limit_per_min": LIMITER.per_minute,
        "user_daily_quota": settings.user_daily_quota,
        "login_max_failures": settings.login_max_failures,
        "login_lock_seconds": settings.login_lock_seconds,
    }


@app.get("/api/documents")
def list_documents(request: Request) -> Dict[str, Any]:
    _ensure_workspace(request, _default_workspace_id)
    return {
        "items": [
            {
                "id": doc.id,
                "title": doc.title,
                "source": doc.source,
                "chars": doc.chars,
                "chunks": doc.chunk_count,
                "created_at": doc.created_at,
            }
            for doc in store.list_documents()
        ]
    }


@app.post("/api/documents")
async def upload_document(request: Request, file: UploadFile = File(...)) -> Dict[str, Any]:
    _ensure_admin(request)
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "empty file")
    if len(raw) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(413, f"file larger than {settings.max_upload_mb} MB")

    try:
        text = parse_upload(file.filename or "", raw)
    except UnsupportedFile as exc:
        raise HTTPException(415, str(exc)) from exc

    if len(text.strip()) < 20:
        raise HTTPException(422, "document has too little text to index")

    title = Path(file.filename or "upload").stem
    doc = store.add_document(title, text, source=file.filename or "upload")
    return {
        "id": doc.id,
        "title": doc.title,
        "chars": doc.chars,
        "chunks": doc.chunk_count,
    }


@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: str, request: Request) -> Dict[str, Any]:
    _ensure_admin(request)
    if not store.remove_document(doc_id):
        raise HTTPException(404, "document not found")
    return {"deleted": doc_id}


@app.post("/api/feedback")
def submit_feedback(req: FeedbackRequest, request: Request) -> Dict[str, Any]:
    """Record a reader's helpful / not-helpful verdict on an answer."""
    principal = getattr(request.state, "principal", None) or {
        "id": "demo",
        "role": "admin",
        "email": "demo@local",
    }
    workspace_id = req.workspace or _default_workspace_id
    _ensure_workspace(request, workspace_id)
    try:
        cleaned = feedback_mod.validate_feedback(
            req.verdict, req.question, req.answer, req.note
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return feedback_mod.create_feedback(
        _task_database,
        user_id=principal.get("id", ""),
        workspace_id=workspace_id,
        question=cleaned["question"],
        answer=cleaned["answer_excerpt"],
        verdict=cleaned["verdict"],
        note=cleaned["note"],
        mode=req.mode,
    )


@app.post("/api/chat")
async def chat(req: ChatRequest, request: Request) -> StreamingResponse:
    _ensure_workspace(request, req.workspace or _default_workspace_id)
    # Retrieval normally sees only the current question: folding all history
    # into it lets the previous topic outvote a genuinely new question.  The
    # one exception is a short, clearly elliptical follow-up ("那它呢 / 为什么"),
    # for which the most recent non-follow-up user question is prepended.
    # Assistant turns never enter retrieval; generation still sees history.
    query = rewrite_followup_query(req.message, req.history)
    generation_question = _compose_question(req.message, req.history)

    # --- idempotency ------------------------------------------------------
    # A double-click or a client retry must not cost a second generation.
    # Identical request_id -> replay the recorded stream. If the first request
    # is still running, wait for it instead of racing it.
    request_id = (req.request_id or "").strip()
    replay = await _claim_request(request_id)
    if replay is not None:
        return replay

    kb = pick_store(req.workspace)

    async def event_stream():
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        started = time.perf_counter()
        recorded: List[Tuple[str, Dict[str, Any]]] = []

        def emit(event: str, data: Dict[str, Any]) -> None:
            if request_id:
                recorded.append((event, data))
            loop.call_soon_threadsafe(queue.put_nowait, (event, data))

        def work() -> None:
            try:
                emit("stage", {"stage": "retrieve", "label": "检索知识库"})
                retrieved = kb.search(query, settings.top_k)
                emit(
                    "retrieved",
                    {
                        "count": len(retrieved),
                        "elapsed_ms": round((time.perf_counter() - started) * 1000),
                    },
                )

                emit("stage", {"stage": "rerank", "label": "重排序候选"})
                kept, method = rerank_candidates(query, retrieved, settings.rerank_k)

                # Refusal guard. A cross encoder is the only signal measured to
                # separate "on topic" from "actually answers it" on this corpus
                # (22 covered 0.406-1.0 / 14 uncovered 0.0-0.421, AUC 0.99).
                # It scores without reordering: its ordering measured worse than
                # plain retrieval (Recall@3 0.90 vs 0.95), so only the score is
                # used, and only when the optional flag is on.
                guard = (
                    cross_score(query, retrieved, top=3)
                    if settings.cross_rerank
                    else None
                )

                emit(
                    "sources",
                    {
                        "method": method,
                        "items": [
                            {
                                "id": chunk.id,
                                "title": chunk.doc_title,
                                "score": round(score, 3),
                                "preview": chunk.text[:180],
                            }
                            for chunk, score in kept
                        ],
                    },
                )

                emit("stage", {"stage": "generate", "label": "生成回答"})
                # Carry the *first-stage* score, not the rerank score: rerank
                # rescales to 0-10 (or heuristics), which cannot be compared to
                # a fixed coverage threshold. The retrieval score is 0-1 and is
                # the only number here that means "how close was the corpus".
                # Exception: the cross encoder also outputs 0-1 and answers a
                # stricter question ("does this passage answer it"), so when that
                # path ran its score is what the refusal threshold was measured
                # on — keep it instead of the first-stage one.
                score_by_id = {chunk.id: score for chunk, score in retrieved}
                if guard is not None and kept:
                    # The guard belongs to the best candidate: it is the one the
                    # extractive answer will draw from.
                    score_by_id[kept[0][0].id] = guard
                contexts = [
                    {
                        "title": c.doc_title,
                        "text": c.text,
                        "score": round(score_by_id.get(c.id, score), 3),
                    }
                    for c, score in kept
                ]
                refused = False
                for delta in provider.generate_stream(generation_question, contexts):
                    if not refused and delta.strip().startswith("知识库里没有找到"):
                        refused = True
                    emit("token", {"delta": delta})
                METRICS.stream("chat", (time.perf_counter() - started) * 1000, refused)

                emit(
                    "done",
                    {
                        "elapsed_ms": round((time.perf_counter() - started) * 1000),
                        "mode": provider.name,
                        "citations": [c.id for c, _ in kept],
                    },
                )
            except Exception as exc:  # surface failures instead of a hung stream
                emit("error", {"message": f"{type(exc).__name__}: {exc}"})
            finally:
                # Record before releasing waiters so a replay can never observe
                # a released key with no cached stream behind it.
                if request_id:
                    IDEMPOTENCY.save(request_id, recorded)
                    with _IDEM_LOCK:
                        settled = _idem_inflight.pop(request_id, None)
                    if settled is not None:
                        settled.set()
                loop.call_soon_threadsafe(queue.put_nowait, None)

        threading.Thread(target=work, daemon=True).start()

        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=120)
            except asyncio.TimeoutError:
                yield sse("error", {"message": "request timed out"})
                break
            if item is None:
                break
            if await request.is_disconnected():
                break
            yield sse(item[0], item[1])

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/team")
def team(req: ChatRequest, request: Request) -> Dict[str, Any]:
    """Four fixed roles: retriever, analyst, writer, verifier — JSON, not SSE.

    Verification runs before release, so this endpoint cannot stream: a stream
    would hand the user an unverified sentence first and a correction later.
    """
    _ensure_workspace(request, req.workspace or _default_workspace_id)
    started = time.perf_counter()
    run = agent_team.run_team(
        pick_store(req.workspace),
        provider,
        rewrite_followup_query(req.message, req.history),
        generation_question=_compose_question(req.message, req.history),
    )
    elapsed = round((time.perf_counter() - started) * 1000)
    refused = run.answer.startswith("知识库里没有找到")
    METRICS.stream("team", elapsed, refused)
    return {
        "answer": run.answer,
        "refused": refused,
        "elapsed_ms": elapsed,
        "contexts": len(run.contexts),
        "guard": None if run.guard is None else round(run.guard, 3),
        "roles": [
            {
                "role": trace.role,
                "ok": trace.ok,
                "summary": trace.summary,
                "elapsed_ms": trace.elapsed_ms,
            }
            for trace in run.traces
        ],
        "verifier": run.verifier,
    }


@app.post("/api/agent")
async def agent_chat(req: ChatRequest, request: Request) -> StreamingResponse:
    """Plan -> call tools -> answer. Same SSE shape as /api/chat, plus plan/tool.

    Extra events, in order, before the usual sources/token/done:
        event: plan   {"planner": "llm"|"rule", "steps": [{tool, why, args}], "stopped": str}
        event: tool   {"index", "tool", "args", "ok", "summary", "elapsed_ms"}
    """
    _ensure_workspace(request, req.workspace or _default_workspace_id)
    query = rewrite_followup_query(req.message, req.history)
    generation_question = _compose_question(req.message, req.history)

    # Same idempotency contract as /api/chat. A tool-calling request is more
    # expensive than a plain one, so a client retry matters more here, not less.
    request_id = (req.request_id or "").strip()
    replay = await _claim_request(request_id)
    if replay is not None:
        return replay

    kb = pick_store(req.workspace)

    async def event_stream():
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        started = time.perf_counter()
        recorded: List[Tuple[str, Dict[str, Any]]] = []

        def emit(event: str, data: Dict[str, Any]) -> None:
            if request_id:
                recorded.append((event, data))
            loop.call_soon_threadsafe(queue.put_nowait, (event, data))

        def work() -> None:
            try:
                emit("stage", {"stage": "plan", "label": "规划任务"})
                run = agent_loop.run(kb, provider, query)
                emit(
                    "plan",
                    {
                        "planner": run.planner,
                        "stopped": run.stopped,
                        "steps": [
                            {"tool": step.tool, "why": step.why, "args": step.args}
                            for step in run.steps
                        ],
                    },
                )
                for trace in run.traces:
                    emit(
                        "tool",
                        {
                            "index": trace.index,
                            "tool": trace.tool,
                            "args": trace.args,
                            "ok": trace.ok,
                            "summary": trace.summary,
                            "elapsed_ms": trace.elapsed_ms,
                        },
                    )

                emit(
                    "retrieved",
                    {
                        "count": len(run.contexts),
                        "elapsed_ms": round((time.perf_counter() - started) * 1000),
                    },
                )
                emit(
                    "sources",
                    {
                        "method": f"agent:{run.planner}",
                        "items": [
                            {
                                "id": f"ctx-{i}",
                                "title": ctx.get("title") or "资料",
                                "score": 1.0,
                                "preview": (ctx.get("text") or "")[:180],
                            }
                            for i, ctx in enumerate(run.contexts)
                        ],
                    },
                )

                # Same coverage gate as /api/chat and /api/team. This path used
                # to answer "混合检索的权重怎么定" on a first-stage score of
                # 0.464 while both other entry points refused it — three doors,
                # one corpus, two verdicts. The guard scores the evidence the
                # writer will actually draw from; a tool result (a sum, a count)
                # is exempt, because there is no passage to judge.
                if (
                    settings.cross_rerank
                    and run.contexts
                    and (run.contexts[0].get("title") or "")
                    not in agent_team.TOOL_TITLES
                ):
                    guard = cross_score(
                        query,
                        [(ctx, ctx.get("score") or 0.0) for ctx in run.contexts],
                        top=3,
                    )
                    if guard is not None:
                        run.contexts[0] = {**run.contexts[0], "score": round(guard, 3)}

                emit("stage", {"stage": "generate", "label": "生成回答"})
                refused = False
                for delta in provider.generate_stream(generation_question, run.contexts):
                    if not refused and delta.strip().startswith("知识库里没有找到"):
                        refused = True
                    emit("token", {"delta": delta})
                METRICS.stream("agent", (time.perf_counter() - started) * 1000, refused)

                emit(
                    "done",
                    {
                        "elapsed_ms": round((time.perf_counter() - started) * 1000),
                        "mode": provider.name,
                        "planner": run.planner,
                        "stopped": run.stopped,
                        "citations": [
                            {"id": f"ctx-{i}", "title": ctx.get("title") or "资料"}
                            for i, ctx in enumerate(run.contexts)
                        ],
                    },
                )
            except Exception as exc:
                emit("error", {"message": f"{type(exc).__name__}: {exc}"})
            finally:
                if request_id:
                    IDEMPOTENCY.save(request_id, recorded)
                    with _IDEM_LOCK:
                        settled = _idem_inflight.pop(request_id, None)
                    if settled is not None:
                        settled.set()
                loop.call_soon_threadsafe(queue.put_nowait, None)

        threading.Thread(target=work, daemon=True).start()

        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=120)
            except asyncio.TimeoutError:
                yield sse("error", {"message": "request timed out"})
                break
            if item is None:
                break
            if await request.is_disconnected():
                break
            yield sse(item[0], item[1])

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _compose_question(message: str, history: List[Dict[str, str]]) -> str:
    """Fold recent turns into the question so the retriever sees the topic."""
    if not history:
        return message.strip()
    tail = history[-4:]
    lines = ["Earlier in this conversation:"]
    for turn in tail:
        role = turn.get("role", "user")
        content = (turn.get("content") or "").strip()
        if content:
            lines.append(f"{role}: {content[:300]}")
    lines.append("")
    lines.append(f"Question: {message.strip()}")
    return "\n".join(lines)


# ----------------------------------------------------------- agent tasks

def _task_or_404(task_id: str, request: Optional[Request] = None) -> Dict[str, Any]:
    task = TASK_STORE.get(task_id)
    if task is None:
        raise HTTPException(404, "任务不存在")
    if request is not None:
        _ensure_workspace(request, task["workspace"])
    return task


@app.post("/api/agent/tasks")
def create_agent_task(req: ChatRequest, request: Request) -> Dict[str, Any]:
    """Create a durable task and run until completion or an approval gate."""
    workspace_id = req.workspace or _default_workspace_id
    _ensure_workspace(request, workspace_id)
    kb = pick_store(req.workspace)
    try:
        task = AGENT_TASKS.create(
            kb,
            req.message.strip(),
            workspace_id=workspace_id,
            generation_question=_compose_question(req.message, req.history),
            request_id=req.request_id or "",
        )
    except TaskError as exc:
        raise HTTPException(400, str(exc)) from exc
    return task


@app.get("/api/agent/tasks")
def list_agent_tasks(
    request: Request,
    workspace: Optional[str] = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10000),
    status: Optional[Literal[
        "running", "awaiting_approval", "completed", "cancelled", "failed"
    ]] = None,
    q: Optional[str] = Query(default=None, max_length=100),
) -> Dict[str, Any]:
    """Recent durable tasks, newest first; supports filters and offset paging."""
    workspace_id = workspace or _default_workspace_id
    _ensure_workspace(request, workspace_id)
    return {
        "items": TASK_STORE.list_tasks(
            workspace_id,
            limit,
            status=status or "",
            query=q or "",
            offset=offset,
        ),
        "total": TASK_STORE.count_tasks(workspace_id, status or "", q or ""),
        "counts": TASK_STORE.status_counts(workspace_id, q or ""),
        "limit": limit,
        "offset": offset,
    }


@app.post("/api/agent/tasks/cleanup")
def cleanup_agent_tasks(
    request: Request,
    workspace: Optional[str] = None,
    status: Optional[Literal["completed", "cancelled", "failed"]] = None,
    q: Optional[str] = Query(default=None, max_length=100),
) -> Dict[str, Any]:
    """Delete finished tasks in the current workspace/filter; notes stay."""
    workspace_id = workspace or _default_workspace_id
    _ensure_workspace(request, workspace_id)
    try:
        deleted = TASK_STORE.delete_finished(
            workspace_id, status=status or "", query=q or ""
        )
    except TaskError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"deleted": deleted, "workspace": workspace_id}


@app.get("/api/agent/tasks/export.csv")
def export_agent_tasks_csv(
    request: Request,
    workspace: Optional[str] = None,
    status: Optional[Literal[
        "running", "awaiting_approval", "completed", "cancelled", "failed"
    ]] = None,
    q: Optional[str] = Query(default=None, max_length=100),
) -> Response:
    """Download the currently filtered task history as UTF-8 CSV with BOM."""
    workspace_id = workspace or _default_workspace_id
    _ensure_workspace(request, workspace_id)
    limit = 5000
    items = TASK_STORE.list_tasks(
        workspace_id, limit, status=status or "", query=q or "", offset=0
    )
    total = TASK_STORE.count_tasks(workspace_id, status or "", q or "")
    return Response(
        content="\ufeff" + render_tasks_csv(items),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": (
                'attachment; filename="knowledge-desk-tasks.csv"'
            ),
            "X-Task-Count": str(total),
            "X-Task-Truncated": "true" if total > limit else "false",
        },
    )


@app.get("/api/agent/audit/overview")
def agent_audit_overview(request: Request, workspace: Optional[str] = None) -> Dict[str, Any]:
    """Workspace-wide task audit health: hash chain + optional HMAC anchors."""
    workspace_id = workspace or _default_workspace_id
    _ensure_workspace(request, workspace_id)
    return TASK_STORE.audit_overview(workspace_id)


@app.get("/api/agent/audit/overview/report")
def export_agent_audit_overview_report(request: Request, workspace: Optional[str] = None) -> Response:
    """Download the workspace audit health check as a Markdown record."""
    workspace_id = workspace or _default_workspace_id
    _ensure_workspace(request, workspace_id)
    overview = TASK_STORE.audit_overview(workspace_id)
    return Response(
        content=render_audit_overview_report(overview),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": (
                'attachment; filename="knowledge-desk-audit-health.md"'
            )
        },
    )


@app.get("/api/agent/tasks/{task_id}/audit/verify")
def verify_agent_task_audit(task_id: str, request: Request) -> Dict[str, Any]:
    """Verify the tamper-evident hash chain of a task's audit events."""
    _task_or_404(task_id, request)
    return TASK_STORE.verify_events(task_id)


@app.get("/api/agent/tasks/{task_id}/report")
def export_agent_task_report(task_id: str, request: Request) -> Response:
    """Download a Markdown audit report with steps, approvals, evidence and events."""
    task = _task_or_404(task_id, request)
    return Response(
        content=render_task_report(task),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": (
                f'attachment; filename="knowledge-desk-task-{task_id}.md"'
            )
        },
    )


@app.get("/api/agent/tasks/{task_id}")
def get_agent_task(task_id: str, request: Request) -> Dict[str, Any]:
    return _task_or_404(task_id, request)


@app.post("/api/agent/tasks/{task_id}/approve")
def approve_agent_task(task_id: str, req: TaskApprovalRequest, request: Request) -> Dict[str, Any]:
    """Approve or reject the pending write operation, then resume the task."""
    kb = pick_store(_task_or_404(task_id, request)["workspace"])
    try:
        return AGENT_TASKS.approve(
            task_id, kb, approved=req.approved,
            comment=req.comment, approver=req.approver,
        )
    except TaskNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except TaskConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except TaskError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/agent/tasks/{task_id}/resume")
def resume_agent_task(task_id: str, request: Request) -> Dict[str, Any]:
    """Recover a task left running by a crash; completed steps are not re-run."""
    kb = pick_store(_task_or_404(task_id, request)["workspace"])
    try:
        return AGENT_TASKS.resume(task_id, kb)
    except TaskNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except TaskConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except TaskError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/agent/tasks/{task_id}/retry")
def retry_agent_task(task_id: str, request: Request) -> Dict[str, Any]:
    """Reset failed steps of a failed task and run it again."""
    kb = pick_store(_task_or_404(task_id, request)["workspace"])
    try:
        return AGENT_TASKS.retry(task_id, kb)
    except TaskNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except TaskConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except TaskError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.delete("/api/agent/tasks/{task_id}")
def delete_agent_task(task_id: str, request: Request) -> Dict[str, Any]:
    """Delete a finished task; notes created by it remain."""
    _task_or_404(task_id, request)
    try:
        return AGENT_TASKS.delete(task_id)
    except TaskNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except TaskConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/agent/tasks/{task_id}/rerun")
def rerun_agent_task(task_id: str, request: Request) -> Dict[str, Any]:
    """Create a fresh task with the same question and a lineage link to the source."""
    kb = pick_store(_task_or_404(task_id, request)["workspace"])
    try:
        return AGENT_TASKS.rerun(task_id, kb)
    except TaskNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except TaskConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except TaskError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/agent/tasks/{task_id}/cancel")
def cancel_agent_task(task_id: str, request: Request) -> Dict[str, Any]:
    _task_or_404(task_id, request)
    try:
        return AGENT_TASKS.cancel(task_id)
    except TaskNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except TaskConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/agent/notes")
def list_agent_notes(
    request: Request,
    workspace: Optional[str] = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10000),
    q: Optional[str] = Query(default=None, max_length=100),
) -> Dict[str, Any]:
    """Saved notes for one workspace, newest first, with search and paging."""
    workspace_id = workspace or _default_workspace_id
    _ensure_workspace(request, workspace_id)
    return {
        "items": TASK_STORE.list_notes(
            workspace_id, limit=limit, offset=offset, query=q or ""
        ),
        "total": TASK_STORE.count_notes(workspace_id, q or ""),
        "limit": limit,
        "offset": offset,
    }


@app.get("/api/agent/notes/export.csv")
def export_agent_notes_csv(
    request: Request,
    workspace: Optional[str] = None,
    q: Optional[str] = Query(default=None, max_length=100),
) -> Response:
    """Download the currently filtered saved notes as UTF-8 CSV with BOM."""
    workspace_id = workspace or _default_workspace_id
    _ensure_workspace(request, workspace_id)
    limit = 5000
    items = TASK_STORE.list_notes(
        workspace_id, limit=limit, offset=0, query=q or ""
    )
    total = TASK_STORE.count_notes(workspace_id, q or "")
    return Response(
        content="\ufeff" + render_notes_csv(items),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": (
                'attachment; filename="knowledge-desk-notes.csv"'
            ),
            "X-Note-Count": str(total),
            "X-Note-Truncated": "true" if total > limit else "false",
        },
    )


@app.patch("/api/agent/notes/{note_id}")
def update_agent_note(
    note_id: str,
    req: NoteUpdateRequest,
    request: Request,
    workspace: Optional[str] = None,
) -> Dict[str, Any]:
    """Edit a saved note in place; the originating task and audit remain intact."""
    _ensure_workspace(request, workspace or _default_workspace_id)
    content = req.content.strip()
    if not content:
        raise HTTPException(422, "笔记内容不能为空")
    updated = TASK_STORE.update_note(
        note_id, workspace or _default_workspace_id, content
    )
    if updated is None:
        raise HTTPException(404, "笔记不存在")
    return updated


@app.delete("/api/agent/notes/{note_id}")
def delete_agent_note(note_id: str, request: Request, workspace: Optional[str] = None) -> Dict[str, Any]:
    """Remove one saved note without touching the task or its audit trail."""
    _ensure_workspace(request, workspace or _default_workspace_id)
    if not TASK_STORE.delete_note(note_id, workspace or _default_workspace_id):
        raise HTTPException(404, "笔记不存在")
    return {"deleted": note_id}


# ------------------------------------------------------------- admin routes

if not EPHEMERAL and _database is not None and _store_registry is not None:
    api_admin.install(_database, _store_registry, settings.max_upload_mb)
    app.include_router(api_admin.router)


# ------------------------------------------------------------- static front

if FRONTEND_DIST.is_dir():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="ui")
