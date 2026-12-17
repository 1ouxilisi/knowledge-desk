"""TF-IDF + cosine retriever, standard library only.

This is the lowest fallback tier: it needs no embedding model and no vector
database. Kept in the pipeline so the app still answers when the heavier
vector stack is unavailable.
"""

import math
import re
from collections import Counter
from typing import Any, Dict, List, Tuple

from .corpus import item_to_text
from .. import lexicon
from .retriever import Retriever

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def tokenize(text: str) -> List[str]:
    text = text.lower()
    tokens = _TOKEN_RE.findall(text)
    tokens.extend(_CJK_RE.findall(text))
    tokens.extend(lexicon.find_terms(text))
    return tokens


def _tfidf_vector(tokens: List[str], df: Dict[str, int], n_docs: int) -> Dict[str, float]:
    tf = Counter(tokens)
    total = sum(tf.values()) or 1
    vector: Dict[str, float] = {}
    for token, count in tf.items():
        idf = math.log((n_docs + 1) / (df.get(token, 0) + 1)) + 1.0
        vector[token] = (count / total) * idf
    return vector


def _cosine(a: Dict[str, float], b: Dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(value * b.get(token, 0.0) for token, value in a.items())
    norm_a = math.sqrt(sum(v * v for v in a.values()))
    norm_b = math.sqrt(sum(v * v for v in b.values()))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


class TfidfRetriever(Retriever):
    mode = "tfidf"

    def __init__(self, items: List[Dict[str, Any]]):
        self.items = items
        documents = [tokenize(item_to_text(item)) for item in items]

        df: Dict[str, int] = Counter()
        for tokens in documents:
            for token in set(tokens):
                df[token] += 1
        n_docs = len(items)
        self._doc_vectors = [_tfidf_vector(tokens, df, n_docs) for tokens in documents]

    def retrieve(
        self, query: str, top_k: int = 3, min_score: float = 0.05
    ) -> List[Tuple[Dict[str, Any], float]]:
        query_tokens = tokenize(query)
        if not query_tokens:
            return []
        # Reuse the document idf: approximate with query-only df is fine for a fallback.
        q_vector = _tfidf_vector(query_tokens, {}, len(self.items))

        scored: List[Tuple[Dict[str, Any], float]] = []
        for item, doc_vector in zip(self.items, self._doc_vectors):
            score = _cosine(q_vector, doc_vector)
            if score >= min_score:
                scored.append((item, score))

        scored.sort(key=lambda pair: pair[1], reverse=True)
        return scored[:top_k]
