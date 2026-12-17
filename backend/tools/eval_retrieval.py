"""Retrieval evaluation: Recall@1, Recall@3, MRR@3 over hand-written sets.

Why this exists: the earlier build shipped a "hybrid retrieval" claim with no
number behind it. Worse, its default embedding was a hashing bag-of-tokens, so
the "dense" half of the blend was a second lexical signal wearing a vector
costume. You cannot defend that in an interview, and you cannot tell whether a
change helps.

Two sets are reported: the original 20-case set used while tuning, and an
independent 20-case holdout written afterwards to measure the optimism gap.

Run:
    python -m tools.eval_retrieval                  # hash vs lexical, offline
    python -m tools.eval_retrieval --local          # also score bge-small-zh
    python -m tools.eval_retrieval --set holdout    # held-out set only

Ground truth is the entry id, not the chunk id: chunk ids are per-document
uuids and change on every restart, while the "## 7 · ..." header is stable and
readable.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Tuple

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from app.rag.embedding import HashEmbeddingProvider, LocalEmbeddingProvider  # noqa: E402
from app.seed import load_seed_pieces  # noqa: E402
from app.store import KnowledgeStore  # noqa: E402

KB = BACKEND / "data" / "kb.json"
EVAL = BACKEND / "data" / "eval_set.json"
HOLDOUT = BACKEND / "data" / "eval_set_holdout.json"
HEADER = re.compile(r"^## (\d+) ·")


def extract_entry_id(text: str) -> int | None:
    match = HEADER.match(text)
    return int(match.group(1)) if match else None


def build_store(provider, title: str = "AI 应用工程知识库") -> KnowledgeStore:
    store = KnowledgeStore(450, 80, embedding_provider=provider)
    pieces = load_seed_pieces(KB)
    store.add_document(title, "\n\n".join(pieces), source="eval", pieces=pieces)
    return store


def evaluate(store: KnowledgeStore, cases: List[Dict], weight: float, top_k: int = 6) -> Dict:
    hit1 = hit3 = 0
    mrr = 0.0
    misses: List[Tuple[str, int, List[int]]] = []

    for case in cases:
        results = store.search(case["query"], top_k=top_k, lexical_weight=weight)
        ranked = [extract_entry_id(chunk.text) for chunk, _ in results]
        target = case["expect_id"]
        rank = ranked.index(target) + 1 if target in ranked else 0

        if rank == 1:
            hit1 += 1
        if 1 <= rank <= 3:
            hit3 += 1
        if 1 <= rank <= 3:
            mrr += 1.0 / rank
        else:
            misses.append((case["query"], target, ranked[:3]))

    total = len(cases)
    return {
        "recall@1": hit1 / total,
        "recall@3": hit3 / total,
        "mrr@3": mrr / total,
        "misses": misses,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--local", action="store_true", help="also score a local sentence-transformers model")
    parser.add_argument("--model", default="BAAI/bge-small-zh-v1.5")
    parser.add_argument("--cache", default="/home/user/.cache/hf")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--alpha", type=float, default=0.4, help="lexical weight in the hybrid blend")
    parser.add_argument(
        "--set", choices=["primary", "holdout", "all"], default="all",
        help="evaluation set(s) to report (default: both)",
    )
    args = parser.parse_args()

    all_sets = [("主评测集（调参用）", EVAL), ("留出评测集（独立编写）", HOLDOUT)]
    if args.set == "primary":
        selected = all_sets[:1]
    elif args.set == "holdout":
        selected = all_sets[1:]
    else:
        selected = all_sets
    loaded = [(label, json.loads(path.read_text(encoding="utf-8"))) for label, path in selected]
    print(
        " · ".join(f"{label}: {len(cases)} 题" for label, cases in loaded)
        + f" · 语料 {len(load_seed_pieces(KB))} 条 · 混合权重 lexical={args.alpha}"
    )

    runs: List[Tuple[str, KnowledgeStore, float]] = []

    hash_provider = HashEmbeddingProvider()
    hash_store = build_store(hash_provider)
    runs.append(("纯词法 (w=1.0)", hash_store, 1.0))
    runs.append(("哈希稠密 (w=0.0)", hash_store, 0.0))
    runs.append((f"哈希混合 (w={args.alpha})", hash_store, args.alpha))

    if args.local:
        local_store = build_store(LocalEmbeddingProvider(args.model, args.cache))
        runs.append(("bge 纯语义 (w=0.0)", local_store, 0.0))
        runs.append((f"bge 混合 (w={args.alpha})", local_store, args.alpha))

    header = f"{'策略':<24}{'Recall@1':>10}{'Recall@3':>10}{'MRR@3':>8}"
    for label, cases in loaded:
        print(f"\n== {label} · {len(cases)} 题 ==")
        print(header)
        print("-" * len(header))
        for name, store, weight in runs:
            result = evaluate(store, cases, weight)
            print(f"{name:<24}{result['recall@1']:>10.3f}{result['recall@3']:>10.3f}{result['mrr@3']:>8.3f}")
            if args.verbose and result["misses"]:
                for query, target, got in result["misses"]:
                    print(f"    漏: {query[:28]} → 期望 {target}, 实得 {got}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
