"""Agent layer: tools, planning rules, and the loop's three guards."""

import pytest
from fastapi.testclient import TestClient

from app.agent import loop as agent_loop
from app.agent.planner import Step, rule_plan
from app.agent.tools import ToolError, calc
from app.main import app, provider, store

client = TestClient(app)


# ------------------------------------------------------------------- tools


def test_calc_basic_and_fullwidth() -> None:
    assert calc("12*8+3").payload["value"] == 99
    assert calc("（10-4）÷2").payload["value"] == 3.0
    assert calc("2**10").payload["value"] == 1024


def test_calc_rejects_non_arithmetic() -> None:
    for bad in ["__import__('os').system('ls')", "open('x')", "abc", "9**999"]:
        with pytest.raises(ToolError):
            calc(bad)


# ------------------------------------------------------------------ planner


def test_rule_plan_routes_by_intent() -> None:
    assert rule_plan("知识库里有多少个片段")[0].tool == "doc_stats"
    assert rule_plan("知识库里有多少文档和片段？")[0].tool == "doc_stats"
    assert rule_plan("这个知识库有多大")[0].tool == "doc_stats"
    assert rule_plan("有哪些文档")[0].tool == "list_sources"
    assert rule_plan("12*8+3 等于多少")[0].tool == "calc"
    assert rule_plan("Agent 怎么防止陷入死循环")[0].tool == "search_knowledge"


def test_source_intent_generalises_beyond_literal_phrases() -> None:
    """The agent eval set caught two substring misses; the fix is a pattern.

    "都有什么资料" and "从哪来的" are the same intent as "哪些资料" but share no
    substring with it. Matching shape instead of sentences fixes both without
    swallowing a retrieval question that merely mentions 文档.
    """
    assert rule_plan("知识库里都有什么资料？")[0].tool == "list_sources"
    assert rule_plan("这些内容都是从哪来的？")[0].tool == "list_sources"
    assert rule_plan("文档切分为什么要按结构切？")[0].tool == "search_knowledge"


def test_rule_plan_does_not_guess_arithmetic() -> None:
    """"20 条里有 6 条" strips to "20 6" — not computable, must not go to calc."""
    assert rule_plan("20 条里有 6 条是检索类，占多少")[0].tool == "search_knowledge"


# --------------------------------------------------------------------- loop


def test_repeat_call_is_cut_off(monkeypatch) -> None:
    same = Step(tool="calc", args={"expression": "1+1"}, why="repeat")
    monkeypatch.setattr(agent_loop, "plan", lambda *_: ([same, same], "rule"))
    run = agent_loop.run(store, provider, "算一下")
    assert run.stopped == "repeat"
    assert len(run.traces) == 2
    assert run.traces[-1].ok is False
    assert "重复" in run.traces[-1].summary


def test_all_steps_failing_falls_back_to_search(monkeypatch) -> None:
    bad = Step(tool="calc", args={"expression": "not math"}, why="will fail")
    monkeypatch.setattr(agent_loop, "plan", lambda *_: ([bad], "rule"))
    run = agent_loop.run(store, provider, "文档切分")
    assert run.stopped == "fallback_search"
    assert run.contexts, "agent must degrade to retrieval rather than answer from nothing"


def test_unknown_tool_is_reported_not_raised(monkeypatch) -> None:
    bad = Step(tool="does_not_exist", args={}, why="typo")
    monkeypatch.setattr(agent_loop, "plan", lambda *_: ([bad], "rule"))
    run = agent_loop.run(store, provider, "随便问")
    assert run.traces[0].ok is False
    assert run.stopped == "fallback_search"


# ----------------------------------------------------------------- endpoint


def _read_agent(payload: dict) -> list[tuple[str, str]]:
    events: list[tuple[str, str]] = []
    current = ""
    with client.stream("POST", "/api/agent", json=payload) as response:
        assert response.status_code == 200
        for line in response.iter_lines():
            if line.startswith("event:"):
                current = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                events.append((current, line[5:]))
    return events


def test_agent_endpoint_event_order() -> None:
    events = _read_agent({"message": "知识库里有多少个片段"})
    names = [name for name, _ in events]

    assert names[0] == "stage"
    assert "plan" in names
    assert "tool" in names
    assert names.index("plan") < names.index("tool")
    assert names.index("tool") < names.index("sources")
    assert names.index("sources") < names.index("done")
    assert names[-1] == "done"

    plan_payload = next(data for name, data in events if name == "plan")
    assert "doc_stats" in plan_payload

    tool_payload = next(data for name, data in events if name == "tool")
    assert '"ok": true' in tool_payload


def test_agent_endpoint_answers_a_normal_question() -> None:
    events = _read_agent({"message": "Agent 怎么防止陷入死循环"})
    tokens = [data for name, data in events if name == "token"]
    assert tokens, "agent stream should still emit tokens"
    assert events[-1][0] == "done"


def test_agent_endpoint_replays_same_request_id() -> None:
    """A retried tool-calling request must not run the tools twice."""
    payload = {"message": "12*8+3 等于多少", "request_id": "agent-idem-1"}

    with client.stream("POST", "/api/agent", json=payload) as first:
        body_first = "".join(first.iter_text())
        replay_header_first = first.headers.get("x-idempotent-replay")

    with client.stream("POST", "/api/agent", json=payload) as second:
        body_second = "".join(second.iter_text())
        replay_header_second = second.headers.get("x-idempotent-replay")

    assert replay_header_first is None
    assert replay_header_second == "true"
    assert body_first == body_second, "replay must be byte-identical, elapsed_ms included"
