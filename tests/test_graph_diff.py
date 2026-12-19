"""The code graph diff (Stage 9.4): hand-made graphs, then the fixture repo's commits."""

import itertools
import json
from pathlib import Path

import pytest

from codegraph.graph.diff import diff_graphs, diff_path, run_graph_update, summary
from codegraph.graph.schema import Edge, GraphFingerprint, Node, Site
from codegraph.graph.store import NetworkXGraphStore
from codegraph.ingestion.pipeline import run_chunking
from tests.test_ingestion_update import INCLUDE, MAX_TOKENS, REPO, build_history, checkout


def store(
    commit: str, nodes: list[Node], edges: list[Edge], builder: int = 3
) -> NetworkXGraphStore:
    graph = NetworkXGraphStore(
        GraphFingerprint(builder_version=builder, repo="r", commit=commit, chunks_sha256="0" * 64)
    )
    for node in nodes:
        graph.add_node(node)
    for edge in edges:
        graph.add_edge(edge)
    return graph


def fn(name: str, file: str = "m.py", line: int = 1) -> Node:
    return Node(
        id=f"m.{name}",
        kind="function",
        name=name,
        file_path=file,
        start_line=line,
        end_line=line + 1,
        module="m",
        source_kind="library",
    )


def calls(a: str, b: str, *sites: tuple[int, str]) -> Edge:
    return Edge(
        source=f"m.{a}",
        target=f"m.{b}",
        type="CALLS",
        sites=tuple(Site(line=line, rule=rule, context="body") for line, rule in sites),
    )


def test_hand_made_graphs_classify_every_kind_of_change() -> None:
    base = store(
        "a",
        [fn("f"), fn("g", line=5), fn("h", line=9), fn("gone"), fn("doc", line=20)],
        [
            calls("f", "g", (2, "scope")),
            calls("g", "h", (6, "scope")),
            calls("h", "f", (10, "scope")),
            calls("f", "gone", (3, "scope")),
        ],
    )
    target = store(
        "b",
        [
            fn("f"),
            fn("g", line=7),  # shifted
            fn("h", file="other.py", line=9),  # changed: moved to another file
            fn("new", line=30),
            fn("doc", line=20),
        ],
        [
            calls("f", "g", (2, "scope")),  # unchanged
            calls("g", "h", (8, "scope")),  # shifted
            calls("h", "f", (10, "unique_method_name")),  # changed rule
            calls("f", "new", (3, "scope")),  # added (and f -> gone removed)
        ],
    )
    diff = diff_graphs(base, target, changed_files=["m.py"])
    assert diff["added_nodes"] == ["m.new"] and diff["removed_nodes"] == ["m.gone"]
    assert diff["changed_nodes"] == ["m.h"]
    assert diff["nodes"]["shifted"] == 1
    assert diff["added_edges"] == [["m.f", "m.new", "CALLS"]]
    assert diff["removed_edges"] == [["m.f", "m.gone", "CALLS"]]
    assert diff["changed_edges"] == [["m.h", "m.f", "CALLS"]]
    assert diff["edges"]["shifted"] == 1
    assert diff["edges"]["added_sites_by_rule"] == {"CALLS/scope": 1}
    assert diff["edges"]["removed_sites_by_rule"] == {"CALLS/scope": 1}
    # m.h now lives in other.py, which git did not report: its changed edge is outside.
    assert diff["edges_outside_changed_files"] == [["m.h", "m.f", "CALLS"]]
    assert diff["by_file"]["edges"] == {"m.py": 2, "other.py": 1}
    assert not diff["builder_version_changed"]
    assert summary(diff)["edges_outside_changed_files"] == 1
    assert "added_edges" not in summary(diff)


def test_a_graph_diffed_with_itself_is_empty() -> None:
    graph = store("a", [fn("f"), fn("g")], [calls("f", "g", (2, "scope"))])
    diff = diff_graphs(graph, graph)
    assert diff["nodes"]["added"] == diff["nodes"]["removed"] == diff["nodes"]["changed"] == 0
    assert diff["edges"]["added"] == diff["edges"]["removed"] == diff["edges"]["changed"] == 0
    assert "edges_outside_changed_files" not in diff


def test_a_builder_version_change_is_flagged() -> None:
    diff = diff_graphs(store("a", [fn("f")], []), store("b", [fn("f")], [], builder=4))
    assert diff["builder_version_changed"]


@pytest.fixture(scope="module")
def graphs(tmp_path_factory: pytest.TempPathFactory):
    """The fixture repo with every commit chunked; graphs are built per test."""
    root, commits = build_history(tmp_path_factory.mktemp("graph-history") / "repo")
    chunks_dir = tmp_path_factory.mktemp("graph-chunks")
    paths = {}
    for commit in commits:
        checkout(root, commit)
        out = run_chunking(
            root,
            repo=REPO,
            commit=commit,
            include=INCLUDE,
            exclude=[],
            max_tokens=MAX_TOKENS,
            chunks_dir=chunks_dir,
        )
        paths[commit] = out.chunks_path
    return root, commits, paths


def graph_update(root: Path, base: str, target: str, chunks: dict, graph_dir: Path, **kw):
    checkout(root, target)
    return run_graph_update(
        root,
        repo=REPO,
        base_commit=base,
        commit=target,
        include=INCLUDE,
        exclude=[],
        chunks_path=chunks[target],
        graph_dir=graph_dir,
        **kw,
    )


def test_without_a_base_graph_there_is_no_diff(graphs, tmp_path: Path) -> None:
    root, commits, chunks = graphs
    out = graph_update(root, commits[0], commits[1], chunks, tmp_path)
    assert out.diff is None and "no graph for the base commit" in (out.reason or "")
    assert out.build.graph_path.exists()


def test_the_fixture_commits(graphs, tmp_path: Path) -> None:
    root, commits, chunks = graphs
    checkout(root, commits[0])
    graph_update(root, commits[0], commits[0], chunks, tmp_path)  # the base graph
    diffs = []
    for base, target in itertools.pairwise(commits):
        out = graph_update(root, base, target, chunks, tmp_path, changed_files=[])
        assert out.diff_path == diff_path(tmp_path, REPO, base, target)
        assert json.loads(out.diff_path.read_text()) == out.diff
        diffs.append(out.diff)
    # 1: a function body edited: nothing structural changes.
    assert diffs[0]["nodes"]["added"] == diffs[0]["edges"]["added"] == 0
    # 2: a line added on top: nodes and sites shift, nothing else.
    assert diffs[1]["nodes"]["shifted"] > 0 and diffs[1]["edges"]["shifted"] > 0
    assert diffs[1]["nodes"]["changed"] == diffs[1]["edges"]["added"] == 0
    # 3: pkg/b.py deleted, pkg/c.py added, the test module renamed.
    assert {"pkg.b", "pkg.b.b", "tests.test_a"} <= set(diffs[2]["removed_nodes"])
    assert {"pkg.c", "pkg.c.c", "tests.test_a2"} <= set(diffs[2]["added_nodes"])
    # 4: g moved from pkg.a to pkg.c.
    assert "pkg.a.g" in diffs[3]["removed_nodes"] and "pkg.c.g" in diffs[3]["added_nodes"]
    assert ["pkg.c", "pkg.c.g", "CONTAINS"] in diffs[3]["added_edges"]
