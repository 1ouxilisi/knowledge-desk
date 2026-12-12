"""In-memory knowledge store with a hybrid (vector + lexical) index.

Design note — why rebuild the whole index on every write instead of an
incremental index: a personal/team knowledge base lives in the hundreds-to-low
thousands of chunks, where a full rebuild costs a few milliseconds to a couple
of seconds and buys exact consistency. Incremental indexing only pays off at a
scale this service is not built for, and it adds a class of drift bugs
(stale vectors, orphaned ids) that are expensive to debug in production.
"""

from __future__ import annotations

import math
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Sequence, Tuple

from .ingest import split_text
from .rag.embedding import build_embedding_provider
from .rag.tfidf_retriever import tokenize


@dataclass
class Chunk:
    id: str
    doc_id: str
    doc_title: str
    index: int
    text: str


@dataclass
class Document:
    id: str
    title: str
    source: str
    chars: int
    chunk_count: int
    created_at: float
    chunks: List[Chunk] = field(default_factory=list)


def _cosine_sparse(a: Dict[str, float], b: Dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(value * b.get(token, 0.0) for token, value in a.items())
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def _cosine_dense(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


class KnowledgeStore:
    """Thread-safe document store. Reads and writes both rebuild the index."""

    def __init__(
        self,
        chunk_size: int = 700,
        chunk_overlap: int = 120,
        embedding_provider=None,
    ):
        self._chunk_size = chunk_size
        self._chunk_overlap = chunk_overlap
        self._lock = threading.RLock()
        self._docs: Dict[str, Document] = {}
        self._chunks: List[Chunk] = []
        self._embedding = embedding_provider or build_embedding_provider()
        self._dense: List[List[float]] = []
        self._sparse: List[Dict[str, float]] = []
        self._df: Dict[str, int] = {}
        self._version = 0

    # ---------------------------------------------------------------- write

    def add_document(
        self,
        title: str,
        text: str,
        source: str = "upload",
        pieces: Sequence[str] | None = None,
    ) -> Document:
        """Index a document.

        ``pieces`` lets the caller supply structure-aware chunks, which is what
        the bundled Q&A corpus does: every entry is already a self-contained
        question/answer pair, so splitting it with a character window would cut
        answers in half for no reason. Uploaded files have no such structure
        and fall through to ``split_text``.
        """
        chunks_text = list(pieces) if pieces else split_text(text, self._chunk_size, self._chunk_overlap)
        if not chunks_text:
            raise ValueError("document produced no text chunks")

        doc_id = uuid.uuid4().hex[:12]
        chunks = [
            Chunk(id=f"{doc_id}#{i}", doc_id=doc_id, doc_title=title, index=i, text=piece)
            for i, piece in enumerate(chunks_text)
        ]
        doc = Document(
            id=doc_id,
            title=title or source,
            source=source,
            chars=len(text),
            chunk_count=len(chunks),
            created_at=time.time(),
            chunks=chunks,
        )
        with self._lock:
            self._docs[doc_id] = doc
            self.rebuild()
        return doc

    def remove_document(self, doc_id: str) -> bool:
        with self._lock:
            if doc_id not in self._docs:
                return False
            del self._docs[doc_id]
            self.rebuild()
            return True

    def clear(self) -> None:
        with self._lock:
            self._docs.clear()
            self.rebuild()

    # ---------------------------------------------------------------- index

    def rebuild(self) -> None:
        """Re-embed every chunk and recompute document frequencies."""
        with self._lock:
            self._chunks = [c for doc in self._docs.values() for c in doc.chunks]
            texts = [c.text for c in self._chunks]
            self._dense = self._embedding.embed(texts) if texts else []
            self._df = {}
            self._sparse = []
            for text in texts:
                tokens = tokenize(text)
                tf: Dict[str, int] = {}
                for token in tokens:
                    tf[token] = tf.get(token, 0) + 1
                self._sparse.append(tf)
                for token in tf:
                    self._df[token] = self._df.get(token, 0) + 1
            self._version += 1

    @property
    def version(self) -> int:
        return self._version

    @property
    def embedding_name(self) -> str:
        return self._embedding.name

    # ----------------------------------------------------------------- read

    def list_documents(self) -> List[Document]:
        with self._lock:
            return sorted(self._docs.values(), key=lambda d: d.created_at, reverse=True)

    def stats(self) -> Dict[str, object]:
        with self._lock:
            return {
                "documents": len(self._docs),
                "chunks": len(self._chunks),
                "characters": sum(d.chars for d in self._docs.values()),
                "embedding": self._embedding.name,
                "version": self._version,
            }

    def search(self, query: str, top_k: int = 6, lexical_weight: float = 0.4) -> List[Tuple[Chunk, float]]:
        """Hybrid score: (1-w) * cosine(dense) + w * cosine(lexical-tf)."""
        with self._lock:
            if not query.strip() or not self._chunks:
                return []

            query_dense = self._embedding.embed([query])[0]
            query_tokens = tokenize(query)
            q_tf: Dict[str, float] = {}
            for token in query_tokens:
                q_tf[token] = q_tf.get(token, 0.0) + 1.0
            n_docs = max(1, len(self._chunks))
            q_sparse = {
                token: (count / len(query_tokens))
                * (math.log((n_docs + 1) / (self._df.get(token, 0) + 1)) + 1.0)
                for token, count in q_tf.items()
            }

            scored: List[Tuple[Chunk, float]] = []
            for chunk, dense, sparse_tf in zip(self._chunks, self._dense, self._sparse):
                n_chunk = sum(sparse_tf.values()) or 1
                d_sparse = {
                    token: (count / n_chunk)
                    * (math.log((n_docs + 1) / (self._df.get(token, 0) + 1)) + 1.0)
                    for token, count in sparse_tf.items()
                }
                dense_score = _cosine_dense(query_dense, dense)
                lexical_score = _cosine_sparse(q_sparse, d_sparse)
                score = (1.0 - lexical_weight) * dense_score + lexical_weight * lexical_score
                scored.append((chunk, score))

            scored.sort(key=lambda pair: pair[1], reverse=True)
            return scored[: max(1, top_k)]
