"""Stage 8.7: the rewrite step checked offline on recorded rewrites (fakes, no API keys)."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from codegraph.evaluation.dataset import read_items
from codegraph.evaluation.rewrite_check import (
    added_groups,
    check_rewrites,
    format_check,
    grade_for,
    recorded_rewrites,
)

ROOT = Path(__file__).resolve().parents[1]
ITEMS = {i.id: i for i in read_items(ROOT / "evals/fastapi-0124309/v1.jsonl")}
QID = "multi_hop-008"  # essential: analyze_param#part1, params.Query, add_param_to_fields, ...
ANALYZE = "fastapi.dependencies.utils.analyze_param#part1"
ADD = "fastapi.dependencies.utils.add_param_to_fields"
QUERY_CLS = "fastapi.params.Query"
OTHER = "fastapi.routing.APIRoute"


def run(**answer: Any) -> dict[str, Any]:
    base = {
        "question": "How is q a query parameter?",
        "queries": ["How is q a query parameter?", "analyze_param query", "add_param_to_fields"],
        "grades": [
            {
                "round": 0,
                "pool": [ANALYZE, OTHER],
                "labels": {ANALYZE: "relevant", OTHER: "irrelevant"},
            },
            {"round": 1, "pool": [ANALYZE, ADD], "labels": {ANALYZE: "relevant", ADD: "partial"}},
            {"round": 2, "pool": [ANALYZE, ADD], "labels": {}},
        ],
        "steps": [
            {"node": "rewrite_query", "round": 0, "elapsed_ms": 2500},
            {"node": "rewrite_query", "round": 1, "elapsed_ms": 2000},
        ],
    }
    return {"questions": [{"id": QID, "answer": {**base, **answer}}]}


def test_the_recorded_rewrites_and_their_inputs() -> None:
    first, second = recorded_rewrites(run())
    assert (first.round, first.query, first.elapsed_s) == (0, "analyze_param query", 2.5)
    assert first.tried == ("How is q a query parameter?",)
    assert first.labels == ((ANALYZE, "relevant"), (OTHER, "irrelevant"))
    assert first.pool == (ANALYZE,)  # the irrelevant chunk was pruned before the search
    assert second.tried == ("How is q a query parameter?", "analyze_param query")
    grade = grade_for(second)
    assert [c.label for c in grade.chunks] == ["relevant", "partial"]
    assert grade.sufficient.sufficient is False
    # a rewrite that stopped (repeated) sent no query to the search
    stopped = run(queries=["How is q a query parameter?", "analyze_param query"])
    assert len(recorded_rewrites(stopped)) == 1
    with pytest.raises(ValueError, match=r"before 8\.1"):
        recorded_rewrites(run(grades=[{"round": 0}, {"round": 1}]))


def test_queries_are_scored_by_the_essential_groups_they_add() -> None:
    item = ITEMS[QID]
    assert added_groups(item, [ANALYZE], [ANALYZE, OTHER]) == 0
    assert added_groups(item, [ANALYZE], [ADD, QUERY_CLS]) == 2
    results = {"analyze_param query": [ADD], "add_param_to_fields": [], "short": [QUERY_CLS]}

    class Writer:
        def rewrite_query(self, question: str, grade: Any, tried: list[str]) -> Any:
            assert tried and grade.chunks
            return SimpleNamespace(
                query="short", entity=None, meta=SimpleNamespace(cost_usd=0.0001)
            )

    report = check_rewrites(
        recorded_rewrites(run()), {"low": Writer()}, lambda q: results[q], ITEMS
    )
    s = report["summary"]
    assert s["recorded"]["added_groups"] == 1 and s["recorded"]["rewrites_adding"] == 1
    assert s["low"]["added_groups"] == 2  # Query is in neither pool, so both rewrites add it
    assert s["recorded"]["elapsed_p50_s"] == 2.5
    text = format_check(report)
    assert "| recorded | 2 | 1 | 1 |" in text and "low        +1  short" in text
