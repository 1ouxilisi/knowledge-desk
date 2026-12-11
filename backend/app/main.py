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
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import settings
from .ingest import UnsupportedFile, parse_upload
from .rag.llm import build_provider
from .rerank import rerank as rerank_candidates
from .store import KnowledgeStore

BASE_DIR = Path(__file__).resolve().parent          # backend/app
BACKEND_DIR = BASE_DIR.parent                        # backend
SERVICE_DIR = BACKEND_DIR.parent                     # rag-agent-service
FRONTEND_DIST = SERVICE_DIR / "frontend" / "dist"

SEED_CANDIDATES = [
    (BACKEND_DIR / "data" / "kb.json", "AI 应用工程知识库"),
    (BACKEND_DIR / "data" / "knowledge.json", "Safety & Task Basics"),
]

store = KnowledgeStore(settings.chunk_size, settings.chunk_overlap)
provider = build_provider()

app = FastAPI(title="Knowledge Desk", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# --------------------------------------------------------------------- seed

def seed_from_items() -> None:
    """Load the bundled Q&A corpus as one readable document."""
    if store.stats()["documents"] > 0:
        return

    for path, title in SEED_CANDIDATES:
        if not path.is_file():
            continue
        items = json.loads(path.read_text(encoding="utf-8"))
        blocks = [f"# {title}", ""]
        for item in items:
            blocks.append(f"## {item.get('id')} · {item.get('question', '').strip()}")
            meta = f"Category: {item.get('category', '-')} · Difficulty: {item.get('difficulty', '-')}"
            blocks.append(meta)
            options = item.get("options") or []
            if options:
                letters = "ABCD"
                rendered = "; ".join(
                    f"{letters[i] if i < len(letters) else i + 1}) {opt}"
                    for i, opt in enumerate(options)
                )
                blocks.append(f"Options: {rendered}")
            blocks.append(f"Answer: {item.get('answer', '')}")
            explanation = item.get("explanation", "")
            if explanation:
                blocks.append(f"Why: {explanation}")
            blocks.append("")
        text = "\n".join(blocks)
        store.add_document(title, text, source=f"seed:{path.name}")
        return


seed_from_items()


# ------------------------------------------------------------------ schemas

class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    history: List[Dict[str, str]] = Field(default_factory=list)


def sse(event: str, data: Dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# -------------------------------------------------------------------- routes

@app.get("/api/health")
def health() -> Dict[str, Any]:
    return {"ok": True}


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
    }


@app.get("/api/documents")
def list_documents() -> Dict[str, Any]:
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
async def upload_document(file: UploadFile = File(...)) -> Dict[str, Any]:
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
def delete_document(doc_id: str) -> Dict[str, Any]:
    if not store.remove_document(doc_id):
        raise HTTPException(404, "document not found")
    return {"deleted": doc_id}


@app.post("/api/chat")
async def chat(req: ChatRequest, request: Request) -> StreamingResponse:
    # Retrieval looks at the current question only. Folding the conversation
    # history into the query would let the previous topic outvote the new one —
    # the failure mode is a correct-looking answer to the wrong question.
    # History is still passed to generation so follow-ups like "why?" resolve.
    query = req.message.strip()
    generation_question = _compose_question(req.message, req.history)

    async def event_stream():
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        started = time.perf_counter()

        def emit(event: str, data: Dict[str, Any]) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, (event, data))

        def work() -> None:
            try:
                emit("stage", {"stage": "retrieve", "label": "检索知识库"})
                retrieved = store.search(query, settings.top_k)
                emit(
                    "retrieved",
                    {
                        "count": len(retrieved),
                        "elapsed_ms": round((time.perf_counter() - started) * 1000),
                    },
                )

                emit("stage", {"stage": "rerank", "label": "重排序候选"})
                kept, method = rerank_candidates(query, retrieved, settings.rerank_k)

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
                contexts = [
                    {"title": c.doc_title, "text": c.text} for c, _ in kept
                ]
                for delta in provider.generate_stream(generation_question, contexts):
                    emit("token", {"delta": delta})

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


# ------------------------------------------------------------- static front

if FRONTEND_DIST.is_dir():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="ui")
