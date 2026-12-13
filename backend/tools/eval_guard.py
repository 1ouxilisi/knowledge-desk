"""测交叉编码器守卫的两侧分布：能答的题 vs 明确答不了的题。

守卫只做一件事——决定答还是拒。它不参与排序（拿它重排 Recall@3 反而从
0.95 掉到 0.90），所以评估也只关心这一件事：它给出的 0–1 分数能不能把
「这段就是答案」和「这段只是同话题」分开。

用法（CPU，约 5 分钟）：
    RAG_LOCAL_EMBEDDING=BAAI/bge-small-zh-v1.5 \
    RAG_EMBEDDING_CACHE=/home/user/.cache/hf \
    python3 tools/eval_guard.py [--verbose]

正例：data/eval_set.json 的 20 条（每条都有 expect_id，即语料里确有答案）。
负例：data/guard_uncovered.json 的 14 条（明确在语料主题之外）。
边界：同一文件里的 edge 一条，单列，不计入 AUC。
"""

import argparse
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.config import settings  # noqa: E402
from app.rerank import cross_score  # noqa: E402
from app.seed import load_seed_pieces  # noqa: E402
from app.store import KnowledgeStore  # noqa: E402

DATA = BACKEND / "data"
THRESHOLD = 0.35  # 线上实际用的阈值，和 app/rag/llm.py 的 MIN_COVERAGE 一致


def build_store() -> KnowledgeStore:
    store = KnowledgeStore(settings.chunk_size, settings.chunk_overlap)
    pieces = load_seed_pieces(DATA / "kb.json")
    store.add_document(
        "AI 应用工程知识库", "\n\n".join(pieces), source="seed:kb.json", pieces=pieces
    )
    return store


def guard_value(store: KnowledgeStore, query: str) -> float:
    retrieved = store.search(query, settings.top_k)
    value = cross_score(query, retrieved, top=3)
    return 0.0 if value is None else value


def auc(pos: list[float], neg: list[float]) -> float:
    """Mann-Whitney U / 概率意义：随机取一条正例，分数高于随机负例的概率。"""
    wins = 0.0
    for p in pos:
        for n in neg:
            if p > n:
                wins += 1.0
            elif p == n:
                wins += 0.5
    return wins / (len(pos) * len(neg))


def best_threshold(pos: list[float], neg: list[float]) -> tuple[float, int]:
    """扫所有候选切点，取错判最少的那条；正确拒答与误拒同权。"""
    candidates = sorted(set(pos + neg))
    best_cut, best_wrong = 0.0, len(pos) + len(neg) + 1
    for i in range(len(candidates) + 1):
        cut = 0.0 if i == 0 else candidates[i - 1]  # 低于 cut 判为拒答
        wrong = sum(1 for p in pos if p < cut) + sum(1 for n in neg if n >= cut)
        if wrong < best_wrong:
            best_cut, best_wrong = cut, wrong
    return best_cut, best_wrong


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--verbose", action="store_true", help="逐条打印分数")
    args = parser.parse_args()

    store = build_store()
    covered = json.loads((DATA / "eval_set.json").read_text(encoding="utf-8"))
    labels = json.loads((DATA / "guard_uncovered.json").read_text(encoding="utf-8"))

    pos, neg, edge = [], [], []
    for item in covered:
        score = guard_value(store, item["query"])
        pos.append(score)
        if args.verbose:
            print(f"  covered   {score:.3f}  {item['query']}")
    for query in labels["uncovered"]:
        score = guard_value(store, query)
        neg.append(score)
        if args.verbose:
            print(f"  uncovered {score:.3f}  {query}")
    for query in labels.get("edge", []):
        score = guard_value(store, query)
        edge.append((query, score))
        if args.verbose:
            print(f"  edge      {score:.3f}  {query}")

    print()
    print(f"covered   n={len(pos):2d}  min {min(pos):.3f}  median {sorted(pos)[len(pos) // 2]:.3f}  max {max(pos):.3f}")
    print(f"uncovered n={len(neg):2d}  min {min(neg):.3f}                  max {max(neg):.3f}")
    print(f"AUC {auc(pos, neg):.4f}")
    print()

    false_refuse = sum(1 for p in pos if p < THRESHOLD)
    correct_refuse = sum(1 for n in neg if n < THRESHOLD)
    print(
        f"@ {THRESHOLD:.2f}（线上值）: 正例被误拒 {false_refuse}/{len(pos)}，"
        f"负例被正确拒 {correct_refuse}/{len(neg)}"
    )
    cut, wrong = best_threshold(pos, neg)
    print(f"@ {cut:.3f}（扫出来的最优点）: 错判 {wrong}/{len(pos) + len(neg)}")

    if edge:
        print()
        for query, score in edge:
            verdict = "拒答" if score < THRESHOLD else "作答"
            print(f"edge  {score:.3f}  {verdict}  {query}")


if __name__ == "__main__":
    main()
