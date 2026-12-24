"""Eval 2: judge-v2's checks and scores, on the real answers the external review named.

The marks are scripted: these tests fix what code does with a judge's reply. Whether a model
marks these answers well is measured against hand grades, not here."""

import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from codegraph.agent.prompts import REFUSAL
from codegraph.config import Settings
from codegraph.decider import Prices
from codegraph.evaluation import judge as jd
from codegraph.evaluation import judge_v2 as j2
from codegraph.evaluation import points_v2 as p2
from codegraph.evaluation import release as rl
from codegraph.evaluation.build import DatasetPaths
from codegraph.evaluation.dataset import DatasetError
from codegraph.evaluation.judge_prompts_v2 import JUDGE_V2_SYSTEM
from codegraph.retrieval.cache import BytesCache, cache_key

ROOT = Path(__file__).resolve().parents[1] / "evals/fastapi-0124309"
RUN = json.loads((ROOT / "release/results/release-v1-dstar-fix1.json").read_text())
RECORDS = {j2.case_id(r): r for r in RUN["questions"]}
V1_POINTS = rl.key_points(DatasetPaths(ROOT))
POINTS = p2.apply_edits(V1_POINTS, p2.read_edits(ROOT))
_v1, _verified, _ = rl.load_sources(DatasetPaths(ROOT))
ITEMS = {**_v1, **_verified}


def given(case: str, **changes: Any) -> j2.JudgeInput:
    record = RECORDS[case]
    item = ITEMS[record["id"]]
    fields = {
        "question": item.question,
        "reference": item.reference_answer,
        "points": POINTS[record["id"]],
        "answer": record["answer"]["answer"],
        "context": "",
    }
    return j2.JudgeInput(**{**fields, **changes})


def reply(
    case: str,
    quotes: dict[int, str],
    *,
    contradicted: tuple[int, ...] = (),
    wrong: tuple[tuple[str, str], ...] = (),
    asserted: dict[int, str] | None = None,
    not_found: tuple[tuple[str, str, str], ...] = (),
) -> j2.JudgeV2Output:
    """Marks for a case: a quote for each point that is stated (or contradicted)."""
    points = POINTS[RECORDS[case]["id"]]
    asserted = asserted or {}
    return j2.JudgeV2Output(
        points=[
            j2.PointMark(
                index=i,
                quote=quotes.get(i, ""),
                verdict="contradicted"
                if i in contradicted
                else ("stated" if i in quotes else "missing"),
            )
            for i in range(len(points.points))
        ],
        wrong_claims=[j2.WrongClaim(quote=q, evidence=e, why="") for q, e in wrong],
        must_not_claim=[
            j2.ClaimMark(index=i, quote=asserted.get(i, ""), asserted=i in asserted)
            for i in range(len(points.must_not_claim))
        ],
        not_found=[j2.NotFoundMark(quote=q, verdict=v, evidence=e) for q, v, e in not_found],
    )


def scored(case: str, out: j2.JudgeV2Output) -> dict[str, Any]:
    item = ITEMS[RECORDS[case]["id"]]
    return j2.score(POINTS[item.id].points, out, answerable=item.answerable)


# --- the review's examples --------------------------------------------------------------------

F15 = {
    0: "It passes `request.path_params`, `request.query_params`",
    1: "looks up each field's alias in the received mapping",
    3: "then merges the values and collects the errors",
}
F15_ABSENCE = "how `_validate_value_with_model_field` and `_get_multidict_value` work internally"


def test_f15_a_not_found_sentence_does_not_state_a_point() -> None:
    lenient = reply("F15", {**F15, 2: F15_ABSENCE}, not_found=((F15_ABSENCE, "needed", ""),))
    assert any("does not state a point" in p for p in j2.reply_problems(lenient, given("F15")))
    honest = reply("F15", F15, not_found=((F15_ABSENCE, "needed", ""),))
    assert j2.reply_problems(honest, given("F15")) == []
    out = scored("F15", honest)
    assert out["label"] == "incomplete" and out["metrics"]["completeness"] == 0.75


def test_f17_an_unstated_guard_is_missing_and_not_fully_correct() -> None:
    quotes = {0: "keeps its errors in `errors`", 2: "it raises a `RequestValidationError`"}
    out = scored("F17", reply("F17", quotes))
    assert out["label"] == "incomplete" and out["metrics"]["wrong_claim"] == 0.0


def test_structural_004_needs_the_names_not_the_count() -> None:
    texts = [p.text for p in POINTS["structural-004"].points]
    assert len(texts) == 4 and not any("Ten" in t for t in texts)
    quotes = {
        0: "`serialize_response` falls back to it",
        1: "Two exception handlers do",
        2: "The OpenAPI generation path also calls it directly",
        3: "`get_swagger_ui_html` encodes parameters",
    }
    assert scored("structural-004", reply("structural-004", quotes))["label"] == "fully correct"


def test_structural_006_a_short_list_is_incomplete_not_wrong() -> None:
    quotes = {
        0: "`get_parameterless_sub_dependant` returns a `get_dependant` result",
        2: "`solve_dependencies` calls `get_dependant` to rebuild a sub-dependency",
        3: "`_build_dependant_with_parameterless_dependencies` calls `get_dependant`",
    }
    out = scored("structural-006", reply("structural-006", quotes))
    assert out["label"] == "incomplete" and out["wrong"] == []


def test_multi_hop_002_a_wrong_claim_counts_even_when_every_point_is_stated() -> None:
    quotes = {
        0: 'asserts that the `scope="function"` session is closed',
        1: "is registered on `function_astack`",
        2: "before the response is sent",
        3: "request scope exits after the response is sent",
    }
    claim = "Those two stacks are set up in `_solve_dependencies`"
    proof = "The route wrapper opens the function stack inside the request stack"
    out = reply("multi_hop-002", quotes, wrong=((claim, proof),))
    assert j2.reply_problems(out, given("multi_hop-002")) == []
    result = scored("multi_hop-002", out)
    assert RECORDS["multi_hop-002"]["metrics"]["correctness"] == 1.0  # judge-v1
    assert result["metrics"]["fully_correct"] == 0.0 and result["wrong"] == [claim]
    assert result["metrics"]["essential_coverage"] == 1.0


# --- refusals ---------------------------------------------------------------------------------


@pytest.mark.parametrize("case", ["explanation-018", "conv-020", "conv-029"])
def test_the_fixed_refusal_states_the_absence_and_nothing_else(case: str) -> None:
    record, item = RECORDS[case], ITEMS[RECORDS[case]["id"]]
    points = POINTS[item.id]
    assert j2.by_rule(record, item, points)
    marks = j2.refusal_marks(points.points, points.must_not_claim, record["answer"]["answer"])
    assert [m.verdict for m in marks.points].count("stated") == 1
    out = scored(case, marks)
    assert out["label"] == "fully correct"
    assert out["metrics"]["completeness"] == 1 / len(points.points)
    assert out["metrics"]["invented"] == 0.0


def test_other_refusals_go_to_the_judge() -> None:
    text = REFUSAL.format(commit="0124309")
    answerable = {**RECORDS["F15"], "answer": {**RECORDS["F15"]["answer"], "answer": text}}
    assert not j2.by_rule(answerable, ITEMS["F15"], POINTS["F15"])
    assert not j2.by_rule(RECORDS["conv-022"], ITEMS["multi_hop-016"], POINTS["multi_hop-016"])
    assert j2.is_fixed_refusal(REFUSAL.format(commit="2d6a884"))
    assert not j2.is_fixed_refusal(text + " Use a middleware instead.")


# --- the user's rule for hedged absence -------------------------------------------------------


@pytest.mark.parametrize(
    ("quote", "answer", "limited"),
    [
        ("FastAPI does not appear to provide this", "FastAPI does not appear to provide this.", 0),
        ("There is no @app.cron decorator", "There is no @app.cron decorator in FastAPI.", 0),
        ("The context does not show it", "The context does not show it (a/b.py:1-2).", 1),
        # the 8.3 check's A03: the first clause is limited, the second is about FastAPI
        (
            "FastAPI does not appear to have a built-in JWT switch",
            "The context shows no `app.enable_jwt` method, so FastAPI does not appear to have "
            "a built-in JWT switch like that.",
            0,
        ),
    ],
)
def test_a_denial_counts_only_when_it_is_about_fastapi(
    quote: str, answer: str, limited: int
) -> None:
    assert j2.limited_to_context(quote, answer) == bool(limited)


CONV_021 = (
    "The `APIRouter.get` signature in the context has no caching parameter",
    "none of them is `cache_ttl` or anything cache-related",
    "the context shows no response-caching option for GET routes",
)


@pytest.mark.parametrize(
    ("case", "quote"),
    [
        *(("conv-021", q) for q in CONV_021),
        ("conv-021", " ... ".join(CONV_021[:2])),  # what judge-v1 quoted
        ("explanation-017", "FastAPI does not have a built-in ORM"),  # "in the context shown"
    ],
)
def test_no_sentence_of_these_answers_states_the_absence(case: str, quote: str) -> None:
    problems = j2.reply_problems(reply(case, {0: quote}), given(case))
    assert any("speaks of the context" in p for p in problems)


# --- wrong claims and invented features -------------------------------------------------------


def test_must_not_claim_stops_fully_correct_and_marks_an_invention() -> None:
    answer = "FastAPI has none built in. Pass cache_ttl=60 to @app.get to cache the response."
    out = reply("conv-029", {0: "FastAPI has none"}, asserted={0: "Pass cache_ttl=60 to @app.get"})
    assert j2.reply_problems(out, given("conv-029", answer=answer)) == []
    result = scored("conv-029", out)
    assert result["label"] == "wrong claim" and result["metrics"]["invented"] == 1.0


def test_denying_the_absence_point_is_an_invention_too() -> None:
    out = reply("conv-020", {0: "call app.enable_rate_limit()"}, contradicted=(0,))
    assert scored("conv-020", out)["metrics"]["invented"] == 1.0
    assert scored("F15", reply("F15", F15))["metrics"]["invented"] is None


def test_a_contradicted_supporting_point_counts_and_repeats_are_one_claim() -> None:
    points = POINTS["lookup-001"].points
    assert points[2].role == "supporting"
    quote = "the errors are sent as they are, without any encoding"
    out = reply(
        "lookup-001",
        {0: "a", 1: "b", 2: quote},
        contradicted=(2,),
        wrong=(("without any encoding", "made JSON-safe with jsonable_encoder"),),
    )
    result = scored("lookup-001", out)
    assert result["label"] == "wrong claim" and result["wrong"] == [quote]


# --- "not found" ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("verdict", "unnecessary"),
    [("needed", 0.0), ("already_answered", 1.0), ("in_context", 1.0), ("not_asked", 1.0)],
)
def test_only_a_needed_not_found_is_necessary(verdict: str, unnecessary: float) -> None:
    out = reply("F15", F15, not_found=((F15_ABSENCE, verdict, "x"),))
    assert scored("F15", out)["metrics"]["unnecessary_not_found"] == unnecessary


def test_in_context_and_already_answered_need_evidence() -> None:
    context = "  829 | def _validate_value_with_model_field(\n  830 |     *, field: ModelField"
    line = "829 | def _validate_value_with_model_field("
    good = reply("F15", F15, not_found=((F15_ABSENCE, "in_context", line),))
    assert j2.reply_problems(good, given("F15", context=context)) == []
    assert j2.reply_problems(good, given("F15", context="something else"))
    said = reply("F15", F15, not_found=((F15_ABSENCE, "already_answered", "not in the answer"),))
    assert j2.reply_problems(said, given("F15"))


def test_every_not_found_sentence_must_be_marked() -> None:
    assert any("no entry for" in p for p in j2.reply_problems(reply("F15", F15), given("F15")))


# --- checking a reply -------------------------------------------------------------------------


def test_quotes_ignore_layout_citations_and_line_numbers() -> None:
    text = "It calls `f` (a/b.py:1-2; c.py:3), then\n  stops."
    assert j2.quoted_in("it calls f, then stops", text)
    assert j2.quoted_in("It calls ... stops", text)
    assert j2.quoted_in("x = 1\n  12 | y = 2", "   11 | x = 1\n   12 | y = 2")
    assert not j2.quoted_in("it calls g", text)
    assert not j2.quoted_in("all", text)  # whole words only
    assert not j2.quoted_in("", text) and not j2.quoted_in("...", text)


def test_invented_quotes_and_evidence_are_refused() -> None:
    out = reply("F17", {0: "it never raises"}, wrong=(("it raises a", "not in the code"),))
    problems = j2.reply_problems(out, given("F17"))
    assert any("points 0" in p for p in problems)
    assert any("evidence is not in the reference or the code" in p for p in problems)
    short = out.model_copy(update={"points": out.points[:1]})
    assert any("exactly one entry" in p for p in j2.reply_problems(short, given("F17")))


# --- the model, direct and batched ------------------------------------------------------------


class FakeClient:
    """Answers with the replies in order; a batch answers its requests, last first."""

    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.direct: list[dict[str, Any]] = []
        self.sent: list[dict[str, Any]] = []
        self.messages = SimpleNamespace(create=self._create, batches=self)

    def _message(self) -> Any:
        body = self.replies.pop(0)
        text = body if isinstance(body, str) else body.model_dump_json()
        usage = SimpleNamespace(input_tokens=1_000_000, output_tokens=0)
        return SimpleNamespace(
            id="msg",
            model="claude-haiku-5-5",
            stop_reason="end_turn",
            usage=usage,
            content=[SimpleNamespace(type="text", text=text)],
        )

    def _create(self, **request: Any) -> Any:
        self.direct.append(request)
        return self._message()

    def create(self, requests: list[dict[str, Any]]) -> Any:
        self.sent = requests
        return SimpleNamespace(id="batch-1")

    def retrieve(self, batch_id: str) -> Any:
        return SimpleNamespace(processing_status="ended")

    def results(self, batch_id: str) -> Any:
        for request in reversed(self.sent):
            if not self.replies or self.replies[0] is None:
                result = SimpleNamespace(type="errored")
                self.replies = self.replies[1:]
            else:
                result = SimpleNamespace(type="succeeded", message=self._message())
            yield SimpleNamespace(custom_id=request["custom_id"], result=result)


GOOD = reply("F15", F15, not_found=((F15_ABSENCE, "needed", ""),))
BAD = reply("F15", F15)  # the "not found" sentence is not marked


def judge_with(client: FakeClient, tmp_path: Path) -> j2.JudgeV2:
    prices = Prices({"claude-haiku-5-5": {"input": 0.10, "output": 0.50}})
    model = j2.JudgeV2Model(client, "claude-haiku-5-5")  # type: ignore[arg-type]
    return j2.JudgeV2(model, cache=BytesCache(tmp_path / "judge.sqlite"), prices=prices)


def test_a_bad_reply_is_asked_for_once_more_with_its_problems(tmp_path: Path) -> None:
    client = FakeClient(BAD, GOOD)
    assert judge_with(client, tmp_path).answer(given("F15")).out == GOOD
    assert "problems_with_your_last_reply" in client.direct[1]["messages"][0]["content"]


WORSE = GOOD.model_copy(update={"points": GOOD.points[:1]})


def test_two_bad_replies_fail_and_nothing_is_guessed(tmp_path: Path) -> None:
    with pytest.raises(jd.JudgeError, match="twice"):
        judge_with(FakeClient(WORSE, WORSE), tmp_path).answer(given("F15"))


@pytest.mark.parametrize("replies", [(BAD, BAD), (BAD, WORSE), (WORSE, BAD)])
def test_failed_not_found_marks_leave_the_rest_scored(replies: Any, tmp_path: Path) -> None:
    marked = judge_with(FakeClient(*replies), tmp_path).answer(given("F15"))
    assert marked.out == BAD and marked.unscored
    item = ITEMS["F15"]
    out = j2.score(POINTS["F15"].points, BAD, answerable=item.answerable, not_found_scored=False)
    assert out["metrics"]["unnecessary_not_found"] is None and out["not_found"] is None
    assert out["metrics"]["completeness"] == 0.75


def test_a_source_note_on_evidence_is_accepted_and_nothing_else() -> None:
    context = '  90 |     detail="Not authenticated",\n  427 |     is_coroutine = check(call)'
    note = '90 |   detail="Not authenticated", (fastapi/security/http.py:87-92, more code)'
    assert j2.proves(note, context)
    assert j2.proves("fastapi/routing.py:427: is_coroutine = check(call)", context)
    assert not j2.proves("fastapi/routing.py:427: is_coroutine = other(call)", context)
    assert not j2.proves("(fastapi/routing.py:427)", context)  # a place is not a quote
    assert not j2.quoted_in(note, context)  # quotes of the answer stay word for word


def test_a_batch_sends_the_direct_request_at_half_the_price(tmp_path: Path) -> None:
    direct_client, batch_client = FakeClient(GOOD), FakeClient(GOOD)
    direct = judge_with(direct_client, tmp_path / "a")
    direct.answer(given("F15"))
    batched = judge_with(batch_client, tmp_path / "b")
    batched.batch([given("F15").render()], say=lambda _: None)
    assert batch_client.sent[0]["params"] == direct_client.direct[0]
    assert batched.answer(given("F15")).out == GOOD
    assert batch_client.direct == []  # read from the cache
    assert direct.spend.cost_usd == pytest.approx(0.10)
    assert batched.spend.cost_usd == pytest.approx(0.05)
    assert batched.spend.calls == 1
    assert (
        batched.batch([given("F15").render()], say=lambda _: None) is None
    )  # nothing left to send


def test_second_requests_can_be_batched_too(tmp_path: Path) -> None:
    client = FakeClient(BAD, GOOD)
    judge = judge_with(client, tmp_path)
    first = given("F15").render()
    judge.batch([first], say=lambda _: None)
    again = judge.second_requests([given("F15")])
    assert len(again) == 1 and "problems_with_your_last_reply" in again[0]
    judge.batch(again, say=lambda _: None)
    assert judge.answer(given("F15")).out == GOOD and client.direct == []


def test_a_batch_error_is_asked_for_directly(tmp_path: Path) -> None:
    client = FakeClient(None, GOOD)
    judge = judge_with(client, tmp_path)
    judge.batch([given("F15").render()], say=lambda _: None)
    assert judge.answer(given("F15")).out == GOOD and len(client.direct) == 1


def test_a_reply_that_cannot_be_parsed_is_paid_for_and_fails(tmp_path: Path) -> None:
    judge = judge_with(FakeClient("not json"), tmp_path)
    with pytest.raises(jd.JudgeError, match="parse"):
        judge.answer(given("F15"))
    assert judge.spend.cost_usd == pytest.approx(0.10)


def test_no_direct_call_is_made_past_the_spending_limit(tmp_path: Path) -> None:
    client = FakeClient(BAD, GOOD)  # each reply costs $0.10
    judge = judge_with(client, tmp_path)
    judge.max_usd = 0.10
    with pytest.raises(jd.JudgeError, match="not asked"):
        judge.answer(given("F15"))
    assert len(client.direct) == 1


def test_models_do_not_share_replies_or_files() -> None:
    def key(model: str) -> str:
        return j2.JudgeV2(j2.JudgeV2Model(None, model)).key("x")  # type: ignore[arg-type]

    assert key("claude-haiku-5-5") != key("claude-sonnet-5-6")
    paths = {j2.judgments_path(Path("r/run.json"), m).name for m in ("a", "b")}
    assert paths == {"run.judge-v2.1.a.json", "run.judge-v2.1.b.json"}
    assert Settings(_env_file=None).judge_v2_llm_model == "claude-haiku-5-5"


# --- a saved run ------------------------------------------------------------------------------


class NoContexts:
    def input(self, record: Any, item: Any, points: Any) -> j2.JudgeInput:
        return given(j2.case_id(record))


def test_judging_a_saved_run_leaves_it_alone_and_reports_failures(tmp_path: Path) -> None:
    run = copy.deepcopy(RUN)
    records = j2.cases_of(run, {"F15", "F17", "explanation-018"})
    judge = judge_with(FakeClient(GOOD, "x"), tmp_path)
    out = j2.judge_saved(
        run, records, ITEMS, POINTS, judge, NoContexts(), run_name="r", run_sha256="s"
    )
    assert run == RUN
    by_case = {row["case"]: row for row in out["cases"]}
    assert by_case["explanation-018"]["by"] == "rule"
    assert by_case["F15"]["label"] == "incomplete"
    assert "failed" in by_case["F17"] and "metrics" not in by_case["F17"]
    assert out["summary"]["failed"] == ["F17"] and out["summary"]["all"]["cases"] == 2
    assert "NOT SCORED" in j2.format_summary(out)


def test_references_are_not_cases() -> None:
    assert len(j2.cases_of(RUN)) == 78


def test_a_context_of_another_size_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(j2, "documents_for", lambda ids, chunks: [])
    monkeypatch.setattr(j2, "render_context", lambda documents, lines, calls: "x" * 40)
    contexts = j2.Contexts(SimpleNamespace(), jd.RepoLines(None))
    record = copy.deepcopy(RECORDS["F15"])
    record["answer"]["context_tokens"] = 10
    assert contexts.context(record) == "x" * 40
    record["answer"]["context_tokens"] = 11
    with pytest.raises(jd.JudgeError, match="rebuilt context"):
        contexts.context(record)


def test_steps_separate_the_rules_the_points_and_the_judge() -> None:
    roles = {q: [p.role for p in kp.points] for q, kp in V1_POINTS.items()}
    cases = "structural-004", "conv-029", "F15", "multi_hop-002", "conv-021", "explanation-017"
    records = [RECORDS[c] for c in cases]
    rows: dict[str, Any] = {
        j2.case_id(r): {"answerable": ITEMS[r["id"]].answerable} for r in records
    }
    rows["F15"] = {**rows["F15"], **scored("F15", GOOD)}
    found = {c["case"]: c for c in j2.changes(records, roles, POINTS, rows)}
    assert found["structural-004"]["changed_by"] == ["points"]
    assert found["conv-029"]["changed_by"] == ["rules", "points"]
    assert found["F15"]["changed_by"] == ["judge"]
    assert found["multi_hop-002"]["changed_by"] == []
    assert found["conv-021"]["changed_by"] == [] and not found["conv-021"]["points"]
    assert found["explanation-017"]["changed_by"] == ["rules"]


# --- key points v2 ----------------------------------------------------------------------------


def test_only_the_listed_questions_change() -> None:
    edits = p2.read_edits(ROOT)
    for qid, kp in V1_POINTS.items():
        same = [(p.role, p.text) for p in POINTS[qid].points] == [
            (p.role, p.text) for p in kp.points
        ]
        assert same == (qid not in edits.questions or not edits.questions[qid].edits), qid


def test_every_unanswerable_question_has_one_essential_point_and_a_forbidden_claim() -> None:
    for item in ITEMS.values():
        if item.answerable or item.id not in POINTS:
            continue
        points = POINTS[item.id]
        essential = [p for p in points.points if p.role == "essential"]
        assert len(essential) == 1 and essential[0].absence, item.id
        assert points.must_not_claim, item.id


def test_a_point_can_be_split_in_two() -> None:
    last = POINTS["multi_hop-011"].points[-2:]
    assert [(p.role, p.v1) for p in last] == [("essential", 3), ("supporting", 3)]
    assert "setdefault" not in last[0].text and "setdefault" in last[1].text
    with pytest.raises(ValueError, match="needs the text that stays"):
        p2.PointEdit.model_validate(
            {
                "point": 0,
                "was": "w",
                "role": "essential",
                "split": {"role": "supporting", "text": "t"},
                "rule": "asked",
                "reason": "r",
            }
        )


def test_no_essential_point_asks_for_a_count_of_listed_names() -> None:
    for qid in ("structural-009", "structural-010", "structural-012", "structural-015"):
        for p in POINTS[qid].points:
            assert not {"three", "four", "six"} & set(p.text.lower().split()), qid


def test_an_edit_must_name_the_v1_text() -> None:
    edit = {"point": 0, "was": "other text", "drop": True, "rule": "count", "reason": "r"}
    file = p2.PointsV2File.model_validate(
        {"format": 2, "reviewed_by": None, "questions": {"structural-004": {"edits": [edit]}}}
    )
    with pytest.raises(DatasetError, match="structural-004: point 0"):
        p2.apply_edits(V1_POINTS, file)
    with pytest.raises(ValueError, match="either drops"):
        p2.PointEdit.model_validate({**edit, "role": "essential"})


def test_haikus_wrong_claims_are_called_an_undercount() -> None:
    path = ROOT / "release/results/judgments/release-v1-dstar-fix1.judge-v2.claude-haiku-5-5.json"
    judgments = json.loads(path.read_text(encoding="utf-8"))
    assert "likely an undercount" in j2.format_summary(judgments)
    judgments["judge"]["model"] = "claude-sonnet-5-6"
    assert "undercount" not in j2.format_summary(judgments)


# --- the frozen prompt ------------------------------------------------------------------------


def test_v2_1_changed_nothing_about_how_correctness_is_judged() -> None:
    text = JUDGE_V2_SYSTEM
    rules = text[text.index("Grade what the answer says") : text.index("4. not_found:")]
    judge_v2 = "cf8f77a68fb8a4cea812662ab6e147193f3af93bbd42d6f8b8556361a4ab7409"
    assert hashlib.sha256(rules.encode()).hexdigest() == judge_v2


def test_the_two_places_of_code_are_apart() -> None:
    text = given("F15", context="the context", code="the code").render()
    order = [
        "<reference_answer>",
        "<reference_code>",
        "<key_points>",
        "<agent_context>",
        "<answer>",
    ]
    assert sorted(order, key=text.index) == order
    assert "never saw this" in text and "<reference_code>" not in given("F15").render()


# --- judge-v1 stays as it was -----------------------------------------------------------------


def test_v1_keys_are_unchanged() -> None:
    seen: list[str] = []

    class Cache:
        def get_many(self, keys: list[str]) -> dict[str, bytes]:
            seen.extend(keys)
            output = {"points": [{"text": "t", "role": "essential"}]}
            return {keys[0]: json.dumps({"output": output}).encode()}

    model = SimpleNamespace(model="m", cache_identity="m|effort=medium")
    item = ITEMS["lookup-001"]
    jd.Judge(model, cache=Cache()).key_points(item)  # type: ignore[arg-type]
    payload = {"question": item.question, "reference_answer": item.reference_answer}
    user = json.dumps(payload, ensure_ascii=False, indent=1)
    parts = (1, "key_points", "m|effort=medium", "judge-v1", jd.KEY_POINTS_SYSTEM, user)
    assert seen == [cache_key(*parts)]
