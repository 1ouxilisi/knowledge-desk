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

    @property
    def live_llm(self) -> bool:
        return bool(self.api_key)

    @property
    def live_embedding(self) -> bool:
        return bool(self.api_key and self.embedding_model)


settings = Settings()
