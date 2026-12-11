"""RAG pipeline: choose a retriever tier, retrieve, then generate a grounded answer.

Retrieval tiers, in order:
  1. Chroma vector store + embedding provider
  2. In-memory vector store + embedding provider
  3. TF-IDF (standard library) fallback

Any failure in a higher tier drops to the next one; the active retrieval
mode is returned in the response so the setup is visible.
"""

from typing import Any, Dict, List, Tuple

from . import llm
from .corpus import load_corpus
from .embedding import build_embedding_provider
from .retriever import Retriever
from .tfidf_retriever import TfidfRetriever
from .vector_retriever import VectorRetriever
from .vector_store import ChromaVectorStore, InMemoryVectorStore


def _build_retriever(items: List[Dict[str, Any]]) -> Tuple[Retriever, str, str]:
    embedding = build_embedding_provider()
    note = ""

    # Tier 1: ChromaDB vector store.
    try:
        store = ChromaVectorStore()
        return VectorRetriever(items, embedding, store), "chroma-vector", note
    except ImportError:
        note = "chromadb not installed; "
    except Exception as exc:  # store/embedding failure -> drop a tier
        note = f"Chroma tier failed ({type(exc).__name__}); "

    # Tier 2: in-memory vector store.
    try:
        store = InMemoryVectorStore()
        return VectorRetriever(items, embedding, store), "memory-vector", note
    except Exception as exc:
        note += f"vector tier failed ({type(exc).__name__}); "

    # Tier 3: TF-IDF fallback.
    return TfidfRetriever(items), "tfidf", note + "using TF-IDF fallback."


class RagPipeline:
    def __init__(self, corpus_path: str, top_k: int = 3):
        self.items = load_corpus(corpus_path)
        self.retriever, self.retrieval_mode, self.retrieval_note = _build_retriever(self.items)
        self.top_k = top_k
        self._active_provider, self._fallback = llm.provider_with_fallback()

    def ask(self, question: str) -> Dict[str, Any]:
        question = (question or "").strip()
        if not question:
            return {
                "answer": "Please enter a question.",
                "sources": [],
                "mode": "mock",
                "retrieval": self.retrieval_mode,
                "note": "",
            }

        retrieved = self.retriever.retrieve(question, top_k=self.top_k)
        contexts = [item for item, _ in retrieved]

        answer: str
        mode = self._active_provider.name
        note = self.retrieval_note
        try:
            answer = self._active_provider.generate(question, contexts)
        except Exception as exc:
            answer = self._fallback.generate(question, contexts)
            mode = "mock-fallback"
            note += f" Live provider failed ({type(exc).__name__}); answered offline."

        sources: List[Dict[str, Any]] = [
            {
                "id": item.get("id"),
                "category": item.get("category", ""),
                "difficulty": item.get("difficulty", ""),
                "question": item.get("question", ""),
                "answer": item.get("answer", ""),
                "explanation": item.get("explanation", ""),
                "score": round(score, 3),
            }
            for item, score in retrieved
        ]

        return {
            "answer": answer,
            "sources": sources,
            "mode": mode,
            "retrieval": self.retrieval_mode,
            "note": note.strip(),
        }
