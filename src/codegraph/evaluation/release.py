"""The release evaluation (Eval 1): one set of cases from the three frozen sets, one run.

The set (``evals/<dataset>/release/release-v1.yaml``) lists **cases by reference**: a v1 test
question, a verified question or a conversation dialogue, each with its release category. No
content is copied, so the verified set stays byte for byte as provided, and every case keeps
its source's provenance and commit. The manifest (``release-v1.manifest.json``, written once by
``codegraph eval release-build``) records the set's sha256 and the sha256 of every source file
the cases are read from; ``read_release`` refuses the set when any of them changed, so a change
to a source means a new release version.

A run (``codegraph eval release``) answers every case through the production path:

- a single-turn case: ``Agent.run(question)``, the question string and nothing else;
- a dialogue: every turn through the condenser and ``Agent.run`` (``conversation_eval.play``), as
  the API plays a conversation; only the final turn is scored;
- a **reference** for each follow-up's target: the target question asked alone, in the same
  run, for the follow-up gap (reported, not gated).

**release-v2** (Eval 2) is a second set beside the first, 102 cases: v1's 78, and 14 false
premises and 10 dialogues of ``questions-v2.yaml`` and ``conversations-v2.yaml`` (source
``new``). It is judged by judge-v2 only, against the v2 key points, so its manifest also covers
those files. v1's set, manifest and hashes are untouched.

The reference answers, key points and gold never reach the agent or the condenser: they are read
only by the scoring code and the judge after each answer. Records carry ``case``, ``source`` and
``release_category``; the gate's slices (``codegraph.evaluation.gate``) filter on them.
"""

import hashlib
import json
import re
import statistics
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from codegraph.evaluation import agent_eval as ae
from codegraph.evaluation import conversation_eval as ce
from codegraph.evaluation.build import DatasetPaths
from codegraph.evaluation.dataset import (
    DatasetError,
    EvalItem,
    EvalQuestion,
    read_items,
    write_items,
)
from codegraph.evaluation.points_v2 import PointsV2, PointV2
from codegraph.evaluation.retrieval_metrics import bootstrap_ci

RELEASE_DIR = "release"
RELEASE_VERSION = "v1"
VERSIONS = ("v1", "v2")
QUESTIONS_V2 = "questions-v2.yaml"  # written and reviewed: the items with their key points
ITEMS_V2 = "items-v2.jsonl"  # built from it, with resolved gold
CONVERSATIONS_V2 = "conversations-v2.yaml"
REFERENCE = "reference"  # the release category of the gap's reference answers (not a case)

Source = Literal["v1", "verified", "conversation", "new"]
Category = Literal["lookup", "multi_hop", "false_premise", "conversation"]
CATEGORIES: tuple[Category, ...] = ("lookup", "multi_hop", "false_premise", "conversation")


class DuplicateError(DatasetError):
    pass


class ReleaseCase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str  # the source's own id: a v1 or verified question id, or a dialogue id
    source: Source
    category: Category


class ReleaseFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    status: str
    cases: tuple[ReleaseCase, ...] = Field(min_length=1)


@dataclass(frozen=True)
class Case:
    """A resolved case: the item the answer is scored against (the dialogue's target for a
    dialogue), and the dialogue when the case has one."""

    case: ReleaseCase
    item: EvalItem
    dialogue: ce.Dialogue | None = None

    @property
    def id(self) -> str:
        return self.case.id


# --- files --------------------------------------------------------------------------------------


def release_root(v1: DatasetPaths) -> Path:
    return v1.root / RELEASE_DIR


def set_path(v1: DatasetPaths, version: str = RELEASE_VERSION) -> Path:
    return release_root(v1) / f"release-{version}.yaml"


def manifest_path(v1: DatasetPaths, version: str = RELEASE_VERSION) -> Path:
    return release_root(v1) / f"release-{version}.manifest.json"


def results_dir(v1: DatasetPaths) -> Path:
    return release_root(v1) / "results"


def run_path(v1: DatasetPaths, tag: str = "", version: str = RELEASE_VERSION) -> Path:
    return results_dir(v1) / f"release-{version}{f'-{tag}' if tag else ''}.json"


def source_files(v1: DatasetPaths, version: str = RELEASE_VERSION) -> dict[str, Path]:
    """Every file the cases and their key points are read from, by a stable name."""
    from codegraph.evaluation import judge as jd
    from codegraph.evaluation import verified as vf

    verified = vf.set_paths(v1)
    conversations, _ = ce.set_paths(v1.root)
    files = {
        "v1_items": v1.items,
        "v1_key_points": jd.points_path(v1.root),
        "verified_source": vf.source_path(verified.root),
        "verified_items": verified.items,
        "verified_key_points": jd.points_path(verified.root),
        "conversations": conversations,
    }
    if version == "v2":
        from codegraph.evaluation.points_v2 import POINTS_V2_FILE

        root = release_root(v1)
        files |= {
            "key_points_v2": v1.root / POINTS_V2_FILE,
            "questions_v2": root / QUESTIONS_V2,
            "items_v2": root / ITEMS_V2,
            "conversations_v2": root / CONVERSATIONS_V2,
        }
    return files


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_file(path: Path) -> ReleaseFile:
    try:
        return ReleaseFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (yaml.YAMLError, ValidationError) as err:
        raise DatasetError(f"{path}: not a valid release set: {err}") from err


# --- resolving the cases ------------------------------------------------------------------------


def resolve(
    release: ReleaseFile,
    v1_items: Mapping[str, EvalItem],
    verified_items: Mapping[str, EvalItem],
    dialogues: Mapping[str, ce.Dialogue],
    new_items: Mapping[str, EvalItem] | None = None,
) -> list[Case]:
    """Every case resolved to its item (and dialogue), or a ``DatasetError`` naming every
    problem: an unknown id, a v1 or new question outside the test split, a dialogue whose
    target is neither a v1 dev question nor a new test question, a duplicate case, a category
    the case cannot have."""
    new = new_items or {}
    problems: list[str] = []
    seen: set[str] = set()
    cases: list[Case] = []
    for case in release.cases:
        if case.id in seen:
            problems.append(f"{case.id}: listed twice")
        seen.add(case.id)
        if case.source == "conversation":
            dialogue = dialogues.get(case.id)
            fresh = new.get(dialogue.target) if dialogue else None
            target = fresh or (v1_items.get(dialogue.target) if dialogue else None)
            if dialogue is None:
                problems.append(f"{case.id}: no such dialogue")
            elif target is None or target.split != ("test" if fresh else "dev"):
                problems.append(f"{case.id}: target {dialogue.target} is not a v1 dev question")
            elif case.category != "conversation":
                problems.append(f"{case.id}: a dialogue's category is conversation")
            else:
                cases.append(Case(case, target, dialogue))
            continue
        pool = {"v1": v1_items, "verified": verified_items, "new": new}[case.source]
        item = pool.get(case.id)
        if item is None:
            problems.append(f"{case.id}: not in the {case.source} items")
            continue
        if case.source != "verified" and item.split != "test":
            problems.append(f"{case.id}: a {case.source} case must be a test question")
        wanted: tuple[str, ...] = ("lookup", "multi_hop")
        if not item.answerable:
            wanted = ("false_premise",)
        if case.category not in wanted:
            problems.append(f"{case.id}: category {case.category} (expected one of {wanted})")
        cases.append(Case(case, item))
    if problems:
        raise DatasetError("the release set does not resolve:\n  " + "\n  ".join(problems))
    return cases


def load_sources(
    v1: DatasetPaths,
) -> tuple[dict[str, EvalItem], dict[str, EvalItem], dict[str, ce.Dialogue]]:
    from codegraph.evaluation import verified as vf

    v1_items = {i.id: i for i in read_items(v1.items)}
    verified_items = {i.id: i for i in read_items(vf.set_paths(v1).items)}
    dialogues, _ = ce.read_set(v1.root)  # refused if it no longer matches its own manifest
    return v1_items, verified_items, {d.id: d for d in dialogues}


class NewQuestion(BaseModel):
    """One entry of ``questions-v2.yaml``. ``from``, ``review`` and ``nearly`` are its history:
    the draft it came from, what the review changed, what makes a false premise believable."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    item: EvalQuestion
    points: tuple[PointV2, ...] = Field(min_length=1)
    must_not_claim: tuple[str, ...] = ()
    source: str | None = Field(default=None, alias="from")
    review: str | None = None
    nearly: str | None = None

    @property
    def key_points(self) -> PointsV2:
        digest = hashlib.sha256(self.item.reference_answer.encode("utf-8")).hexdigest()
        return PointsV2(
            reference_sha256=digest, points=self.points, must_not_claim=self.must_not_claim
        )


def read_new_questions(v1: DatasetPaths) -> list[NewQuestion]:
    path = release_root(v1) / QUESTIONS_V2
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))["questions"]
        found = [NewQuestion.model_validate(q) for q in raw]
    except (yaml.YAMLError, KeyError, TypeError, ValidationError) as err:
        raise DatasetError(f"{path}: not a valid questions file: {err}") from err
    ids = [q.item.id for q in found]
    if len(set(ids)) != len(ids):
        raise DatasetError(f"{path}: a question id is used twice")
    for q in found:
        absent = [p for p in q.points if p.absence]
        if len(absent) != int(not q.item.answerable):
            raise DatasetError(f"{q.item.id}: exactly the unanswerable have one absence point")
        if absent and (absent[0].role != "essential" or not q.must_not_claim):
            raise DatasetError(f"{q.item.id}: needs an essential absence point and a claim")
    return found


def load_new(
    v1: DatasetPaths,
) -> tuple[dict[str, EvalItem], dict[str, PointsV2], dict[str, ce.Dialogue]]:
    """release-v2's own questions (dev ones too), their key points and its dialogues."""
    questions = read_new_questions(v1)
    items = {i.id: i for i in read_items(release_root(v1) / ITEMS_V2)}
    stale = [
        q.item.id
        for q in questions
        if items.get(q.item.id) is None or items[q.item.id].question_only() != q.item
    ]
    if stale or len(items) != len(questions):
        raise DatasetError(f"{ITEMS_V2} is not built from {QUESTIONS_V2}: {stale}")
    path = release_root(v1) / CONVERSATIONS_V2
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))["dialogues"]
    dialogues = {d["id"]: ce.Dialogue.model_validate(d) for d in raw}
    wrong = [
        d.id
        for d in dialogues.values()
        if d.target not in items or d.target_question != items[d.target].question
    ]
    if wrong or len(dialogues) != len(raw):
        raise DatasetError(f"{path}: a repeated id, or a target that does not match: {wrong}")
    return items, {q.item.id: q.key_points for q in questions}, dialogues


def build_new_items(v1: DatasetPaths, chunks: Sequence[Any], repo_root: Path) -> int:
    """Write ``items-v2.jsonl`` from the questions; refused once release-v2 is frozen."""
    from codegraph.evaluation.build import build_items, repo_file_lines

    if manifest_path(v1, "v2").exists():
        raise DatasetError("release-v2 is frozen: put a change into a new release version")
    questions = [q.item for q in read_new_questions(v1)]
    items = build_items(questions, chunks, repo_file_lines(repo_root))
    return write_items(release_root(v1) / ITEMS_V2, items)


def points_v2(v1: DatasetPaths, version: str = "v2") -> dict[str, PointsV2]:
    """judge-v2's key points: v1's with the reviewed changes, and the new questions'."""
    from codegraph.evaluation.points_v2 import apply_edits, read_edits

    points = apply_edits(key_points(v1), read_edits(v1.root))
    return points if version == "v1" else {**points, **load_new(v1)[1]}


def _resolved(v1: DatasetPaths, version: str) -> list[Case]:
    v1_items, verified_items, dialogues = load_sources(v1)
    release = read_file(set_path(v1, version))
    if version == "v1":
        return resolve(release, v1_items, verified_items, dialogues)
    new_items, _, new_dialogues = load_new(v1)
    shared = sorted((set(new_items) & set(v1_items)) | (set(new_dialogues) & set(dialogues)))
    if shared:
        raise DuplicateError(f"an id is used in v1 and in the new questions: {shared}")
    everything = {**dialogues, **new_dialogues}
    return resolve(release, v1_items, verified_items, everything, new_items)


def build_manifest(v1: DatasetPaths, version: str = RELEASE_VERSION) -> dict[str, Any]:
    """Resolve the set and freeze it: write its manifest on the first build; afterwards refuse
    a build that would change the set or any source file."""
    path = set_path(v1, version)
    cases = _resolved(v1, version)
    counts = {c: sum(1 for x in cases if x.case.category == c) for c in CATEGORIES}
    manifest = {
        "set": version,
        "file": path.name,
        "sha256": sha256(path),
        "cases": len(cases),
        "categories": counts,
        "sources": {name: sha256(p) for name, p in source_files(v1, version).items()},
    }
    target = manifest_path(v1, version)
    if target.exists():
        existing = json.loads(target.read_text(encoding="utf-8"))
        changed = [k for k in ("sha256", "sources") if existing.get(k) != manifest[k]]
        if changed:
            raise DatasetError(
                f"the release set is frozen ({target.name}) and this build would change "
                f"{' and '.join(changed)}; put the change into a new release version instead"
            )
        return existing
    target.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def read_release(
    v1: DatasetPaths, version: str = RELEASE_VERSION
) -> tuple[list[Case], dict[str, Any]]:
    """The frozen set's cases, refused when the set or any source differs from the manifest."""
    target = manifest_path(v1, version)
    if not target.exists():
        raise DatasetError(
            f"{target} is missing: run 'codegraph eval release-build --set {version}'"
        )
    manifest = json.loads(target.read_text(encoding="utf-8"))
    if sha256(set_path(v1, version)) != manifest["sha256"]:
        raise DatasetError(f"{set_path(v1, version)} no longer matches its manifest's hash")
    for name, path in source_files(v1, version).items():
        if sha256(path) != manifest["sources"].get(name):
            raise DatasetError(f"source {name} ({path}) no longer matches the release manifest")
    return _resolved(v1, version), manifest


def key_points(v1: DatasetPaths) -> dict[str, Any]:
    """The judge's key points for every case and reference: v1's (test questions and the
    dialogues' dev targets) and the verified set's, which share no id."""
    from codegraph.evaluation import judge as jd
    from codegraph.evaluation import verified as vf

    ours = jd.read_points(jd.points_path(v1.root))
    theirs = jd.read_points(jd.points_path(vf.set_paths(v1).root))
    shared = sorted(set(ours) & set(theirs))
    if shared:
        raise DuplicateError(f"key points for the same id in two sources: {shared}")
    return {**ours, **theirs}


def items_by_id(cases: Sequence[Case]) -> dict[str, EvalItem]:
    """The item each record is judged against, by the record's ``id``."""
    return {c.item.id: c.item for c in cases}


# --- the run ------------------------------------------------------------------------------------


def references_for(cases: Sequence[Case]) -> list[EvalItem]:
    """The follow-ups' targets, once each, asked alone in the same run for the gap."""
    found: dict[str, EvalItem] = {}
    for c in cases:
        if c.dialogue is not None and c.dialogue.kind == "follow_up":
            found.setdefault(c.item.id, c.item)
    return list(found.values())


def _labels(record: dict[str, Any], case_id: str, source: str, category: str) -> dict[str, Any]:
    return {**record, "case": case_id, "source": source, "release_category": category}


def run_release(
    cases: Sequence[Case],
    agent: Any,
    condenser: Any,
    chunks: Any,
    *,
    window: int,
    manifest: Mapping[str, Any],
    chunk_lines: Mapping[str, Any] | None = None,
    references: bool = True,
    concurrency: int = 4,
    on_record: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Every case through the production path, in the set's order; then the references."""
    started = datetime.now(UTC)
    clock = time.perf_counter()
    stamp = f"{started:%Y%m%dT%H%M%SZ}"
    tags = ["eval:release"]

    def single(case: Case) -> dict[str, Any]:
        answer = agent.run(
            case.item.question,
            trace_attributes={"tags": tags, "metadata": {"case": case.id}},
        )
        record = ae.question_record(case.item, answer, chunk_lines=chunk_lines)
        return _labels(record, case.id, case.case.source, case.case.category)

    def dialogue(case: Case) -> dict[str, Any]:
        assert case.dialogue is not None
        turns, condensation, answer = ce.play(
            case.dialogue,
            agent,
            condenser,
            chunks,
            window=window,
            session_id=f"eval-release-{stamp}-{case.id}",
        )
        record = ce.dialogue_record(
            case.dialogue, case.item, turns, condensation, answer, chunk_lines=chunk_lines
        )
        return _labels(record, case.id, "conversation", "conversation")

    def reference(item: EvalItem) -> dict[str, Any]:
        answer = agent.run(item.question, trace_attributes={"tags": [*tags, "eval:reference"]})
        record = ae.question_record(item, answer, chunk_lines=chunk_lines)
        return _labels(record, f"{REFERENCE}:{item.id}", "v1", REFERENCE)

    def task(work: Case | EvalItem) -> dict[str, Any]:
        if isinstance(work, EvalItem):
            record = reference(work)
        elif work.dialogue is not None:
            record = dialogue(work)
        else:
            record = single(work)
        if on_record is not None:
            on_record(record)
        return record

    work: list[Any] = list(cases) + (references_for(cases) if references else [])
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        records = list(pool.map(task, work))
    metadata = agent.metadata(agent.options)
    version = manifest["set"]
    return {
        "format": f"release-{version}",
        "system": "release",
        "split": "release",
        "agent_prompt_version": metadata["agent_prompt_version"],
        "decider_prompt_version": metadata["decider_prompt_version"],
        "config": dict(metadata),
        "condenser": dict(condenser.record),
        "window": window,
        "dataset": {
            "name": f"release-{version}",
            "version": version,
            "sha256": manifest["sha256"],
            "sources": dict(manifest["sources"]),
        },
        "created_at": started.isoformat(timespec="seconds"),
        "wall_seconds": round(time.perf_counter() - clock, 1),
        "questions": records,
    }


# --- what the slices and the report read --------------------------------------------------------


def scored(records: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The release cases' records: the references are not cases."""
    return [r for r in records if r.get("release_category") != REFERENCE]


def matches(record: Mapping[str, Any], selection: Mapping[str, Any]) -> bool:
    """Whether a record is in a slice: each given filter must hold (``categories``,
    ``sources``, ``kinds`` (single for single-turn cases), ``answerable``)."""
    categories = selection.get("categories")
    if categories and record.get("release_category") not in categories:
        return False
    sources = selection.get("sources")
    if sources and record.get("source") not in sources:
        return False
    kinds = selection.get("kinds")
    if kinds and record.get("kind", "single") not in kinds:
        return False
    answerable = selection.get("answerable")
    return answerable is None or bool(record.get("answerable")) == answerable


def case_cost(record: Mapping[str, Any]) -> float | None:
    """What a case cost: every turn of a dialogue, the answer of a single-turn case."""
    if "dialogue" in record:
        return record["metrics"].get("dialogue_cost_usd")
    return record["answer"].get("cost_usd")


def slice_value(
    records: Sequence[Mapping[str, Any]], selection: Mapping[str, Any], metric: str
) -> tuple[float | None, int]:
    """The mean of ``metric`` over a slice's cases that have it, and how many have it."""
    values = [r["metrics"].get(metric) for r in scored(records) if matches(r, selection)]
    kept = [float(v) for v in values if v is not None]
    return (statistics.mean(kept) if kept else None), len(kept)


def follow_up_gap(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Follow-ups' correctness against their targets asked alone in the same run (points
    below; positive is worse in conversation). Reported, not gated."""
    alone = {
        r["id"]: r["metrics"].get("correctness")
        for r in records
        if r.get("release_category") == REFERENCE
    }
    pairs = [
        (alone[r["id"]], r["metrics"].get("correctness"))
        for r in scored(records)
        if r.get("kind") == "follow_up"
        and alone.get(r["id"]) is not None
        and r["metrics"].get("correctness") is not None
    ]
    if not pairs:
        return {"n": 0}
    diffs = [100 * (a - c) for a, c in pairs]
    low, high = bootstrap_ci(diffs) if len(diffs) > 1 else (diffs[0], diffs[0])
    return {
        "n": len(pairs),
        "alone": round(100 * statistics.mean(a for a, _ in pairs), 1),
        "in_conversation": round(100 * statistics.mean(c for _, c in pairs), 1),
        "gap_points": round(statistics.mean(diffs), 1),
        "gap_interval": [round(low, 1), round(high, 1)],
    }


def summarize(run: Mapping[str, Any]) -> dict[str, Any]:
    records = scored(run["questions"])
    costs = [case_cost(r) for r in records]
    known = [c for c in costs if c is not None]
    by_category: dict[str, Any] = {}
    for category in CATEGORIES:
        rows = [r for r in records if r.get("release_category") == category]
        value, n = slice_value(rows, {}, "correctness")
        by_category[category] = {"cases": len(rows), "judged": n, "correctness": value}
    return {
        "cases": len(records),
        "references": len(run["questions"]) - len(records),
        "by_category": by_category,
        "correctness": slice_value(records, {}, "correctness")[0],
        "follow_up_gap": follow_up_gap(run["questions"]),
        "cost_usd_cases": round(sum(known), 4) if len(known) == len(costs) else None,
        "cost_usd_all": round(sum(case_cost(r) or 0.0 for r in run["questions"]), 4),
        "statuses": {
            s: sum(1 for r in records if r["answer"]["status"] == s)
            for s in ("answered", "partial", "refused")
        },
        "agent": ae.summarize(records),
    }


def format_summary(run: Mapping[str, Any]) -> str:
    s = run["summary"]

    def pct(value: float | None) -> str:
        return "-" if value is None else f"{100 * value:.1f}"

    lines = [
        f"release run: {s['cases']} cases (+{s['references']} references), "
        f"statuses {s['statuses']}",
        f"  correctness, all cases: {pct(s['correctness'])}",
    ]
    for category, c in s["by_category"].items():
        lines.append(
            f"  {category:<14} {c['cases']:>3} cases, correctness {pct(c['correctness'])}"
            f" ({c['judged']} judged)"
        )
    gap = s["follow_up_gap"]
    if gap.get("n"):
        lines.append(
            f"  follow-ups {gap['in_conversation']} against {gap['alone']} asked alone "
            f"(gap {gap['gap_points']:+.1f}, interval {gap['gap_interval']}, n={gap['n']}; "
            "reported, not gated)"
        )
    cost = s["cost_usd_cases"]
    lines.append(
        "  cost: cases "
        + ("unknown" if cost is None else f"${cost:.3f}")
        + f", with references ${s['cost_usd_all']:.3f}"
        + (
            f", judge ${run['judge'].get('cost_usd', 0):.4f}"
            if isinstance(run.get("judge"), Mapping)
            else ""
        )
    )
    return "\n".join(lines)


# --- the price, before a run --------------------------------------------------------------------

# The committed runs the price is read from: the latest per-source runs of the same agent.
UNCACHED_RUN = ("results/agent", "agent-v2-test-dstar-uncached")  # its cost per agent run
PRICE_RUNS = {
    "v1": ("results/agent", "agent-v2-test-dstar-fix1"),
    "verified": ("verified/results/agent", "agent-v2-test-verified-fix1"),
    "conversation": ("results/conversation", "conversation-v1-dev-fix1"),
}


def estimate(
    cases: Sequence[Case], runs: Mapping[str, Mapping[str, Any]], *, references: bool = True
) -> dict[str, Any]:
    """The run's cost before it starts: each source's mean and 90th-percentile cost per case
    and judge cost per answer, from its last committed run, times the cases."""

    def stats(run: Mapping[str, Any], cost: Callable[[Mapping[str, Any]], Any]) -> dict:
        values = sorted(float(cost(q) or 0.0) for q in run["questions"])
        judge = (run.get("judge") or {}).get("cost_usd") or 0.0
        return {
            "mean": statistics.mean(values),
            "p90": values[min(len(values) - 1, round(0.9 * (len(values) - 1)))],
            "judge": judge / max(1, len(run["questions"])),
        }

    per = {
        "v1": stats(runs["v1"], lambda q: q["answer"]["cost_usd"]),
        "verified": stats(runs["verified"], lambda q: q["answer"]["cost_usd"]),
        "conversation": stats(runs["conversation"], lambda q: q["metrics"]["dialogue_cost_usd"]),
    }
    counts = {s: sum(1 for c in cases if c.case.source == s) for s in per}
    counts["references"] = len(references_for(cases)) if references else 0
    expected = high = judging = 0.0
    for source, n in counts.items():
        p = per["v1" if source == "references" else source]
        expected += n * p["mean"]
        high += n * p["p90"]
        judging += n * p["judge"]
    return {
        "cases": counts,
        "per_case_usd": {s: {k: round(v, 5) for k, v in p.items()} for s, p in per.items()},
        "agent_usd": {"expected": round(expected, 3), "high": round(high, 3)},
        "judge_usd": round(judging, 3),
        "total_usd": {
            "expected": round(expected + judging, 3),
            "high": round(high + judging, 3),
        },
    }


def estimate_uncached(
    cases: Sequence[Case], uncached: Mapping[str, Any], *, references: bool = False
) -> dict[str, Any]:
    """The agent's cost with every cache off: agent runs (a dialogue makes one per turn) times
    the mean and 90th-percentile cost of a run that was measured uncached. No judging."""
    costs = sorted(float(q["answer"]["cost_usd"]) for q in uncached["questions"])
    p90 = costs[round(0.9 * (len(costs) - 1))]
    turns = sum(1 + len(c.dialogue.history) if c.dialogue else 1 for c in cases)
    turns += len(references_for(cases)) if references else 0
    return {
        "cases": len(cases),
        "agent_runs": turns,
        "per_agent_run_usd": {"mean": round(statistics.mean(costs), 5), "p90": round(p90, 5)},
        "agent_usd": round(turns * statistics.mean(costs), 3),
    }


# --- which cases rest on code that a newer release changed --------------------------------------


def changed_lines(diff: str) -> dict[str, list[tuple[int, int]]]:
    """The old side's changed line ranges of a ``git diff -U0``, by file."""
    changed: dict[str, list[tuple[int, int]]] = {}
    path: str | None = None
    for line in diff.splitlines():
        if line.startswith("--- "):
            path = line[6:] if line.startswith("--- a/") else None
        elif path and (hunk := re.match(r"@@ -(\d+)(?:,(\d+))? ", line)):
            start, count = int(hunk[1]), int(hunk[2] or 1)
            changed.setdefault(path, []).append((start, start + max(count, 1) - 1))
    return changed


def drifted(cases: Sequence[Case], changed: Mapping[str, Sequence[tuple[int, int]]]) -> list[str]:
    """The cases whose essential gold, the cited lines or else the chunks, was changed. Their
    reference answers may still hold: this says which to read, not which are wrong. A missing
    feature has no gold, so it is never listed."""

    def touched(item: EvalItem) -> bool:
        spans = [
            (span.file_path, span.start_line, span.end_line)
            for group in item.resolved_gold
            if group.role == "essential"
            for span in (group.citations or group.chunks)
        ]
        return any(
            a <= end and start <= b for f, start, end in spans for a, b in changed.get(f, ())
        )

    return [c.id for c in cases if touched(c.item)]
