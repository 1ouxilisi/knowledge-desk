"""Embedding providers.

Two implementations are shipped:

* ``HashEmbeddingProvider`` - a deterministic, dependency-free hashing
  bag-of-tokens vector. It is **not** a semantic embedding; it exists so the
  vector-store retrieval path can be exercised with no model and no API key.
* ``OpenAICompatEmbeddingProvider`` - calls any OpenAI-compatible
  ``/embeddings`` endpoint over ``urllib`` (no SDK required).

A local sentence-transformers model can be added behind the same interface;
see ``README.md`` for the upgrade notes.
"""

import hashlib
import json
import math
import os
import urllib.request
from abc import ABC, abstractmethod
from typing import List, Sequence

from .tfidf_retriever import tokenize

EMBED_DIM = 256


def _normalize(vector: List[float]) -> List[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    if norm == 0:
        return vector
    return [v / norm for v in vector]


class EmbeddingProvider(ABC):
    name: str = "base"

    @abstractmethod
    def embed(self, texts: Sequence[str]) -> List[List[float]]:
        """Return one normalized vector per input text."""
        raise NotImplementedError


class HashEmbeddingProvider(EmbeddingProvider):
    """Dependency-free hashing vector bag-of-tokens (placeholder, not semantic)."""

    name = "hash"

    def _vector(self, text: str) -> List[float]:
        vector = [0.0] * EMBED_DIM
        for token in tokenize(text):
            digest = hashlib.md5(token.encode("utf-8")).hexdigest()
            bucket = int(digest[:8], 16) % EMBED_DIM
            vector[bucket] += 1.0
        return _normalize(vector)

    def embed(self, texts: Sequence[str]) -> List[List[float]]:
        return [self._vector(text) for text in texts]


class OpenAICompatEmbeddingProvider(EmbeddingProvider):
    """Calls an OpenAI-compatible ``/embeddings`` endpoint."""

    name = "api"

    def __init__(self, base_url: str, api_key: str, model: str, timeout: int = 20):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def embed(self, texts: Sequence[str]) -> List[List[float]]:
        payload = {"model": self.model, "input": list(texts)}
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}/embeddings",
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
        # Endpoint returns embeddings in input order.
        return [_normalize(item["embedding"]) for item in data["data"]]


class LocalEmbeddingProvider(EmbeddingProvider):
    """Sentence-transformers model loaded from local disk or the HF hub.

    Not the default: it pulls torch (~1 GB installed) and is too heavy for a
    512 MB free instance. It exists for offline evaluation and for machines
    that would rather not send documents to a third-party API.
    """

    name = "local"

    def __init__(self, model_name: str, cache_dir: str = ""):
        self.model_name = model_name
        self._cache_dir = cache_dir or None
        self._model = None

    def _load(self):
        if self._model is None:
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(self.model_name, cache_folder=self._cache_dir)
        return self._model

    def embed(self, texts: Sequence[str]) -> List[List[float]]:
        if not texts:
            return []
        model = self._load()
        vectors = model.encode(list(texts), normalize_embeddings=True, batch_size=32)
        return [[float(x) for x in vector] for vector in vectors]


def build_embedding_provider() -> EmbeddingProvider:
    """Choose an embedding provider from environment variables.

    Order of precedence:

    1. ``RAG_API_KEY`` + ``RAG_EMBEDDING_MODEL`` -> OpenAI-compatible API.
    2. ``RAG_LOCAL_EMBEDDING`` -> local sentence-transformers model
       (e.g. ``BAAI/bge-small-zh-v1.5``).
    3. Hashing placeholder so the vector path still runs with no model and
       no key. Its vectors are bag-of-tokens, not semantics.
    """
    api_key = os.environ.get("RAG_API_KEY", "").strip()
    model = os.environ.get("RAG_EMBEDDING_MODEL", "").strip()
    if api_key and model:
        base_url = os.environ.get("RAG_BASE_URL", "https://api.openai.com/v1").strip()
        return OpenAICompatEmbeddingProvider(base_url, api_key, model)
    local_model = os.environ.get("RAG_LOCAL_EMBEDDING", "").strip()
    if local_model:
        cache_dir = os.environ.get("RAG_EMBEDDING_CACHE", "").strip()
        return LocalEmbeddingProvider(local_model, cache_dir)
    return HashEmbeddingProvider()
