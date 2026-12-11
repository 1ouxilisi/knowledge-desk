"""Retriever interface shared by every retrieval implementation.

A retriever turns a natural-language query into a ranked list of corpus
items. Each returned pair is ``(item, score)`` where score is a similarity
measure in ``[0, 1]`` (cosine for vector stores, cosine for TF-IDF).
"""

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Tuple


class Retriever(ABC):
    """Base class for pluggable retrievers."""

    #: Short label shown in the API response, e.g. "chroma-embedding".
    mode: str = "base"

    @abstractmethod
    def retrieve(
        self, query: str, top_k: int = 3, min_score: float = 0.05
    ) -> List[Tuple[Dict[str, Any], float]]:
        """Return the top-k relevant items with their similarity scores."""
        raise NotImplementedError
