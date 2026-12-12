"""Does the cross encoder rerank better than the heuristic, and what does it cost?

Compares three orders over the 20-case set:

  first stage     — what retrieval alone returns
  heuristic       — TF-IDF coverage + phrase + length, no model
  cross           — bge-reranker-base scoring each (query, passage) pair jointly

Ground truth is the entry id, parsed from the ``## <id> · ...`` chunk header,
not the chunk uuid — chunk ids change on restart, the header is stable.

Run:
    RAG_LOCAL_EMBEDDING=BAAI/bge-small-zh-v1.5 python3 tools/eval_cross_rerank.py
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from app.main import store  # noqa: E402
from app.rerank import cross_rerank, heuristic_rerank  # noqa: E402

HEAD = re.compile(r"^##\s*(\d+)\s*·")
TOP_K = 6
KEEP = 3


def entry_id(chunk) -> int | None:
    match = HEAD.match(chunk.text.strip())
    return int(match.group(1)) if match else None


def hit(rows, expect: int) -> tuple[int, int]:
    ids = [entry_id(chunk) for chunk, _ in rows]
    return (1 if ids and ids[0] == expect else 0), (1 if expect in ids else 0)


def main() -> None:
    cases = json.loads((BACKEND / "data" / "eval_set.json").read_text(encoding="utf-8"))
    totals = {name: [0, 0] for name in ("first", "heuristic", "cross")}
    timings = {name: 0.0 for name in ("heuristic", "cross")}

    for case in cases:
        query, expect = case["query"], int(case["expect_id"])
        retrieved = store.search(query, top_k=TOP_K)

        r1, r3 = hit(retrieved[:KEEP], expect)
        totals["first"][0] += r1
        totals["first"][1] += r3

        start = time.perf_counter()
        kept_h = heuristic_rerank(query, retrieved, keep=KEEP)
        timings["heuristic"] += time.perf_counter() - start
        r1, r3 = hit(kept_h, expect)
        totals["heuristic"][0] += r1
        totals["heuristic"][1] += r3

        start = time.perf_counter()
        kept_c = cross_rerank(query, retrieved, keep=KEEP)
        timings["cross"] += time.perf_counter() - start
        r1, r3 = hit(kept_c, expect)
        totals["cross"][0] += r1
        totals["cross"][1] += r3

    n = len(cases)
    print(f"n={n}  top_k={TOP_K}  keep={KEEP}\n")
    print(f"{'':<12}{'Recall@1':>10}{'Recall@3':>10}{'平均耗时':>12}")
    for name, label in (("first", "一阶段"), ("heuristic", "启发式重排"), ("cross", "交叉编码器")):
        r1, r3 = totals[name]
        cost = timings.get(name)
        cost_text = f"{cost / n * 1000:.0f} ms" if cost is not None else "-"
        print(f"{label:<12}{r1 / n:>10.2f}{r3 / n:>10.2f}{cost_text:>12}")


if __name__ == "__main__":
    main()
