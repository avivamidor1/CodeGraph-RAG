from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

from codegraph.cli import build_parser
from codegraph.evaluation.dataset import DatasetError, EvalItem, read_items
from codegraph.evaluation.retrieval_eval import (
    LangfuseBackend,
    LocalBackend,
    RunContext,
    RunSpec,
    compare_runs,
    format_summary,
    read_run,
    read_runs,
    read_specs,
    results_table,
    run_retrieval_eval,
    select_items,
    write_run,
)
from codegraph.evaluation.retrieval_metrics import (
    METRICS,
    GroupRank,
    aggregate,
    bootstrap_ci,
    group_ranks,
    paired_difference,
    score_question,
)
from codegraph.retrieval.retriever import RetrievalConfig

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "evals" / "fastapi-0124309"


@pytest.fixture(scope="module")
def items() -> list[EvalItem]:
    return read_items(DATASET / "v1.jsonl")


def by_id(items: list[EvalItem], qid: str) -> EvalItem:
    return next(i for i in items if i.id == qid)


# --- Group ranks and per-question metrics --------------------------------------------------


def test_a_group_is_found_by_any_match_id(items: list[EvalItem]) -> None:
    item = by_id(items, "explanation-012")  # 2 essential groups, then 1 supporting
    retrieved = [
        "noise.a",
        "fastapi.routing.request_response.<locals>.app",  # an equivalent of group 2
        "noise.b",
        "fastapi.routing.request_response",  # the same group again, later
    ]
    ranks = group_ranks(item, retrieved)
    assert ranks == [
        GroupRank("essential", None),
        GroupRank("essential", 2),
        GroupRank("supporting", None),
    ]


def test_metrics_of_one_question() -> None:
    ranks = [GroupRank("essential", 3), GroupRank("essential", 12), GroupRank("supporting", 1)]
    assert score_question(ranks) == {
        "recall@5": 0.5,
        "recall@10": 0.5,
        "recall@20": 1.0,
        "complete@10": 0.0,
        "mrr@20": pytest.approx(1 / 3),  # the supporting group at rank 1 does not count
    }
    none = score_question([GroupRank("essential", None), GroupRank("essential", 25)])
    assert none == dict.fromkeys(METRICS, 0.0)
    both = score_question([GroupRank("essential", 1), GroupRank("essential", 10)])
    assert both["complete@10"] == 1.0 and both["mrr@20"] == 1.0
    with pytest.raises(ValueError, match="without essential"):
        score_question([GroupRank("supporting", 1)])


def test_aggregate_by_slice() -> None:
    def record(category: str, value: float) -> dict[str, Any]:
        return {
            "metrics": dict.fromkeys(METRICS, value),
            "slices": {"category": category, "split": "dev"},
        }

    result = aggregate([record("lookup", 1.0), record("lookup", 0.0), record("structural", 0.5)])
    assert next(iter(result)) == "all"
    assert result["all"]["n"] == 3 and result["all"]["recall@10"] == pytest.approx(0.5)
    assert result["category:lookup"]["recall@10"] == pytest.approx(0.5)
    assert result["category:structural"]["n"] == 1
    assert result["split:dev"]["n"] == 3


# --- Bootstrap ----------------------------------------------------------------------------------


def test_bootstrap_is_seeded_and_brackets_the_mean() -> None:
    values = [0.0, 1.0, 1.0, 0.5, 0.0, 1.0, 1.0, 0.25]
    low, high = bootstrap_ci(values)
    assert low < np.mean(values) < high
    assert bootstrap_ci(values) == (low, high)
    assert bootstrap_ci([0.7] * 5) == pytest.approx((0.7, 0.7))
    with pytest.raises(ValueError):
        bootstrap_ci([])


def test_paired_difference_is_clear_only_when_the_interval_excludes_zero() -> None:
    a = {f"q{i}": 0.0 for i in range(30)}
    better = {f"q{i}": 1.0 if i % 3 else 0.0 for i in range(30)}
    d = paired_difference(a, better, "recall@10")
    assert d.diff == pytest.approx(20 / 30) and d.clear and d.low > 0
    noisy = {f"q{i}": 1.0 if i == 0 else 0.0 for i in range(30)}
    mixed = {f"q{i}": 1.0 if i == 1 else 0.0 for i in range(30)}
    assert not paired_difference(noisy, mixed, "recall@10").clear
    with pytest.raises(ValueError, match="different questions"):
        paired_difference({"q1": 1.0}, {"q1": 1.0, "q2": 0.0}, "recall@10")


# --- Configurations ----------------------------------------------------------------------------


def test_the_committed_configurations_parse() -> None:
    specs = read_specs(DATASET / "retrieval-configs.yaml")
    assert {"bm25", "a-dense", "b-hybrid", "c-rerank50"} <= set(specs)
    assert specs["c-rerank50"].config.rerank and specs["bm25"].config.mode == "sparse"


def test_configuration_files_are_checked(tmp_path: Path) -> None:
    path = tmp_path / "c.yaml"
    path.write_text("- {name: x, config: {mode: dense}}\n- {name: x}\n")
    with pytest.raises(DatasetError, match="defined twice"):
        read_specs(path)
    path.write_text("- {name: x, config: {mode: dense, typo: 1}}\n")
    with pytest.raises(ValidationError):
        read_specs(path)
    path.write_text("- {name: Bad Name}\n")
    with pytest.raises(ValidationError):
        read_specs(path)


def test_select_items_keeps_answerable_questions_of_the_split(items: list[EvalItem]) -> None:
    dev = select_items(items, "dev")
    assert len(dev) == 17 and all(i.answerable and i.split == "dev" for i in dev)
    assert len(select_items(items, "test")) == 48
    assert len(select_items(items, "all")) == 65
    with pytest.raises(ValueError):
        select_items(items, "train")


# --- Runs ---------------------------------------------------------------------------------------


class PerfectSearcher:
    """Puts each question's essential gold first (by a match id), then filler."""

    def __init__(self, items: list[EvalItem], miss: set[str] = frozenset()) -> None:  # type: ignore[assignment]
        self.items = {i.question: i for i in items}
        self.miss = miss
        self.calls: list[tuple[str, RetrievalConfig]] = []

    def search(self, query: str, config: RetrievalConfig, search_filter: Any) -> SimpleNamespace:
        self.calls.append((query, config))
        item = self.items[query]
        gold = (
            []
            if item.id in self.miss
            else [sorted(g.match_ids)[0] for g in item.resolved_gold if g.role == "essential"]
        )
        ids = (gold + [f"filler.{n}" for n in range(config.top_k)])[: config.top_k]
        return SimpleNamespace(chunk_ids=ids, elapsed_ms=12.5, rerank_model=None)


def context(**kwargs: Any) -> RunContext:
    return RunContext(
        dataset={"name": "fastapi-0124309-v1", "version": "v1", "sha256": "abc"},
        index={"commit": "0124309"},
        **kwargs,
    )


def test_a_local_run_scores_every_question(items: list[EvalItem]) -> None:
    searcher = PerfectSearcher(items, miss={"lookup-004"})
    seen: list[str] = []
    calls = [0]

    def usage() -> dict[str, Any]:
        calls[0] += 1
        return {"embedding": {"tokens": 100 * calls[0], "cost_usd": 0.001 * calls[0]}}

    run = run_retrieval_eval(
        RunSpec(name="perfect"),
        items,
        searcher,
        LocalBackend(),
        context(usage=usage),
        split="dev",
        on_question=lambda r: seen.append(r["id"]),
    )
    assert len(seen) == 17 and run["metrics"]["all"]["n"] == 17
    assert run["metrics"]["all"]["recall@10"] == pytest.approx(16 / 17)
    missed = next(q for q in run["questions"] if q["id"] == "lookup-004")
    assert missed["metrics"]["mrr@20"] == 0.0 and missed["groups"][0]["rank"] is None
    assert run["usage"] == {"embedding": {"tokens": 100, "cost_usd": 0.001}}
    assert run["latency_ms"] == {"p50": 12.5, "p95": 12.5}
    assert run["config"] == RetrievalConfig().model_dump() and run["filter"] == {}
    assert run["api_cache"] is True and run["langfuse"] == {}
    assert len(run["questions"][0]["retrieved"]) == 20


def test_a_run_needs_twenty_results(items: list[EvalItem]) -> None:
    spec = RunSpec(name="short", config=RetrievalConfig(top_k=10))
    with pytest.raises(ValueError, match="at least 20"):
        run_retrieval_eval(
            spec, items, PerfectSearcher(items), LocalBackend(), context(), split="dev"
        )


def test_run_files_tables_and_comparisons(items: list[EvalItem], tmp_path: Path) -> None:
    good = run_retrieval_eval(
        RunSpec(name="good"), items, PerfectSearcher(items), LocalBackend(), context(), split="dev"
    )
    dev_ids = {i.id for i in select_items(items, "dev")}
    misses = {i for i in dev_ids if i.startswith(("lookup", "structural"))}
    bad = run_retrieval_eval(
        RunSpec(name="bad"),
        items,
        PerfectSearcher(items, miss=misses),
        LocalBackend(),
        context(api_cache=False),
        split="dev",
    )
    results = tmp_path / "results"
    write_run(results / "good-dev.json", good)
    write_run(results / "bad-dev.json", bad)
    assert read_run(results / "good-dev.json") == good
    runs = read_runs(results, "dev")
    assert [r["name"] for r in runs] == ["bad", "good"]

    table = results_table(runs)
    lines = table.splitlines()
    assert lines[0].startswith("| config | n | recall@5 |") and "lookup recall@10" in lines[0]
    assert lines[2].startswith("| bad | 17 |") and lines[3].startswith("| good | 17 |")
    assert lines[3].split(" | ")[3] == "100.0"  # recall@10
    assert lines[3].endswith("| cached | cached |") and not lines[2].endswith("cached |")

    report = compare_runs(bad, good)
    assert report.splitlines()[0].startswith("good minus bad on dev")
    assert "all (n=17):" in report and "category:lookup" in report
    assert "*" in report  # a clear difference overall
    assert "perfect" not in format_summary(good) and "good on dev (17 questions)" in format_summary(
        good
    )


def test_a_run_file_of_another_format_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "x-dev.json"
    path.write_text('{"format": 99}')
    with pytest.raises(DatasetError, match="format"):
        read_run(path)


# --- Langfuse experiments ---------------------------------------------------------------------


class FakeLangfuse:
    """Runs the task and evaluators the way Langfuse's run_experiment does."""

    def __init__(self, items: list[EvalItem], sha256: str = "abc", drop: str | None = None):
        self.dataset = SimpleNamespace(
            metadata={"sha256": sha256},
            items=[
                SimpleNamespace(
                    id=f"ds:{i.id}", input={"question": i.question}, metadata={"question_id": i.id}
                )
                for i in items
            ],
        )
        self.drop = drop
        self.kwargs: dict[str, Any] = {}
        self.evaluations: list[Any] = []
        self.run_evaluations: list[Any] = []
        self.flushed = False

    def get_dataset(self, name: str) -> Any:
        return self.dataset

    def run_experiment(self, *, data, task, evaluators, run_evaluators, **kwargs):  # type: ignore[no-untyped-def]
        self.kwargs = kwargs
        results = []
        for item in data:
            if item.metadata["question_id"] == self.drop:
                continue  # Langfuse logs a failed item and leaves it out
            output = task(item=item)
            for evaluator in evaluators:
                self.evaluations.extend(evaluator(input=item.input, output=output))
            results.append(SimpleNamespace(item=item, output=output))
        for evaluator in run_evaluators:
            self.run_evaluations.extend(evaluator(item_results=results))
        return SimpleNamespace(item_results=results, experiment_url="http://lf/exp/1")

    def flush(self) -> None:
        self.flushed = True

    def get_current_trace_id(self) -> str:
        return "trace-1"


def test_a_langfuse_run_scores_each_item_and_the_run(items: list[EvalItem]) -> None:
    langfuse = FakeLangfuse(items)
    run = run_retrieval_eval(
        RunSpec(name="b-hybrid", description="B"),
        items,
        PerfectSearcher(items),
        LangfuseBackend(langfuse, "fastapi-0124309-v1", "abc"),
        context(),
        split="dev",
    )
    assert run["langfuse"]["experiment_url"] == "http://lf/exp/1"
    assert all(q["trace_id"] == "trace-1" for q in run["questions"])
    assert run["langfuse"]["run_name"].startswith("retrieval b-hybrid dev ")
    assert langfuse.kwargs["max_concurrency"] == 1 and langfuse.kwargs["description"] == "B"
    assert len(langfuse.evaluations) == 17 * len(METRICS)
    assert {e.name for e in langfuse.run_evaluations} == {f"mean {m}" for m in METRICS}
    means = {e.name: e.value for e in langfuse.run_evaluations}
    assert means["mean recall@10"] == 1.0
    # structural-005 has 8 essential groups: even a perfect ranking finds only 5 in the top 5.
    assert means["mean recall@5"] == pytest.approx(1 - (3 / 8) / 17)
    assert langfuse.flushed and [q["id"] for q in run["questions"]] == [
        i.id for i in select_items(items, "dev")
    ]


def test_a_langfuse_run_checks_the_dataset_and_lost_items(items: list[EvalItem]) -> None:
    args = (RunSpec(name="x"), items, PerfectSearcher(items))
    with pytest.raises(DatasetError, match="eval upload"):
        run_retrieval_eval(
            *args,
            LangfuseBackend(FakeLangfuse(items, sha256="old"), "d", "abc"),
            context(),
            split="dev",
        )
    partial = FakeLangfuse([i for i in items if i.id != "lookup-004"])
    with pytest.raises(DatasetError, match="lookup-004"):
        run_retrieval_eval(*args, LangfuseBackend(partial, "d", "abc"), context(), split="dev")
    lossy = FakeLangfuse(items, drop="lookup-004")
    with pytest.raises(RuntimeError, match="lost 1"):
        run_retrieval_eval(*args, LangfuseBackend(lossy, "d", "abc"), context(), split="dev")


def test_cli_parses_the_retrieval_commands() -> None:
    args = build_parser().parse_args(["eval", "retrieval", "--config", "b-hybrid", "--no-cache"])
    assert (args.config, args.split, args.no_cache, args.no_trace) == (
        "b-hybrid",
        "dev",
        True,
        False,
    )
    args = build_parser().parse_args(
        ["eval", "retrieval-compare", "a-dense", "b-hybrid", "--split", "test"]
    )
    assert (args.a, args.b, args.split) == ("a-dense", "b-hybrid", "test")
    args = build_parser().parse_args(["eval", "retrieval-table", "--metric", "mrr@20"])
    assert (args.metric, args.split) == ("mrr@20", "dev")
