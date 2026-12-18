"""Runtime configuration, all from environment variables.

Nothing here requires a paid key: every component has an offline fallback, so
the service boots and answers with zero configuration.
"""

import os
from dataclasses import dataclass


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    # LLM (any OpenAI-compatible endpoint: OpenAI, DeepSeek, Moonshot, vLLM...)
    api_key: str = os.environ.get("RAG_API_KEY", "").strip()
    base_url: str = os.environ.get("RAG_BASE_URL", "https://api.openai.com/v1").strip()
    model: str = os.environ.get("RAG_MODEL", "gpt-4o-mini").strip()
    embedding_model: str = os.environ.get("RAG_EMBEDDING_MODEL", "").strip()

    # Retrieval
    top_k: int = _int("RAG_TOP_K", 6)
    rerank_k: int = _int("RAG_RERANK_K", 3)

    # Chunking — tuned so one Q&A entry from the bundled corpus stays intact.
    chunk_size: int = _int("RAG_CHUNK_SIZE", 450)
    chunk_overlap: int = _int("RAG_CHUNK_OVERLAP", 80)

    # Upload guard
    max_upload_mb: int = _int("RAG_MAX_UPLOAD_MB", 5)

    # Per-user production guards (0 disables the corresponding guard)
    user_daily_quota: int = _int("RAG_USER_DAILY_QUOTA", 200)
    login_max_failures: int = _int("RAG_LOGIN_MAX_FAILURES", 5)
    login_lock_seconds: int = _int("RAG_LOGIN_LOCK_SECONDS", 300)

    # Server-side rotating backups (0 interval disables automatic backups)
    backup_interval_hours: int = _int("RAG_BACKUP_INTERVAL_HOURS", 24)
    backup_keep: int = _int("RAG_BACKUP_KEEP", 7)
    backup_dir: str = os.environ.get("RAG_BACKUP_DIR", "").strip()

    # Cross-encoder rerank. Optional: pulls a ~1.1 GB model on first use, so it
    # stays off unless asked for. When on, its 0-1 score also drives the refusal
    # threshold, which is the only measured signal that separates "on topic" from
    # "answers the question" (AUC 0.99 on 22 + 14 hand-labelled questions).
    cross_rerank: bool = _bool("RAG_CROSS_RERANK", False)
    cross_model: str = os.environ.get(
        "RAG_CROSS_MODEL", "BAAI/bge-reranker-base"
    ).strip()

    # White-label brand shown on the login page, header and empty chat state.
    brand_name: str = os.environ.get("RAG_BRAND_NAME", "Knowledge Desk").strip() or "Knowledge Desk"
    brand_tagline: str = (
        os.environ.get("RAG_BRAND_TAGLINE", "企业知识库 · 登录后使用").strip()
        or "企业知识库 · 登录后使用"
    )

    @property
    def live_llm(self) -> bool:
        return bool(self.api_key)

    @property
    def live_embedding(self) -> bool:
        return bool(self.api_key and self.embedding_model)


settings = Settings()
