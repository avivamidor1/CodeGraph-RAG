"""The retrieval evaluation harness: run a named configuration over a split, score it,
save the run, and compare runs.

Named configurations live in ``evals/<dataset>/retrieval-configs.yaml``: each has a
``name``, an optional ``description``, a ``config`` (``RetrievalConfig`` fields) and
an optional ``filter`` (``SearchFilter`` fields).

A run retrieves the top 20 for every answerable question of the split, scores the
gold groups' ranks (``retrieval_metrics``) and writes
``results/retrieval/<name>-<split>.json``: the configuration, the dataset's hash, the
index fingerprint, the reranker model used, latency and cost, the metrics per slice,
and every question's group ranks and retrieved ids. Tables and comparisons are built
from these files alone, without calling any API.

With tracing on, the run is also a Langfuse experiment on the dataset
(``fastapi-0124309-v1``): each question's retrieval trace is linked to its dataset
item, scored with the five metrics, and the run carries their means. Only a frozen
dataset whose items file and Langfuse copy both match the manifest's hash is run.
"""

import asyncio
import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

import numpy as np
import yaml
from pydantic import BaseModel, ConfigDict, Field

from codegraph.evaluation.build import DatasetPaths
from codegraph.evaluation.dataset import DatasetError, EvalItem
from codegraph.evaluation.retrieval_metrics import (
    HEADLINE,
    MAX_K,
    METRICS,
    aggregate,
    group_ranks,
    paired_difference,
    question_slices,
    score_question,
)
from codegraph.retrieval.filters import SearchFilter
from codegraph.retrieval.retriever import RetrievalConfig

CONFIGS_FILE = "retrieval-configs.yaml"
RESULTS_DIR = Path("results") / "retrieval"
SPLITS = ("dev", "test", "all")
RUN_FORMAT = 1


class RunSpec(BaseModel):
    """One named configuration from ``retrieval-configs.yaml``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]*$")
    description: str = ""
    # "hybrid": our retriever (any mode); "qdrant-bm25": Qdrant's server-side BM25,
    # a reference row only (it reads top_k from the config and nothing else).
    searcher: Literal["hybrid", "qdrant-bm25"] = "hybrid"
    # Test-chunk strategy 2 (3.8): leave test chunks out unless the question is about
    # tests, read from the gold label as a stand-in for Stage 6's filter decision.
    tests_filter: Literal["none", "about-tests-oracle"] = "none"

    def filter_for(self, item: EvalItem) -> SearchFilter:
        """The filter for one question: ``filter``, plus strategy 2 when it is on."""
        if self.tests_filter == "none" or item.about_tests:
            return self.filter
        if "test" in self.filter.source_kinds:
            raise ValueError("the oracle test filter cannot apply to a tests-only filter")
        if "test" in self.filter.exclude_source_kinds:
            return self.filter
        return self.filter.model_copy(
            update={"exclude_source_kinds": (*self.filter.exclude_source_kinds, "test")}
        )

    config: RetrievalConfig = RetrievalConfig()
    filter: SearchFilter = SearchFilter()


def configs_path(paths: DatasetPaths) -> Path:
    return paths.root / CONFIGS_FILE


def results_dir(paths: DatasetPaths) -> Path:
    return paths.root / RESULTS_DIR


def run_path(paths: DatasetPaths, name: str, split: str) -> Path:
    return results_dir(paths) / f"{name}-{split}.json"


def read_specs(path: Path) -> dict[str, RunSpec]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    if not isinstance(data, list):
        raise DatasetError(f"{path}: expected a list of configurations")
    specs: dict[str, RunSpec] = {}
    for entry in data:
        spec = RunSpec.model_validate(entry)
        if spec.name in specs:
            raise DatasetError(f"{path}: configuration {spec.name!r} is defined twice")
        specs[spec.name] = spec
    return specs


def select_items(items: Sequence[EvalItem], split: str) -> list[EvalItem]:
    """The answerable questions of the split (unanswerable ones have no gold)."""
    if split not in SPLITS:
        raise ValueError(f"split must be one of {SPLITS}")
    return [i for i in items if i.answerable and (split == "all" or i.split == split)]


# --- Running ---------------------------------------------------------------------------------


class Searcher(Protocol):
    """What the harness needs from a retriever (``HybridRetriever.search``)."""

    def search(self, query: str, config: RetrievalConfig, search_filter: SearchFilter) -> Any: ...


def question_record(item: EvalItem, result: Any) -> dict[str, Any]:
    """One question's entry in a run file: where each gold group was found, and why."""
    retrieved = list(result.chunk_ids)
    ranks = group_ranks(item, retrieved)
    return {
        "id": item.id,
        "slices": question_slices(item),
        "answer_source": item.answer_source,
        "groups": [{"role": g.role, "rank": g.rank} for g in ranks],
        "metrics": score_question(ranks),
        "retrieved": retrieved,
        "elapsed_ms": round(float(result.elapsed_ms), 1),
        "rerank_model": result.rerank_model,
    }


class Backend(Protocol):
    """Runs a task over the questions: locally, or as a Langfuse experiment."""

    def run(
        self,
        items: Sequence[EvalItem],
        task: Callable[[EvalItem], dict[str, Any]],
        *,
        run_name: str,
        description: str,
        metadata: Mapping[str, str],
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """The task's outputs in item order, and where the run can be seen."""
        ...


class LocalBackend:
    def __init__(self, concurrency: int = 1) -> None:
        self.concurrency = concurrency  # questions at once (8.11; wall time only)

    def run(self, items, task, *, run_name, description, metadata):  # type: ignore[no-untyped-def]
        if self.concurrency <= 1:
            return [task(item) for item in items], {}
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(self.concurrency) as pool:
            return list(pool.map(task, items)), {}


class LangfuseBackend:
    """Each question is an item of a Langfuse experiment on the uploaded dataset.

    The experiment runner traces each task (the retrieval is nested in it), links the
    trace to its dataset item, and stores the evaluators' scores. Questions run one at
    a time, so the API calls and the caches are used in order; with ``concurrency`` above 1
    (8.11) that many run at once, each in a worker thread (the SDK awaits a synchronous task
    in its event loop, which would run them one by one), for wall time only.
    """

    def __init__(
        self,
        langfuse: Any,
        dataset_name: str,
        expected_sha256: str,
        metrics: Sequence[str] = METRICS,
        concurrency: int = 1,
    ) -> None:
        self.concurrency = concurrency
        self.langfuse = langfuse
        self.dataset_name = dataset_name
        self.expected_sha256 = expected_sha256
        self.metrics = tuple(metrics)  # scored per item; a None value is left out

    def run(self, items, task, *, run_name, description, metadata):  # type: ignore[no-untyped-def]
        from langfuse import Evaluation

        dataset = self.langfuse.get_dataset(self.dataset_name)
        remote_hash = (dataset.metadata or {}).get("sha256")
        if remote_hash != self.expected_sha256:
            raise DatasetError(
                f"Langfuse dataset {self.dataset_name} has hash {remote_hash}, the manifest "
                f"{self.expected_sha256}: run 'codegraph eval upload'"
            )
        by_id = {(i.metadata or {}).get("question_id"): i for i in dataset.items}
        missing = [item.id for item in items if item.id not in by_id]
        if missing:
            raise DatasetError(f"not in the Langfuse dataset: {', '.join(missing)}")
        ours = {item.id: item for item in items}

        def langfuse_task(*, item: Any, **_: Any) -> dict[str, Any]:
            record = task(ours[item.metadata["question_id"]])
            return {**record, "trace_id": self.langfuse.get_current_trace_id()}

        run_task: Any = langfuse_task
        if self.concurrency > 1:

            async def run_task(*, item: Any, **_: Any) -> dict[str, Any]:
                # the thread gets a copy of the context, so the task's spans stay in its trace
                return await asyncio.to_thread(langfuse_task, item=item)

        def metric_scores(*, output: Mapping[str, Any], **_: Any) -> list[Any]:
            values = {m: output["metrics"].get(m) for m in self.metrics}
            return [Evaluation(name=m, value=v) for m, v in values.items() if v is not None]

        def run_means(*, item_results: Sequence[Any], **_: Any) -> list[Any]:
            outputs = [r.output for r in item_results if isinstance(r.output, Mapping)]
            means = []
            for m in self.metrics:
                values = [o["metrics"].get(m) for o in outputs]
                values = [v for v in values if v is not None]
                if values:
                    means.append(Evaluation(name=f"mean {m}", value=float(np.mean(values))))
            return means

        result = self.langfuse.run_experiment(
            name=run_name,
            run_name=run_name,
            description=description,
            data=[by_id[item.id] for item in items],
            task=run_task,
            evaluators=[metric_scores],
            run_evaluators=[run_means],
            max_concurrency=max(1, self.concurrency),
            metadata=dict(metadata),
        )
        outputs = {
            r.output["id"]: r.output for r in result.item_results if isinstance(r.output, Mapping)
        }
        failed = [item.id for item in items if item.id not in outputs]
        if failed:
            raise RuntimeError(f"the Langfuse experiment lost {len(failed)} question(s): {failed}")
        self.langfuse.flush()
        info = {"run_name": run_name, "experiment_url": result.experiment_url}
        return [outputs[item.id] for item in items], info


@dataclass
class RunContext:
    """What a run file records about the inputs, besides the configuration."""

    dataset: Mapping[str, Any]  # name, version, sha256
    index: Mapping[str, Any]  # the collection's fingerprint
    usage: Callable[[], dict[str, Any]] = dict  # cumulative API usage so far
    # Whether embeddings and rerank scores could come from the disk cache. Only a run
    # without it measures real latency and cost per question.
    api_cache: bool = True


def run_retrieval_eval(
    spec: RunSpec,
    items: Sequence[EvalItem],
    searcher: Searcher,
    backend: Backend,
    context: RunContext,
    *,
    split: str,
    on_question: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Retrieve for every question, score it, and return the run (see ``write_run``)."""
    if spec.config.top_k < MAX_K:
        raise ValueError(f"a run must return at least {MAX_K} chunks (top_k)")
    selected = select_items(items, split)
    if not selected:
        raise ValueError(f"no answerable questions in split {split!r}")

    def task(item: EvalItem) -> dict[str, Any]:
        result = searcher.search(item.question, spec.config, spec.filter_for(item))
        record = question_record(item, result)
        if on_question is not None:
            on_question(record)
        return record

    usage_before = context.usage()
    started = datetime.now(UTC)
    clock = time.perf_counter()
    # Langfuse derives the experiment's id from the dataset and this name, so it must be
    # unique per run: two runs named alike would land in one experiment.
    run_name = f"retrieval {spec.name} {split} {started:%Y-%m-%dT%H:%M:%SZ}"
    records, info = backend.run(
        selected,
        task,
        run_name=run_name,
        description=spec.description or f"Retrieval evaluation of {spec.name} on {split}",
        metadata={"config": spec.name, "split": split, "dataset": str(context.dataset["name"])},
    )
    usage = _usage_delta(usage_before, context.usage())
    latencies = [r["elapsed_ms"] for r in records]
    return {
        "format": RUN_FORMAT,
        "name": spec.name,
        "description": spec.description,
        "searcher": spec.searcher,
        "split": split,
        "config": spec.config.model_dump(),
        "filter": spec.filter.describe(),
        "tests_filter": spec.tests_filter,
        "dataset": dict(context.dataset),
        "index": dict(context.index),
        "rerank_models": sorted({r["rerank_model"] for r in records if r["rerank_model"]}),
        "created_at": started.isoformat(timespec="seconds"),
        "wall_seconds": round(time.perf_counter() - clock, 1),
        "api_cache": context.api_cache,
        "langfuse": info,
        "latency_ms": {
            "p50": round(float(np.percentile(latencies, 50)), 1),
            "p95": round(float(np.percentile(latencies, 95)), 1),
        },
        "usage": usage,
        "metrics": aggregate(records),
        "questions": records,
    }


def _usage_delta(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    """Per API: what this run added (numbers only)."""
    delta: dict[str, Any] = {}
    for api, values in after.items():
        prior = before.get(api, {})
        delta[api] = {
            key: round(value - prior.get(key, 0), 8)
            for key, value in values.items()
            if isinstance(value, int | float)
        }
    return delta


# --- Run files -------------------------------------------------------------------------------


def write_run(path: Path, run: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(run, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def read_run(path: Path) -> dict[str, Any]:
    run = json.loads(path.read_text(encoding="utf-8"))
    if run.get("format") != RUN_FORMAT:
        raise DatasetError(f"{path}: unknown run format {run.get('format')!r}")
    return run


def read_runs(directory: Path, split: str) -> list[dict[str, Any]]:
    """Every run file of the split, in name order."""
    return [read_run(p) for p in sorted(directory.glob(f"*-{split}.json"))]


def per_question(run: Mapping[str, Any], metric: str) -> dict[str, float]:
    return {q["id"]: q["metrics"][metric] for q in run["questions"]}


# --- Reports ---------------------------------------------------------------------------------


def _pct(value: float) -> str:
    return f"{value * 100:.1f}"


def format_summary(run: Mapping[str, Any], path: Path | None = None) -> str:
    metrics = run["metrics"]
    overall = metrics["all"]
    lines = [
        f"{run['name']} on {run['split']} ({overall['n']} questions): "
        + ", ".join(f"{m} {_pct(overall[m])}" for m in METRICS),
        "per category:",
    ]
    for name, row in metrics.items():
        if name.startswith("category:"):
            lines.append(
                f"  {name.removeprefix('category:'):<12} n={row['n']:<3} "
                + " ".join(f"{m} {_pct(row[m]):>5}" for m in METRICS)
            )
    cache_note = " (API cache on: not real latency or cost)" if run["api_cache"] else ""
    lines.append(
        f"latency p50 {run['latency_ms']['p50']} ms, p95 {run['latency_ms']['p95']} ms; "
        f"usage {json.dumps(run['usage'])}{cache_note}"
    )
    if run["langfuse"].get("experiment_url"):
        lines.append(f"Langfuse: {run['langfuse']['experiment_url']}")
    if path is not None:
        lines.append(f"saved to {path}")
    return "\n".join(lines)


def compare_runs(a: Mapping[str, Any], b: Mapping[str, Any]) -> str:
    """``b`` against ``a`` on every metric, overall and per category, with intervals."""
    if a["split"] != b["split"]:
        raise ValueError("compare runs on the same split")
    lines = [
        f"{b['name']} minus {a['name']} on {a['split']} "
        "(paired bootstrap, 95% interval; * = interval excludes 0)"
    ]
    slices = ["all", *sorted(k for k in a["metrics"] if k.startswith("category:"))]
    for slice_name in slices:
        ids = {q["id"] for q in a["questions"] if _in_slice(q, slice_name)}
        lines.append(f"{slice_name} (n={len(ids)}):")
        for metric in METRICS:
            qa = {k: v for k, v in per_question(a, metric).items() if k in ids}
            qb = {k: v for k, v in per_question(b, metric).items() if k in ids}
            d = paired_difference(qa, qb, metric)
            lines.append(
                f"  {metric:<12} {_pct(d.mean_a):>5} -> {_pct(d.mean_b):>5}  "
                f"diff {d.diff * 100:+5.1f} [{d.low * 100:+5.1f}, {d.high * 100:+5.1f}]"
                f"{' *' if d.clear else ''}"
            )
    return "\n".join(lines)


def _in_slice(question: Mapping[str, Any], slice_name: str) -> bool:
    if slice_name == "all":
        return True
    dimension, value = slice_name.split(":", 1)
    return question["slices"].get(dimension) == value


def results_table(runs: Sequence[Mapping[str, Any]], metric: str = HEADLINE) -> str:
    """A Markdown table: one row per run, overall metrics and ``metric`` per category."""
    if not runs:
        return "(no runs)"
    categories = sorted(
        {
            k.removeprefix("category:")
            for r in runs
            for k in r["metrics"]
            if k.startswith("category:")
        }
    )
    header = ["config", "n", *METRICS, *(f"{c} {metric}" for c in categories), "p50 ms", "$/q"]
    # Latency and cost only mean something for runs that did not use the API cache.
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for run in runs:
        overall = run["metrics"]["all"]
        cost = sum(u.get("cost_usd", 0.0) for u in run["usage"].values()) / overall["n"]
        cells = [
            run["name"],
            str(overall["n"]),
            *(_pct(overall[m]) for m in METRICS),
            *(
                _pct(run["metrics"][f"category:{c}"][metric])
                if f"category:{c}" in run["metrics"]
                else "-"
                for c in categories
            ),
            "cached" if run["api_cache"] else f"{run['latency_ms']['p50']:.0f}",
            "cached" if run["api_cache"] else f"{cost:.6f}",
        ]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


# --- Misses -----------------------------------------------------------------------------------

MISS_K = 10  # an essential group not in the top 10 counts as a miss


def deep_config(config: RetrievalConfig) -> RetrievalConfig:
    """The same search, keeping every candidate the final stage sees."""
    return config.model_copy(
        update={"top_k": config.rerank_depth if config.rerank else config.prefetch_limit}
    )


def find_misses(
    run: Mapping[str, Any],
    items: Sequence[EvalItem],
    searcher: Searcher,
    spec: RunSpec,
) -> list[dict[str, Any]]:
    """Every essential group of the run not found in the top 10, with what the deeper
    search shows about it: its rank in each candidate list, after fusion and at the
    end, and what kinds of chunks filled the top 10."""
    by_id = {item.id: item for item in items}
    deep = deep_config(spec.config)
    misses = []
    for question in run["questions"]:
        missed = [
            index
            for index, group in enumerate(question["groups"])
            if group["role"] == "essential" and (group["rank"] is None or group["rank"] > MISS_K)
        ]
        if not missed:
            continue
        item = by_id[question["id"]]
        result = searcher.search(item.question, deep, spec.filter_for(item))
        chunks = list(getattr(result, "chunks", []))
        top = chunks[:MISS_K]
        top_kinds: dict[str, int] = {}
        for c in top:
            top_kinds[c.chunk.source_kind] = top_kinds.get(c.chunk.source_kind, 0) + 1
        essential_count = sum(g["role"] == "essential" for g in question["groups"])
        for index in missed:
            group = item.resolved_gold[index]
            hit = next((c for c in chunks if c.chunk.chunk_id in group.match_ids), None)
            names = {chunk_id.split("#part")[0] for chunk_id in group.match_ids}
            sibling = next(
                (
                    c.chunk.chunk_id
                    for c in top
                    if c.chunk.qualified_name in names and c.chunk.chunk_id not in group.match_ids
                ),
                None,
            )
            misses.append(
                {
                    "id": item.id,
                    "category": item.category,
                    "question": item.question,
                    "group": index,
                    "essential_groups": essential_count,
                    "gold": sorted(group.match_ids),
                    "gold_kinds": sorted({c.source_kind for c in group.chunks}),
                    "rank": question["groups"][index]["rank"],
                    "deep_rank": hit.rank if hit else None,
                    "fused_rank": hit.fused_rank if hit else None,
                    "list_ranks": dict(hit.ranks) if hit else {},
                    "top_kinds": top_kinds,
                    "other_part_in_top": sibling,
                    "top3": [c.chunk.chunk_id for c in top[:3]],
                }
            )
    return misses


def format_misses(misses: Sequence[Mapping[str, Any]], depth: int) -> str:
    lines = [f"{len(misses)} essential group(s) not in the top {MISS_K}:"]
    for m in misses:
        where = (
            f"final {m['deep_rank']}, fused {m['fused_rank']}, lists {m['list_ranks']}"
            if m["deep_rank"]
            else f"not among the {depth} candidates the last stage sees"
        )
        kinds = "/".join(m["gold_kinds"])
        gold = ", ".join(m["gold"][:3]) + (" ..." if len(m["gold"]) > 3 else "")
        lines += [
            f"- {m['id']} group {m['group']} of {m['essential_groups']} ({kinds}): {gold}",
            f"    {where}; top 10 kinds {m['top_kinds']}"
            + (
                f"; another part in the top 10: {m['other_part_in_top']}"
                if m["other_part_in_top"]
                else ""
            ),
            f"    top 3: {', '.join(m['top3'])}",
        ]
    return "\n".join(lines)
