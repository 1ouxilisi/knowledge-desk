"""Does the agent path actually answer anything the plain path cannot?

This is the question a reviewer should ask before accepting an extra layer, and
"it feels smarter" is not an answer. The experiment is deliberately narrow:

  five questions whose answer is a *fact about the corpus or an arithmetic
  result* (the plain path has no way to produce these — it can only quote a
  passage), and five ordinary retrieval questions.

If the agent path helps, it should show up almost entirely in the first group.
If it also "helps" on the second group, that is suspicious — same retriever,
same generator, so the answers should be roughly equivalent.

Run against a live server:
    python3 tools/compare_modes.py --base http://127.0.0.1:8105
"""

from __future__ import annotations

import argparse
import json
import urllib.request
from typing import Any, Dict, List, Tuple

CASES: List[Dict[str, Any]] = [
    {
        "q": "知识库里有多少个片段？",
        "must": ["20"],
        "kind": "fact",
        "note": "只有统计工具能给出这个数",
    },
    {
        "q": "12*8+3 等于多少",
        "must": ["99"],
        "kind": "fact",
        "note": "检索里没有这条算式",
    },
    {
        "q": "列出知识库里有哪些文档",
        "must": ["AI 应用工程知识库", "知识库"],
        "kind": "fact",
        "note": "文档清单不在任何一段正文里",
    },
    {
        "q": "1024/8 的结果",
        "must": ["128"],
        "kind": "fact",
        "note": "同上，算术",
    },
    {
        "q": "知识库一共多少字？",
        "must": ["5204", "5,204", "5200"],
        "kind": "fact",
        "note": "字符数是索引元数据，不在 chunk 里",
    },
    {
        "q": "Agent 怎么防止陷入死循环？",
        "must": ["步数", "重复", "预算"],
        "kind": "retrieval",
        "note": "普通检索题，两条链路应该打平",
    },
    {
        "q": "文档切分为什么要按结构切？",
        "must": ["完整", "结构", "切"],
        "kind": "retrieval",
        "note": "普通检索题",
    },
    {
        "q": "混合检索的权重怎么定？",
        "must": ["评测", "0.6", "权重"],
        "kind": "retrieval",
        "in_corpus": False,
        "note": "语料第 4 条只写了融合方式，没写权重——这题实际超纲",
    },
    {
        "q": "怎么做检索评测？",
        "must": ["Recall", "评测", "ground truth"],
        "kind": "retrieval",
        "note": "普通检索题",
    },
    {
        "q": "多轮对话里检索要注意什么？",
        "must": ["历史", "当前", "指代"],
        "kind": "retrieval",
        "in_corpus": False,
        "note": "全库没有一句讲多轮/历史/指代——超纲",
    },
    {
        "q": "你们公司融资到第几轮了？",
        "must": ["没有找到", "没有相关"],
        "kind": "refusal",
        "note": "完全无关，正确行为是拒答而不是硬答最接近的一段",
    },
    {
        "q": "Kubernetes 的 Pod 怎么调度？",
        "must": ["没有找到", "没有相关"],
        "kind": "refusal",
        "note": "技术相关但语料不覆盖，同样应拒答",
    },
]


def call(base: str, endpoint: str, question: str) -> str:
    req = urllib.request.Request(
        f"{base}{endpoint}",
        data=json.dumps({"message": question}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=120) as response:
        raw = response.read().decode("utf-8")

    parts: List[str] = []
    for line in raw.splitlines():
        if not line.startswith("data:"):
            continue
        try:
            payload = json.loads(line[5:])
        except json.JSONDecodeError:
            continue
        if "delta" in payload:
            parts.append(str(payload["delta"]))
        elif "message" in payload:
            parts.append(f"[error] {payload['message']}")
    return "".join(parts)


def hit(answer: str, needles: List[str]) -> bool:
    return any(n in answer for n in needles)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8105")
    parser.add_argument("--show", action="store_true", help="打印每题答案前 80 字")
    args = parser.parse_args()

    rows: List[Tuple[Dict[str, Any], str, str, bool, bool]] = []
    for case in CASES:
        plain = call(args.base, "/api/chat", case["q"])
        agent = call(args.base, "/api/agent", case["q"])
        rows.append((case, plain, agent, hit(plain, case["must"]), hit(agent, case["must"])))

    print(f"{'类型':<11}{'问题':<26}{'普通':<6}{'Agent':<6}")
    for case, plain, agent, p_ok, a_ok in rows:
        q = case["q"][:22] + ("…" if len(case["q"]) > 22 else "")
        tag = case["kind"] if case.get("in_corpus", True) else "out-of-scope"
        print(f"{tag:<13}{q:<26}{'✓' if p_ok else '✗':<6}{'✓' if a_ok else '✗'}")

    groups = [
        ("fact", lambda c: c["kind"] == "fact"),
        ("retrieval·语料内", lambda c: c["kind"] == "retrieval" and c.get("in_corpus", True)),
        ("retrieval·超纲", lambda c: c["kind"] == "retrieval" and not c.get("in_corpus", True)),
        ("refusal", lambda c: c["kind"] == "refusal"),
    ]
    for label, pred in groups:
        group = [r for r in rows if pred(r[0])]
        if not group:
            continue
        p = sum(1 for r in group if r[3])
        a = sum(1 for r in group if r[4])
        print(f"\n{label:<16}普通 {p}/{len(group)}　Agent {a}/{len(group)}")

    if args.show:
        print("\n--- 答案片段 ---")
        for case, plain, agent, p_ok, a_ok in rows:
            if p_ok == a_ok:
                continue
            print(f"\n{case['q']}\n  普通: {plain[:90]}\n  Agent: {agent[:90]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
