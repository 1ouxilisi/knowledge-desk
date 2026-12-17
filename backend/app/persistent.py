"""Persistent knowledge store: the in-memory index of ``store`` backed by SQLite.

The retrieval maths is unchanged — this class only decides *where the bytes
live*. Two rules shape the design:

1. **The DB is the source of truth.** The in-memory index is a cache that is
   rebuilt from it at boot. If the process dies mid-write the next boot loads
   whatever committed, and a half-written document simply is not there.
2. **Write order is document → chunks → vectors → index.** A crash after the
   document row but before its vectors leaves a document with zero chunks,
   which ``reconcile()`` removes on the next boot. The reverse order would
   leave vectors pointing at rows that do not exist.
"""

from __future__ import annotations

import array
import hashlib
import threading
import time
import uuid
from typing import Dict, List, Sequence, Tuple

from .db import Database
from .ingest import split_text
from .store import Chunk, Document, KnowledgeStore, _cosine_dense, _cosine_sparse
from .rag.tfidf_retriever import tokenize

import math


def _pack(vector: Sequence[float]) -> bytes:
    return array.array("f", vector).tobytes()


def _unpack(blob: bytes, dim: int) -> List[float]:
    arr = array.array("f")
    arr.frombytes(blob)
    return list(arr[:dim])


class PersistentKnowledgeStore(KnowledgeStore):
    """A ``KnowledgeStore`` whose documents survive a restart."""

    def __init__(
        self,
        db: Database,
        workspace_id: str,
        chunk_size: int = 700,
        chunk_overlap: int = 120,
        embedding_provider=None,
    ):
        super().__init__(chunk_size, chunk_overlap, embedding_provider)
        self.db = db
        self.workspace_id = workspace_id
        self._write_lock = threading.Lock()
        self.load()

    # ----------------------------------------------------------------- load

    def load(self) -> None:
        """Rebuild the in-memory index from the database."""
        with self._lock:
            rows = self.db.query(
                "SELECT id, title, source, chars, chunk_count, created_at "
                "FROM documents WHERE workspace_id=? ORDER BY created_at",
                (self.workspace_id,),
            )
            self._docs = {}
            all_chunks: List[Chunk] = []
            for row in rows:
                doc = Document(
                    id=row["id"],
                    title=row["title"],
                    source=row["source"],
                    chars=row["chars"],
                    chunk_count=row["chunk_count"],
                    created_at=row["created_at"],
                )
                self._docs[doc.id] = doc
                all_chunks.extend(doc.chunks)

            chunk_rows = self.db.query(
                "SELECT c.id, c.doc_id, c.idx, c.text, c.doc_id AS did, d.title AS dtitle "
                "FROM chunks c JOIN documents d ON d.id = c.doc_id "
                "WHERE c.workspace_id=? ORDER BY c.doc_id, c.idx",
                (self.workspace_id,),
            )
            vectors = {
                r["chunk_id"]: _unpack(r["vector"], r["dim"])
                for r in self.db.query(
                    "SELECT e.chunk_id, e.vector, e.dim FROM embeddings e "
                    "JOIN chunks c ON c.id = e.chunk_id WHERE c.workspace_id=?",
                    (self.workspace_id,),
                )
            }

            self._chunks = []
            self._dense = []
            missing_vectors = 0
            for row in chunk_rows:
                chunk = Chunk(
                    id=row["id"],
                    doc_id=row["doc_id"],
                    doc_title=row["dtitle"],
                    index=row["idx"],
                    text=row["text"],
                )
                self._chunks.append(chunk)
                vec = vectors.get(chunk.id)
                if vec is None:
                    missing_vectors += 1
                    vec = self._embedding.embed([chunk.text])[0]
                self._dense.append(vec)
                doc = self._docs.get(chunk.doc_id)
                if doc is not None:
                    doc.chunks.append(chunk)

            self._df = {}
            self._sparse = []
            for chunk in self._chunks:
                tf: Dict[str, int] = {}
                for token in tokenize(chunk.text):
                    tf[token] = tf.get(token, 0) + 1
                self._sparse.append(tf)
                for token in tf:
                    self._df[token] = self._df.get(token, 0) + 1

            self._version += 1

        if missing_vectors:
            # Vectors were lost (old schema, manual delete). Re-embed and persist
            # so the next boot does not pay for it again.
            self._persist_all_vectors()

    def _persist_all_vectors(self) -> None:
        with self._lock:
            pairs = list(zip(self._chunks, self._dense))
        with self.db.connect() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO embeddings(chunk_id, vector, dim, model) VALUES (?,?,?,?)",
                [
                    (chunk.id, _pack(vec), len(vec), self._embedding.name)
                    for chunk, vec in pairs
                ],
            )

    def reconcile(self) -> Dict[str, int]:
        """Delete rows that a crash could have left half-written."""
        removed_docs = 0
        removed_chunks = 0
        orphans = self.db.query(
            "SELECT d.id FROM documents d WHERE d.workspace_id=? AND "
            "NOT EXISTS (SELECT 1 FROM chunks c WHERE c.doc_id = d.id)",
            (self.workspace_id,),
        )
        for row in orphans:
            self.db.execute("DELETE FROM documents WHERE id=?", (row["id"],))
            removed_docs += 1
        stale = self.db.query(
            "SELECT c.id FROM chunks c WHERE c.workspace_id=? AND "
            "NOT EXISTS (SELECT 1 FROM embeddings e WHERE e.chunk_id = c.id)",
            (self.workspace_id,),
        )
        for row in stale:
            self.db.execute("DELETE FROM chunks WHERE id=?", (row["id"],))
            removed_chunks += 1
        if removed_docs or removed_chunks:
            self.load()
        return {"documents": removed_docs, "chunks": removed_chunks}

    # ---------------------------------------------------------------- write

    def add_document(
        self,
        title: str,
        text: str,
        source: str = "upload",
        pieces: Sequence[str] | None = None,
    ) -> Document:
        chunks_text = (
            list(pieces)
            if pieces
            else split_text(text, self._chunk_size, self._chunk_overlap)
        )
        if not chunks_text:
            raise ValueError("document produced no text chunks")

        doc_id = uuid.uuid4().hex[:12]
        chunks = [
            Chunk(
                id=f"{doc_id}#{i}",
                doc_id=doc_id,
                doc_title=title,
                index=i,
                text=piece,
            )
            for i, piece in enumerate(chunks_text)
        ]
        vectors = self._embedding.embed(chunks_text)
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]

        doc = Document(
            id=doc_id,
            title=title or source,
            source=source,
            chars=len(text),
            chunk_count=len(chunks),
            created_at=time.time(),
            chunks=chunks,
        )

        with self._write_lock:
            # Document row first: a crash after this point leaves a document
            # with no chunks, which reconcile() removes.
            self.db.execute(
                "INSERT INTO documents(id, workspace_id, title, source, chars, chunk_count, created_at, sha256) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (
                    doc.id,
                    self.workspace_id,
                    doc.title,
                    doc.source,
                    doc.chars,
                    doc.chunk_count,
                    doc.created_at,
                    digest,
                ),
            )
            with self.db.connect() as conn:
                conn.executemany(
                    "INSERT INTO chunks(id, workspace_id, doc_id, idx, text) VALUES (?,?,?,?,?)",
                    [(c.id, self.workspace_id, c.doc_id, c.index, c.text) for c in chunks],
                )
                conn.executemany(
                    "INSERT OR REPLACE INTO embeddings(chunk_id, vector, dim, model) VALUES (?,?,?,?)",
                    [
                        (c.id, _pack(v), len(v), self._embedding.name)
                        for c, v in zip(chunks, vectors)
                    ],
                )

            with self._lock:
                self._docs[doc.id] = doc
                for chunk, vec in zip(chunks, vectors):
                    self._chunks.append(chunk)
                    self._dense.append(vec)
                    tf: Dict[str, int] = {}
                    for token in tokenize(chunk.text):
                        tf[token] = tf.get(token, 0) + 1
                    self._sparse.append(tf)
                    for token in tf:
                        self._df[token] = self._df.get(token, 0) + 1
                self._version += 1
        return doc

    def remove_document(self, doc_id: str) -> bool:
        with self._write_lock:
            if self._docs.get(doc_id) is None:
                return False
            self.db.execute("DELETE FROM documents WHERE id=?", (doc_id,))
            with self._lock:
                del self._docs[doc_id]
                keep = [i for i, c in enumerate(self._chunks) if c.doc_id != doc_id]
                self._chunks = [self._chunks[i] for i in keep]
                self._dense = [self._dense[i] for i in keep]
                self._sparse = [self._sparse[i] for i in keep]
                self._recount_df()
                self._version += 1
            return True

    def clear(self) -> None:
        with self._write_lock:
            self.db.execute("DELETE FROM documents WHERE workspace_id=?", (self.workspace_id,))
            with self._lock:
                self._docs.clear()
                self._chunks = []
                self._dense = []
                self._sparse = []
                self._df = {}
                self._version += 1

    def _recount_df(self) -> None:
        self._df = {}
        for tf in self._sparse:
            for token in tf:
                self._df[token] = self._df.get(token, 0) + 1

    def rebuild(self) -> None:
        """Kept for interface compatibility: recompute the derived index only."""
        with self._lock:
            self._chunks = [c for doc in self._docs.values() for c in doc.chunks]
            texts = [c.text for c in self._chunks]
            if texts and len(self._dense) != len(texts):
                self._dense = self._embedding.embed(texts)
            self._df = {}
            self._sparse = []
            for text in texts:
                tf: Dict[str, int] = {}
                for token in tokenize(text):
                    tf[token] = tf.get(token, 0) + 1
                self._sparse.append(tf)
                for token in tf:
                    self._df[token] = self._df.get(token, 0) + 1
            self._version += 1

    # ----------------------------------------------------------------- read

    def has_document_hash(self, digest: str) -> bool:
        row = self.db.query_one(
            "SELECT id FROM documents WHERE workspace_id=? AND sha256=?",
            (self.workspace_id, digest),
        )
        return row is not None


class StoreRegistry:
    """One ``PersistentKnowledgeStore`` per workspace, created on demand."""

    def __init__(self, db: Database, chunk_size: int, chunk_overlap: int, embedding_provider):
        self.db = db
        self._chunk_size = chunk_size
        self._chunk_overlap = chunk_overlap
        self._embedding = embedding_provider
        self._stores: Dict[str, PersistentKnowledgeStore] = {}
        self._lock = threading.Lock()

    def get(self, workspace_id: str) -> PersistentKnowledgeStore:
        with self._lock:
            store = self._stores.get(workspace_id)
            if store is None:
                store = PersistentKnowledgeStore(
                    self.db,
                    workspace_id,
                    self._chunk_size,
                    self._chunk_overlap,
                    self._embedding,
                )
                self._stores[workspace_id] = store
            return store

    def invalidate(self, workspace_id: str) -> None:
        with self._lock:
            self._stores.pop(workspace_id, None)