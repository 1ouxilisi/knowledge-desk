"""测四角色 /api/team 这条链路的两侧：有答案的题它答不答得对，离题的题它拦不拦得住。

它和 /api/chat 共用同一道覆盖下限，但回答是多角色拼出来的，所以要单独量三件事：
作答率（该答的有没有答）、引用合法性（Verifier 放没放过去）、拒答率（不该答的有没有拦住）。

用法（CPU，约 1–2 分钟）：
    RAG_LOCAL_EMBEDDING=BAAI/bge-small-zh-v1.5 \
    RAG_EMBEDDING_CACHE=/home/user/.cache/hf \
    RAG_CROSS_RERANK=1 \
    python3 tools/eval_team.py [--verbose]

正例：data/eval_set.json 的 20 条（语料里确有答案）。
负例：data/guard_uncovered.json 的 14 条（明确在语料主题之外）。
"""

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.config import settings  # noqa: E402
from app.agent.team import run_team  # noqa: E402
from app.rag.llm import MockProvider  # noqa: E402
from app.seed import load_seed_pieces  # noqa: E402
from app.store import KnowledgeStore  # noqa: E402

DATA = BACKEND / "data"


def build_store() -> KnowledgeStore:
    store = KnowledgeStore(settings.chunk_size, settings.chunk_overlap)
    pieces = load_seed_pieces(DATA / "kb.json")
    store.add_document(
        "AI 应用工程知识库", "\n\n".join(pieces), source="seed:kb.json", pieces=pieces
    )
    return store


def load_queries(path: Path, key: str = "uncovered") -> list[str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data[key]
    return [item if isinstance(item, str) else item["query"] for item in data]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    store = build_store()
    provider = MockProvider()
    covered = load_queries(DATA / "eval_set.json")
    uncovered = load_queries(DATA / "guard_uncovered.json")

    print(f"cross_rerank={settings.cross_rerank}  embedding={store.stats().get('embedding')}")
    print()

    answered, cited, times = 0, 0, []
    misses: list[str] = []
    for query in covered:
        started = time.perf_counter()
        run = run_team(store, provider, query)
        times.append((time.perf_counter() - started) * 1000)
        ok_refusal = run.answer.startswith("知识库里没有找到")
        if not ok_refusal:
            answered += 1
            if run.verifier.get("ok"):
                cited += 1
            else:
                misses.append(f"[引用被拦] {query} — {run.verifier.get('reason')}")
        else:
            misses.append(f"[该答却拒] {query} — guard={run.guard}")
    print(
        f"有答案 {len(covered)} 条：作答 {answered} / 引用在范围内 {cited} / "
        f"中位 {statistics.median(times):.0f} ms"
    )

    refused, leaked = 0, []
    for query in uncovered:
        run = run_team(store, provider, query)
        if run.answer.startswith("知识库里没有找到"):
            refused += 1
        else:
            leaked.append(f"[该拒却答] {query} — guard={run.guard}")
    print(f"离题 {len(uncovered)} 条：拒答 {refused} / 漏放 {len(leaked)}")

    if args.verbose:
        print()
        for line in misses + leaked:
            print("  " + line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
