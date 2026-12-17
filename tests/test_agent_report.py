"""Stage 8.1: the agent run report, filling old runs from traces, and comparing two runs."""

from pathlib import Path
from typing import Any

import pytest

from codegraph.evaluation.agent_report import (
    UNGRADED,
    agent_report,
    backfill_from_traces,
    compare_agent_runs,
    format_comparison,
    format_noise,
    format_report,
    format_table,
    needs_backfill,
    repeat_noise,
    rounds_from_observations,
    run_row,
)
from codegraph.evaluation.dataset import read_items

ROOT = Path(__file__).resolve().parents[1]
ITEMS = {i.id: i for i in read_items(ROOT / "evals/fastapi-0124309/v1.jsonl")}

# explanation-002's two essential groups.
CALL = "fastapi.security.oauth2.OAuth2PasswordBearer.__call__"
ERROR = "fastapi.security.oauth2.OAuth2.make_not_authenticated_error"


def step(node: str, ms: float, cost: float = 0.0, model: str | None = None) -> dict[str, Any]:
    calls = []
    if model:
        calls = [{"source": "llm", "model": model, "usage": {"input": 100}, "cost_usd": cost}]
    return {
        "node": node,
        "round": 0,
        "elapsed_ms": ms,
        "usage": {},
        "cost_usd": cost,
        "calls": calls,
        "error": False,
    }


def question(
    qid: str = "explanation-002",
    *,
    category: str = "explanation",
    route: str = "lookup",
    gold_route: str = "lookup",
    confidence: float = 0.9,
    status: str = "answered",
    grades: list[dict[str, Any]] | None = None,
    chunk_ids: tuple[str, ...] = (CALL, ERROR, "t"),
    cited: tuple[str, ...] = (CALL,),
    metrics: dict[str, Any] | None = None,
    cost: float = 0.02,
    tool_calls: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if grades is None:
        grades = [
            {
                "round": 0,
                "p_sufficient": 0.86,
                "pool": [CALL, "t"],
                "labels": {CALL: "relevant", "t": "partial"},
            },
            {
                "round": 1,
                "p_sufficient": 0.92,
                "pool": [CALL, ERROR, "t"],
                "labels": {CALL: "relevant", ERROR: "relevant", "t": "partial"},
            },
        ]
    return {
        "id": qid,
        "category": category,
        "answerable": ITEMS[qid].answerable,
        "gold_route": gold_route,
        "metrics": {
            "pool_recall": 1.0,
            "route_correct": float(route == gold_route),
            "cost_usd": cost,
            **(metrics or {}),
        },
        "answer": {
            "status": status,
            "route": route,
            "route_reason": "decided",
            "route_confidence": confidence,
            "rewrites": max(len(grades) - 1, 0),
            "chunk_ids": list(chunk_ids),
            "citations": [{"chunk_id": c} for c in cited] + [{"chunk_id": None}],
            "context_tokens": 400,
            "cost_usd": cost,
            "elapsed_ms": 8000.0,
            "tool_calls": tool_calls or [],
            "grades": grades,
            "steps": [
                step("route", 200),
                step("rewrite_query", 2500, 0.001, "claude-haiku-5-5"),
                step("generate", 4000, cost - 0.001, "claude-sonnet-5-5"),
            ],
            "trace_id": "t-" + qid,
        },
    }


def run(*questions: dict[str, Any], split: str = "dev") -> dict[str, Any]:
    return {
        "split": split,
        "agent_prompt_version": "v2",
        "created_at": "now",
        "cache": False,
        "questions": list(questions),
    }


CHUNKS = {CALL: (100, "library"), ERROR: (50, "library"), "t": (300, "test")}


# --- filling old runs from traces -------------------------------------------------------------


def span(name: str, start: str, output: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, "startTime": start, "output": output}


TRACE = [
    span("agent.grade_context", "2", {"decision": {"grades": {"a": "relevant", "b": "partial"}}}),
    span("agent.merge", "1", {"chunk_ids": ["a", "b"]}),
    span("agent.merge", "3", {"chunk_ids": ["a", "b", "c"]}),
    span("agent.grade_context", "4", {"decision": {"grades": {"a": "relevant", "c": "partial"}}}),
    span("agent.generate", "5", {"decision": {"context_tokens": 123}}),
]


def test_rounds_read_from_the_merge_and_grade_spans_in_time_order() -> None:
    found = rounds_from_observations(TRACE)
    assert found["grades"] == [
        {"pool": ["a", "b"], "labels": {"a": "relevant", "b": "partial"}},
        {"pool": ["a", "b", "c"], "labels": {"a": "relevant", "c": "partial"}},
    ]
    assert found["context_tokens"] == 123


def test_backfill_fills_only_what_is_missing_and_skips_mismatched_traces() -> None:
    old = question(grades=[{"round": 0}, {"round": 1}])
    del old["answer"]["context_tokens"]
    short = question("lookup-001", category="lookup", grades=[{"round": 0}])
    r = run(old, short)
    assert needs_backfill(r)
    assert backfill_from_traces(r, lambda trace_id: TRACE) == 1  # short's trace has 2 rounds
    filled = r["questions"][0]["answer"]
    assert filled["grades"][1]["pool"] == ["a", "b", "c"]
    assert filled["context_tokens"] == 123
    assert "labels" not in r["questions"][1]["answer"]["grades"][0]


# --- the report -------------------------------------------------------------------------------


def test_report_splits_the_context_by_label_and_kind_against_what_was_cited() -> None:
    report = agent_report(run(question()), ITEMS, CHUNKS)
    ctx = report["context"]
    assert ctx["chunk_tokens"] == 450 and ctx["cited_tokens"] == 100
    assert ctx["cited_share"] == pytest.approx(100 / 450)
    assert ctx["by_label"]["partial"] == {"chunks": 1, "tokens": 300}
    assert ctx["by_label"]["relevant"] == {
        "chunks": 2,
        "tokens": 150,
        "cited_chunks": 1,
        "cited_tokens": 100,
    }
    assert ctx["by_source_kind"]["test"]["tokens"] == 300
    assert ctx["essential_chunk_labels"] == {"relevant": 2}


def test_report_counts_rewrites_that_found_or_lost_evidence() -> None:
    lost = question(
        grades=[
            {"round": 0, "p_sufficient": 0.7, "pool": [CALL], "labels": {CALL: "relevant"}},
            {"round": 1, "p_sufficient": 0.8, "pool": [CALL, ERROR], "labels": {}},
            {"round": 2, "p_sufficient": 0.8, "pool": [ERROR], "labels": {ERROR: "relevant"}},
        ],
        status="partial",
        chunk_ids=(ERROR,),
        metrics={"pool_recall": 0.5},
    )
    loop = agent_report(run(question(), lost), ITEMS, CHUNKS)["loop"]
    assert loop["rewrites"] == 3
    assert loop["rewrites_adding_essential"] == {1: 2} and loop["rounds_losing_essential"] == {2: 1}
    first, second = loop["questions"]
    assert first["essential_recall_by_round"] == [0.5, 1.0]
    assert second["essential_recall_by_round"] == [0.5, 1.0, 0.5]
    assert not first["complete_but_not_answered"] and not second["answered_without_evidence"]


def test_unlabelled_final_chunks_are_counted_as_ungraded() -> None:
    q = question(grades=[{"round": 0, "p_sufficient": None, "pool": [CALL], "labels": {}}])
    assert UNGRADED in agent_report(run(q), ITEMS, CHUNKS)["context"]["by_label"]


def test_route_fallback_what_if_from_recorded_confidences() -> None:
    wrong = question("multi_hop-003", category="multi_hop", gold_route="both", confidence=0.37)
    shaky = question("lookup-001", category="lookup", confidence=0.55)
    sure = question("explanation-002", confidence=0.95)
    routing = agent_report(run(wrong, shaky, sure), ITEMS, CHUNKS)["routing"]
    assert [m["id"] for m in routing["misroutes"]] == ["multi_hop-003"]
    assert routing["fallback"]["0.5"] == {
        "misroutes_covered": ["multi_hop-003"],
        "correct_moved": [],
    }
    assert routing["fallback"]["0.6"]["correct_moved"] == ["lookup-001"]


def test_report_sums_cost_and_time_by_model_and_node_and_formats() -> None:
    graph_call = {
        "tool": "get_callees",
        "arguments": {"name": "x"},
        "chunk_ids": ["a", "b"],
        "outline": "x" * 400,
        "error": None,
    }
    repeat = {"tool": "get_callees", "arguments": {}, "chunk_ids": [], "error": "repeated"}
    report = agent_report(
        run(
            question(cost=0.02),
            question("lookup-001", category="lookup", cost=0.04, tool_calls=[graph_call, repeat]),
        ),
        ITEMS,
        CHUNKS,
    )
    cost, time_, graph = report["cost"], report["time"], report["graph"]
    assert cost["total_usd"] == pytest.approx(0.06) and cost["per_1000_usd"] == pytest.approx(30)
    assert cost["by_model"]["claude-sonnet-5-5"]["cost_usd"] == pytest.approx(0.058)
    assert next(iter(cost["by_node"])) == "generate"
    assert time_["by_node"]["generate"]["share"] == pytest.approx(8 / 13.4)
    assert (graph["ran"], graph["repeated"], graph["outline_tokens_max"]) == (1, 1, 100)
    text = format_report(report)
    assert "| claude-sonnet-5-5 |" in text and "## The loop" in text


# --- two runs compared ------------------------------------------------------------------------


def test_compare_pairs_questions_and_skips_metrics_either_run_lacks() -> None:
    a = run(
        question(metrics={"essential_cited": 0.5}, cost=0.04),
        question("lookup-019", category="lookup", metrics={"pool_recall": None}),
    )
    b = run(
        question(metrics={"essential_cited": 1.0}, cost=0.02),
        question("lookup-019", category="lookup", metrics={"pool_recall": None}),
    )
    comparison = compare_agent_runs(a, b)
    overall = comparison["slices"]["all"]["metrics"]
    assert overall["essential_cited"]["diff"] == pytest.approx(0.5)
    assert overall["essential_cited"]["n"] == 1 and overall["pool_recall"]["n"] == 1
    assert overall["cost_usd"]["diff"] == pytest.approx(-0.01)
    assert set(comparison["slices"]) == {"all", "explanation", "lookup"}
    assert comparison["b"]["per_1000_usd"] == pytest.approx(20)
    assert list(overall)[-1] == "cost_usd"  # amounts after the fractions
    text = format_comparison(comparison, "a", "b")
    assert "$40.00/1k" in text and "| generate |" in text


def test_compare_refuses_different_splits_or_questions() -> None:
    with pytest.raises(ValueError, match="same split"):
        compare_agent_runs(run(question()), run(question(), split="test"))
    with pytest.raises(ValueError, match="different questions"):
        compare_agent_runs(run(question()), run(question("lookup-001", category="lookup")))


# --- many runs, and repeats (8.4) -------------------------------------------------------------


def judged(q: dict[str, Any], label: str, correctness: float) -> dict[str, Any]:
    q["metrics"]["correctness"] = correctness
    q["judge"] = {"correctness": {"label": label}}
    return q


def test_run_rows_make_one_table_with_categories() -> None:
    r = run(
        judged(question(cost=0.02), "correct", 1.0),
        judged(question("lookup-001", category="lookup", cost=0.04), "incorrect", 0.0),
    )
    row = run_row("agent-x", r)
    assert row["correctness"] == 0.5 and row["by_category"] == {"explanation": 1.0, "lookup": 0.0}
    assert row["per_1000_usd"] == pytest.approx(30)
    text = format_table([row])
    assert text.splitlines()[0].endswith("explanation corr. | lookup corr. |")
    assert "| agent-x | 2 | 50.0 |" in text and "%" not in text


def test_repeat_noise_spreads_and_label_changes() -> None:
    a = run(
        judged(question(cost=0.02), "correct", 1.0),
        judged(question("lookup-001", category="lookup"), "correct", 1.0),
    )
    b = run(
        judged(question(cost=0.04), "correct", 1.0),
        judged(question("lookup-001", category="lookup"), "partly_correct", 0.5),
    )
    noise = repeat_noise({"r1": a, "r2": b})
    assert noise["metrics"]["correctness"]["spread"] == pytest.approx(0.25)
    assert noise["metrics"]["cost_usd"]["spread"] == pytest.approx(0.01)
    assert noise["label_differs"] == 0.5 and noise["questions_with_label_change"] == ["lookup-001"]
    assert "Correctness label differs between repeats on 50.0%" in format_noise(noise)
    with pytest.raises(ValueError):
        repeat_noise({"r1": a})
