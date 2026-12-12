"""Stage 8.2: the answer judges.

Scoring, the key points file and the run-level flow use a scripted judge model. The real
model (``JudgeModel``) is tested on recorded responses from
``tests/fixtures/judge/recorded-v1.json``; to record them again (after a prompt or request
change), run with an Anthropic key:

    CODEGRAPH_RECORD_JUDGE=1 uv run pytest tests/test_judge.py
"""

import json
import os
from pathlib import Path
from typing import Any

import anthropic
import pytest

from codegraph.config import Settings
from codegraph.decider import Prices
from codegraph.evaluation.agent_eval import METRICS, format_run, summarize
from codegraph.evaluation.dataset import read_items
from codegraph.evaluation.judge import (
    CitationVerdict,
    CorrectnessOutput,
    FaithfulnessOutput,
    Judge,
    JudgeError,
    JudgeModel,
    KeyPoint,
    KeyPoints,
    KeyPointsOutput,
    PointItem,
    PointVerdict,
    RepoLines,
    SentenceItem,
    answer_sentences,
    citation_metrics,
    judge_record,
    judge_run,
    points_problems,
    propose_points,
    read_points,
    reference_sha256,
    score_correctness,
    score_faithfulness,
    score_id,
    write_points,
)
from codegraph.retrieval.cache import BytesCache
from tests.decider_support import RecordingLangfuse, Recordings

ROOT = Path(__file__).resolve().parents[1]
ITEMS = {i.id: i for i in read_items(ROOT / "evals/fastapi-0124309/v1.jsonl")}
ITEM = ITEMS["lookup-001"]  # gold: fastapi/exception_handlers.py:20-26
UNANSWERABLE = ITEMS["lookup-019"]

E = KeyPoint(role="essential", text="It answers with status 422.")
E2 = KeyPoint(role="essential", text='The body is {"detail": [...]}.')
S = KeyPoint(role="supporting", text="The errors are made JSON-safe with jsonable_encoder.")


def points_for(item: Any, *points: KeyPoint, reviewed: bool = True) -> KeyPoints:
    return KeyPoints(
        reference_sha256=reference_sha256(item),
        source="test",
        reviewed_by="claude" if reviewed else None,
        points=points or (E, E2, S),
    )


@pytest.fixture
def repo(tmp_path: Path) -> RepoLines:
    target = tmp_path / "fastapi" / "exception_handlers.py"
    target.parent.mkdir(parents=True)
    target.write_text("\n".join(f"line {n}" for n in range(1, 31)) + "\n")
    return RepoLines(tmp_path)


# --- scoring ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("verdicts", "errors", "score", "label"),
    [
        (["covered", "covered", "missing"], [], 1.0, "correct"),
        (["covered", "covered", "covered"], ["a wrong claim"], 1.0, "partly_correct"),
        (["covered", "missing", "covered"], [], 0.5, "partly_correct"),
        (["covered", "contradicted", "covered"], [], 0.5, "incorrect"),
        (["missing", "missing", "covered"], [], 0.0, "incorrect"),
        (["covered", "covered", "contradicted"], [], 1.0, "partly_correct"),
    ],
)
def test_correctness_label_from_the_essential_points(verdicts, errors, score, label) -> None:  # type: ignore[no-untyped-def]
    out = score_correctness((E, E2, S), verdicts, errors)
    assert (out["score"], out["label"]) == (score, label)


def test_faithfulness_scores_claims_and_citations() -> None:
    rows = [
        {"text": "a", "claim": True, "verdict": "supported", "shows": [True, False]},
        {"text": "b", "claim": True, "verdict": "partly", "shows": []},
        {"text": "c", "claim": False, "verdict": "supported", "shows": []},
    ]
    out = score_faithfulness(rows)
    assert out["score"] == 0.75 and out["faithful"] == 1.0  # partly is not unsupported
    assert out["citation_support"] == 0.5 and out["claims_cited"] == 0.5
    rows[1]["verdict"] = "unsupported"
    assert score_faithfulness(rows)["faithful"] == 0.0
    assert score_faithfulness([])["score"] is None


def test_citation_overlap_with_the_reference_lines() -> None:
    cites = [
        {"file_path": "fastapi/exception_handlers.py", "start_line": 25, "end_line": 30},
        {"file_path": "fastapi/exception_handlers.py", "start_line": 1, "end_line": 5},
        {"file_path": "fastapi/routing.py", "start_line": 20, "end_line": 26},
    ]
    out = citation_metrics(ITEM, cites)
    assert out["gold_overlap"] == pytest.approx(1 / 3)
    assert out["width_p50"] == 6 and out["count"] == 3
    assert citation_metrics(ITEM, [])["gold_overlap"] is None


def test_sentences_share_numbered_citations_and_leave_out_absences(repo: RepoLines) -> None:
    answer = (
        "It answers with 422 and the errors as detail. "
        "The handler returns a JSONResponse (fastapi/exception_handlers.py:20-26). "
        "It encodes them first (fastapi/exception_handlers.py:20-26; fastapi/missing.py:3). "
        "Not found in the context: the WebSocket case."
    )
    evidence = answer_sentences(answer, repo)
    assert [c.ref for c in evidence.cited] == [
        "fastapi/exception_handlers.py:20-26",
        "fastapi/missing.py:3",
    ]
    assert [s.citations for s in evidence.sentences] == [(), (0,), (0, 1)]
    assert evidence.absences == ["Not found in the context: the WebSocket case."]
    assert evidence.cited[0].excerpt.splitlines()[0] == "   20 | line 20"
    assert evidence.cited[1].excerpt == "(file not found)"


def test_long_citations_are_cut_and_say_so(repo: RepoLines, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr("codegraph.evaluation.judge.MAX_EXCERPT_LINES", 3)
    text = repo.excerpt("fastapi/exception_handlers.py", 10, 30)
    assert text.splitlines()[-1].endswith("(18 more lines not shown)")
    assert len(text.splitlines()) == 4
    assert repo.excerpt("fastapi/exception_handlers.py", 99, 100).startswith("(the file has")


# --- the key points file ----------------------------------------------------------------------


def test_points_file_round_trip_and_problems(tmp_path: Path) -> None:
    path = tmp_path / "judge" / "key-points-v1.yaml"
    points = {ITEM.id: points_for(ITEM), UNANSWERABLE.id: points_for(UNANSWERABLE, E)}
    write_points(path, points, [UNANSWERABLE.id, ITEM.id])
    assert path.read_text().startswith("# Key points")
    back = read_points(path)
    assert list(back) == [UNANSWERABLE.id, ITEM.id] and back == points
    assert points_problems([ITEM, UNANSWERABLE], back) == []

    stale = {ITEM.id: back[ITEM.id].model_copy(update={"reference_sha256": "x"})}
    unreviewed = {ITEM.id: points_for(ITEM, reviewed=False)}
    no_essential = {ITEM.id: points_for(ITEM, S)}
    assert points_problems([ITEM], {}) == ["lookup-001: no key points"]
    assert "stale" in points_problems([ITEM], stale)[0]
    assert "not reviewed" in points_problems([ITEM], unreviewed)[0]
    assert points_problems([ITEM], unreviewed, need_review=False) == []
    assert "no essential" in points_problems([ITEM], no_essential)[0]


# --- the judge on a scripted model ------------------------------------------------------------


class ScriptedModel:
    """Answers each request with what the test scripts, and records it traced like the real
    model: one generation per request, with a reported model and usage."""

    name = "judge"
    model = "scripted-judge"
    cache_identity = "scripted-judge|v1"

    def __init__(self, **outputs: Any) -> None:
        self.outputs = outputs
        self.requests: list[tuple[str, dict[str, Any]]] = []

    def ask(self, calls, method, system, user, output):  # type: ignore[no-untyped-def]
        self.requests.append((method, json.loads(user)))
        with calls.generation(f"judge.{method}", model=self.model, input={"user": user}) as gen:
            result = self.outputs[method]
            if isinstance(result, Exception):
                raise result
            gen.record(
                model="scripted-judge-1",
                usage={"input": 1000, "output": 100},
                output=result.model_dump(),
                request_id="req",
            )
        return result


PRICES = Prices({"scripted-judge-1": {"input": 1.0, "output": 5.0}})
CORRECT = CorrectnessOutput(
    points=[
        PointVerdict(index=0, verdict="covered", evidence="422"),
        PointVerdict(index=1, verdict="covered", evidence="detail"),
        PointVerdict(index=2, verdict="missing", evidence=""),
    ],
    errors=[],
)


def faithful_for(sentences: int, own: list[list[int]]) -> FaithfulnessOutput:
    return FaithfulnessOutput(
        sentences=[
            SentenceItem(
                index=i,
                claim=True,
                verdict="supported",
                citations=[CitationVerdict(index=j, shows=True) for j in own[i]],
                reason="",
            )
            for i in range(sentences)
        ]
    )


ANSWER = (
    "It sends 422 with the errors as detail. "
    "The handler builds that JSONResponse (fastapi/exception_handlers.py:20-26)."
)


def record(answer: str = ANSWER, status: str = "answered", item: Any = ITEM) -> dict[str, Any]:
    """One question of an agent run file, with the fields the judge and the summary read."""
    citations = []
    if status != "refused":
        citations = [
            {
                "file_path": "fastapi/exception_handlers.py",
                "start_line": 20,
                "end_line": 26,
                "chunk_id": "c",
            }
        ]
    return {
        "id": item.id,
        "category": item.category,
        "answerable": item.answerable,
        "gold_route": item.gold_route,
        "plan_recall": None,
        "metrics": {
            **dict.fromkeys(METRICS),
            "route_correct": 1.0,
            "cost_usd": 0.01,
            "elapsed_s": 1.0,
        },
        "answer": {
            "answer": answer,
            "status": status,
            "route": item.gold_route,
            "grounded": True,
            "trace_id": "agent-trace-" + item.id,
            "citations": citations,
            "elapsed_ms": 1000,
            "cost_usd": 0.01,
            "rewrites": 0,
            "revised": False,
            "tool_calls": [],
            "errors": [],
        },
    }


def test_judge_record_scores_an_answer(repo: RepoLines) -> None:
    model = ScriptedModel(correctness=CORRECT, faithfulness=faithful_for(2, [[], [0]]))
    judge = Judge(model, prices=PRICES)
    out = judge_record(record(), ITEM, points_for(ITEM), judge, repo)
    assert out["errors"] == []
    assert out["metrics"] == {
        "correctness": 1.0,
        "correct": 1.0,
        "faithfulness": 1.0,
        "faithful": 1.0,
        "citation_support": 1.0,
        "claims_cited": 0.5,
        "citation_gold_overlap": 1.0,
    }
    assert out["correctness"]["by"] == "judge"
    method, payload = model.requests[1]
    assert method == "faithfulness" and payload["sentences"][1]["citations"] == [0]
    assert payload["cited_lines"][0]["lines"].startswith("   20 | line 20")
    assert judge.spend.calls == 2 and judge.spend.cost_usd == pytest.approx(2 * 0.0015)


def test_refusals_are_scored_by_rule_without_a_call(repo: RepoLines) -> None:
    model = ScriptedModel()
    judge = Judge(model)
    refused = judge_record(record("No.", "refused"), ITEM, points_for(ITEM), judge, repo)
    assert refused["correctness"]["label"] == "incorrect" and refused["metrics"]["correct"] == 0
    assert refused["faithfulness"] is None and refused["metrics"]["faithfulness"] is None
    right = judge_record(
        record("No.", "refused", UNANSWERABLE),
        UNANSWERABLE,
        points_for(UNANSWERABLE, E),
        judge,
        repo,
    )
    assert right["correctness"]["label"] == "correct" and right["correctness"]["by"] == "rule"
    assert model.requests == []


def test_a_malformed_judgment_is_an_error_not_a_score(repo: RepoLines) -> None:
    short = CorrectnessOutput(points=CORRECT.points[:2], errors=[])
    wrong_cites = faithful_for(2, [[0], [0]])  # the first sentence cites nothing
    out = judge_record(
        record(),
        ITEM,
        points_for(ITEM),
        Judge(ScriptedModel(correctness=short, faithfulness=wrong_cites)),
        repo,
    )
    assert out["metrics"]["correctness"] is None and out["metrics"]["faithfulness"] is None
    assert [e.split(":")[0] for e in out["errors"]] == ["correctness", "faithfulness"]
    failing = ScriptedModel(correctness=JudgeError("boom"), faithfulness=faithful_for(2, [[], [0]]))
    out = judge_record(record(), ITEM, points_for(ITEM), Judge(failing), repo)
    assert out["errors"] == ["correctness: boom"] and out["metrics"]["faithfulness"] == 1.0


def test_judgments_are_cached_by_input_and_prompt(tmp_path: Path, repo: RepoLines) -> None:
    cache = BytesCache(tmp_path / "judge.sqlite")
    model = ScriptedModel(correctness=CORRECT, faithfulness=faithful_for(2, [[], [0]]))
    first = Judge(model, cache=cache, prices=PRICES)
    judge_record(record(), ITEM, points_for(ITEM), first, repo)
    again = Judge(model, cache=cache, prices=PRICES)
    judge_record(record(), ITEM, points_for(ITEM), again, repo)
    assert len(model.requests) == 2  # the second judge asked nothing
    assert again.spend.cached == 2 and again.spend.cost_usd == pytest.approx(first.spend.cost_usd)
    judge_record(record(ANSWER + " More."), ITEM, points_for(ITEM), again, repo)
    assert len(model.requests) == 4  # a different answer is a different request


class ScoringLangfuse(RecordingLangfuse):
    def __init__(self) -> None:
        super().__init__()
        self.scores: list[dict[str, Any]] = []

    def create_score(self, **fields: Any) -> None:
        self.scores.append(fields)


def test_judge_run_fills_the_run_and_sends_scores(repo: RepoLines) -> None:
    langfuse = ScoringLangfuse()
    model = ScriptedModel(correctness=CORRECT, faithfulness=faithful_for(2, [[], [0]]))
    run = {
        "created_at": "2026-12-10T12:36:12+00:00",
        "questions": [record(), record("No.", "refused", UNANSWERABLE)],
    }
    points = {ITEM.id: points_for(ITEM), UNANSWERABLE.id: points_for(UNANSWERABLE, E)}
    summary = judge_run(run, ITEMS, points, Judge(model, langfuse=langfuse), repo)
    assert summary["failed"] == [] and summary["calls"] == 2 and run["judge"] is summary
    first = run["questions"][0]
    assert first["metrics"]["route_correct"] == 1.0 and first["metrics"]["correctness"] == 1.0
    assert set(first["judge"]) == {"correctness", "faithfulness", "citations", "errors"}
    names = [s["name"] for s in langfuse.scores if s["trace_id"] == "agent-trace-lookup-001"]
    assert names == [
        "correctness",
        "correct",
        "faithfulness",
        "faithful",
        "citation_support",
        "claims_cited",
        "citation_gold_overlap",
        "correct_label",
    ]
    label = langfuse.scores[names.index("correct_label")]
    assert label["data_type"] == "CATEGORICAL" and label["value"] == "correct"
    assert label["score_id"] == score_id("agent-trace-lookup-001", "correct_label")
    # The refusal sends only what it has: correctness, correct and the label.
    refusal = [s["name"] for s in langfuse.scores if s["trace_id"] == "agent-trace-lookup-019"]
    assert refusal == ["correctness", "correct", "correct_label"]
    spans = langfuse.named("judge.answer")
    assert len(spans) == 2 and langfuse.named("judge.correctness")[0]["parent"] == "judge.answer"
    # lookup-001 answered correctly, and lookup-019 (unanswerable) refused: both correct.
    assert summarize(run["questions"])["by_category"]["lookup"]["correct"] == 1.0


def test_score_ids_are_stable_per_trace_and_name() -> None:
    assert score_id("t", "correctness") == score_id("t", "correctness")
    assert score_id("t", "correctness") != score_id("t", "faithfulness")
    assert len(score_id("t", "x")) == 32


def test_propose_points_keeps_current_reviewed_entries() -> None:
    proposed = KeyPointsOutput(points=[PointItem(text=" It is 422. ", role="essential")])
    model = ScriptedModel(key_points=proposed)
    kept = points_for(ITEM)
    out = propose_points([ITEM, UNANSWERABLE], {ITEM.id: kept}, Judge(model))
    assert out[ITEM.id] is kept and len(model.requests) == 1
    new = out[UNANSWERABLE.id]
    assert new.reviewed_by is None and new.points == (
        KeyPoint(role="essential", text="It is 422."),
    )
    redone = propose_points([ITEM], {ITEM.id: kept}, Judge(model), redo={ITEM.id})
    assert redone[ITEM.id].reviewed_by is None


def test_format_run_shows_the_judged_scores() -> None:
    q = record()
    q["metrics"].update(
        correctness=0.5,
        correct=0.0,
        faithfulness=1.0,
        faithful=1.0,
        citation_support=1.0,
        claims_cited=1.0,
        citation_gold_overlap=0.5,
    )
    run = {"agent_prompt_version": "v2", "split": "dev", "questions": [q]}
    run["summary"] = summarize([q])
    text = format_run(run)
    assert "judged: correctness 50.0, correct 0.0" in text
    assert "| lookup | 1 | 50.0 | 0.0 | 100.0 | 100.0 | 100.0 | 100.0 | 50.0 |" in text


# --- the real model on recorded responses -----------------------------------------------------

RECORDINGS = Path(__file__).parent / "fixtures" / "judge" / "recorded-v1.json"
RECORD = os.environ.get("CODEGRAPH_RECORD_JUDGE") == "1"


@pytest.fixture(scope="module")
def recordings():  # type: ignore[no-untyped-def]
    store = Recordings(
        RECORDINGS, record=RECORD, how="record with CODEGRAPH_RECORD_JUDGE=1 and an Anthropic key"
    )
    yield store
    store.save()


def real_model(recordings: Recordings) -> JudgeModel:
    import httpx2

    key = Settings().anthropic_api_key if RECORD else None
    client = anthropic.Anthropic(
        api_key=key.get_secret_value() if key else "test-key",
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(recordings.handle)),
        max_retries=0,
    )
    return JudgeModel(client, "claude-haiku-5-5")


HAIKU = Prices(
    {
        "claude-haiku-5-5": {
            "input": 0.10,
            "output": 0.50,
            "cache_read_input_tokens": 0.01,
            "cache_creation_input_tokens": 0.125,
        }
    }
)


def test_real_judge_grades_and_traces_on_recorded_responses(
    recordings: Recordings, repo: RepoLines
) -> None:
    langfuse = RecordingLangfuse()
    judge = Judge(real_model(recordings), langfuse=langfuse, prices=HAIKU)
    wrong = (
        "It answers with status 400 and a plain-text body. "
        "The handler returns that response (fastapi/exception_handlers.py:20-26)."
    )
    good = judge_record(record(), ITEM, points_for(ITEM), judge, repo)
    bad = judge_record(record(wrong), ITEM, points_for(ITEM), judge, repo)
    assert good["errors"] == [] and bad["errors"] == []
    assert good["correctness"]["label"] == "correct"
    assert bad["correctness"]["label"] == "incorrect"
    assert "contradicted" in [p["verdict"] for p in bad["correctness"]["points"]]
    # The fake file's lines ("line 20", ...) show nothing the answers claim.
    assert good["metrics"]["faithfulness"] < 1.0
    generations = langfuse.of_type("generation")
    assert {g["name"] for g in generations} == {"judge.correctness", "judge.faithfulness"}
    assert all(g["model"].startswith("claude-haiku") for g in generations)
    assert judge.spend.cost_usd > 0 and judge.spend.unpriced == 0


def test_real_judge_proposes_key_points_on_a_recorded_response(recordings: Recordings) -> None:
    out = Judge(real_model(recordings), prices=HAIKU).key_points(ITEM)
    assert any(p.role == "essential" and "422" in p.text for p in out.points)
