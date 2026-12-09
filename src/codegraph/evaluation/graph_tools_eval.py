"""Evaluation of the graph tools on the structural questions (Stage 5.7).

Each question's hand-written plan (``tool-plans-v1.yaml``, fixed in 5.1) is run through
the ``GraphToolkit``: every call is traced, and the calls' chunks and nodes are pooled in
call order. Per question:

    essential_recall  the share of essential gold groups with a returned chunk (a group
                      is matched as in Stage 3: any of its chunks, or their equivalents)
    complete          1 when every essential group is found
    all_recall        the share of all gold groups found, supporting ones included
    precision         the result's nodes that belong to some gold group, over all the
                      result's nodes (the start excluded). Meaningful because structural
                      gold lists every member of the set; None when nothing came back
    entity            whether the first call's name resolved to one of the dataset's
                      ``entities`` (None for a question with none, or when the call starts
                      from a description rather than a name)

Means are reported for the graph-answerable structural questions (the done-when rule),
for every structural question, and for the multi-hop ``get_path`` checks apart.

**Hybrid search, side by side.** Stage 3's configuration C (``c-rerank50``) ranked every
question; its run file gives, with no new API calls, C's essential recall at 10 and at the
graph result's own size (its number of chunks, at most the 20 the run file holds).

**Entity resolution on its own.** Every qualified name in the dataset's ``entities`` (all
70 questions), written three ways: the short name, the last two dotted parts
(``APIRouter.api_route``), and a public re-export where a package ``__init__`` imports it
(``fastapi.Depends``). Names only, no search: the top candidate must be the entity.
"""

import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from codegraph.evaluation.build import DatasetPaths
from codegraph.evaluation.dataset import EvalItem, ResolvedGroup
from codegraph.evaluation.retrieval_eval import Backend, read_run, run_path
from codegraph.evaluation.retrieval_metrics import GroupRank, group_ranks
from codegraph.evaluation.tool_plans import TOOL_PLANS_VERSION, QuestionPlan, ToolPlans
from codegraph.graph.entities import EntityResolver, is_identifier, normalize_name, plain_name
from codegraph.graph.store import GraphStore
from codegraph.graph.tools import GraphToolkit

RUN_FORMAT = 1
GRAPH_METRICS = ("essential_recall", "complete", "all_recall", "precision")
HYBRID_CONFIG = "c-rerank50"  # Stage 3's default, configuration C
HYBRID_DEPTH = 20  # what a Stage 3 run file holds per question
SLICES = ("structural_graph", "structural_all", "path_check")


def results_dir(paths: DatasetPaths) -> Path:
    return paths.root / "results" / "graph-tools"


def graph_run_path(paths: DatasetPaths, split: str) -> Path:
    return results_dir(paths) / f"plans-{TOOL_PLANS_VERSION}-{split}.json"


# --- scoring --------------------------------------------------------------------------


def node_in_group(node_id: str, group: ResolvedGroup) -> bool:
    return any(chunk_id.split("#part")[0] == node_id for chunk_id in group.match_ids)


def score(item: EvalItem, chunk_ids: Sequence[str], nodes: Sequence[str]) -> dict[str, Any]:
    ranks = group_ranks(item, chunk_ids)
    essential = [g for g in ranks if g.role == "essential"]
    found = [g for g in essential if g.rank is not None]
    precision = None
    if nodes:
        hits = sum(any(node_in_group(n, g) for g in item.resolved_gold) for n in nodes)
        precision = hits / len(nodes)
    return {
        "essential_recall": len(found) / len(essential),
        "complete": float(len(found) == len(essential)),
        "all_recall": sum(g.rank is not None for g in ranks) / len(ranks),
        "precision": precision,
    }


def hybrid_scores(item: EvalItem, retrieved: Sequence[str], k: int) -> dict[str, float]:
    """Configuration C's essential recall at 10 and at the graph result's size."""

    def recall_at(n: int) -> float:
        ranks: list[GroupRank] = group_ranks(item, list(retrieved)[:n])
        essential = [g for g in ranks if g.role == "essential"]
        return sum(g.rank is not None for g in essential) / len(essential)

    size = max(1, min(k, HYBRID_DEPTH))
    return {"recall@10": recall_at(10), "recall@size": recall_at(size), "size": size}


def slice_of(item: EvalItem, plan: QuestionPlan) -> str:
    if item.category == "multi_hop":
        return "path_check"
    return "structural_graph" if plan.graph_answerable else "structural_other"


def aggregate(records: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Means per slice; None values are left out of a mean."""
    groups: dict[str, list[Mapping[str, Any]]] = {name: [] for name in SLICES}
    for record in records:
        if record["slice"] in ("structural_graph", "structural_other"):
            groups["structural_all"].append(record)
        if record["slice"] in groups:
            groups[record["slice"]].append(record)
    out: dict[str, dict[str, Any]] = {}
    for name, rows in groups.items():
        if not rows:
            continue
        summary: dict[str, Any] = {"n": len(rows)}
        for metric in GRAPH_METRICS:
            values = [r["metrics"][metric] for r in rows if r["metrics"][metric] is not None]
            summary[metric] = float(np.mean(values)) if values else None
        entity = [r["entity"] for r in rows if r["entity"] is not None]
        summary["entity"] = float(np.mean(entity)) if entity else None
        hybrid = [r["hybrid"] for r in rows if r.get("hybrid")]
        if hybrid:
            summary["hybrid_recall@10"] = float(np.mean([h["recall@10"] for h in hybrid]))
            summary["hybrid_recall@size"] = float(np.mean([h["recall@size"] for h in hybrid]))
        out[name] = summary
    return out


# --- running --------------------------------------------------------------------------


def run_plan(toolkit: GraphToolkit, item: EvalItem, plan: QuestionPlan) -> dict[str, Any]:
    """Run a question's calls, pool their chunks and nodes, and score them."""
    calls: list[dict[str, Any]] = []
    chunk_ids: list[str] = []
    nodes: list[str] = []
    for call in plan.calls:
        context = toolkit.call(call.tool, **call.arguments())
        trace = context.trace
        resolutions = (
            [trace["source"], trace["target"]] if call.tool == "get_path" else [trace["resolution"]]
        )
        result = trace.get("result", {})
        calls.append(
            {
                "tool": call.tool,
                "arguments": call.arguments(),
                "resolved": [
                    {
                        "status": r["status"],
                        "matched_by": r["matched_by"],
                        "top": r["candidates"][0]["id"] if r["candidates"] else None,
                    }
                    for r in resolutions
                ],
                "nodes": context.nodes,
                "chunk_ids": context.chunk_ids,
                "total": result.get("total"),
                "truncated": result.get("truncated"),
                "excluded": result.get("excluded"),
                "more_at_low": result.get("more_at_low"),
                "paths": len(result.get("paths", [])) if call.tool == "get_path" else None,
                "outline_tokens": trace["outline_tokens"],
                "elapsed_ms": trace["elapsed_ms"],
                "outline": context.content,
            }
        )
        chunk_ids.extend(c for c in context.chunk_ids if c not in chunk_ids)
        nodes.extend(n for n in context.nodes if n not in nodes)
    first = calls[0]["resolved"][0]
    first_name = plan.calls[0].name or plan.calls[0].source or ""
    entity = None
    # A description is not an entity, so it is not scored against the dataset's entities.
    if item.entities and is_identifier(normalize_name(first_name)):
        entity = float(first["status"] == "resolved" and first["top"] in item.entities)
    ranks = group_ranks(item, chunk_ids)
    return {
        "id": item.id,
        "category": item.category,
        "split": item.split,
        "slice": slice_of(item, plan),
        "graph_answerable": plan.graph_answerable,
        "metrics": score(item, chunk_ids, nodes),
        "entity": entity,
        "groups": [
            {"role": rank.role, "any_of": list(gold.any_of), "found": rank.rank is not None}
            for gold, rank in zip(item.resolved_gold, ranks, strict=True)
        ],
        "chunk_ids": chunk_ids,
        "nodes": nodes,
        "outline_tokens": sum(c["outline_tokens"] for c in calls),
        "elapsed_ms": round(sum(c["elapsed_ms"] for c in calls), 1),
        "calls": calls,
    }


def select(
    plans: ToolPlans, items: Sequence[EvalItem], split: str
) -> list[tuple[EvalItem, QuestionPlan]]:
    by_id = plans.by_question()
    return [
        (item, by_id[item.id])
        for item in items
        if item.id in by_id and item.answerable and (split == "all" or item.split == split)
    ]


def run_graph_tools_eval(
    toolkit: GraphToolkit,
    plans: ToolPlans,
    items: Sequence[EvalItem],
    backend: Backend,
    *,
    split: str,
    dataset: Mapping[str, Any],
    hybrid_run: Mapping[str, Any] | None = None,
    on_question: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    selected = select(plans, items, split)
    if not selected:
        raise ValueError(f"no planned questions in split {split!r}")
    plan_of = {item.id: plan for item, plan in selected}
    retrieved = {}
    if hybrid_run is not None:
        retrieved = {q["id"]: q["retrieved"] for q in hybrid_run["questions"]}

    def task(item: EvalItem) -> dict[str, Any]:
        record = run_plan(toolkit, item, plan_of[item.id])
        if item.id in retrieved:
            record["hybrid"] = hybrid_scores(item, retrieved[item.id], len(record["chunk_ids"]))
        if on_question is not None:
            on_question(record)
        return record

    started = datetime.now(UTC)
    clock = time.perf_counter()
    run_name = f"graph-tools plans-{TOOL_PLANS_VERSION} {split} {started:%Y-%m-%dT%H:%M:%SZ}"
    records, info = backend.run(
        [item for item, _ in selected],
        task,
        run_name=run_name,
        description=f"Graph tools on the planned structural questions ({split})",
        metadata={"plans": TOOL_PLANS_VERSION, "split": split, "dataset": str(dataset["name"])},
    )
    return {
        "format": RUN_FORMAT,
        "plans": TOOL_PLANS_VERSION,
        "split": split,
        "dataset": dict(dataset),
        "graph": toolkit.store.fingerprint.model_dump(),
        "hybrid_config": HYBRID_CONFIG if hybrid_run is not None else None,
        "created_at": started.isoformat(timespec="seconds"),
        "wall_seconds": round(time.perf_counter() - clock, 1),
        "langfuse": info,
        "metrics": aggregate(records),
        "questions": records,
    }


def read_hybrid_run(paths: DatasetPaths, split: str) -> dict[str, Any] | None:
    """Stage 3's configuration C run on the split, or None when there is none."""
    path = run_path(paths, HYBRID_CONFIG, split)
    return read_run(path) if path.exists() else None


# --- entity resolution on its own -----------------------------------------------------


def name_forms(store: GraphStore, entity: str) -> dict[str, str]:
    """The ways a person writes ``entity``: short, two dotted parts, public re-export."""
    plain = plain_name(entity)
    parts = plain.split(".")
    forms = {"short": parts[-1]}
    if len(parts) >= 2:
        forms["dotted"] = ".".join(parts[-2:])
    exports = []
    for edge in store.in_edges(entity, ["IMPORTS"]):
        source = store.node(edge.source)
        if (
            source is None
            or source.kind != "module"
            or not (source.file_path or "").endswith("__init__.py")
        ):
            continue
        for site in edge.sites:
            bound = site.alias or (site.as_written or "").rsplit(".", 1)[-1]
            exports.append(f"{edge.source}.{bound}")
    if exports:
        forms["reexport"] = min(exports, key=lambda n: (len(n), n))
    return forms


def entity_check(resolver: EntityResolver, items: Sequence[EvalItem]) -> dict[str, Any]:
    entities = sorted({e for item in items for e in item.entities})
    rows = []
    for entity in entities:
        if resolver.store.node(entity) is None:
            rows.append({"entity": entity, "form": "-", "written": entity, "outcome": "not_a_node"})
            continue
        for form, written in name_forms(resolver.store, entity).items():
            resolution = resolver.resolve(written)
            if resolution.status == "resolved":
                top = resolution.candidates[0].node.id
                outcome = "correct" if top == entity else "wrong"
            else:
                outcome = resolution.status
                top = None
            rows.append(
                {"entity": entity, "form": form, "written": written, "outcome": outcome, "top": top}
            )
    summary: dict[str, dict[str, int]] = {}
    for row in rows:
        counts = summary.setdefault(row["form"], {})
        counts[row["outcome"]] = counts.get(row["outcome"], 0) + 1
    return {"entities": len(entities), "summary": summary, "rows": rows}


# --- reports --------------------------------------------------------------------------


def _pct(value: float | None) -> str:
    return "  -  " if value is None else f"{100 * value:5.1f}"


def format_run(run: Mapping[str, Any]) -> str:
    lines = [f"graph tools, plans {run['plans']}, split {run['split']}"]
    lines.append(
        f"  {'question':<16} {'ess.rec':>7} {'all.rec':>7} {'prec':>6} {'entity':>6} "
        f"{'nodes':>5} {'tokens':>6} {'C@10':>6} {'C@size':>6}"
    )
    for q in run["questions"]:
        m, h = q["metrics"], q.get("hybrid") or {}
        entity = "-" if q["entity"] is None else ("yes" if q["entity"] else "no")
        mark = "" if q["graph_answerable"] else " *"
        lines.append(
            f"  {q['id'] + mark:<16} {_pct(m['essential_recall']):>7} {_pct(m['all_recall']):>7} "
            f"{_pct(m['precision']):>6} {entity:>6} {len(q['nodes']):>5} "
            f"{q['outline_tokens']:>6} {_pct(h.get('recall@10')):>6} "
            f"{_pct(h.get('recall@size')):>6}"
        )
    lines.append("  (* not graph-answerable: left out of the done-when rule)")
    lines.append("")
    lines.append(
        f"  {'slice':<18} {'n':>3} {'ess.rec':>7} {'complete':>8} {'prec':>6} "
        f"{'C@10':>6} {'C@size':>6}"
    )
    for name, s in run["metrics"].items():
        lines.append(
            f"  {name:<18} {s['n']:>3} {_pct(s['essential_recall']):>7} {_pct(s['complete']):>8} "
            f"{_pct(s['precision']):>6} {_pct(s.get('hybrid_recall@10')):>6} "
            f"{_pct(s.get('hybrid_recall@size')):>6}"
        )
    url = (run.get("langfuse") or {}).get("experiment_url")
    if url:
        lines.append(f"  Langfuse: {url}")
    return "\n".join(lines)


def format_misses(run: Mapping[str, Any]) -> str:
    """Every essential group not found, with what each call resolved to and returned."""
    lines = []
    for q in run["questions"]:
        missed = [g for g in q["groups"] if g["role"] == "essential" and not g["found"]]
        if not missed:
            continue
        lines.append(f"{q['id']}: missed {[g['any_of'] for g in missed]}")
        for call in q["calls"]:
            lines.append(f"  {call['tool']} {call['arguments']} -> {call['resolved']}")
            lines.append(f"    nodes {call['nodes']}")
    return "\n".join(lines) if lines else "no essential group missed"


def format_entity_check(check: Mapping[str, Any]) -> str:
    lines = [f"entity resolution on {check['entities']} dataset entities (names only):"]
    for form, counts in check["summary"].items():
        total = sum(counts.values())
        detail = ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))
        lines.append(f"  {form:<9} {counts.get('correct', 0)}/{total}  ({detail})")
    for row in check["rows"]:
        if row["outcome"] != "correct":
            lines.append(
                f"    {row['outcome']:<11} {row['written']!r} for {row['entity']}"
                f" -> {row.get('top')}"
            )
    return "\n".join(lines)
