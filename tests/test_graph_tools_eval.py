from pathlib import Path

import pytest

from codegraph.evaluation import graph_tools_eval as gte
from codegraph.evaluation.dataset import EvalItem, read_items
from codegraph.evaluation.retrieval_eval import LocalBackend
from codegraph.evaluation.tool_plans import parse_tool_plans
from codegraph.graph.context import ChunkStore
from codegraph.graph.store import NetworkXGraphStore
from codegraph.graph.tools import GraphToolkit
from codegraph.ingestion.chunk import read_chunks
from tests.test_graph_build import FIXTURE, run, write_fixture_chunks
from tests.test_pipeline import FakeLangfuse

ROOT = Path(__file__).resolve().parents[1]
ITEMS = {i.id: i for i in read_items(ROOT / "evals" / "fastapi-0124309" / "v1.jsonl")}


# --- scoring on real items ------------------------------------------------------------


def test_score_counts_groups_and_precision() -> None:
    item = ITEMS["structural-002"]  # HTTPBasic, HTTPBearer, HTTPDigest, all essential
    scores = gte.score(
        item,
        ["fastapi.security.http.HTTPBasic", "fastapi.security.http.HTTPBearer"],
        ["fastapi.security.http.HTTPBasic", "fastapi.security.http.HTTPBearer", "x.Other"],
    )
    assert scores["essential_recall"] == pytest.approx(2 / 3)
    assert scores["complete"] == 0.0
    assert scores["precision"] == pytest.approx(2 / 3)
    assert gte.score(item, [], [])["precision"] is None


def test_a_part_gold_matches_only_that_part_but_any_node_of_it() -> None:
    item = ITEMS["structural-005"]  # APIRouter.get#part3 and others, by part
    group = item.resolved_gold[0]
    assert gte.node_in_group("fastapi.routing.APIRouter.get", group)
    assert not gte.node_in_group("fastapi.routing.APIRouter", group)
    part1 = gte.score(item, ["fastapi.routing.APIRouter.get#part1"], [])
    part3 = gte.score(item, ["fastapi.routing.APIRouter.get#part3"], [])
    assert part1["essential_recall"] == 0.0 and part3["essential_recall"] > 0


def test_supporting_groups_count_only_in_all_recall() -> None:
    item = ITEMS["structural-013"]  # solve_dependencies#part1 essential, readers supporting
    scores = gte.score(item, ["fastapi.dependencies.utils.request_params_to_args"], [])
    assert scores["essential_recall"] == 0.0
    assert scores["all_recall"] == pytest.approx(1 / 3)


def test_hybrid_scores_at_10_and_at_size() -> None:
    item = ITEMS["structural-002"]
    retrieved = ["a"] * 0 + [
        "fastapi.security.http.HTTPBasic",
        "x1",
        "x2",
        "fastapi.security.http.HTTPBearer",
    ]
    scores = gte.hybrid_scores(item, retrieved, k=2)
    assert scores == {
        "recall@10": pytest.approx(2 / 3),
        "recall@size": pytest.approx(1 / 3),
        "size": 2,
    }
    assert gte.hybrid_scores(item, retrieved, k=0)["size"] == 1
    assert gte.hybrid_scores(item, retrieved, k=99)["size"] == gte.HYBRID_DEPTH


def test_aggregate_slices_and_none() -> None:
    def record(slice_: str, recall: float, precision, entity) -> dict:
        return {
            "slice": slice_,
            "metrics": {
                "essential_recall": recall,
                "complete": float(recall == 1),
                "all_recall": recall,
                "precision": precision,
            },
            "entity": entity,
            "hybrid": {"recall@10": 0.5, "recall@size": 0.25, "size": 3},
        }

    out = gte.aggregate(
        [
            record("structural_graph", 1.0, 0.5, 1.0),
            record("structural_graph", 0.5, None, None),
            record("structural_other", 0.0, 0.0, 0.0),
            record("path_check", 1.0, 1.0, None),
        ]
    )
    assert out["structural_graph"]["n"] == 2
    assert out["structural_graph"]["essential_recall"] == pytest.approx(0.75)
    assert out["structural_graph"]["precision"] == pytest.approx(0.5)  # None left out
    assert out["structural_graph"]["entity"] == pytest.approx(1.0)
    assert out["structural_all"]["n"] == 3
    assert out["path_check"]["n"] == 1
    assert out["structural_all"]["hybrid_recall@size"] == pytest.approx(0.25)


# --- the runner on the fixture package ------------------------------------------------


def _item(question_id: str, category: str, gold: list[tuple[str, str]], entities=()) -> EvalItem:
    """A synthetic item whose gold names fixture chunks."""
    groups = [{"role": role, "any_of": [ref]} for role, ref in gold]
    resolved = [
        {
            "role": role,
            "any_of": [ref],
            "chunks": [
                {
                    "chunk_id": ref,
                    "file_path": "pkg/core.py",
                    "start_line": 1,
                    "end_line": 2,
                    "source_kind": "library",
                }
            ],
        }
        for role, ref in gold
    ]
    return EvalItem.model_validate(
        {
            "id": question_id,
            "question": "q",
            "category": category,
            "gold_route": "structural" if category == "structural" else "both",
            "entities": list(entities),
            "gold": groups,
            "reference_answer": "a",
            "provenance": "hand",
            "split": "dev",
            "resolved_gold": resolved,
            "answer_source": "library",
        }
    )


@pytest.fixture(scope="module")
def toolkit(tmp_path_factory: pytest.TempPathFactory) -> GraphToolkit:
    tmp = tmp_path_factory.mktemp("gte")
    store = NetworkXGraphStore.load(run(tmp).graph_path)
    chunks = ChunkStore(read_chunks(write_fixture_chunks(tmp / "chunks2")), repo_root=FIXTURE)
    return GraphToolkit(store, chunks, langfuse=FakeLangfuse())


PLANS = parse_tool_plans(
    """
version: v1
dataset: d-v1
plans:
  - question_id: structural-901
    graph_answerable: true
    reason: subclasses
    calls:
      - tool: get_subclasses
        name: Base
        within: pkg.core
  - question_id: multi_hop-901
    graph_answerable: true
    reason: a path
    calls:
      - tool: get_path
        source: Router.make
        target: Base.__init__
"""
)


def test_run_scores_each_question_and_compares_with_hybrid(toolkit: GraphToolkit) -> None:
    items = [
        _item(
            "structural-901",
            "structural",
            [("essential", "pkg.core.Router"), ("supporting", "pkg.calls.Child")],
            entities=["pkg.core.Base"],
        ),
        _item("multi_hop-901", "multi_hop", [("essential", "pkg.core.Router.__init__")]),
        _item("structural-902", "structural", [("essential", "pkg.core.Router")]),  # no plan
    ]
    hybrid = {"questions": [{"id": "structural-901", "retrieved": ["pkg.core.Router"]}]}
    seen = []
    result = gte.run_graph_tools_eval(
        toolkit,
        PLANS,
        items,
        LocalBackend(),
        split="dev",
        dataset={"name": "d-v1"},
        hybrid_run=hybrid,
        on_question=lambda r: seen.append(r["id"]),
    )
    assert seen == ["structural-901", "multi_hop-901"]
    first, path = result["questions"]
    assert first["slice"] == "structural_graph" and first["entity"] == 1.0
    # within pkg.core: Router is listed; calls.Child (supporting) is left out by the filter
    assert first["metrics"]["essential_recall"] == 1.0
    assert first["metrics"]["all_recall"] == 0.5
    assert first["metrics"]["precision"] == 1.0
    assert first["calls"][0]["resolved"] == [
        {"status": "resolved", "matched_by": "short_name", "top": "pkg.core.Base"}
    ]
    assert "get_subclasses('Base')" in first["calls"][0]["outline"]
    assert first["hybrid"]["recall@10"] == 1.0
    assert path["slice"] == "path_check" and path["calls"][0]["paths"] >= 1
    assert path["metrics"]["essential_recall"] == 1.0
    assert set(result["metrics"]) == {"structural_graph", "structural_all", "path_check"}
    assert result["graph"]["builder_version"] >= 1


def test_no_planned_question_in_the_split(toolkit: GraphToolkit) -> None:
    with pytest.raises(ValueError, match="no planned questions"):
        gte.run_graph_tools_eval(
            toolkit, PLANS, [], LocalBackend(), split="test", dataset={"name": "d-v1"}
        )


def test_reports_render(toolkit: GraphToolkit) -> None:
    items = [_item("structural-901", "structural", [("essential", "pkg.nothing.X")])]
    result = gte.run_graph_tools_eval(
        toolkit, PLANS, items, LocalBackend(), split="dev", dataset={"name": "d-v1"}
    )
    assert "structural-901" in gte.format_run(result)
    assert gte.format_misses(result).startswith("structural-901: missed [['pkg.nothing.X']]")


# --- entity forms ---------------------------------------------------------------------


def test_name_forms_and_entity_check(toolkit: GraphToolkit) -> None:
    store = toolkit.store
    assert gte.name_forms(store, "pkg.core.Router") == {
        "short": "Router",
        "dotted": "core.Router",
        "reexport": "pkg.api.Router",
    }
    assert gte.name_forms(store, "pkg.core.helper.<locals>.inner")["dotted"] == "helper.inner"
    items = [
        _item(
            "structural-903",
            "structural",
            [("essential", "pkg.core.Router")],
            entities=["pkg.core.Router", "pkg.core.Base", "pkg.not_a_node"],
        )
    ]
    check = gte.entity_check(toolkit.resolver, items)
    assert check["entities"] == 3
    assert check["summary"]["short"] == {"correct": 2}
    assert check["summary"]["-"] == {"not_a_node": 1}
    assert "entity resolution on 3" in gte.format_entity_check(check)


def test_the_command_is_wired() -> None:
    from codegraph.cli import _eval, build_parser

    args = build_parser().parse_args(
        ["eval", "graph-tools", "--split", "test", "--no-search", "--no-trace"]
    )
    assert (args.handler, args.split, args.no_search, args.no_trace) == (_eval, "test", True, True)


def test_a_description_is_not_scored_as_an_entity(toolkit: GraphToolkit) -> None:
    plans = parse_tool_plans(
        """
version: v1
dataset: d-v1
plans:
  - question_id: structural-904
    graph_answerable: true
    reason: a description
    calls:
      - tool: get_subclasses
        name: the base class of routers
"""
    )
    item = _item(
        "structural-904", "structural", [("essential", "pkg.core.Router")], ["pkg.core.Base"]
    )
    result = gte.run_graph_tools_eval(
        toolkit, plans, [item], LocalBackend(), split="dev", dataset={"name": "d-v1"}
    )
    assert result["questions"][0]["entity"] is None
