"""Eval 1: the release set, its runner and its gate (no API keys, no services)."""

import copy
import json
import re
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from codegraph.agent.models import AgentAnswer, Citation
from codegraph.cli import build_parser
from codegraph.config.settings import Settings
from codegraph.conversation.condenser import Condensation
from codegraph.evaluation import judge as jd
from codegraph.evaluation import release as rl
from codegraph.evaluation import verified as vf
from codegraph.evaluation.build import DatasetPaths
from codegraph.evaluation.dataset import DatasetError, read_items
from codegraph.evaluation.gate import (
    Expected,
    GatedRun,
    GateFile,
    Slice,
    Threshold,
    check_gate,
    expected_fingerprint,
    format_gate,
    read_gate,
)
from codegraph.evaluation.judge_prompts import JUDGE_PROMPT_VERSION

ROOT = Path(__file__).resolve().parents[1] / "evals" / "fastapi-0124309"
V1 = DatasetPaths(ROOT)


@pytest.fixture(scope="module")
def release() -> tuple[list[rl.Case], dict[str, Any]]:
    return rl.read_release(V1)


# --- the committed set --------------------------------------------------------------------------


def test_the_set_has_the_approved_78_cases(release: tuple[list[rl.Case], Any]) -> None:
    cases, manifest = release
    assert len(cases) == manifest["cases"] == 78
    assert manifest["categories"] == {
        "lookup": 28,
        "multi_hop": 33,
        "false_premise": 2,
        "conversation": 15,
    }
    by_source = {
        s: sum(c.case.source == s for c in cases) for s in ("v1", "verified", "conversation")
    }
    assert by_source == {"v1": 43, "verified": 20, "conversation": 15}
    assert len({c.id for c in cases}) == 78
    removed = {"structural-013", "explanation-001", "explanation-007", "explanation-015",
               "explanation-016", "lookup-006", "lookup-017"}  # fmt: skip
    assert not removed & {c.id for c in cases}
    assert [r.id for r in rl.references_for(cases)] == [
        "multi_hop-009", "lookup-004", "lookup-011", "explanation-006", "structural-010",
        "lookup-019", "lookup-020", "lookup-018",
    ]  # fmt: skip


def test_verified_cases_are_the_verified_items_unchanged(
    release: tuple[list[rl.Case], Any],
) -> None:
    cases, manifest = release
    verified = {i.id: i for i in read_items(vf.set_paths(V1).items)}
    mine = [c for c in cases if c.case.source == "verified"]
    assert {c.id for c in mine} == set(verified)
    for c in mine:
        assert c.item == verified[c.id]  # the same object as built from the set, every field
    raw = json.loads(vf.source_path(vf.set_paths(V1).root).read_text(encoding="utf-8"))
    by_id = {r["id"]: r for r in raw["items"]}
    for c in mine:
        assert c.item.question == by_id[c.id]["question"]
        assert c.item.reference_answer == by_id[c.id]["expected_answer"]
    assert manifest["sources"]["verified_source"] == vf.file_sha256(
        vf.source_path(vf.set_paths(V1).root)
    )


def test_cases_come_from_their_splits_and_categories(release: tuple[list[rl.Case], Any]) -> None:
    cases, _ = release
    for c in cases:
        if c.case.source == "v1":
            assert c.item.split == "test"
        if c.case.source == "conversation":
            assert c.dialogue is not None and c.item.split == "dev"
            assert c.item.id == c.dialogue.target
        if not c.item.answerable and c.case.source != "conversation":
            assert c.case.category == "false_premise"
    points = rl.key_points(V1)
    assert {c.item.id for c in cases} <= set(points)
    assert jd.points_problems(list(rl.items_by_id(cases).values()), points) == []


# --- freezing and refusing changes --------------------------------------------------------------


def copy_dataset(tmp_path: Path) -> DatasetPaths:
    folder = tmp_path / "fastapi-0124309"
    shutil.copytree(ROOT, folder, ignore=shutil.ignore_patterns("results", "candidates*"))
    return DatasetPaths(folder)


def test_a_changed_source_or_set_is_refused(tmp_path: Path) -> None:
    v1 = copy_dataset(tmp_path)
    assert len(rl.read_release(v1)[0]) == 78
    points = jd.points_path(vf.set_paths(v1).root)
    points.write_text(points.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(DatasetError, match="verified_key_points"):
        rl.read_release(v1)
    with pytest.raises(DatasetError, match="frozen"):
        rl.build_manifest(v1)


def test_the_build_freezes_and_reproduces_the_manifest(tmp_path: Path) -> None:
    v1 = copy_dataset(tmp_path)
    committed = json.loads(rl.manifest_path(V1).read_text(encoding="utf-8"))
    rl.manifest_path(v1).unlink()
    assert rl.build_manifest(v1) == committed
    path = rl.set_path(v1)
    path.write_text(path.read_text(encoding="utf-8").replace("lookup-001", "lookup-003"))
    with pytest.raises(DatasetError):  # now listed twice, and the set changed
        rl.build_manifest(v1)


def test_resolve_names_every_problem() -> None:
    v1_items, verified_items, dialogues = rl.load_sources(V1)
    bad = rl.ReleaseFile(
        version="v1",
        status="test",
        cases=(
            rl.ReleaseCase(id="nope-001", source="v1", category="lookup"),
            rl.ReleaseCase(id="lookup-004", source="v1", category="lookup"),  # a dev question
            rl.ReleaseCase(id="explanation-017", source="v1", category="lookup"),  # unanswerable
            rl.ReleaseCase(id="conv-001", source="conversation", category="lookup"),
            rl.ReleaseCase(id="F01", source="verified", category="multi_hop"),
            rl.ReleaseCase(id="F01", source="verified", category="multi_hop"),
        ),
    )
    with pytest.raises(DatasetError) as err:
        rl.resolve(bad, v1_items, verified_items, dialogues)
    text = str(err.value)
    for expected in ("nope-001", "lookup-004: a v1 case must be a test", "explanation-017",
                     "conv-001: a dialogue's category", "F01: listed twice"):  # fmt: skip
        assert expected in text


# --- the run, on fakes --------------------------------------------------------------------------


class FakeAgent:
    """Records exactly what it is given."""

    options = None

    def __init__(self) -> None:
        self.inputs: list[tuple[str, Any]] = []

    def metadata(self, options: Any) -> dict[str, Any]:
        return {"agent_prompt_version": "v2", "decider_prompt_version": "v1", "config": {}}

    def run(self, question: str, options: Any = None, *, trace_attributes: Any = None):
        self.inputs.append((question, options))
        return AgentAnswer(
            question=question,
            answer="It does (fastapi/routing.py:1-2).",
            status="answered",
            route="both",
            citations=(
                Citation(
                    text="fastapi/routing.py:1-2",
                    file_path="fastapi/routing.py",
                    start_line=1,
                    end_line=2,
                    chunk_id="c1",
                ),
            ),
            cost_usd=0.002,
            trace_id="t" * 32,
        )


class FakeCondenser:
    def __init__(self) -> None:
        self.record = {"prompt_version": "condense-v3"}
        self.inputs: list[tuple[str, int]] = []

    def condense(self, question, history, *, session_id=None, as_written=False) -> Condensation:
        self.inputs.append((question, len(history)))
        if not history or "?" not in question:
            return Condensation(question=question, standalone=True, called=bool(history))
        return Condensation(question=f"(about the last answer) {question}", standalone=False,
                            called=True, source="model")  # fmt: skip


CHUNKS = {"c1": SimpleNamespace(qualified_name="fastapi.routing.APIRoute")}
PICK = ("lookup-001", "explanation-017", "F01", "conv-001", "conv-026")  # in the set's order


def play(release: tuple[list[rl.Case], Any], references: bool = True) -> tuple[Any, ...]:
    cases, manifest = release
    pick = [c for c in cases if c.id in PICK]
    agent, condenser = FakeAgent(), FakeCondenser()
    run = rl.run_release(pick, agent, condenser, CHUNKS, window=3, manifest=manifest,
                         references=references, concurrency=1)  # fmt: skip
    return pick, agent, condenser, run


def test_every_case_runs_through_the_production_path(release: tuple[list[rl.Case], Any]) -> None:
    *_, run = play(release)
    records = run["questions"]
    assert [r["case"] for r in records] == [*PICK, "reference:multi_hop-009"]
    assert [r["release_category"] for r in records] == [
        "lookup", "false_premise", "multi_hop", "conversation", "conversation", "reference",
    ]  # fmt: skip
    single = {r["case"]: r for r in records}
    assert single["F01"]["source"] == "verified" and single["F01"]["id"] == "F01"
    assert single["conv-001"]["id"] == "multi_hop-009"  # judged against its target
    assert single["conv-001"]["kind"] == "follow_up" and len(single["conv-001"]["turns"]) == 2
    assert run["dataset"]["sources"] == release[1]["sources"]
    assert run["condenser"] == {"prompt_version": "condense-v3"} and run["window"] == 3
    assert rl.scored(records)[-1]["case"] == "conv-026"
    assert not play(release, references=False)[3]["questions"][-1]["case"].startswith("reference")


def test_the_agent_never_sees_answers_or_key_points(release: tuple[list[rl.Case], Any]) -> None:
    pick, agent, condenser, _ = play(release)
    users = {c.item.question for c in pick if c.dialogue is None}
    for c in pick:
        if c.dialogue is not None:
            users |= {*c.dialogue.history, c.dialogue.question}
    users |= {c.item.question for c in pick if c.dialogue and c.dialogue.kind == "follow_up"}
    secrets = set()
    points = rl.key_points(V1)
    for c in pick:
        secrets.add(c.item.reference_answer)
        secrets |= {p.text for p in points[c.item.id].points}
    for question, options in agent.inputs:
        assert options is None  # no per-run option either: the agent's own defaults
        plain = question.removeprefix("(about the last answer) ")
        assert plain in users, question
        assert not any(s in question for s in secrets)
    for question, _ in condenser.inputs:
        assert question in users


def test_the_summary_reports_categories_cost_and_the_gap(
    release: tuple[list[rl.Case], Any],
) -> None:
    *_, run = play(release)
    for r in run["questions"]:
        r["metrics"]["correctness"] = 0.5 if r.get("kind") == "follow_up" else 1.0
    s = rl.summarize(run)
    assert s["cases"] == 5 and s["references"] == 1
    assert s["by_category"]["conversation"]["cases"] == 2
    assert s["follow_up_gap"]["gap_points"] == 50.0 and s["follow_up_gap"]["n"] == 1
    assert s["cost_usd_cases"] == pytest.approx(0.002 * 3 + 0.004 + 0.004)
    assert "follow-ups 50.0 against 100.0" in rl.format_summary({**run, "summary": s})


def test_the_price_comes_from_the_committed_runs(release: tuple[list[rl.Case], Any]) -> None:
    cases, _ = release

    def run(cost: float, judge: float, key: str = "answer") -> dict[str, Any]:
        q = {"answer": {"cost_usd": cost}, "metrics": {"dialogue_cost_usd": cost}}
        return {"questions": [q] * 10, "judge": {"cost_usd": judge * 10}}

    plan = rl.estimate(cases, {"v1": run(0.003, 0.001), "verified": run(0.004, 0.002),
                               "conversation": run(0.006, 0.001)})  # fmt: skip
    assert plan["cases"] == {"v1": 43, "verified": 20, "conversation": 15, "references": 8}
    expected = 51 * 0.003 + 20 * 0.004 + 15 * 0.006
    assert plan["agent_usd"]["expected"] == pytest.approx(expected, abs=1e-3)
    assert plan["judge_usd"] == pytest.approx(51 * 0.001 + 20 * 0.002 + 15 * 0.001, abs=1e-3)


# --- the gate -----------------------------------------------------------------------------------


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    for name in [*Settings.model_fields, "decider_prices_per_mtok"]:
        monkeypatch.delenv(name.upper(), raising=False)
    return Settings(_env_file=None)


def record(case: str, category: str, source: str, *, kind: str | None = None,
           answerable: bool = True, **metrics: float) -> dict[str, Any]:  # fmt: skip
    r: dict[str, Any] = {
        "id": case, "case": case, "source": source, "release_category": category,
        "answerable": answerable, "answer": {"cost_usd": 0.003},
        "metrics": {"trace_ok": 1.0, **metrics},
    }  # fmt: skip
    if kind:
        r.update(kind=kind, dialogue=case)
        r["metrics"].setdefault("dialogue_cost_usd", 0.006)
    return r


def release_run(settings: Settings, lookup: float = 1.0) -> dict[str, Any]:
    records = [
        record("a", "lookup", "v1", correctness=lookup, pool_recall=1.0),
        record("b", "multi_hop", "verified", correctness=0.9, pool_recall=0.8),
        record("c", "conversation", "conversation", kind="follow_up", correctness=1.0,
               passed_through=0.0, entities_kept=1.0),
        record("d", "conversation", "conversation", kind="switch", correctness=1.0,
               passed_through=1.0),
        record("reference:x", "reference", "v1", correctness=0.0),
    ]  # fmt: skip
    return {
        "split": "release",
        "dataset": {"sha256": "set", "sources": {"v1_items": "h"}},
        "config": copy.deepcopy(expected_fingerprint(settings)),
        "condenser": {"prompt_version": "condense-v3"},
        "window": 3,
        "judge": {"prompt_version": JUDGE_PROMPT_VERSION, "points_sha256": "p", "failed": []},
        "questions": records,
    }


def release_expected(settings: Settings, **changes: Any) -> Expected:
    base = {
        "fingerprint": expected_fingerprint(settings),
        "judge_prompt_version": JUDGE_PROMPT_VERSION,
        "points_sha256": "p",
        "dataset_sha256": "set",
        "split_sizes": {"release": 4},
        "condenser": {"prompt_version": "condense-v3"},
        "conversation_window": 3,
        "release_sources": {"v1_items": "h"},
    }
    return Expected(**{**base, **changes})


GATED = GatedRun(
    name="rel",
    kind="release",
    dataset="release",
    split="release",
    thresholds={"trace_ok": Threshold(min=1.0), "per_1000_usd": Threshold(max=6.8)},
    slices=[
        Slice(name="correctness", metric="correctness", min=0.85),
        Slice(name="lookup", metric="correctness", categories=("lookup",), min=0.9),
        Slice(name="pass_through", metric="passed_through", kinds=("switch", "standalone"),
              min=0.83),
        Slice(name="evidence", metric="pool_recall", kinds=("single",), min=0.8),
    ],
)  # fmt: skip


def test_a_release_run_of_this_code_passes_and_references_do_not_count(
    settings: Settings,
) -> None:
    (result,) = check_gate(GateFile(format=1, runs=[GATED]), {"rel": release_run(settings)},
                           {"release": release_expected(settings)})  # fmt: skip
    assert result.passed, result.failures
    assert result.values["correctness"] == pytest.approx(0.975)  # the reference's 0 left out
    assert result.values["evidence"] == pytest.approx(0.9)
    assert result.values["per_1000_usd"] == pytest.approx(1000 * (0.003 * 2 + 0.006 * 2) / 4)


def test_a_weak_slice_fails_despite_a_strong_overall_score(settings: Settings) -> None:
    run = release_run(settings, lookup=0.8)  # overall 0.925, lookup 0.8
    (result,) = check_gate(GateFile(format=1, runs=[GATED]), {"rel": run},
                           {"release": release_expected(settings)})  # fmt: skip
    assert result.values["correctness"] >= 0.85
    assert result.failures == ["lookup: 0.8 below the minimum 0.9 (1 cases)"]
    assert "FAIL  rel (release)" in format_gate([result], GateFile(format=1, runs=[GATED]))


def test_a_release_run_on_other_sources_or_cases_fails(settings: Settings) -> None:
    gate = GateFile(format=1, runs=[GATED])
    changed = release_expected(settings, release_sources={"v1_items": "other"})
    (result,) = check_gate(gate, {"rel": release_run(settings)}, {"release": changed})
    assert "played on other source files than the release manifest names" in result.failures
    run = release_run(settings)
    run["questions"].pop(0)
    (result,) = check_gate(gate, {"rel": run}, {"release": release_expected(settings)})
    assert "3 cases, the release set has 4" in result.failures
    run = release_run(settings)
    run["window"] = 5
    (result,) = check_gate(gate, {"rel": run}, {"release": release_expected(settings)})
    assert any("window 5" in f for f in result.failures)


def test_gated_run_rules() -> None:
    with pytest.raises(ValueError, match="kind release goes with dataset release"):
        GatedRun(name="x", kind="release", split="release", slices=GATED.slices)
    with pytest.raises(ValueError, match="only a release run has slices"):
        GatedRun(name="x", split="test", thresholds={"trace_ok": Threshold(min=1)},
                 slices=GATED.slices)  # fmt: skip
    with pytest.raises(ValueError, match="thresholds or slices"):
        GatedRun(name="x", split="test")
    with pytest.raises(ValueError, match="min or max"):
        Slice(name="s", metric="m")


def test_the_release_gate_holds_the_approved_bounds() -> None:
    gate = read_gate(ROOT / "gate-v1.yaml")
    (gated,) = gate.runs
    assert gated.kind == "release" and gated.dataset == "release"
    bounds = {s.name: s.min for s in gated.slices}
    assert bounds == {
        "correctness": 0.85, "lookup_correctness": 0.90, "multi_hop_correctness": 0.81,
        "multi_hop_evidence": 0.76, "evidence_in_context": 0.81, "evidence_cited": 0.80,
        "faithfulness": 0.85, "citation_support": 0.97, "grounded": 0.95,
        "verified_correctness": 0.82, "verified_evidence": 0.70,
        "verified_library_citations": 0.66, "route": 0.81, "false_premise": 0.52,
        "follow_up_correctness": 0.71, "pass_through": 0.83, "entities_kept": 0.66,
    }  # fmt: skip
    # count bounds as fractions: 5/6, 6/9 and 35/43 pass; one fewer fails
    for name, ok, short in (("pass_through", 5 / 6, 4 / 6), ("entities_kept", 6 / 9, 5 / 9),
                            ("route", 35 / 43, 34 / 43)):  # fmt: skip
        assert ok >= bounds[name] > short


def test_the_release_gate_reads_the_committed_set(settings: Settings) -> None:
    from codegraph.evaluation.gate import expected_for_gate

    gate = read_gate(ROOT / "gate-v1.yaml")
    expected = expected_for_gate(settings, ROOT, gate)["release"]
    manifest = json.loads(rl.manifest_path(V1).read_text(encoding="utf-8"))
    assert expected.dataset_sha256 == manifest["sha256"]
    assert expected.release_sources == manifest["sources"]
    assert expected.split_sizes == {"release": 78}
    assert expected.points_sha256 == jd.points_digest(rl.key_points(V1))


@pytest.mark.parametrize(
    "argv",
    [
        ["eval", "release", "--dry-run"],
        ["eval", "release", "--case", "F01", "--tag", "x", "--no-judge", "--no-references"],
        ["eval", "release-build"],
        ["eval", "judge", "release-v1-x", "--dataset", "release"],
    ],
)
def test_the_release_commands_parse(argv: list[str]) -> None:
    assert build_parser().parse_args(argv).eval_command in ("release", "release-build", "judge")


# --- release-v2 (Eval 2) ------------------------------------------------------------------------


@pytest.fixture(scope="module")
def release_v2() -> tuple[list[rl.Case], dict[str, Any]]:
    return rl.read_release(V1, "v2")


def test_v2_is_v1_and_24_new_cases(release: Any, release_v2: Any) -> None:
    old, new = [c.case for c in release[0]], [c.case for c in release_v2[0]]
    assert len(new) == release_v2[1]["cases"] == 102 and new[:78] == old
    assert [c.source for c in new[78:]] == ["new"] * 14 + ["conversation"] * 10
    unanswerable = [c for c in release_v2[0] if not c.item.answerable]
    assert len(unanswerable) == 20
    v1_sources = release[1]["sources"]
    assert {k: release_v2[1]["sources"][k] for k in v1_sources} == v1_sources


def test_the_new_dialogues_have_targets_no_other_case_has(release_v2: Any) -> None:
    new = [c for c in release_v2[0] if c.dialogue is not None and c.item.split == "test"]
    targets = [c.item.id for c in new]
    assert len(new) == len(set(targets)) == 10
    assert not set(targets) & {c.item.id for c in release_v2[0] if c not in new}
    for c in new:
        history = " ".join(c.dialogue.history).lower()
        if c.dialogue.kind == "follow_up":  # what it refers to is in the history's questions
            assert any(e.lower() in history for e in c.dialogue.entities_any), c.id


def test_the_reviewed_drafts_are_dev_and_in_no_release_set(release_v2: Any) -> None:
    dev = [q for q in rl.read_new_questions(V1) if q.item.split == "dev"]
    assert len(dev) == 11 and all(q.source for q in dev)
    assert not {q.item.id for q in dev} & {c.item.id for c in release_v2[0]}


def test_every_case_of_v2_has_key_points_for_judge_v2(release_v2: Any) -> None:
    points = rl.points_v2(V1)
    for c in release_v2[0]:
        kp = points[c.item.id]
        assert kp.reference_sha256 == jd.reference_sha256(c.item), c.id
        assert sum(p.absence for p in kp.points) == int(not c.item.answerable), c.id


# The user's rule: a question that misunderstands a real feature needs a second essential point.
MISUNDERSTOOD = {
    "lookup-021", "lookup-022", "lookup-023", "lookup-026", "lookup-027", "lookup-028",
    "lookup-030", "explanation-029", "explanation-030",
}  # fmt: skip


def test_a_bare_refusal_is_enough_only_when_the_thing_does_not_exist() -> None:
    from codegraph.agent.prompts import REFUSAL
    from codegraph.evaluation.judge_v2 import refusal_marks, score

    refusal = REFUSAL.format(commit="0124309")
    for q in rl.read_new_questions(V1):
        if q.item.answerable:
            continue
        essential = [p for p in q.points if p.role == "essential"]
        assert len(essential) == (2 if q.item.id in MISUNDERSTOOD else 1), q.item.id
        marks = refusal_marks(q.points, q.must_not_claim, refusal)
        label = score(q.points, marks, answerable=False)["label"]
        wanted = "incomplete" if q.item.id in MISUNDERSTOOD else "fully correct"
        assert label == wanted, q.item.id


def test_v2_refuses_a_changed_file_and_leaves_v1_alone(tmp_path: Path) -> None:
    v1 = copy_dataset(tmp_path)
    path = rl.release_root(v1) / rl.QUESTIONS_V2
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(DatasetError, match="questions_v2"):
        rl.read_release(v1, "v2")
    with pytest.raises(DatasetError, match="frozen"):
        rl.build_manifest(v1, "v2")
    with pytest.raises(DatasetError, match="frozen"):
        rl.build_new_items(v1, [], tmp_path)
    assert len(rl.read_release(v1)[0]) == 78


def test_a_new_case_must_be_a_test_question() -> None:
    v1_items, verified_items, dialogues = rl.load_sources(V1)
    new_items = rl.load_new(V1)[0]
    case = {"id": "lookup-021", "source": "new", "category": "false_premise"}  # a dev draft
    bad = rl.ReleaseFile.model_validate({"version": "x", "status": "", "cases": [case]})
    with pytest.raises(DatasetError, match="must be a test question"):
        rl.resolve(bad, v1_items, verified_items, dialogues, new_items)


def test_a_v2_run_says_so_and_is_priced_uncached(release_v2: Any) -> None:
    cases, manifest = release_v2
    pick = [c for c in cases if c.id in ("lookup-023", "conv-104")]
    run = rl.run_release(pick, FakeAgent(), FakeCondenser(), CHUNKS, window=3,
                         manifest=manifest, references=False, concurrency=1)  # fmt: skip
    assert run["format"] == "release-v2" and run["dataset"]["version"] == "v2"
    assert rl.run_path(V1, "x", "v2").name == "release-v2-x.json"
    uncached = {"questions": [{"answer": {"cost_usd": c}} for c in (0.004, 0.006)]}
    plan = rl.estimate_uncached(pick, uncached)
    assert plan["agent_runs"] == 4 and plan["agent_usd"] == 0.02  # conv-104 has three turns


def test_drift_lists_the_cases_whose_evidence_changed(release: Any) -> None:
    diff = "\n".join(
        [
            "--- a/fastapi/exception_handlers.py",
            "+++ b/fastapi/exception_handlers.py",
            "@@ -20,2 +20,3 @@ async def x",
            "--- /dev/null",
            "+++ b/new.py",
            "@@ -0,0 +1,9 @@",
        ]
    )
    changed = rl.changed_lines(diff)
    assert changed == {"fastapi/exception_handlers.py": [(20, 21)]}
    found = rl.drifted(release[0], changed)
    assert "lookup-001" in found and "lookup-010" not in found
    assert rl.drifted(release[0], {}) == []


# --- release-v2's gate --------------------------------------------------------------------------


@pytest.fixture
def v2_gate(settings: Settings) -> tuple[GateFile, dict[str, Any], dict[str, Expected]]:
    from codegraph.evaluation.gate import expected_for_gate, load_runs

    gate = read_gate(ROOT / "gate.yaml")
    return gate, load_runs(ROOT, gate), expected_for_gate(settings, ROOT, gate)


def test_the_v2_gate_holds_the_approved_limits(v2_gate: Any) -> None:
    (gated,) = v2_gate[0].runs
    assert (gated.dataset, gated.judge) == ("release-v2", "claude-haiku-5-5")
    assert gated.thresholds["invented"].max == 0  # fixed
    assert gated.thresholds["unscored"].max == 1
    assert {s.name: s.min if s.min is not None else s.max for s in gated.slices} == {
        "fully_correct": 0.55, "fully_correct_lookup": 0.71, "fully_correct_multi_hop": 0.42,
        "fully_correct_conversation": 0.50, "fully_correct_missing_features": 0.35,
        "completeness": 0.68, "wrong_claims": 0.11, "unneeded_not_found": 0.65,
        "evidence_in_context": 0.82, "multi_hop_evidence": 0.76, "verified_evidence": 0.73,
        "evidence_cited": 0.77, "verified_library_citations": 0.68, "route": 0.80,
        "grounded": 0.97, "pass_through": 0.75, "entities_kept": 0.66,
    }  # fmt: skip


def failures(v2_gate: Any, change: Any) -> str:
    gate, runs, expected = v2_gate
    run = copy.deepcopy(runs[gate.runs[0].name])
    change(run)
    (result,) = check_gate(gate, {gate.runs[0].name: run}, expected)
    return " | ".join(result.failures)


def test_one_invented_feature_fails_the_gate(v2_gate: Any) -> None:
    def invent(run: Any) -> None:
        case = next(q for q in run["questions"] if q["case"] == "lookup-026")
        case["metrics"]["invented"] = 1.0

    assert failures(v2_gate, lambda run: None) == ""
    assert "invented 1 above the maximum 0" in failures(v2_gate, invent)


def test_unscored_cases_and_another_judge_fail_the_gate(v2_gate: Any) -> None:
    def unscore(*names: str) -> Any:
        def change(run: Any) -> None:
            for q in run["questions"]:
                if q["case"] in names:
                    q["metrics"]["fully_correct"] = None

        return change

    gate, runs, _ = v2_gate
    judged = [q for q in runs[gate.runs[0].name]["questions"] if q["answerable"]]
    already = [q["case"] for q in judged if q["metrics"].get("fully_correct") is None]
    scored = [q["case"] for q in judged if q["metrics"].get("fully_correct") is not None]
    assert failures(v2_gate, unscore(*scored[: 1 - len(already)])) == ""  # one is allowed
    assert "unscored 2" in failures(v2_gate, unscore(*scored[: 2 - len(already)]))
    assert "unscored_missing_features 1" in failures(v2_gate, unscore("lookup-026"))
    other = failures(v2_gate, lambda run: run["judge"].update(model="claude-sonnet-5-6"))
    assert "the gate names claude-haiku-5-5" in other
    old = failures(v2_gate, lambda run: run["judge"].update(prompt_version="judge-v2"))
    assert "judge-v2.1" in old


def test_a_large_drop_fails_and_judgments_must_be_of_the_run(v2_gate: Any) -> None:
    from codegraph.evaluation.gate import with_judgments

    def drop(run: Any) -> None:
        right = [q for q in run["questions"] if q["metrics"].get("fully_correct") == 1.0]
        for q in right[:20]:
            q["metrics"]["fully_correct"] = 0.0

    assert re.search(r"fully_correct: 0\.4\d+ below the minimum 0\.55", failures(v2_gate, drop))
    with pytest.raises(ValueError, match="another file"):
        with_judgments({"questions": []}, {"run_sha256": "a", "run": "r", "cases": []}, "b")
    with pytest.raises(ValueError, match="names its judge"):
        GatedRun(name="x", kind="release", dataset="release-v2", split="release",
                 thresholds={"trace_ok": Threshold(min=1)})  # fmt: skip
