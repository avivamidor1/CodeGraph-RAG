"""Evaluating the decision layer on the dataset (Stage 6.7).

One run is one backend on one split, every decision in it, question by question (a Langfuse
experiment item per question, or locally). Each backend runs alone, with no fallback, so a
failure is counted, not hidden. Per question:

- **plan** on the question: the route against ``gold_route``, the test policy against
  ``decider/test-policy-v1.yaml`` (accepted, safe, narrowing).
- **grade** on each of the question's sufficiency sets (``decider/sufficiency-v1.yaml``, 10
  chunks each): sufficiency against the set's label; and on the ``retrieved`` set, the grades
  of its first 5 chunks against ``decider/grader-labels-v1.yaml`` (the same chunks, so one
  request serves both, and each chunk is graded in the context the agent will give it).
- **ground** on the reference answer and its false variant (``decider/grounding-v1.yaml``),
  each with the question's gold chunks (every chunk of every gold group).
- **entities** (the ``llm`` run only: the query writer is always Haiku), resolved on the code
  graph without search, against ``entities``.

The run file keeps every decision with its probabilities, so thresholds and summaries are
recomputed from it without new calls. ``summarize`` applies the plan's metrics; thresholds
are tuned on dev and carried to test from the dev run file of the same backend.
"""

import json
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, get_args

from langchain_core.documents import Document

from codegraph.decider import Decider, DeciderError
from codegraph.decider.models import DecisionMeta, Route, TestPolicy
from codegraph.decider.prompts import PROMPT_VERSION
from codegraph.evaluation import decider_metrics as dm
from codegraph.evaluation.build import DatasetPaths
from codegraph.evaluation.dataset import EvalItem
from codegraph.evaluation.decider_gold import TestPolicyGold
from codegraph.evaluation.decider_sets import (
    GRADER_DEPTH,
    GraderQuestion,
    GroundingVariant,
    SufficiencySet,
)
from codegraph.evaluation.retrieval_metrics import group_ranks
from codegraph.ingestion.chunk import Chunk
from codegraph.ingestion.header import embedding_text

RUN_FORMAT = 1
NA = "\u2013"  # an en dash for "no value" in report tables
DECISIONS = ("plan", "grade", "ground", "entities")
ROUTES: tuple[str, ...] = get_args(Route)
POLICIES: tuple[str, ...] = get_args(TestPolicy)


def results_dir(paths: DatasetPaths) -> Path:
    return paths.root / "results" / "decider"


def run_path(paths: DatasetPaths, backend: str, split: str, tag: str = "") -> Path:
    return results_dir(paths) / f"{backend}-{split}{'-' + tag if tag else ''}.json"


# --- Inputs ------------------------------------------------------------------------------------


class Inputs:
    """Everything a run reads: the items, the four label files and the chunks."""

    def __init__(
        self,
        items: Sequence[EvalItem],
        policy: Sequence[TestPolicyGold],
        grader: Sequence[GraderQuestion],
        sufficiency: Sequence[SufficiencySet],
        grounding: Sequence[GroundingVariant],
        chunks: Mapping[str, Chunk],
    ) -> None:
        self.items = {i.id: i for i in items}
        self.policy = {p.id: p for p in policy}
        self.grader = {g.id: g for g in grader}
        self.sets: dict[str, list[SufficiencySet]] = {}
        for s in sufficiency:
            self.sets.setdefault(s.question_id, []).append(s)
        self.grounding = {v.id: v for v in grounding}
        self.chunks = chunks

    def document(self, chunk_id: str) -> Document:
        chunk = self.chunks[chunk_id]
        return Document(
            id=chunk_id,
            page_content=embedding_text(chunk, True),
            metadata={
                "chunk_id": chunk_id,
                "qualified_name": chunk.qualified_name,
                "location": chunk.location,
                "source_kind": chunk.source_kind,
            },
        )

    def gold_documents(self, item: EvalItem) -> list[Document]:
        ids = dict.fromkeys(c.chunk_id for g in item.resolved_gold for c in g.chunks)
        return [self.document(i) for i in ids]


def _meta(meta: DecisionMeta) -> dict[str, Any]:
    return {
        "backend": meta.backend,
        "model": meta.model,
        "cached": meta.cached,
        "elapsed_ms": meta.elapsed_ms,
        "cost_usd": meta.cost_usd,
        "usage": meta.usage,
        "fallback_from": list(meta.fallback_from),
    }


# --- One question ------------------------------------------------------------------------------


def run_question(
    item: EvalItem,
    inputs: Inputs,
    decider: Decider,
    *,
    writer: Any = None,
    decisions: Sequence[str] = DECISIONS,
    filter_recall: Callable[[EvalItem, str], dict[str, float] | None] | None = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "id": item.id,
        "split": item.split,
        "category": item.category,
        "errors": [],
    }

    def attempt(name: str, work: Callable[[], Any]) -> Any:
        try:
            return work()
        except DeciderError as err:
            record["errors"].append({"decision": name, "error": str(err)[:500]})
            return None

    if "plan" in decisions:
        plan = attempt("plan", lambda: decider.plan(item.question))
        if plan is not None:
            gold = inputs.policy[item.id]
            entry = {
                "gold_route": item.gold_route,
                "route": plan.route.label,
                "route_confidence": plan.route.confidence,
                "route_probabilities": plan.route.probabilities,
                "tests": plan.tests.label,
                "tests_confidence": plan.tests.confidence,
                "tests_probabilities": plan.tests.probabilities,
                "tests_accepted": list(gold.accepted),
                "tests_safe": list(gold.safe),
                "meta": _meta(plan.meta),
            }
            if filter_recall is not None and item.answerable:
                entry["recall@10"] = filter_recall(item, plan.tests.label)
            record["plan"] = entry

    if "grade" in decisions:
        grades = []
        for s in inputs.sets.get(item.id, []):
            docs = [inputs.document(c) for c in s.chunk_ids]
            grade = attempt("grade", lambda docs=docs: decider.grade_context(item.question, docs))
            if grade is None:
                continue
            entry = {
                "set": s.id,
                "kind": s.kind,
                "gold": s.sufficient,
                "clean": s.clean,
                "sufficient": grade.sufficient.sufficient,
                "confidence": grade.sufficient.confidence,
                "p": dm.p_yes(
                    grade.sufficient.sufficient,
                    grade.sufficient.probability,
                    grade.sufficient.confidence,
                ),
                "chunks": [[c.chunk_id, c.label, c.confidence] for c in grade.chunks],
                "meta": _meta(grade.meta),
            }
            if s.kind == "retrieved":
                labels = inputs.grader[item.id].chunks
                if [c.chunk_id for c in labels] != list(s.chunk_ids[:GRADER_DEPTH]):
                    raise ValueError(f"{item.id}: grader labels and the set's chunks differ")
                entry["labeled"] = [
                    [c.chunk_id, c.label, grade.chunks[i].label] for i, c in enumerate(labels)
                ]
            grades.append(entry)
        record["grade"] = grades

    if "ground" in decisions and item.id in inputs.grounding:
        variant = inputs.grounding[item.id]
        docs = inputs.gold_documents(item)
        entry = {"kind": variant.kind}
        for which, answer in (
            ("reference", item.reference_answer),
            ("variant", variant.variant(item.reference_answer)),
        ):
            result = attempt(
                "ground", lambda a=answer: decider.check_grounding(item.question, a, docs)
            )
            if result is None:
                entry = None
                break
            entry[which] = {
                "sentences": [
                    [
                        s.index,
                        s.supported,
                        s.confidence,
                        dm.p_yes(s.supported, s.probability, s.confidence),
                    ]
                    for s in result.sentences
                ],
                "meta": _meta(result.meta),
            }
            if which == "variant":
                hits = [i for i, s in enumerate(result.sentences) if variant.changed_text in s.text]
                entry["changed"] = hits[0] if hits else None
        if entry is not None:
            record["ground"] = entry

    if "entities" in decisions and writer is not None:
        extraction = attempt("entities", lambda: writer.extract_entities(item.question))
        if extraction is not None:
            record["entities"] = {
                "gold": list(item.entities),
                "extracted": [
                    [e.text, e.kind, e.status, e.resolved_to] for e in extraction.entities
                ],
                "resolved": list(extraction.resolved),
                "meta": _meta(extraction.meta),
            }

    record["metrics"] = question_metrics(record)
    return record


def question_metrics(record: Mapping[str, Any]) -> dict[str, float | None]:
    """Per-question scores, for Langfuse (at threshold 0.5)."""
    out: dict[str, float | None] = {}
    plan = record.get("plan")
    if plan:
        out["route_correct"] = float(plan["route"] == plan["gold_route"])
        out["tests_accepted"] = float(plan["tests"] in plan["tests_accepted"])
        out["tests_safe"] = float(plan["tests"] in plan["tests_safe"])
    grades = record.get("grade") or []
    if grades:
        out["sufficiency_accuracy"] = dm.mean(float((g["p"] >= 0.5) == g["gold"]) for g in grades)
        labeled = [x for g in grades for x in g.get("labeled", [])]
        if labeled:
            out["chunk_accuracy"] = dm.mean(float(gold == got) for _, gold, got in labeled)
    ground = record.get("ground")
    if ground and ground.get("changed") is not None:
        ref = [s[3] for s in ground["reference"]["sentences"]]
        var = [s[3] for s in ground["variant"]["sentences"]]
        out["reference_grounded"] = float(all(p >= 0.5 for p in ref))
        out["variant_caught"] = float(var[ground["changed"]] < 0.5)
    ents = record.get("entities")
    if ents and ents["gold"]:
        got, gold = set(ents["resolved"]), set(ents["gold"])
        out["entity_recall"] = len(got & gold) / len(gold)
    return out


# --- A run ------------------------------------------------------------------------------------


def run_decider_eval(
    inputs: Inputs,
    decider: Decider,
    backend_runner: Any,
    *,
    backend: str,
    split: str,
    dataset: Mapping[str, Any],
    config: Mapping[str, Any],
    writer: Any = None,
    decisions: Sequence[str] = DECISIONS,
    filter_recall: Callable[[EvalItem, str], dict[str, float] | None] | None = None,
    on_question: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    items = [i for i in inputs.items.values() if split == "all" or i.split == split]
    if not items:
        raise ValueError(f"no questions in split {split!r}")

    def task(item: EvalItem) -> dict[str, Any]:
        record = run_question(
            item,
            inputs,
            decider,
            writer=writer,
            decisions=decisions,
            filter_recall=filter_recall,
        )
        if on_question is not None:
            on_question(record)
        return record

    started = datetime.now(UTC)
    clock = time.perf_counter()
    run_name = f"decider {backend} {split} {started:%Y-%m-%dT%H:%M:%SZ}"
    records, info = backend_runner.run(
        items,
        task,
        run_name=run_name,
        description=f"The decision layer on {backend} ({split})",
        metadata={
            "backend": backend,
            "split": split,
            "prompt_version": PROMPT_VERSION,
            "dataset": str(dataset["name"]),
        },
    )
    return {
        "format": RUN_FORMAT,
        "backend": backend,
        "split": split,
        "decisions": list(decisions),
        "prompt_version": PROMPT_VERSION,
        "config": dict(config),
        "dataset": dict(dataset),
        "created_at": started.isoformat(timespec="seconds"),
        "wall_seconds": round(time.perf_counter() - clock, 1),
        "langfuse": info,
        "questions": records,
    }


def write_run(path: Path, run: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(run, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def read_run(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


# --- Summaries --------------------------------------------------------------------------------


def _sufficiency_points(run: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        {"gold": g["gold"], "p": g["p"], "clean": g["clean"], "kind": g["kind"]}
        for q in run["questions"]
        for g in q.get("grade", [])
    ]


def _grounding_pairs(run: Mapping[str, Any]) -> list[dict[str, Any]]:
    pairs = []
    for q in run["questions"]:
        ground = q.get("ground")
        if not ground or ground.get("changed") is None:
            continue
        pairs.append(
            {
                "id": q["id"],
                "kind": ground["kind"],
                "changed": ground["changed"],
                "reference": [s[3] for s in ground["reference"]["sentences"]],
                "variant": [s[3] for s in ground["variant"]["sentences"]],
            }
        )
    return pairs


def tuned_thresholds(dev_run: Mapping[str, Any]) -> dict[str, float]:
    """The thresholds chosen on dev: sufficiency by accuracy on all sets, grounding by the
    mean of catch rate and 1 - false alarm."""
    points = _sufficiency_points(dev_run)
    pairs = _grounding_pairs(dev_run)
    return {
        "sufficient": dm.tune(lambda t: dm.sufficiency_scores(points, t)["all"]["accuracy"]),
        "supported": dm.tune(dm.balanced_grounding(pairs)),
    }


def _calls(run: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {d: [] for d in DECISIONS}
    for q in run["questions"]:
        if "plan" in q:
            out["plan"].append(q["plan"]["meta"])
        out["grade"] += [g["meta"] for g in q.get("grade", [])]
        ground = q.get("ground")
        if ground:
            out["ground"] += [ground["reference"]["meta"], ground["variant"]["meta"]]
        if "entities" in q:
            out["entities"].append(q["entities"]["meta"])
    return out


def cost_and_latency(run: Mapping[str, Any]) -> dict[str, Any]:
    out = {}
    for decision, metas in _calls(run).items():
        if not metas:
            continue
        fresh = [m["elapsed_ms"] for m in metas if not m["cached"]]
        costs = [m["cost_usd"] for m in metas]
        out[decision] = {
            "n": len(metas),
            "uncached": len(fresh),
            "p50_ms": dm.percentile(fresh, 50),
            "p95_ms": dm.percentile(fresh, 95),
            "cost_per_1000_usd": (
                None if any(c is None for c in costs) else 1000 * dm.mean(costs)  # type: ignore[operator]
            ),
            "input_tokens_mean": dm.mean(m["usage"].get("input", 0) for m in metas),
            "models": sorted({m["model"] for m in metas}),
        }
    return out


def summarize(run: Mapping[str, Any], thresholds: Mapping[str, float] | None = None) -> dict:
    qs = run["questions"]
    out: dict[str, Any] = {
        "backend": run["backend"],
        "split": run["split"],
        "questions": len(qs),
        "errors": sum(len(q["errors"]) for q in qs),
    }
    plans = [q["plan"] for q in qs if "plan" in q]
    if plans:
        gold = [p["gold_route"] for p in plans]
        got = [p["route"] for p in plans]
        pairs = [(p["route_confidence"], p["route"] == p["gold_route"]) for p in plans]
        out["route"] = {
            "n": len(plans),
            "accuracy": dm.mean(float(ok) for _, ok in pairs),
            "per_route": dm.per_label(gold, got, ROUTES),
            "confusion": dm.confusion(gold, got, ROUTES),
            "by_confidence": dm.by_bucket(pairs),
            "coverage": dm.coverage(pairs),
        }
        narrowing_possible = sum(any(t != "include" for t in p["tests_accepted"]) for p in plans)
        out["tests"] = {
            "n": len(plans),
            "accuracy": dm.mean(float(p["tests"] in p["tests_accepted"]) for p in plans),
            "safe_rate": dm.mean(float(p["tests"] in p["tests_safe"]) for p in plans),
            "narrowing": dm.mean(
                float(p["tests"] != "include" and p["tests"] in p["tests_safe"]) for p in plans
            ),
            "narrowing_possible": narrowing_possible / len(plans),
            "chosen": {t: sum(p["tests"] == t for p in plans) for t in POLICIES},
            "by_confidence": dm.by_bucket(
                [(p["tests_confidence"], p["tests"] in p["tests_accepted"]) for p in plans]
            ),
        }
        recalls = [p["recall@10"] for p in plans if p.get("recall@10")]
        if recalls:
            out["tests"]["recall@10_none"] = dm.mean(r["none"] for r in recalls)
            out["tests"]["recall@10_chosen"] = dm.mean(r["chosen"] for r in recalls)
            out["tests"]["recall@10_n"] = len(recalls)
    labeled = [x for q in qs for g in q.get("grade", []) for x in g.get("labeled", [])]
    if labeled:
        gold = [x[1] for x in labeled]
        got = [x[2] for x in labeled]
        two = lambda labels: ["relevant" if x == "relevant" else "other" for x in labels]  # noqa: E731
        out["chunks"] = {
            "n": len(labeled),
            "accuracy": dm.mean(float(a == b) for a, b in zip(gold, got, strict=True)),
            "kappa": dm.cohen_kappa(gold, got),
            "accuracy_two": dm.mean(
                float(a == b) for a, b in zip(two(gold), two(got), strict=True)
            ),
            "kappa_two": dm.cohen_kappa(two(gold), two(got)),
            "relevant_recall": dm.per_label(gold, got, ("relevant",))["relevant"]["recall"],
            "per_label": dm.per_label(gold, got, ("relevant", "partial", "irrelevant")),
            "confusion": dm.confusion(gold, got, ("relevant", "partial", "irrelevant")),
        }
    points = _sufficiency_points(run)
    if points:
        out["sufficiency"] = {"at_0.5": dm.sufficiency_scores(points, 0.5)}
        if thresholds:
            t = thresholds["sufficient"]
            out["sufficiency"]["at_tuned"] = dm.sufficiency_scores(points, t)
    pairs = _grounding_pairs(run)
    if pairs:
        out["grounding"] = {"at_0.5": dm.grounding_scores(pairs, 0.5)}
        if thresholds:
            out["grounding"]["at_tuned"] = dm.grounding_scores(pairs, thresholds["supported"])
    ents = [q["entities"] for q in qs if "entities" in q]
    if ents:
        with_gold = [e for e in ents if e["gold"]]
        tp = sum(len(set(e["resolved"]) & set(e["gold"])) for e in with_gold)
        out["entities"] = {
            "questions_with_gold": len(with_gold),
            "recall": tp / sum(len(e["gold"]) for e in with_gold) if with_gold else None,
            "precision": (tp / n if (n := sum(len(e["resolved"]) for e in with_gold)) else None),
            "names_without_gold": sum(
                sum(x[1] == "name" for x in e["extracted"]) for e in ents if not e["gold"]
            ),
        }
    out["calls"] = cost_and_latency(run)
    if thresholds:
        out["thresholds"] = dict(thresholds)
    return out


def flips(a: Mapping[str, Any], b: Mapping[str, Any]) -> dict[str, Any]:
    """How many labels differ between two runs of the same backend and split."""
    qa = {q["id"]: q for q in a["questions"]}
    counts = {
        "route": [0, 0],
        "tests": [0, 0],
        "chunk": [0, 0],
        "sufficient": [0, 0],
        "sentence": [0, 0],
    }

    def add(key: str, x: Any, y: Any) -> None:
        counts[key][0] += int(x != y)
        counts[key][1] += 1

    for q in b["questions"]:
        p = qa.get(q["id"])
        if p is None:
            continue
        if "plan" in p and "plan" in q:
            add("route", p["plan"]["route"], q["plan"]["route"])
            add("tests", p["plan"]["tests"], q["plan"]["tests"])
        ga = {g["set"]: g for g in p.get("grade", [])}
        for g in q.get("grade", []):
            if g["set"] in ga:
                add("sufficient", ga[g["set"]]["sufficient"], g["sufficient"])
                for x, y in zip(ga[g["set"]]["chunks"], g["chunks"], strict=False):
                    add("chunk", x[1], y[1])
        if p.get("ground") and q.get("ground"):
            for which in ("reference", "variant"):
                for x, y in zip(
                    p["ground"][which]["sentences"], q["ground"][which]["sentences"], strict=False
                ):
                    add("sentence", x[1], y[1])
    return {k: {"flipped": v[0], "n": v[1]} for k, v in counts.items()}


# --- Reports ----------------------------------------------------------------------------------


def _pct(value: float | None) -> str:
    return NA if value is None else f"{100 * value:.1f}"


def _money(value: float | None) -> str:
    return NA if value is None else f"${value:.4f}"


def _ms(value: float | None) -> str:
    return NA if value is None else f"{value:.0f}"


def format_comparison(summaries: Sequence[Mapping[str, Any]]) -> str:
    """One Markdown table, a column per backend."""
    rows: list[tuple[str, Callable[[Mapping[str, Any]], str]]] = [
        ("Questions", lambda s: str(s["questions"])),
        ("Errors", lambda s: str(s["errors"])),
        ("Route accuracy", lambda s: _pct(s.get("route", {}).get("accuracy"))),
        ("Test policy accuracy", lambda s: _pct(s.get("tests", {}).get("accuracy"))),
        ("Test policy safe rate", lambda s: _pct(s.get("tests", {}).get("safe_rate"))),
        ("Test policy narrowing", lambda s: _pct(s.get("tests", {}).get("narrowing"))),
        ("C recall@10, no filter", lambda s: _pct(s.get("tests", {}).get("recall@10_none"))),
        ("C recall@10, chosen filter", lambda s: _pct(s.get("tests", {}).get("recall@10_chosen"))),
        ("Chunk grades: accuracy (3 labels)", lambda s: _pct(s.get("chunks", {}).get("accuracy"))),
        (
            "Chunk grades: kappa (3 labels)",
            lambda s: (
                NA if s.get("chunks", {}).get("kappa") is None else f"{s['chunks']['kappa']:.2f}"
            ),
        ),
        (
            "Chunk grades: kappa (relevant or not)",
            lambda s: (
                NA
                if s.get("chunks", {}).get("kappa_two") is None
                else f"{s['chunks']['kappa_two']:.2f}"
            ),
        ),
        ("Recall of relevant chunks", lambda s: _pct(s.get("chunks", {}).get("relevant_recall"))),
    ]
    for key, label in (("at_0.5", "0.5"), ("at_tuned", "tuned")):
        rows += [
            (
                f"Sufficiency accuracy, all ({label})",
                lambda s, k=key: _pct(
                    s.get("sufficiency", {}).get(k, {}).get("all", {}).get("accuracy")
                ),
            ),
            (
                f"Sufficiency accuracy, clean ({label})",
                lambda s, k=key: _pct(
                    s.get("sufficiency", {}).get(k, {}).get("clean", {}).get("accuracy")
                ),
            ),
            (
                f"False 'sufficient', all ({label})",
                lambda s, k=key: _pct(
                    s.get("sufficiency", {}).get(k, {}).get("all", {}).get("false_sufficient")
                ),
            ),
            (
                f"Grounding accuracy ({label})",
                lambda s, k=key: _pct(s.get("grounding", {}).get(k, {}).get("accuracy")),
            ),
            (
                f"False claims caught ({label})",
                lambda s, k=key: _pct(s.get("grounding", {}).get(k, {}).get("catch_rate")),
            ),
            (
                f"True answers flagged ({label})",
                lambda s, k=key: _pct(s.get("grounding", {}).get(k, {}).get("false_alarm")),
            ),
        ]
    rows.append(
        (
            "Thresholds (sufficient, supported)",
            lambda s: (
                ", ".join(f"{v:.2f}" for v in s["thresholds"].values())
                if s.get("thresholds")
                else NA
            ),
        )
    )
    for decision in ("plan", "grade", "ground"):
        rows += [
            (
                f"{decision}: p50 / p95 ms (uncached)",
                lambda s, d=decision: (
                    f"{_ms(s['calls'].get(d, {}).get('p50_ms'))} / "
                    f"{_ms(s['calls'].get(d, {}).get('p95_ms'))}"
                ),
            ),
            (
                f"{decision}: cost per 1,000",
                lambda s, d=decision: _money(s["calls"].get(d, {}).get("cost_per_1000_usd")),
            ),
        ]
    head = "| Metric | " + " | ".join(f"{s['backend']} ({s['split']})" for s in summaries) + " |"
    sep = "|---|" + "---|" * len(summaries)
    lines = [head, sep]
    for label, cell in rows:
        lines.append(f"| {label} | " + " | ".join(cell(s) for s in summaries) + " |")
    return "\n".join(lines)


def recall_at_10(item: EvalItem, ranked: Sequence[str]) -> float:
    ranks = [g for g in group_ranks(item, ranked) if g.role == "essential"]
    return sum(g.rank is not None and g.rank <= 10 for g in ranks) / len(ranks)
