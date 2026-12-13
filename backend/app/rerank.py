"""Second-stage reranking.

Retrieval optimises for recall; reranking optimises for precision. The first
stage returns ``top_k`` candidates cheaply, then this stage reorders them with a
more expensive signal and keeps only ``rerank_k`` for the prompt.

Three implementations behind one function:

* ``cross_score`` — a local cross encoder scores the top (query, passage)
  pairs jointly. Not a reranker in this build: its ordering measured *worse*
  than plain retrieval, so it is used only as the refusal guard.
* ``llm_rerank`` — asks the live model to score each candidate 0-10 against the
  question and returns the order it gives. Accurate but costs a round trip.
* ``heuristic_rerank`` — query-term coverage, title/phrase hits and a length
  penalty. No network, deterministic, and good enough to keep obviously
  irrelevant chunks out of the context window.

The heuristic is also the fallback whenever the live call fails, so a reranking
outage degrades quality but never breaks the answer.
"""

from __future__ import annotations

import json
import re
from typing import List, Optional, Sequence, Tuple

from .config import settings
from .rag.llm import OpenAICompatProvider
from .rag.tfidf_retriever import tokenize
from .store import Chunk

_RERANK_SYSTEM = (
    "You rank retrieved passages by how directly they answer the question. "
    "Return ONLY a JSON array of objects, no prose, no code fences: "
    '[{"id": "<passage id>", "score": <0-10 integer>}]. '
    "Score 10 when the passage alone answers the question, 0 when it is unrelated."
)


def heuristic_rerank(
    query: str, candidates: Sequence[Tuple[Chunk, float]], keep: int = 3
) -> List[Tuple[Chunk, float]]:
    if not candidates:
        return []

    q_tokens = set(tokenize(query))
    if not q_tokens:
        return list(candidates[:keep])

    rescored: List[Tuple[Chunk, float]] = []
    for chunk, base in candidates:
        tokens = set(tokenize(chunk.text))
        coverage = len(q_tokens & tokens) / len(q_tokens)

        # Reward the exact query appearing verbatim: usually a definition or a
        # heading, which is what a reader wants first.
        phrase = 0.15 if query.strip().lower() in chunk.text.lower() else 0.0

        # Very long chunks dilute the signal; very short ones rarely carry it.
        length = len(chunk.text)
        length_factor = 1.0 if 200 <= length <= 1200 else 0.85

        score = (0.55 * base + 0.30 * coverage + phrase) * length_factor
        rescored.append((chunk, score))

    rescored.sort(key=lambda pair: pair[1], reverse=True)
    return rescored[:keep]


def _extract_json_array(text: str) -> list:
    text = text.strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.MULTILINE).strip()
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end == -1:
        raise ValueError("no JSON array in reranker output")
    return json.loads(text[start : end + 1])


def llm_rerank(
    query: str, candidates: Sequence[Tuple[Chunk, float]], keep: int = 3
) -> List[Tuple[Chunk, float]]:
    provider = OpenAICompatProvider(
        settings.base_url, settings.api_key, settings.model, timeout=25
    )

    listing = "\n\n".join(
        f"id: {chunk.id}\npassage: {chunk.text[:600]}" for chunk, _ in candidates
    )
    prompt = f"Question: {query}\n\nPassages:\n{listing}"

    raw = provider.chat(
        [
            {"role": "system", "content": _RERANK_SYSTEM},
            {"role": "user", "content": prompt},
        ]
    )
    parsed = _extract_json_array(raw)

    by_id = {chunk.id: (chunk, base) for chunk, base in candidates}
    ordered: List[Tuple[Chunk, float]] = []
    for row in parsed:
        chunk_id = str(row.get("id", ""))
        if chunk_id not in by_id:
            continue
        chunk, base = by_id.pop(chunk_id)
        llm_score = float(row.get("score", 0)) / 10.0
        ordered.append((chunk, 0.5 * base + 0.5 * llm_score))

    # Anything the model omitted keeps its retrieval order at a lower weight.
    ordered.extend((chunk, base * 0.5) for chunk, base in by_id.values())
    ordered.sort(key=lambda pair: pair[1], reverse=True)
    return ordered[:keep]


_CE = None
_CE_FAILED = False


def _cross_model():
    """Lazily load the cross encoder; cache a failure so we do not retry per call.

    Lazy because the model is ~1.1 GB and most runs never ask for it. A failure
    here must not break retrieval: ``rerank`` falls through to the next tier.
    """
    global _CE, _CE_FAILED
    if _CE is not None or _CE_FAILED:
        return _CE
    try:
        from sentence_transformers import CrossEncoder

        _CE = CrossEncoder(settings.cross_model, max_length=512, device="cpu")
    except Exception:
        _CE_FAILED = True
        _CE = None
    return _CE


def cross_score(
    query: str, candidates: Sequence[Tuple[Chunk, float]], top: int = 3
) -> Optional[float]:
    """Best joint score over the top candidates, or None if the model is absent.

    Deliberately not used for ordering. On the 20-case set, cross-encoder
    ordering scored Recall@3 0.90 against 0.95 for plain first-stage order —
    a passage that answers indirectly can outrank the direct one once you score
    "does this answer it" instead of "is this about it". The score is kept for
    the refusal decision, where it is the only signal measured to separate
    "on topic" from "answers it": 22 covered 0.406-1.000 vs 14 uncovered
    0.000-0.421, AUC 0.99, one boundary case at 0.421 still slipping through.
    """
    model = _cross_model()
    if model is None:
        return None
    head = list(candidates)[: max(1, top)]
    if not head:
        return None
    # Accept either a Chunk or the plain {"text": ...} context dict the agent
    # paths carry: the guard scores evidence, and both shapes are evidence.
    pairs = [(query, _evidence_text(chunk)) for chunk, _ in head]
    scores = model.predict(pairs, batch_size=len(pairs), show_progress_bar=False)
    return float(max(scores))


def _evidence_text(item) -> str:
    if isinstance(item, dict):
        return item.get("text") or ""
    return getattr(item, "text", "") or ""


def rerank(
    query: str, candidates: Sequence[Tuple[Chunk, float]], keep: int = 3
) -> Tuple[List[Tuple[Chunk, float]], str]:
    """Return reranked candidates and the method actually used."""
    if not candidates:
        return [], "none"
    if not settings.live_llm or len(candidates) <= keep:
        return heuristic_rerank(query, candidates, keep), "heuristic"

    try:
        return llm_rerank(query, candidates, keep), "llm"
    except Exception:
        return heuristic_rerank(query, candidates, keep), "heuristic-fallback"
