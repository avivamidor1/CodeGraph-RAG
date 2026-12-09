import json
from pathlib import Path

import pytest

from codegraph.cli import build_parser
from codegraph.config import Settings
from codegraph.doctor import check_graph
from codegraph.graph.build import (
    BUILDER_VERSION,
    GraphOutput,
    build_graph,
    format_summary,
    graph_sha256,
    run_graph_build,
)
from codegraph.graph.check import check_build
from codegraph.graph.schema import GraphFingerprint
from codegraph.graph.show import format_node, load_graph
from codegraph.graph.store import NetworkXGraphStore
from codegraph.ingestion.chunk import write_chunks
from codegraph.ingestion.files import discover_files
from codegraph.ingestion.pipeline import chunk_files, output_paths
from tests.test_pipeline import FakeLangfuse

FIXTURE = Path(__file__).parent / "fixtures" / "graph_pkg"
INCLUDE = ["pkg/**/*.py", "tests/**/*.py", "docs_src/**/*.py"]
COMMIT = "0124309edd2a59c8413716739e267c4f4e6e2d14"


def write_fixture_chunks(chunks_dir: Path) -> Path:
    files = discover_files(FIXTURE, INCLUDE)
    chunks = chunk_files(files, repo="fastapi", commit=COMMIT, max_tokens=1500).chunks
    chunks_path, _ = output_paths(chunks_dir, "fastapi", COMMIT)
    chunks_path.parent.mkdir(parents=True, exist_ok=True)
    write_chunks(chunks_path, chunks)
    return chunks_path


def run(tmp_path: Path, langfuse=None) -> GraphOutput:
    chunks_path = write_fixture_chunks(tmp_path / "chunks")
    return run_graph_build(
        FIXTURE,
        repo="fastapi",
        commit=COMMIT,
        include=INCLUDE,
        exclude=[],
        chunks_path=chunks_path,
        graph_dir=tmp_path / "graph",
        langfuse=langfuse,
    )


@pytest.fixture(scope="module")
def output(tmp_path_factory: pytest.TempPathFactory) -> GraphOutput:
    return run(tmp_path_factory.mktemp("build"))


def test_writes_the_graph_stats_and_unresolved_calls(output: GraphOutput) -> None:
    assert output.graph_path.name == "fastapi-0124309.graph.json"
    loaded = NetworkXGraphStore.load(output.graph_path)
    assert list(loaded.edges()) == list(output.build.store.edges())
    assert loaded.fingerprint.builder_version == BUILDER_VERSION
    stats = json.loads(output.stats_path.read_text())
    assert stats["nodes"]["total"] == len(output.build.store)
    calls = stats["calls"]
    assert calls["total"] == calls["resolved"] + calls["builtin"] + calls["unresolved"]
    assert stats["edges"]["CALLS"]["sites"] == sum(len(e.sites) for e in loaded.edges("CALLS"))
    assert set(stats["edges"]) == {"CONTAINS", "IMPORTS", "CALLS", "INHERITS", "REFERENCES"}
    assert stats["depends"]["calls"] == 18
    assert set(stats["seconds"]) == {"definitions", "imports", "references", "depends", "write"}
    unresolved = output.unresolved_path.read_text().splitlines()
    assert len(unresolved) == calls["unresolved"]
    first = json.loads(unresolved[0])
    assert set(first) >= {"scope", "file_path", "line", "callee", "reason", "context"}


def test_every_check_passes_on_the_fixture(output: GraphOutput) -> None:
    def rebuild():
        files = discover_files(FIXTURE, INCLUDE)
        chunks = chunk_files(files, repo="fastapi", commit=COMMIT, max_tokens=1500).chunks
        return build_graph(files, chunks, output.build.store.fingerprint)

    results = check_build(output.build, rebuild=rebuild)
    assert [r.name for r in results] == [
        "definitions",
        "calls",
        "bases",
        "imports",
        "edges",
        "deterministic",
    ]
    assert all(r.passed for r in results), [r.failures for r in results if not r.passed]
    assert next(r for r in results if r.name == "calls").checked > 50


def test_checks_catch_a_miscount(tmp_path: Path) -> None:
    build = run(tmp_path).build
    build.calls.calls_by_file["pkg/calls.py"] -= 1
    build.calls.bases_by_file["pkg/calls.py"] += 1
    build.imports.records.pop()
    results = {r.name: r for r in check_build(build)}
    assert not results["calls"].passed and "pkg/calls.py" in results["calls"].failures[0]
    assert not results["bases"].passed
    assert not results["imports"].passed
    assert results["definitions"].passed and results["edges"].passed


def test_deterministic_check_catches_a_difference(output: GraphOutput, tmp_path: Path) -> None:
    other = run(tmp_path).build
    other.store.add_node(
        other.store.node("pkg.core").model_copy(update={"id": "pkg.extra", "module": "pkg.extra"})
    )
    assert graph_sha256(other.store) != graph_sha256(output.build.store)
    results = check_build(output.build, rebuild=lambda: other)
    assert not results[-1].passed


def test_build_is_traced_with_a_span_per_pass(tmp_path: Path) -> None:
    fake = FakeLangfuse()
    output = run(tmp_path, langfuse=fake)
    assert [s["name"] for s in fake.spans] == [
        "graph-build",
        "graph-definitions",
        "graph-imports",
        "graph-references",
        "graph-depends",
        "graph-write",
    ]
    root = fake.spans[0]
    assert root["input"]["builder_version"] == BUILDER_VERSION
    assert root["output"]["nodes"]["total"] == output.stats["nodes"]["total"]
    assert fake.spans[3]["output"]["calls"]["resolved"] > 0
    assert fake.flushed and output.trace_url == "http://localhost:3000/trace/trace-1"


def test_summary_mentions_the_key_numbers(output: GraphOutput) -> None:
    text = format_summary(output)
    assert text.startswith("Built the code graph of fastapi@0124309")
    assert "CALLS edges by confidence" in text and "Depends calls: 18" in text


def test_show_prints_edges_with_sites_and_source_lines(output: GraphOutput) -> None:
    store = output.build.store
    text = format_node(store, store.node("pkg.calls.Service.run"), repo_root=FIXTURE)
    assert text.startswith("pkg.calls.Service.run  [method]  pkg/calls.py:")
    assert "CALLS out" in text and "-> pkg.calls.Service.prepare  [high]" in text
    assert "L25 self_mro body  | self.prepare()" in text
    assert "CONTAINS in (1)" in text
    medium = format_node(
        store, store.node("pkg.calls.Service.run"), min_confidence="medium", types=["CALLS"]
    )
    assert "unique_method_name" not in medium and "CONTAINS" not in medium
    deps = format_node(store, store.node("pkg.deps.endpoint_a"), types=["REFERENCES"])
    assert "via Security" in deps and "scopes ['me', 'items']" in deps


def test_cli_has_the_graph_commands() -> None:
    parser = build_parser()
    args = parser.parse_args(["graph", "build", "--check", "--no-trace"])
    assert args.check and args.no_trace
    args = parser.parse_args(
        ["graph", "show", "get", "--type", "CALLS", "--min-confidence", "high"]
    )
    assert (args.name, args.type, args.min_confidence) == ("get", ["CALLS"], "high")


def test_doctor_warns_then_passes_then_fails(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path, graph_dir=tmp_path / "graph")
    chunks_path = write_fixture_chunks(settings.chunks_dir)
    assert check_graph(settings).status == "warn"
    run_graph_build(
        FIXTURE,
        repo="fastapi",
        commit=settings.target_repo_commit,
        include=INCLUDE,
        exclude=[],
        chunks_path=chunks_path,
        graph_dir=settings.graph_dir,
    )
    result = check_graph(settings)
    assert result.status == "pass" and "nodes" in result.detail
    assert len(load_graph(settings)) > 0
    chunks_path.write_text(chunks_path.read_text().splitlines()[0] + "\n")
    result = check_graph(settings)
    assert result.status == "fail" and "chunks file changed" in result.detail
    with pytest.raises(RuntimeError, match="different chunks file"):
        load_graph(settings)


def test_fingerprint_is_recorded(output: GraphOutput) -> None:
    fingerprint = output.build.store.fingerprint
    assert isinstance(fingerprint, GraphFingerprint)
    assert fingerprint.repo == "fastapi" and fingerprint.commit == COMMIT
