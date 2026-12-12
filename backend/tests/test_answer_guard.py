"""Coverage guard: say "not in the corpus" instead of quoting a neighbour.

The threshold is not a quality knob. It separates "unrelated" from "related";
it deliberately does not try to separate "on-topic but unanswered", because no
single retrieval score can.
"""

from app.rag.llm import MIN_COVERAGE, NO_ANSWER, MockProvider


def test_low_coverage_refuses_instead_of_answering() -> None:
    provider = MockProvider()
    answer = provider.generate(
        "你们公司融资到第几轮了？",
        [{"title": "AI 应用工程知识库", "text": "无关内容", "score": 0.20}],
    )
    assert answer == NO_ANSWER


def test_covered_question_still_answers() -> None:
    provider = MockProvider()
    answer = provider.generate(
        "Agent 怎么防止陷入死循环？",
        [{"title": "知识库", "text": "## 18 · 怎么防止 Agent 陷入死循环？\nAnswer: 三重限制。", "score": 0.64}],
    )
    assert answer != NO_ANSWER
    assert "三重限制" in answer


def test_missing_score_does_not_trigger_refusal() -> None:
    """Tool output carries no score; it must not be mistaken for low coverage."""
    provider = MockProvider()
    answer = provider.generate("12*8+3 等于多少", [{"title": "计算结果", "text": "12*8+3 = 99"}])
    assert answer == "12*8+3 = 99"


def test_threshold_is_the_measured_one() -> None:
    assert MIN_COVERAGE == 0.35
