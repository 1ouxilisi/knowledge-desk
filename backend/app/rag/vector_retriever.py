"""Vector retriever: embeddings + a vector store, behind the Retriever interface."""

from typing import Any, Dict, List, Tuple

from .corpus import item_to_text
from .embedding import EmbeddingProvider
from .retriever import Retriever
from .vector_store import VectorStore


class VectorRetriever(Retriever):
    """Embeds the query and items, then ranks them in the vector store."""

    def __init__(
        self,
        items: List[Dict[str, Any]],
        embedding: EmbeddingProvider,
        store: VectorStore,
    ):
        self.items = items
        self._by_id = {str(item["id"]): item for item in items}
        self._embedding = embedding
        self._store = store

        texts = [item_to_text(item) for item in items]
        vectors = embedding.embed(texts)
        ids = [str(item["id"]) for item in items]
        metas = [
            {
                "category": item.get("category", ""),
                "question": item.get("question", ""),
            }
            for item in items
        ]
        store.add(ids, vectors, metas, texts)
        self.mode = f"{store.name}-{embedding.name}"

    def retrieve(
        self, query: str, top_k: int = 3, min_score: float = 0.05
    ) -> List[Tuple[Dict[str, Any], float]]:
        if not query.strip():
            return []
        query_vector = self._embedding.embed([query])[0]
        scored = self._store.query(query_vector, top_k=top_k)

        results: List[Tuple[Dict[str, Any], float]] = []
        for id_, score in scored:
            if score < min_score:
                continue
            item = self._by_id.get(id_)
            if item is not None:
                results.append((item, score))
        return results
