"""Stage 8.13: the CI regression gate on committed evaluation runs.

CI has no secrets and no Langfuse, so it cannot run the agent. ``codegraph eval gate`` reads the
run files committed in ``evals/<dataset>/results/agent/`` instead and checks, for every run
named in ``evals/<dataset>/gate.yaml``:

- **That the run is of this code.** Its prompt versions (the agent's, the decider's, the
  judge's), its configuration (``AgentConfig`` and ``AgentOptions`` as the settings give them,
  and from 8.13 the other settings a run depends on, ``recorded_settings``) and the dataset and
  key points it was scored on must equal the code's. A pull request that changes any of them
  fails until it commits a fresh run (and points the gate at it). A run from before 8.13 has
  no ``settings`` block; that is reported, not failed.
- **That it is good enough.** Each threshold (``min`` or ``max``) on the run's headline numbers:
  the judge's correctness and faithfulness, essential groups in context and cited, route
  accuracy, the trace contract, the cost per 1,000 questions. The thresholds are 8.12's
  results minus a noise margin (8.9 measured a repeat moving a question 7.2 points).

Nothing here calls a service; the run files hold everything.
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

GATE_FILE = "gate.yaml"
GATE_FORMAT = 1


class Threshold(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    min: float | None = None
    max: float | None = None

    @model_validator(mode="after")
    def _one_bound(self) -> "Threshold":
        if self.min is None and self.max is None:
            raise ValueError("a threshold needs min or max")
        return self


class Slice(BaseModel):
    """Eval 1: one bound on a release run: ``metric``'s mean over the cases the filters select
    (each filter left out selects all; ``kinds`` names a dialogue's kind, or ``single``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    metric: str
    categories: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    kinds: tuple[str, ...] = ()
    answerable: bool | None = None
    min: float | None = None
    max: float | None = None
    why: str = ""

    @model_validator(mode="after")
    def _one_bound(self) -> "Slice":
        if self.min is None and self.max is None:
            raise ValueError(f"slice {self.name}: a bound needs min or max")
        return self

    @property
    def selection(self) -> dict[str, Any]:
        return {
            "categories": self.categories,
            "sources": self.sources,
            "kinds": self.kinds,
            "answerable": self.answerable,
        }


class GatedRun(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    # a run file in results/agent/ (results/conversation/ for kind conversation; the release
    # set's results/ for kind release)
    name: str
    kind: Literal["agent", "conversation", "release"] = "agent"
    # Fix 1: the dataset the run was scored on; its run files are in that dataset's folder
    # Eval 2: release-v2's judgments are in a file of their own, one per judge
    dataset: Literal["v1", "verified", "release", "release-v2"] = "v1"
    judge: str | None = None  # release-v2 only: the judge model whose judgments are checked
    split: str
    why: str = ""
    thresholds: dict[str, Threshold] = Field(default_factory=dict)
    slices: list[Slice] = Field(default_factory=list)  # Eval 1: kind release only

    @model_validator(mode="after")
    def _kind(self) -> "GatedRun":
        if (self.kind == "release") != self.dataset.startswith("release"):
            raise ValueError(f"{self.name}: kind release goes with dataset release")
        if (self.judge is None) == (self.dataset == "release-v2"):
            raise ValueError(f"{self.name}: a release-v2 run, and no other, names its judge")
        if self.slices and self.kind != "release":
            raise ValueError(f"{self.name}: only a release run has slices")
        if not self.thresholds and not self.slices:
            raise ValueError(f"{self.name}: a gated run needs thresholds or slices")
        names = [s.name for s in self.slices]
        if len(set(names)) != len(names):
            raise ValueError(f"{self.name}: a slice name is used twice")
        return self


class GateFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    format: int
    runs: list[GatedRun] = Field(min_length=1)

    @model_validator(mode="after")
    def _format(self) -> "GateFile":
        if self.format != GATE_FORMAT:
            raise ValueError(f"gate format {self.format}, expected {GATE_FORMAT}")
        names = [run.name for run in self.runs]
        if len(set(names)) != len(names):
            raise ValueError(f"a run is gated twice (names must be unique): {names}")
        return self


def gate_path(dataset_root: Path) -> Path:
    return dataset_root / GATE_FILE


def read_gate(path: Path) -> GateFile:
    return GateFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


# --- what the code expects --------------------------------------------------------------------


@dataclass(frozen=True)
class Expected:
    """What a run of this code records: the fingerprint, and what it was scored against."""

    fingerprint: Mapping[str, Any]  # prompt versions, config, options, settings
    judge_prompt_version: str
    points_sha256: str
    dataset_sha256: str
    split_sizes: Mapping[str, int]
    # Stage 10.8: what a conversation run of this code records
    condenser: Mapping[str, Any] | None = None  # the condenser's prompt version and settings
    conversation_window: int | None = None
    conversation_set: Mapping[str, Any] | None = None  # the frozen set's sha256 and size
    # Eval 1: the release set's source files and their sha256, as its manifest records them
    release_sources: Mapping[str, str] | None = None


def expected_condenser(settings: Any) -> dict[str, Any]:
    """What ``Condenser.record`` is for these settings (built without a client)."""
    from codegraph.conversation.prompts import CONVERSATION_PROMPT_VERSION

    return {
        "prompt_version": CONVERSATION_PROMPT_VERSION,
        "model": settings.condense_llm_model,
        "effort": settings.condense_llm_effort,
        "thinking": settings.condense_llm_thinking,
        "max_tokens": settings.condense_llm_max_tokens,
    }


def expected_fingerprint(settings: Any) -> dict[str, Any]:
    """The run metadata an agent built from ``settings`` records (``Agent.metadata``)."""
    from codegraph.agent.graph import AgentConfig, recorded_settings
    from codegraph.agent.models import AgentOptions
    from codegraph.agent.node import jsonable
    from codegraph.agent.prompts import AGENT_PROMPT_VERSION
    from codegraph.decider.prompts import PROMPT_VERSION as DECIDER_PROMPT_VERSION

    return {
        "agent_prompt_version": AGENT_PROMPT_VERSION,
        "decider_prompt_version": DECIDER_PROMPT_VERSION,
        "config": jsonable(AgentConfig.from_settings(settings).__dict__),
        "options": jsonable(AgentOptions.from_settings(settings).__dict__),
        "settings": jsonable(recorded_settings(settings)),
    }


def digest(value: Any) -> str:
    """A short hash of a JSON value (keys sorted)."""
    text = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


# --- checking one run -------------------------------------------------------------------------


@dataclass
class GateResult:
    name: str
    failures: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    values: dict[str, float | None] = field(default_factory=dict)
    run_hash: str = ""
    code_hash: str = ""

    @property
    def passed(self) -> bool:
        return not self.failures


def _differences(prefix: str, run: Any, code: Any) -> list[str]:
    """Each place where the run's value and the code's differ, as ``prefix.key: run -> code``."""
    if isinstance(run, Mapping) and isinstance(code, Mapping):
        found = []
        for key in sorted(set(run) | set(code)):
            if key not in run:
                found.append(f"{prefix}.{key}: not in the run (the code has {code[key]!r})")
            elif key not in code:
                found.append(f"{prefix}.{key}: {run[key]!r} in the run, gone from the code")
            else:
                found.extend(_differences(f"{prefix}.{key}", run[key], code[key]))
        return found
    return [] if run == code else [f"{prefix}: {run!r} in the run, {code!r} in the code"]


def expected_for_release(settings: Any, v1: Any, version: str = "v1") -> Expected:
    """What a release run of this code records (Eval 1): the release manifest, read and
    checked against every source file, and the key points of all its cases. release-v2 is
    judged by judge-v2, against its own points."""
    from codegraph.evaluation import judge as jd
    from codegraph.evaluation import points_v2 as p2
    from codegraph.evaluation import release as rl
    from codegraph.evaluation.judge_prompts import JUDGE_PROMPT_VERSION
    from codegraph.evaluation.judge_prompts_v2 import JUDGE_V2_PROMPT_VERSION

    cases, manifest = rl.read_release(v1, version)
    if version == "v2":
        prompt = JUDGE_V2_PROMPT_VERSION
        points = p2.digest(rl.points_v2(v1), [c.item.id for c in cases])
    else:
        prompt, points = JUDGE_PROMPT_VERSION, jd.points_digest(rl.key_points(v1))
    return Expected(
        fingerprint=expected_fingerprint(settings),
        judge_prompt_version=prompt,
        points_sha256=points,
        dataset_sha256=manifest["sha256"],
        split_sizes={"release": len(cases)},
        condenser=expected_condenser(settings),
        conversation_window=settings.app_conversation_window,
        release_sources=dict(manifest["sources"]),
    )


def with_judgments(
    run: Mapping[str, Any], judgments: Mapping[str, Any], run_sha256: str
) -> dict[str, Any]:
    """A release-v2 run with its judge-v2 marks beside each record's own metrics, for the
    slices. The judgments must be of this very file. A case that could not be scored has no
    marks; how many there are is a threshold of its own (``unscored``)."""
    if judgments.get("run_sha256") != run_sha256:
        raise ValueError(f"the judgments are of another file than {judgments.get('run')}")
    rows = {row["case"]: row.get("metrics") or {} for row in judgments["cases"]}
    questions = [{**q, "metrics": {**q["metrics"], **rows[q["case"]]}} for q in run["questions"]]
    return {**run, "questions": questions, "judge": {**judgments["judge"], "separate": True}}


def release_values(run: Mapping[str, Any]) -> dict[str, float | None]:
    """The numbers a release run's thresholds can name (its slices are separate)."""
    from codegraph.evaluation.agent_report import _metric_mean
    from codegraph.evaluation.release import case_cost, scored

    cases = scored(run["questions"])
    costs = [case_cost(r) for r in cases]
    known = [c for c in costs if c is not None]
    marked = {}
    if (run.get("judge") or {}).get("separate"):
        blank = [r for r in cases if r["metrics"].get("fully_correct") is None]
        marked = {
            "invented": float(sum(r["metrics"].get("invented") or 0 for r in cases)),
            "unscored": float(len(blank)),
            "unscored_missing_features": float(sum(not r["answerable"] for r in blank)),
        }
    return {
        **marked,
        "trace_ok": _metric_mean(run["questions"], "trace_ok"),
        "per_1000_usd": 1000 * sum(known) / len(known)
        if known and len(known) == len(costs)
        else None,
        "cases": float(len(cases)),
    }


def run_values(run: Mapping[str, Any]) -> dict[str, float | None]:
    """The numbers a threshold can name, from the run's questions."""
    from codegraph.evaluation.agent_report import _metric_mean, run_row

    row = run_row("run", run)
    questions = run["questions"]
    return {
        "correctness": row["correctness"],
        "correct": row["correct"],
        "faithfulness": row["faithfulness"],
        "claims_cited": row["claims_cited"],
        "pool_recall": row["pool_recall"],
        "essential_cited": row["essential_cited"],
        "route_correct": row["route_correct"],
        "trace_ok": _metric_mean(questions, "trace_ok"),
        "grounded": _metric_mean(questions, "grounded"),
        "citations_library": _metric_mean(questions, "citations_library"),
        "per_1000_usd": row["per_1000_usd"],
        "p95_s": row["p95_s"],
    }


def conversation_values(run: Mapping[str, Any]) -> dict[str, float | None]:
    """The numbers a conversation run's thresholds can name (Stage 10.8)."""
    from codegraph.evaluation.agent_report import _metric_mean

    summary = run.get("summary") or {}
    pt, ent = summary.get("pass_through") or {}, summary.get("entities") or {}
    gap = (summary.get("end_to_end") or {}).get("follow_up") or {}
    follow = [q for q in run["questions"] if q.get("kind") == "follow_up"]
    return {
        "pass_through": pt["passed"] / pt["of"] if pt.get("of") else None,
        "entities_kept": ent["kept"] / ent["of"] if ent.get("of") else None,
        "gap_points": gap.get("gap_points"),
        "follow_up_correctness": _metric_mean(follow, "correctness"),
        "trace_ok": _metric_mean(run["questions"], "trace_ok"),
    }


def check_run(run: Mapping[str, Any], gated: GatedRun, expected: Expected) -> GateResult:
    result = GateResult(gated.name)
    fail, warn = result.failures.append, result.warnings.append
    # Scored on this dataset, this split, in full.
    if run.get("split") != gated.split:
        fail(f"split {run.get('split')!r}, the gate expects {gated.split!r}")
    if gated.kind == "conversation":
        _check_conversation(run, expected, fail)
    elif gated.kind == "release":
        _check_release(run, expected, fail)
    else:
        size = expected.split_sizes.get(gated.split)
        if size is not None and len(run["questions"]) != size:
            fail(f"{len(run['questions'])} questions, the {gated.split} split has {size}")
    dataset = (run.get("dataset") or {}).get("sha256")
    if dataset != expected.dataset_sha256:
        fail(f"dataset {dataset} in the run, {expected.dataset_sha256} in the manifest")
    # Of this code: prompts and configuration.
    recorded = dict(run.get("config") or {})
    code = dict(expected.fingerprint)
    if "settings" not in recorded:
        warn("the run predates 8.13 and does not record its settings; they are not checked")
        code.pop("settings")
    result.run_hash, result.code_hash = digest(recorded), digest(code)
    for difference in _differences("config", recorded, code):
        fail(difference)
    # Judged by this judge, on these key points.
    judge = run.get("judge") or {}
    if not judge:
        fail("the run is not judged ('codegraph eval judge')")
    else:
        if judge.get("prompt_version") != expected.judge_prompt_version:
            fail(
                f"judged with {judge.get('prompt_version')}, the code's judge is "
                f"{expected.judge_prompt_version}"
            )
        if judge.get("points_sha256") != expected.points_sha256:
            fail("judged against other key points than the committed ones")
        if gated.judge is not None and judge.get("model") != gated.judge:
            fail(f"judged by {judge.get('model')}, the gate names {gated.judge}")
        if judge.get("failed"):
            fail(f"questions the judge failed on: {', '.join(judge['failed'])}")
    # Good enough.
    if gated.kind == "release":
        values = release_values(run)
    elif gated.kind == "conversation":
        values = conversation_values(run)
    else:
        values = run_values(run)
    for metric, bound in gated.thresholds.items():
        if metric not in values:
            fail(f"unknown metric {metric!r} (known: {', '.join(sorted(values))})")
            continue
        value = values[metric]
        result.values[metric] = value
        if value is None:
            fail(f"{metric}: not measured in the run")
        elif bound.min is not None and value < bound.min:
            fail(f"{metric} {value:.4g} below the minimum {bound.min:g}")
        elif bound.max is not None and value > bound.max:
            fail(f"{metric} {value:.4g} above the maximum {bound.max:g}")
    for piece in gated.slices:  # Eval 1: a release run's slices
        from codegraph.evaluation.release import slice_value

        value, n = slice_value(run["questions"], piece.selection, piece.metric)
        result.values[piece.name] = value
        if value is None:
            fail(f"{piece.name}: no case has {piece.metric}")
        elif piece.min is not None and value < piece.min - 1e-9:
            fail(f"{piece.name}: {value:.4g} below the minimum {piece.min:g} ({n} cases)")
        elif piece.max is not None and value > piece.max + 1e-9:
            fail(f"{piece.name}: {value:.4g} above the maximum {piece.max:g} ({n} cases)")
    return result


def _check_release(run: Mapping[str, Any], expected: Expected, fail: Any) -> None:
    """A release run: of this release set and its sources, in full, with this condenser."""
    from codegraph.evaluation.release import scored

    sources = (run.get("dataset") or {}).get("sources")
    if sources != dict(expected.release_sources or {}):
        fail("played on other source files than the release manifest names")
    size = expected.split_sizes.get("release")
    if len(scored(run["questions"])) != size:
        fail(f"{len(scored(run['questions']))} cases, the release set has {size}")
    for difference in _differences(
        "condenser", run.get("condenser") or {}, expected.condenser or {}
    ):
        fail(difference)
    if run.get("window") != expected.conversation_window:
        fail(f"window {run.get('window')} in the run, {expected.conversation_window} in the code")


def _check_conversation(run: Mapping[str, Any], expected: Expected, fail: Any) -> None:
    """A conversation run: of this condenser, this window, this frozen set, in full."""
    wanted = expected.conversation_set or {}
    recorded = run.get("conversation_set") or {}
    if recorded.get("sha256") != wanted.get("sha256"):
        fail("played on another conversation set than the frozen one")
    if len(run["questions"]) != wanted.get("dialogues"):
        fail(f"{len(run['questions'])} dialogues, the set has {wanted.get('dialogues')}")
    for difference in _differences(
        "condenser", run.get("condenser") or {}, expected.condenser or {}
    ):
        fail(difference)
    if run.get("window") != expected.conversation_window:
        fail(f"window {run.get('window')} in the run, {expected.conversation_window} in the code")


def check_gate(
    gate: GateFile,
    runs: Mapping[str, Mapping[str, Any] | None],
    expected: Expected | Mapping[str, Expected],
) -> list[GateResult]:
    """Every gated run, against what its dataset expects (one ``Expected`` for all, or one per
    dataset name); a missing run file fails."""
    results = []
    for gated in gate.runs:
        run = runs.get(gated.name)
        wanted = expected if isinstance(expected, Expected) else expected.get(gated.dataset)
        if run is None:
            results.append(GateResult(gated.name, failures=["no committed run file"]))
        elif wanted is None:
            results.append(GateResult(gated.name, failures=[f"unknown dataset {gated.dataset}"]))
        else:
            results.append(check_run(run, gated, wanted))
    return results


def run_folder(dataset_root: Path, gated: GatedRun) -> Path:
    """Where a gated run's file is: its dataset's results folder, by kind."""
    from codegraph.evaluation.release import RELEASE_DIR
    from codegraph.evaluation.verified import SET_FOLDER

    if gated.kind == "release":
        return dataset_root / RELEASE_DIR / "results"
    root = dataset_root if gated.dataset == "v1" else dataset_root / SET_FOLDER
    return root / "results" / gated.kind


def load_runs(dataset_root: Path, gate: GateFile) -> dict[str, dict[str, Any] | None]:
    """The gated runs' files, a release-v2 run with its judge's marks; None for a missing one."""
    from codegraph.evaluation.judge_v2 import file_sha256, judgments_path

    runs: dict[str, dict[str, Any] | None] = {}
    for gated in gate.runs:
        path = run_folder(dataset_root, gated) / f"{gated.name}.json"
        run = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
        if run is not None and gated.judge is not None:
            marks = json.loads(judgments_path(path, gated.judge).read_text(encoding="utf-8"))
            run = with_judgments(run, marks, file_sha256(path))
        runs[gated.name] = run
    return runs


def expected_for_gate(settings: Any, dataset_root: Path, gate: GateFile) -> dict[str, Expected]:
    """What the code expects of a run on each dataset the gate names (v1's folder is
    ``dataset_root``; the verified set's is in it). Reads only committed files."""
    from codegraph.evaluation import judge as jd
    from codegraph.evaluation.build import DatasetPaths
    from codegraph.evaluation.freeze import read_manifest
    from codegraph.evaluation.judge_prompts import JUDGE_PROMPT_VERSION
    from codegraph.evaluation.verified import dataset_paths

    conversation_set = None
    if any(g.kind == "conversation" for g in gate.runs):
        from codegraph.evaluation import conversation_eval as ce

        _, conversation_set = ce.read_set(dataset_root)
    expected = {}
    for name in sorted({g.dataset for g in gate.runs}):
        if name.startswith("release"):
            version = "v2" if name == "release-v2" else "v1"
            expected[name] = expected_for_release(settings, DatasetPaths(dataset_root), version)
            continue
        paths = dataset_paths(DatasetPaths(dataset_root), name)
        manifest = read_manifest(paths.manifest)
        if manifest is None:
            raise FileNotFoundError(f"{paths.manifest} is missing")
        expected[name] = Expected(
            fingerprint=expected_fingerprint(settings),
            judge_prompt_version=JUDGE_PROMPT_VERSION,
            points_sha256=jd.points_digest(jd.read_points(jd.points_path(paths.root))),
            dataset_sha256=manifest["sha256"],
            split_sizes=manifest.get("split") or {},
            condenser=expected_condenser(settings),
            conversation_window=settings.app_conversation_window,
            conversation_set=conversation_set,
        )
    return expected


def format_gate(results: Sequence[GateResult], gate: GateFile) -> str:
    lines = []
    for result, gated in zip(results, gate.runs, strict=True):
        verdict = "PASS" if result.passed else "FAIL"
        lines.append(f"{verdict}  {result.name} ({gated.split})")
        if result.run_hash:
            same = "the same" if result.run_hash == result.code_hash else "different"
            lines.append(
                f"      configuration: run {result.run_hash}, code {result.code_hash} ({same})"
            )
        rows = [(m, b.min, b.max) for m, b in gated.thresholds.items()]
        rows += [(p.name, p.min, p.max) for p in gated.slices]
        for metric, low, high in rows:
            value = result.values.get(metric)
            shown = "-" if value is None else f"{value:.4g}"
            limit = f">= {low:g}" if low is not None else f"<= {high:g}"
            lines.append(f"      {metric:<31} {shown:>8}  {limit}")
        lines.extend(f"      warning: {w}" for w in result.warnings)
        lines.extend(f"      FAIL: {f}" for f in result.failures)
    failed = sum(not r.passed for r in results)
    lines.append("")
    lines.append("gate passed" if not failed else f"gate failed: {failed} of {len(results)} run(s)")
    return "\n".join(lines)
