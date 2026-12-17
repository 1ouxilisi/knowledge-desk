"""The hand-written retrieval evaluation sets must stay independent and complete."""

from __future__ import annotations

import json
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"


def _load(name: str):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def test_retrieval_eval_sets_cover_all_entries_without_overlap() -> None:
    primary = _load("eval_set.json")
    holdout = _load("eval_set_holdout.json")
    assert len(primary) == 20 and len(holdout) == 20
    for cases in (primary, holdout):
        assert [case["expect_id"] for case in cases] == list(range(1, 21))
        queries = [case["query"].strip() for case in cases]
        assert all(queries)
        assert len(set(queries)) == len(queries)
    primary_queries = {case["query"].strip() for case in primary}
    holdout_queries = {case["query"].strip() for case in holdout}
    assert primary_queries.isdisjoint(holdout_queries)
