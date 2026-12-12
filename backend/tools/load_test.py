"""Concurrency check: is the "thread-safe in-memory store" claim true under load?

The README says the store is thread-safe and that blocking calls are handed to
a worker thread. Both are claims about behaviour under concurrency, and neither
had been measured — only single-request latency was.

This measures wall-clock time per request until the stream closes, at increasing
concurrency, for both endpoints. It is not a benchmark of the model; the local
embedding model is CPU-bound and GIL-limited, so the ceiling found here is the
ceiling of *this* configuration, which is exactly what a demo runs.

    python3 tools/load_test.py --base http://127.0.0.1:8105 --levels 1 5 10
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import List, Tuple

QUESTIONS = [
    "Agent 怎么防止陷入死循环？",
    "文档切分为什么要按结构切？",
    "怎么减少 RAG 的幻觉？",
    "混合检索和纯向量差别在哪？",
    "块大小设多少合适？",
]


def one(base: str, endpoint: str, question: str) -> Tuple[float, bool]:
    started = time.perf_counter()
    req = urllib.request.Request(
        f"{base}{endpoint}",
        data=json.dumps({"message": question}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as response:
            body = response.read().decode("utf-8")
        # SSE sends "event: done", never a JSON "done" token.
        ok = "event: done" in body
        return time.perf_counter() - started, ok
    except Exception:
        return time.perf_counter() - started, False


def percentile(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round(p * (len(ordered) - 1))))
    return ordered[index]


def run_level(base: str, endpoint: str, concurrency: int) -> None:
    jobs = [QUESTIONS[i % len(QUESTIONS)] for i in range(concurrency)]
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(pool.map(lambda q: one(base, endpoint, q), jobs))
    wall = time.perf_counter() - started

    times = [t for t, _ in results]
    ok = sum(1 for _, good in results if good)
    print(
        f"  {endpoint:<11} 并发 {concurrency:<3}"
        f"P50 {percentile(times, 0.50)*1000:6.0f}ms  "
        f"P95 {percentile(times, 0.95)*1000:6.0f}ms  "
        f"墙钟 {wall:5.2f}s  "
        f"成功 {ok}/{concurrency}  "
        f"吞吐 {concurrency / wall:5.1f} req/s"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8105")
    parser.add_argument("--levels", nargs="+", type=int, default=[1, 5, 10])
    args = parser.parse_args()

    # Warm up so the first request does not pay for model loading or a cold
    # tokeniser; that cost belongs to startup, not to concurrency.
    one(args.base, "/api/chat", QUESTIONS[0])

    for endpoint in ("/api/chat", "/api/agent"):
        print(f"\n{endpoint}")
        for level in args.levels:
            run_level(args.base, endpoint, level)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
