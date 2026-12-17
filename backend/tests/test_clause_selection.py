"""Extractive clause selection.

The failure this pins down: an uploaded policy file has one paragraph per
clause, and a question about a deposit used to come back with the *scope of
application* clause, because the document's own subject words matched that
paragraph best. Selection has to reach sentence level and notice that "how much"
wants a number.
"""

from __future__ import annotations

from app.rag.llm import _best_entry

POLICY = """# 瑞丽市市政道路挖掘审批办法

一、适用范围
本办法适用于瑞丽市城区范围内所有市政道路的开挖、占用与复原作业。

二、审批时限
申请材料齐全的，市政管理部门应当在五个工作日内完成现场勘验，并在勘验后三个工作日内出具许可决定。

三、保证金
道路挖掘保证金按开挖面积计算，每平方米八十元，最高不超过五万元。工程验收合格后三十日内退还。

四、复原要求
开挖单位应当在许可期限内完成复原，复原后的路面平整度偏差不得大于五毫米。
"""


def test_quantity_question_lands_on_the_deposit_clause() -> None:
    answer = _best_entry(POLICY, "道路挖掘保证金怎么算，什么时候退")
    assert "保证金" in answer
    assert "八十元" in answer
    assert "适用范围" not in answer


def test_quantity_question_without_the_noun() -> None:
    answer = _best_entry(POLICY, "保证金每平方米多少钱")
    assert "八十元" in answer


def test_deadline_question_lands_on_the_timing_clause() -> None:
    answer = _best_entry(POLICY, "审批要几天，多久出许可决定")
    assert "工作日" in answer
    assert "保证金" not in answer


def test_clause_heading_is_carried_into_the_answer() -> None:
    answer = _best_entry(POLICY, "路面平整度要求是多少")
    assert "复原" in answer
    assert "五毫米" in answer


def test_qa_corpus_still_selects_its_section() -> None:
    corpus = (
        "## 文档切分为什么要按结构切\n"
        "Answer: 按结构切能保住一个问答单元不被腰斩。\n"
        "Why: 字符窗口会把答案切成两半。\n\n"
        "## 混合检索的权重怎么定\n"
        "Answer: 词法 0.4、向量 0.6，按语料实测调。\n"
        "Why: 中文短问句里实体词权重更高。\n"
    )
    answer = _best_entry(corpus, "混合检索的权重怎么定")
    assert "词法 0.4" in answer
    assert "腰斩" not in answer


def test_single_paragraph_document_is_returned_whole() -> None:
    text = "这是一份只有一句话的说明文档。"
    assert _best_entry(text, "说明什么") == text

def test_coverage_separates_answerable_from_unanswerable() -> None:
    """One chunk holds the whole file, so chunk score cannot say "no".

    The clause-level coverage number has to: questions the document answers
    score well above the threshold, questions it never addresses score well
    below, even though both are "about" the same document.
    """
    from app.rag.llm import CLAUSE_COVERAGE, _select_span

    answerable = ["审批要几天", "道路挖掘保证金怎么算，什么时候退", "路面平整度要求是多少"]
    unanswerable = ["保修期几年", "马路的保修期是几年"]

    for question in answerable:
        _, coverage = _select_span(POLICY, question)
        assert coverage >= CLAUSE_COVERAGE, f"{question} 应当可答，实测 {coverage:.2f}"

    for question in unanswerable:
        _, coverage = _select_span(POLICY, question)
        assert coverage < CLAUSE_COVERAGE, f"{question} 应当拒答，实测 {coverage:.2f}"


def test_offline_provider_refuses_an_uncovered_question() -> None:
    from app.rag.llm import NO_ANSWER, MockProvider

    provider = MockProvider()
    answer = provider.generate(
        "保修期几年",
        [{"title": "rule", "text": POLICY, "score": 0.9}],
    )
    assert answer == NO_ANSWER


def test_offline_provider_answers_a_covered_question() -> None:
    from app.rag.llm import MockProvider

    provider = MockProvider()
    answer = provider.generate(
        "道路挖掘保证金怎么算，什么时候退",
        [{"title": "rule", "text": POLICY, "score": 0.9}],
    )
    assert "八十元" in answer
    assert "三十日" in answer


def test_offline_answer_does_not_double_the_period() -> None:
    from app.rag.llm import MockProvider

    provider = MockProvider()
    answer = provider.generate(
        "路面平整度要求是多少",
        [{"title": "rule", "text": POLICY, "score": 0.9}],
    )
    assert "。。" not in answer


MARKDOWN_POLICY = """# 员工手册

## 年假制度

入职满一年后，享受年假十五个工作日。年假需提前五个工作日申请。

## 门禁时间

办公区早上八点半开门，晚上十点整关门。加班需提前登记。
"""


def test_markdown_title_line_is_not_the_answer() -> None:
    """``# 文档名`` sits above the first ``##``, so splitting on ``##`` left it
    as a section of its own. Typing the document name then made that title the
    best-matching section and the answer came back as "员工手册" — a contents
    entry quoted as if it were the clause.
    """
    from app.rag.llm import _best_entry

    answer = _best_entry(MARKDOWN_POLICY, "员工手册里年假有几天")
    assert "十五个工作日" in answer
    assert answer.strip("。： ") != "员工手册"


def test_markdown_sections_answer_and_refuse_at_sentence_level() -> None:
    from app.rag.llm import CLAUSE_COVERAGE, _select_span

    answer, coverage = _select_span(MARKDOWN_POLICY, "门禁早上几点开门")
    assert "八点半" in answer
    assert coverage >= CLAUSE_COVERAGE

    _, coverage = _select_span(MARKDOWN_POLICY, "公司年会在哪个酒店办")
    assert coverage < CLAUSE_COVERAGE, "文档没写年会在哪，不能拿年假制度充数"


def test_clause_pairing_keeps_document_order() -> None:
    from app.rag.llm import _best_entry

    answer = _best_entry(MARKDOWN_POLICY, "年假有几天")
    assert answer.index("十五个工作日") < answer.index("提前五个工作日申请")


def test_long_hash_line_in_extracted_pdf_is_not_a_heading() -> None:
    """A PDF of a manual quotes markdown, so a prose line can start with "#".

    Treating that line as a heading spliced a whole paragraph into the prefix
    and produced "不会把「员：工手册」四个字" — the heading landing mid-word.
    """
    from app.rag.llm import _best_entry

    text = (
        "# 员工手册这一行是文档名，不是条款。系统会把它排除在答案之外。\n"
        "## 年假制度\n"
        "入职满一年后，享受年假十五个工作日。\n"
    )
    answer = _best_entry(text, "文档名那一行算条款吗")
    assert "员：工手册" not in answer
    assert "不是条款" in answer


TRAVEL_POLICY = """差旅管理办法

一、交通与住宿标准

出差交通与住宿按下表标准执行，凭票报销。

职级：总监及以上，火车：二等座，飞机：经济舱，住宿（一线城市）：600 元/晚，住宿（其他城市）：450 元/晚。

职级：经理，火车：二等座，飞机：经济舱，住宿（一线城市）：450 元/晚，住宿（其他城市）：350 元/晚。
"""


def test_table_row_answers_the_named_rank() -> None:
    """Every row contains 经 (经济舱) and 住宿, so character overlap alone
    hands the 经理 question to the 总监 row — the wrong number, confidently."""
    from app.rag.llm import _best_entry

    answer = _best_entry(TRAVEL_POLICY, "经理出差住宿标准是多少")
    assert "450 元/晚" in answer
    assert "600 元/晚" not in answer


def test_semicolon_enumeration_is_one_sentence() -> None:
    """分号是枚举分隔，不是句末。按分号切会把四档年假拆散，只答得回两档。"""
    from app.rag.llm import _best_entry

    text = (
        "第三章 年假制度\n"
        "累计工作满一年不满三年的，年假五天；满三年不满五年的，年假七天；"
        "满五年不满十年的，年假十天；满十年及以上的，年假十五天。\n"
    )
    answer = _best_entry(text, "年假有几天")
    for clause in ("五天", "七天", "十天", "十五天"):
        assert clause in answer


def test_chapter_heading_prefixes_the_answer() -> None:
    from app.rag.llm import _best_entry

    answer = _best_entry("第三章 年假制度\n累计工作满一年后，年假十五天。\n", "年假有几天")
    assert answer.startswith("第三章 年假制度：")


def test_docx_table_stays_between_its_paragraphs() -> None:
    """document.paragraphs + document.tables 两次分开取会把表格堆到文末，
    表格就丢了它所属的章节，"住宿标准"四个字匹配不上表格行。"""
    import io

    import docx

    from app.ingest import parse_upload

    document = docx.Document()
    document.add_paragraph("一、交通与住宿标准")
    document.add_paragraph("按下表执行。")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "职级"
    table.cell(0, 1).text = "住宿"
    table.cell(1, 0).text = "经理"
    table.cell(1, 1).text = "450 元/晚"
    document.add_paragraph("二、出差补贴")
    document.add_paragraph("每人每天一百元。")
    buf = io.BytesIO()
    document.save(buf)

    text = parse_upload("x.docx", buf.getvalue())
    assert text.index("一、交通") < text.index("450 元/晚") < text.index("二、出差补贴")
