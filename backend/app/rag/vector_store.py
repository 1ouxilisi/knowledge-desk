"""Vector stores.

* ``InMemoryVectorStore`` - dependency-free cosine index held in memory.
* ``ChromaVectorStore`` - ChromaDB adapter, loaded only when ``chromadb`` is
  installed. If the package is missing, importing/constructing it raises
  ``ImportError`` and the pipeline falls back to the in-memory store.
"""

import math
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Sequence, Tuple


def _cosine(a: List[float], b: List[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


class VectorStore(ABC):
    name: str = "base"

    @abstractmethod
    def add(
        self,
        ids: Sequence[str],
        vectors: Sequence[List[float]],
        metadatas: Sequence[Dict[str, Any]],
        documents: Sequence[str],
    ) -> None:
        raise NotImplementedError

    @abstractmethod
    def query(self, vector: List[float], top_k: int) -> List[Tuple[str, float]]:
        """Return ``(id, score)`` pairs sorted by score descending."""
        raise NotImplementedError


class InMemoryVectorStore(VectorStore):
    name = "memory"

    def __init__(self) -> None:
        self._vectors: Dict[str, List[float]] = {}
        self._metas: Dict[str, Dict[str, Any]] = {}

    def add(self, ids, vectors, metadatas, documents) -> None:
        for id_, vector, meta in zip(ids, vectors, metadatas):
            self._vectors[id_] = list(vector)
            self._metas[id_] = dict(meta)

    def query(self, vector: List[float], top_k: int) -> List[Tuple[str, float]]:
        scored = [
            (id_, _cosine(vector, stored))
            for id_, stored in self._vectors.items()
        ]
        scored.sort(key=lambda pair: pair[1], reverse=True)
        return scored[:top_k]

    def metadata(self, id_: str) -> Dict[str, Any]:
        return self._metas.get(id_, {})


class ChromaVectorStore(VectorStore):
    """Adapter for ChromaDB. Raises ImportError if chromadb is not installed."""

    name = "chroma"

    def __init__(self, collection_name: str = "rag-items", persist_dir: str | None = None):
        import chromadb  # noqa: WPS433 - optional dependency, imported on demand

        if persist_dir:
            self._client = chromadb.PersistentClient(path=persist_dir)
        else:
            self._client = chromadb.EphemeralClient()
        self._collection = self._client.get_or_create_collection(
            name=collection_name,
            metadata={"hnsw:space": "cosine"},
        )

    def add(self, ids, vectors, metadatas, documents) -> None:
        self._collection.add(
            ids=list(ids),
            embeddings=[list(v) for v in vectors],
            metadatas=list(metadatas),
            documents=list(documents),
        )

    def query(self, vector: List[float], top_k: int) -> List[Tuple[str, float]]:
        result = self._collection.query(
            query_embeddings=[vector],
            n_results=top_k,
        )
        ids = result.get("ids", [[]])[0]
        distances = result.get("distances", [[]])[0]
        # Chroma cosine distance is in [0, 2]; convert to a similarity score.
        pairs = [(id_, 1.0 - float(distance) / 2.0) for id_, distance in zip(ids, distances)]
        pairs.sort(key=lambda pair: pair[1], reverse=True)
        return pairs
