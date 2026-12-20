"""Fix 1 (F1.2): the verified FastAPI evaluation set, kept verbatim and run like v1."""

import json
from pathlib import Path
from typing import Any

import pytest

from codegraph.agent.models import AgentAnswer, Citation
from codegraph.cli import build_parser
from codegraph.evaluation import judge as jd
from codegraph.evaluation import verified as vf
from codegraph.evaluation.agent_eval import score_answer
from codegraph.evaluation.build import DatasetPaths
from codegraph.evaluation.dataset import DatasetError, EvalQuestion, read_items
from codegraph.evaluation.freeze import content_hash, read_manifest
from codegraph.ingestion.chunk import Chunk
from codegraph.ingestion.files import discover_files
from codegraph.ingestion.pipeline import chunk_files

ROOT = Path(__file__).resolve().parents[1]
V1 = DatasetPaths(ROOT / "evals/fastapi-0124309")
SET = vf.set_paths(V1)
RAW = json.loads(vf.source_path(SET.root).read_text(encoding="utf-8"))
COMMIT = "0124309edd2a59c8413716739e267c4f4e6e2d14"


# --- the committed files ----------------------------------------------------------------------


def test_the_source_file_is_kept_byte_for_byte() -> None:
    manifest = read_manifest(SET.manifest)
    assert manifest is not None
    assert vf.file_sha256(vf.source_path(SET.root)) == manifest["source_sha256"]
    assert manifest["source_sha256"] == (
        "d8757758256a106e89e011664ba40d4cd907ddd019e658d46aa9c2e6d5c85eab"
    )
    assert content_hash(SET.items.read_text(encoding="utf-8")) == manifest["sha256"]
    assert manifest["commit"] == RAW["commit"] == COMMIT
    assert manifest["split"] == {"test": 20} and manifest["items"] == len(RAW["items"]) == 20


def test_every_item_converts_without_changing_the_verified_content() -> None:
    items = {i.id: i for i in read_items(SET.items)}
    assert list(items) == [raw["id"] for raw in RAW["items"]]
    for raw in RAW["items"]:
        item = items[raw["id"]]
        assert item.question == raw["question"]
        assert item.category == raw["category"]
        assert item.reference_answer == raw["expected_answer"]
        assert [g.any_of for g in item.gold] == [(vf.symbol_name(s),) for s in raw["sources"]]
        assert all(g.role == "essential" for g in item.gold)
        assert item.split == "test" and item.provenance == "external"
        assert item.gold_route == vf.GOLD_ROUTES[raw["category"]]
        assert item.entities == () and item.answerable
        for source in raw["sources"]:
            assert source in item.notes  # the sources as written stay with the item


def test_the_sources_resolve_to_library_code_and_nested_definitions_count() -> None:
    items = {i.id: i for i in read_items(SET.items)}
    for item in items.values():
        for group in item.resolved_gold:
            (name,) = group.any_of
            assert group.chunks and all(c.source_kind == "library" for c in group.chunks)
            assert all(c.file_path.startswith("fastapi/") for c in group.chunks)
            assert all(e.startswith(name + ".") for e in group.equivalents)
    handler = items["F01"].resolved_gold[0]
    assert handler.any_of == ("fastapi.routing.get_request_handler",)
    assert len(handler.chunks) == 4  # its four parts; any part matches
    assert "fastapi.routing.get_request_handler.<locals>.app#part1" in handler.equivalents


def test_the_key_points_are_the_sets_verbatim_and_ready_for_the_judge() -> None:
    points = jd.read_points(jd.points_path(SET.root))
    items = read_items(SET.items)
    assert jd.points_problems(items, points) == []
    for raw in RAW["items"]:
        kp = points[raw["id"]]
        assert [p.text for p in kp.points] == raw["key_points"]
        assert all(p.role == "essential" for p in kp.points)
    assert jd.points_path(SET.root).read_text(encoding="utf-8").startswith(vf.POINTS_HEADER)


def test_v1_is_unchanged() -> None:
    manifest = read_manifest(V1.manifest)
    assert manifest is not None
    assert content_hash(V1.items.read_text(encoding="utf-8")) == manifest["sha256"]
    assert len(read_items(V1.items)) == 70


# --- the schema and the conversion -----------------------------------------------------------


def test_symbol_names() -> None:
    assert vf.symbol_name("fastapi/_compat/v2.py::ModelField.validate") == (
        "fastapi._compat.v2.ModelField.validate"
    )
    assert vf.symbol_name("fastapi/routing.py::APIRoute.__init__") == (
        "fastapi.routing.APIRoute.__init__"
    )
    assert vf.symbol_name("fastapi/security/__init__.py::X") == "fastapi.security.X"
    for bad in ("fastapi/routing.py", "fastapi/routing::x", "a.py::", "a.py:: x"):
        with pytest.raises(ValueError):
            vf.symbol_name(bad)


def test_external_ids_follow_their_own_rule_and_v1_keeps_its_own() -> None:
    base: dict[str, Any] = {
        "question": "Q?",
        "gold_route": "both",
        "gold": [{"role": "essential", "any_of": ["pkg.core.work"]}],
        "reference_answer": "A.",
    }
    EvalQuestion(id="F01", category="cross_file_flow", provenance="external", **base)
    with pytest.raises(ValueError, match="external set"):
        EvalQuestion(id="lookup-001", category="cross_file_flow", provenance="external", **base)
    with pytest.raises(ValueError, match="lookup-001"):
        EvalQuestion(id="F01", category="multi_hop", provenance="hand", **base)


def test_a_set_with_unknown_fields_is_refused(tmp_path: Path) -> None:
    raw = json.loads(json.dumps(RAW))
    raw["items"][0]["extra"] = 1
    path = tmp_path / "set.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(DatasetError):
        vf.read_set(path)


# --- building, on the fixture repo -----------------------------------------------------------

REPO = ROOT / "tests/fixtures/eval_repo"


@pytest.fixture(scope="module")
def chunks() -> list[Chunk]:
    files = discover_files(REPO, include=["pkg/**/*.py", "tests/**/*.py", "docs/en/**/*.md"])
    return chunk_files(files, repo="pkg", commit=COMMIT, max_tokens=1500).chunks


def small_set(sources: list[str], **item: Any) -> dict[str, Any]:
    return {
        "name": "Small set",
        "version": 1,
        "repository": "https://example.invalid/pkg",
        "commit": COMMIT,
        "scope": "pkg/ only",
        "usage_note": "Ask as written.",
        "items": [
            {
                "id": "F01",
                "category": "cross_file_flow",
                "question": "How does work use the helper?",
                "expected_answer": "It calls the helper.",
                "key_points": ["work calls helper", "helper defines inner"],
                "sources": sources,
                **item,
            }
        ],
    }


def write_set(folder: Path, data: dict[str, Any]) -> DatasetPaths:
    paths = DatasetPaths(folder)
    folder.mkdir(parents=True, exist_ok=True)
    vf.source_path(folder).write_text(json.dumps(data, indent=2), encoding="utf-8")
    return paths


def test_build_resolves_freezes_and_refuses_a_changed_set(
    tmp_path: Path, chunks: list[Chunk]
) -> None:
    paths = write_set(tmp_path / "verified", small_set(["pkg/core.py::helper"]))
    manifest = vf.build(paths, chunks, repo="pkg", commit=COMMIT)
    (item,) = read_items(paths.items)
    assert item.resolved_gold[0].equivalents == ("pkg.core.helper.<locals>.inner",)
    assert manifest["split"] == {"test": 1}
    points = jd.read_points(jd.points_path(paths.root))
    assert [p.text for p in points["F01"].points] == ["work calls helper", "helper defines inner"]
    # building again changes nothing; a changed source file is refused
    assert vf.build(paths, chunks, repo="pkg", commit=COMMIT)["sha256"] == manifest["sha256"]
    changed = small_set(["pkg/core.py::helper"], question="Another question?")
    vf.source_path(paths.root).write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(DatasetError, match="frozen"):
        vf.build(paths, chunks, repo="pkg", commit=COMMIT)


def test_build_refuses_unknown_symbols_tests_and_another_commit(
    tmp_path: Path, chunks: list[Chunk]
) -> None:
    paths = write_set(tmp_path / "a", small_set(["pkg/core.py::nothing_here"]))
    with pytest.raises(DatasetError, match="not in the chunks file"):
        vf.build(paths, chunks, repo="pkg", commit=COMMIT)
    test_name = next(c.qualified_name for c in chunks if c.source_kind == "test")
    module, _, symbol = test_name.partition(".test_")
    source = f"{module.replace('.', '/')}.py::test_{symbol}"
    paths = write_set(tmp_path / "b", small_set([source]))
    with pytest.raises(DatasetError, match="not library code"):
        vf.build(paths, chunks, repo="pkg", commit=COMMIT)
    with pytest.raises(DatasetError, match="commit"):
        vf.build(paths, chunks, repo="pkg", commit="f" * 40)


def test_the_committed_key_points_follow_from_the_source_file() -> None:
    data = vf.read_set(vf.source_path(SET.root))
    assert vf.key_points(data) == jd.read_points(jd.points_path(SET.root))


# --- the workflow ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ["eval", "build", "--dataset", "verified"],
        ["eval", "upload", "--dataset", "verified"],
        ["eval", "agent", "--dataset", "verified", "--split", "test"],
        ["eval", "judge", "agent-v2-test", "--dataset", "verified"],
        ["eval", "agent-report", "agent-v2-test", "--dataset", "verified"],
        ["eval", "agent-compare", "a", "b", "--dataset", "verified"],
    ],
)
def test_the_eval_commands_take_the_verified_set(argv: list[str]) -> None:
    assert build_parser().parse_args(argv).dataset == "verified"


def test_dataset_paths() -> None:
    assert vf.dataset_paths(V1, "v1") == V1
    assert vf.dataset_paths(V1, "verified").root == V1.root / "verified"
    with pytest.raises(ValueError):
        vf.dataset_paths(V1, "v2")


def test_citations_into_docs_or_tests_are_out_of_scope() -> None:
    item = {i.id: i for i in read_items(SET.items)}["F02"]

    def cite(path: str) -> Citation:
        return Citation(text=f"{path}:1-2", file_path=path, start_line=1, end_line=2)

    answer = AgentAnswer(
        question=item.question,
        answer="A.",
        status="answered",
        route="lookup",
        citations=(
            cite("fastapi/routing.py"),
            cite("docs/en/docs/advanced/strict-content-type.md"),
            cite("tests/test_x.py"),
            cite("fastapi/applications.py"),
        ),
    )
    assert score_answer(item, answer)["citations_library"] == 0.5
    no_citations = answer.model_copy(update={"citations": ()})
    assert score_answer(item, no_citations)["citations_library"] is None
