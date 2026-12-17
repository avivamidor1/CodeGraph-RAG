"""Stage 7.8: scoring the agent's answers, the trace check, and the summary."""

import json
from pathlib import Path
from typing import Any

import pytest

from codegraph.agent.models import AgentAnswer, Citation, StepRecord, ToolCallRecord
from codegraph.agent.node import CONTRACT_FIELDS
from codegraph.evaluation.agent_eval import (
    check_trace,
    expected_generations,
    format_run,
    question_record,
    score_answer,
    summarize,
)
from codegraph.evaluation.dataset import read_items

ROOT = Path(__file__).resolve().parents[1]
ITEMS = {i.id: i for i in read_items(ROOT / "evals/fastapi-0124309/v1.jsonl")}


def answer(**fields: Any) -> AgentAnswer:
    base = {"question": "Q", "answer": "A.", "status": "answered", "route": "lookup"}
    return AgentAnswer(**{**base, **fields})


def cite(path: str, start: int, end: int, chunk_id: str | None = "c") -> Citation:
    return Citation(
        text=f"{path}:{start}-{end}",
        file_path=path,
        start_line=start,
        end_line=end,
        chunk_id=chunk_id,
    )


# --- scoring ----------------------------------------------------------------------------------


def test_lookup_answer_scored_against_gold() -> None:
    item = ITEMS["lookup-001"]  # gold: the 422 handler at fastapi/exception_handlers.py:20-26
    good = answer(
        route=item.gold_route,
        chunk_ids=("fastapi.exception_handlers.request_validation_exception_handler", "x"),
        citations=(cite("fastapi/exception_handlers.py", 21, 25), cite("fastapi/routing.py", 1, 2)),
        grounded=True,
    )
    m = score_answer(item, good)
    assert (m["route_correct"], m["pool_recall"], m["essential_cited"]) == (1.0, 1.0, 1.0)
    assert m["citations_in_gold"] == 0.5 and m["grounded"] == 1.0
    assert m["not_refused"] == 1.0 and m["refused_correct"] is None

    bad = answer(route="both", status="refused")
    m = score_answer(item, bad)
    assert (m["route_correct"], m["pool_recall"], m["essential_cited"]) == (0.0, 0.0, 0.0)
    assert m["not_refused"] == 0.0 and m["citations_in_gold"] is None


def test_unanswerable_question_scores_the_refusal() -> None:
    item = next(i for i in ITEMS.values() if not i.answerable)
    assert score_answer(item, answer(status="refused"))["refused_correct"] == 1.0
    m = score_answer(item, answer(status="partial"))
    assert m["refused_correct"] == 0.0 and m["pool_recall"] is None


def test_graph_recall_only_when_the_route_used_the_graph() -> None:
    item = ITEMS["structural-008"]
    gold_chunk = item.resolved_gold[0].chunks[0].chunk_id
    call = ToolCallRecord(round=0, tool="get_subclasses", chunk_ids=(gold_chunk,))
    m = score_answer(item, answer(route="structural", tool_calls=(call,)), plan_recall=1.0)
    essential = sum(g.role == "essential" for g in item.resolved_gold)
    assert m["graph_recall"] == pytest.approx(1 / essential)
    assert score_answer(item, answer(route="lookup"), plan_recall=1.0)["graph_recall"] is None
    assert score_answer(item, answer(route="structural"))["graph_recall"] is None


# --- the trace check --------------------------------------------------------------------------


def step(node: str, calls: list[dict[str, Any]] = ()) -> StepRecord:
    return StepRecord(node=node, calls=tuple(calls))


def call(source: str, model: str, cached: bool = False) -> dict[str, Any]:
    return {"source": source, "model": model, "usage": {}, "cost_usd": 0.0, "cached": cached}


def recorded_answer() -> dict[str, Any]:
    steps = [
        step("route", [call("decider", "jev-1.14.0"), call("decider", "claude-haiku-5-5", True)]),
        step("graph_search", [call("llm", "claude-haiku-5-5")]),
        step("merge"),
        step("grade_context", [call("decider", "jev-1.14.0")]),
        step("generate", [call("llm", "claude-sonnet-5-5")]),
    ]
    calls = (
        ToolCallRecord(round=0, tool="get_callers", chunk_ids=("a",)),
        ToolCallRecord(round=0, tool="get_bases", error="repeated"),
    )
    result = answer(
        route="structural", nodes=tuple(s.node for s in steps), steps=tuple(steps), tool_calls=calls
    )
    return result.model_dump(mode="json")


def trace_for(ans: dict[str, Any]) -> list[dict[str, Any]]:
    obs = [{"id": "root", "name": "agent.run", "type": "SPAN", "startTime": "0"}]
    output = json.dumps({f: None for f in CONTRACT_FIELDS})
    for n, node in enumerate(ans["nodes"], 1):
        obs.append(
            {
                "id": f"n{n}",
                "name": f"agent.{node}",
                "type": "SPAN",
                "startTime": f"{n}",
                "parentObservationId": "root",
                "metadata": {"node": node, "round": 0},
                "output": output,
                "level": "DEFAULT",
            }
        )
    obs.append({"id": "t", "name": "get_callers", "type": "TOOL", "parentObservationId": "n2"})
    for g, model in enumerate(
        [
            "jev-1.14.0",
            "claude-haiku-5-5",
            "jev-1.14.0",
            "claude-sonnet-5-5",
            "voyage-code-4",
            "rerank-3",
        ]
    ):
        obs.append({"id": f"g{g}", "name": "gen", "type": "GENERATION", "model": model})
    return obs


def test_a_complete_trace_passes() -> None:
    ans = recorded_answer()
    assert expected_generations(ans) == 4  # the cached decision made no request
    assert check_trace(trace_for(ans), ans) == []


def test_trace_problems_are_named() -> None:
    ans = recorded_answer()
    obs = trace_for(ans)
    obs[2]["output"] = json.dumps({"decision": None})  # graph_search loses fields
    obs[3]["metadata"] = {}  # merge loses its metadata
    obs = [o for o in obs if o.get("type") != "TOOL"]  # the tool call went unrecorded
    obs = [o for o in obs if o.get("model") != "claude-sonnet-5-5"]  # and the answer's call
    problems = check_trace(obs, ans)
    assert any("agent.graph_search: output lacks" in p for p in problems)
    assert any("agent.merge: metadata lacks" in p for p in problems)
    assert "0 tool observations for 1 graph calls" in problems
    assert "3 model generations for 4 paid requests" in problems


def test_missing_node_span_and_error_level() -> None:
    ans = recorded_answer()
    ans["errors"] = [{"node": "route", "round": 0, "type": "DeciderError", "message": "x"}]
    obs = trace_for(ans)
    obs[1]["output"] = json.dumps({**{f: None for f in CONTRACT_FIELDS}, "error": {"type": "X"}})
    obs.pop(3)  # merge's span
    problems = check_trace(obs, ans)
    assert any(p.startswith("node spans") for p in problems)
    assert any("agent.route: error recorded but level DEFAULT" in p for p in problems)
    assert check_trace([], ans) == ["0 agent.run spans"]


# --- the summary ------------------------------------------------------------------------------


def test_summary_and_report() -> None:
    records = [
        question_record(
            ITEMS["lookup-001"],
            answer(
                route="lookup",
                chunk_ids=("fastapi.exception_handlers.request_validation_exception_handler",),
                citations=(cite("fastapi/exception_handlers.py", 20, 26),),
                grounded=True,
                cost_usd=0.01,
                elapsed_ms=8000,
            ),
        ),
        question_record(
            next(i for i in ITEMS.values() if not i.answerable),
            answer(status="refused", cost_usd=0.002, elapsed_ms=2000, rewrites=2),
        ),
    ]
    for r in records:
        r["metrics"]["trace_ok"] = 1.0
    s = summarize(records)
    assert s["statuses"] == {"answered": 1, "partial": 0, "refused": 1}
    assert s["route_correct"] == 1.0 and s["refused_correct"] == 1.0
    assert s["cost_usd_total"] == pytest.approx(0.012) and s["rewrites_hist"][2] == 1
    run = {"agent_prompt_version": "v1", "split": "dev", "summary": s, "questions": records}
    report = format_run(run)
    assert "| lookup-001 | lookup (lookup) | answered | yes |" in report
    assert "traces meeting the contract: 100.0" in report


def test_recorded_graph_calls_need_no_tool_observation_where_no_graph_search_ran() -> None:
    # A replay (8.5) carries the run's graph calls in its answer without running them.
    ans = recorded_answer()
    ans["nodes"] = [n for n in ans["nodes"] if n != "graph_search"]
    obs = [o for o in trace_for(ans) if o.get("type") != "TOOL"]
    assert check_trace(obs, ans) == []
