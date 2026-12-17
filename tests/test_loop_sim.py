"""Stage 8.8: the loop's settings simulated on recorded rounds (no API keys)."""

from typing import Any

from codegraph.evaluation.loop_sim import (
    LoopSetting,
    combine,
    default_grid,
    format_settings,
    loop_spend,
    needed_replays,
    replay_index,
    replay_round,
    round_status,
    simulate,
)

R0 = {"a": "relevant", "b": "partial"}
R1 = {"a": "relevant", "b": "partial", "c": "relevant"}
R2 = {"a": "relevant", "b": "partial", "c": "relevant"}  # nothing newly relevant


def grade(round_: int, p: float, labels: dict[str, str]) -> dict[str, Any]:
    return {"round": round_, "p_sufficient": p, "labels": labels, "failed": False}


def step(node: str, round_: int, ms: float, cost: float = 0.0) -> dict[str, Any]:
    return {"node": node, "round": round_, "elapsed_ms": ms, "cost_usd": cost}


def record(qid: str = "q1", status: str = "partial", grades: Any = None) -> dict[str, Any]:
    grades = grades or [grade(0, 0.86, R0), grade(1, 0.88, R1), grade(2, 0.89, R2)]
    steps = [step("route", 0, 500)]
    for r in range(len(grades)):
        if r:
            steps.append(step("rewrite_query", r - 1, 2500, 0.0002))
        steps += [
            step("hybrid_search", r, 1000, 0.001),
            step("graph_search", r, 3000, 0.002),
            step("merge", r, 1),
            step("grade_context", r, 400, 0.0005),
        ]
    return {"id": qid, "answer": {"status": status, "grades": grades, "steps": steps}}


def test_where_each_setting_stops() -> None:
    q = record()
    assert simulate(q, LoopSetting()) == simulate(q, LoopSetting(0.90, 2))
    end = simulate(q, LoopSetting())
    assert (end.round, end.status, end.last) == (2, "partial", True)  # the run as it was
    assert simulate(q, LoopSetting(0.85)).round == 0  # 0.86 suffices at 0.85
    assert simulate(q, LoopSetting(0.85)).status == "answered"
    one = simulate(q, LoopSetting(max_rewrites=1))
    assert (one.round, one.status, one.last) == (1, "partial", False)
    # round 2 found nothing newly relevant, so the rule stops there; round 1 found c
    assert simulate(q, LoopSetting(stop_no_new_relevant=True)).round == 2
    stalled = record(grades=[grade(0, 0.8, R1), grade(1, 0.8, R2), grade(2, 0.8, R2)])
    assert simulate(stalled, LoopSetting(stop_no_new_relevant=True)).round == 1


def test_early_refusal_and_round_status() -> None:
    nothing = {"x": "partial", "y": "irrelevant"}
    q = record("u1", "refused", [grade(0, 0.4, nothing), grade(1, 0.3, nothing)])
    assert simulate(q, LoopSetting(early_refusal=0.5)).status == "refused"
    assert simulate(q, LoopSetting(early_refusal=0.5)).round == 0
    assert simulate(q, LoopSetting(early_refusal=0.3)).round == 1  # p 0.4 is not below 0.3
    assert round_status(grade(0, 0.95, R0), 0.9) == "answered"
    assert round_status(grade(0, 0.5, R0), 0.9) == "partial"
    assert round_status(grade(0, 0.5, nothing), 0.9) == "refused"
    assert round_status(grade(0, 0.5, {"x": "irrelevant"}), 0.9) == "refused"
    assert round_status({**grade(0, 0.1, {}), "failed": True}, 0.9) == "partial"


def test_needed_replays_once_per_answer() -> None:
    q = record()
    grid = [LoopSetting(0.80, 2), LoopSetting(0.85, 2), LoopSetting(0.90, 1)]
    need = needed_replays([q], grid)
    # 0.80 and 0.85 stop at round 0 answered: one replay, at the highest threshold giving it
    assert need == {(0, 0.85): ["q1"], (1, 0.9): ["q1"]}
    final = {"questions": [{"id": "q1", "answer": {"status": "partial"}}]}
    have = replay_index([(None, final)], [q])
    assert ("q1", 2, "partial") in have
    assert needed_replays([q], [LoopSetting()], have=have) == {}
    assert replay_round("replay-haiku-trim-agent-v2-dev-round1-t0.85") == 1
    assert replay_round("replay-haiku-trim-agent-v2-dev") is None


def test_the_loop_saved_and_the_combined_outcome() -> None:
    q = record()
    assert loop_spend(q, 2) == (0.0, 0.0)
    cost, seconds = loop_spend(q, 1)  # round 2: a rewrite, the slower search, merge, grade
    assert round(cost, 6) == 0.0037 and round(seconds, 3) == 5.901
    assert loop_spend(q, 0)[1] == 2 * seconds
    answers = {
        ("q1", 1, "partial"): {
            "metrics": {"correctness": 1.0, "pool_recall": 0.5},
            "answer": {"cost_usd": 0.002},
        },
        ("q1", 2, "partial"): {
            "metrics": {"correctness": 0.5, "pool_recall": 0.5},
            "answer": {"cost_usd": 0.003},
        },
    }
    refused = record("u1", "refused", [grade(0, 0.4, {"x": "partial"})])
    result = combine(
        [q, refused],
        LoopSetting(max_rewrites=1, early_refusal=0.5),
        answers,
        {"q1": True, "u1": False},
    )
    rows = {r["id"]: r for r in result["rows"]}
    assert rows["q1"]["correctness"] == 1.0 and rows["q1"]["rewrites"] == 1
    assert rows["u1"]["correctness"] == 1.0 and rows["u1"]["status"] == "refused"
    s = result["summary"]
    assert s["correctness"] == 1.0 and s["statuses"] == {"answered": 0, "partial": 1, "refused": 1}
    assert "| t0.90-rw1-refuse0.50 | 100.0 |" in format_settings([result])
    assert len(default_grid()) == 30
