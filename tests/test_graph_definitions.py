from pathlib import Path

import pytest

from codegraph.config import Settings
from codegraph.graph.definitions import DefinitionsResult, build_definitions, code_chunk_ids
from codegraph.graph.schema import GraphFingerprint
from codegraph.graph.store import NetworkXGraphStore
from codegraph.ingestion.chunk import read_chunks
from codegraph.ingestion.files import discover_files
from codegraph.ingestion.pipeline import chunk_files, output_paths

FIXTURE = Path(__file__).parent / "fixtures" / "graph_pkg"
INCLUDE = ["pkg/**/*.py", "tests/**/*.py", "docs_src/**/*.py"]
FINGERPRINT = GraphFingerprint(
    builder_version=1, repo="pkg", commit="0" * 40, chunks_sha256="0" * 64
)


def build(root: Path = FIXTURE, include=INCLUDE) -> tuple[DefinitionsResult, list]:
    files = discover_files(root, include)
    chunks = chunk_files(files, repo="pkg", commit="0" * 40, max_tokens=1500).chunks
    return build_definitions(files, chunks, NetworkXGraphStore(FINGERPRINT)), chunks


@pytest.fixture(scope="module")
def built() -> tuple[DefinitionsResult, list]:
    return build()


def contains_children(store: NetworkXGraphStore, node_id: str) -> list[str]:
    return [e.target for e in store.out_edges(node_id, types=["CONTAINS"])]


# --- nodes and CONTAINS --------------------------------------------------------


def test_every_code_chunk_has_a_node_and_every_definition_has_chunks(built) -> None:
    result, chunks = built
    assert result.complete
    code = [c for c in chunks if c.language == "python"]
    for chunk in code:
        node = result.store.node(chunk.qualified_name)
        assert node is not None, chunk.chunk_id
        assert chunk.chunk_id in node.chunk_ids
        assert (node.file_path, node.source_kind) == (chunk.file_path, chunk.source_kind)
        if chunk.part is None:
            assert (node.start_line, node.end_line) == (chunk.start_line, chunk.end_line)


def test_every_file_gets_a_module_node_even_without_a_chunk(built) -> None:
    result, _ = built
    store = result.store
    modules = {n.id: n for n in store.nodes(kind="module")}
    assert len(modules) == len(list(FIXTURE.rglob("*.py")))
    assert {
        "pkg",
        "pkg.core",
        "pkg.sub",
        "pkg.sub.tools",
        "tests.test_core",
        "docs_src.tutorial001",
    } <= set(modules)
    assert modules["pkg"].chunk_ids == ()  # an empty __init__.py
    assert modules["pkg"].file_path == "pkg/__init__.py"
    assert modules["pkg.core"].chunk_ids == ("pkg.core",)
    assert modules["pkg.core"].end_line == len((FIXTURE / "pkg/core.py").read_text().splitlines())
    assert modules["tests.test_core"].is_test and modules["tests.test_core"].source_kind == "test"
    assert modules["docs_src.tutorial001"].source_kind == "example"


def test_contains_mirrors_parent_name_and_forms_a_tree(built) -> None:
    result, chunks = built
    store = result.store
    for chunk in chunks:
        if chunk.kind in ("module", "doc_section"):
            continue
        parents = [e.source for e in store.in_edges(chunk.qualified_name, types=["CONTAINS"])]
        assert parents == [chunk.parent_name], chunk.chunk_id
    for node in store.nodes():
        incoming = store.in_edges(node.id, types=["CONTAINS"])
        assert len(incoming) == (0 if node.kind == "module" else 1)
    for edge in store.edges("CONTAINS"):
        assert edge.confidence == "high"
        assert edge.sites[0].line == store.node(edge.target).start_line


def test_definition_names_follow_the_chunker(built) -> None:
    store = built[0].store
    assert contains_children(store, "pkg.core") == [
        "pkg.core.Base",
        "pkg.core.Router",
        "pkg.core.conditional",
        "pkg.core.conditional@2",
        "pkg.core.helper",
        "pkg.core.helper@2",
        "pkg.core.outer",
    ]
    assert contains_children(store, "pkg.core.Router") == [
        "pkg.core.Router.Config",
        "pkg.core.Router.__init__",
        "pkg.core.Router.build",
        "pkg.core.Router.make",
    ]
    assert contains_children(store, "pkg.core.helper") == ["pkg.core.helper.<locals>.inner"]
    assert contains_children(store, "pkg.core.outer.<locals>.Local") == [
        "pkg.core.outer.<locals>.Local.method"
    ]
    helper2 = store.node("pkg.core.helper@2")
    assert helper2.name == "helper" and helper2.kind == "function"
    assert store.node("pkg.core.Router.make").kind == "method"
    assert [n.id for n in store.find_nodes("helper")] == ["pkg.core.helper", "pkg.core.helper@2"]
    assert store.node("tests.test_core.test_router").is_test


def test_split_definitions_list_every_part(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / "pkg").mkdir(parents=True)
    body = "\n".join(
        f"    value_{i} = compute_something_long({i}, 'padding text here')" for i in range(300)
    )
    (root / "pkg" / "big.py").write_text(f"def big():\n{body}\n    return 1\n")
    result, chunks = build(root, ["pkg/**/*.py"])
    node = result.store.node("pkg.big.big")
    parts = [c.chunk_id for c in chunks if c.qualified_name == "pkg.big.big"]
    assert len(parts) > 1
    assert node.chunk_ids == tuple(parts)
    assert result.complete


def test_missing_chunks_are_reported(tmp_path: Path) -> None:
    files = discover_files(FIXTURE, INCLUDE)
    chunks = chunk_files(files, repo="pkg", commit="0" * 40, max_tokens=1500).chunks
    kept = [c for c in chunks if c.qualified_name != "pkg.core.helper@2"]
    extra = kept[0].model_copy(update={"qualified_name": "pkg.gone", "chunk_id": "pkg.gone"})
    result = build_definitions(files, [*kept, extra], NetworkXGraphStore(FINGERPRINT))
    assert result.definitions_without_chunk == ["pkg.core.helper@2"]
    assert result.chunks_without_node == ["pkg.gone"]
    assert not result.complete


def test_code_chunk_ids_orders_parts() -> None:
    files = discover_files(FIXTURE, INCLUDE)
    chunks = chunk_files(files, repo="pkg", commit="0" * 40, max_tokens=1500).chunks
    grouped = code_chunk_ids(reversed(chunks))
    assert grouped["pkg.core.Base"] == ("pkg.core.Base",)


# --- scope tables --------------------------------------------------------------


def kinds(table, name: str) -> list[str]:
    return [b.kind for b in table.lookup(name)]


def test_module_scope_bindings(built) -> None:
    table = built[0].scopes["pkg.core"]
    assert table.kind == "module" and table.parent is None
    assert table.all_names == ("Base", "Router", "helper")
    assert kinds(table, "helper") == ["def", "def"]
    assert [b.target for b in table.lookup("helper")] == ["pkg.core.helper", "pkg.core.helper@2"]
    assert kinds(table, "conditional") == ["def", "def"]
    assert table.lookup("Router")[0].target == "pkg.core.Router"
    limit = table.lookup("LIMIT")[0]
    assert (limit.annotation_text, limit.value_text) == ("int", "10")
    # a = b = value binds both names to the value
    assert [b.value_text for b in table.lookup("first")] == ["object()"]
    assert [b.value_text for b in table.lookup("second")] == ["object()"]
    # tuple unpacking binds each name, with no single value
    assert {n: table.lookup(n)[0].value for n in ("left", "middle", "right")} == dict.fromkeys(
        ("left", "middle", "right")
    )
    # names inside functions stay out of the module's table
    assert not table.binds("inner") and not table.binds("total")


def test_function_scope_bindings(built) -> None:
    table = built[0].scopes["pkg.core.helper"]
    assert table.kind == "function" and table.parent == "pkg.core"
    assert kinds(table, "x") == ["parameter"]
    y = table.lookup("y")[0]
    assert (y.annotation_text, y.value_text) == ("int", "2")
    assert kinds(table, "inner") == ["def"]
    assert kinds(table, "total") == ["assign", "assign"]  # = and +=
    for name in ("i", "j", "handle", "err"):
        assert kinds(table, name) == ["target"], name
    assert kinds(table, "found") == ["assign"]
    assert kinds(table, "squares") == ["assign"]
    assert not table.binds("k")  # a comprehension has its own scope
    inner = built[0].scopes["pkg.core.helper.<locals>.inner"]
    assert inner.parent == "pkg.core.helper" and kinds(inner, "z") == ["parameter"]
    outer = built[0].scopes["pkg.core.outer"]
    assert kinds(outer, "LIMIT") == ["global"]
    assert kinds(outer, "Local") == ["class"]


def test_class_scope_and_instance_attributes(built) -> None:
    scopes = built[0].scopes
    base = scopes["pkg.core.Base"]
    assert base.kind == "class"
    assert kinds(base, "kind") == ["assign"]
    assert kinds(base, "__init__") == ["def"] and kinds(base, "describe") == ["def"]
    assert sorted(base.instance_attributes) == ["items", "name"]
    assert base.instance_attributes["items"][0].annotation_text == "list[str]"
    router = scopes["pkg.core.Router"]
    assert sorted(router.instance_attributes) == ["child", "prefix"]
    assert router.instance_attributes["child"][0].value_text == 'Base("child")'
    assert kinds(router, "Config") == ["class"]
    # a staticmethod has no receiver, so value.extra is not an instance attribute
    assert scopes["pkg.core.Router.make"].receiver is None
    assert scopes["pkg.core.Router.build"].receiver == "cls"
    assert scopes["pkg.core.Router.__init__"].receiver == "self"
    build_table = scopes["pkg.core.Router.build"]
    assert [
        b.data["splat"] for n in ("cls", "args", "key", "options") for b in build_table.lookup(n)
    ] == [
        False,
        True,
        False,
        True,
    ]


def test_every_node_except_externals_has_a_scope(built) -> None:
    result = built[0]
    assert set(result.scopes) == {n.id for n in result.store.nodes()}


def test_two_files_with_one_module_name_are_refused(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / "pkg" / "a").mkdir(parents=True)
    (root / "pkg" / "a.py").write_text("x = 1\n")
    (root / "pkg" / "a" / "__init__.py").write_text("y = 2\n")
    with pytest.raises(ValueError, match=r"both module 'pkg\.a'"):
        build(root, ["pkg/**/*.py"])


# --- the real repo -------------------------------------------------------------


@pytest.mark.repo
def test_real_chunks_and_graph_nodes_match() -> None:
    settings = Settings()
    repo_root = settings.repos_dir / "fastapi"
    chunks_path, _ = output_paths(settings.chunks_dir, "fastapi", settings.target_repo_commit)
    if not repo_root.exists() or not chunks_path.exists():
        pytest.skip("needs the cloned repo and its chunks (codegraph repo clone, codegraph chunk)")
    files = discover_files(repo_root, settings.index_include, settings.index_exclude)
    chunks = read_chunks(chunks_path)
    result = build_definitions(files, chunks, NetworkXGraphStore(FINGERPRINT))
    assert result.chunks_without_node == []
    assert result.definitions_without_chunk == []
    store = result.store
    assert sum(1 for _ in store.nodes(kind="module")) == sum(
        1 for f in files if f.language == "python"
    )
    route = store.node("fastapi.routing.APIRouter.add_api_route")
    assert route.kind == "method" and route.chunk_ids
    assert [e.source for e in store.in_edges(route.id, types=["CONTAINS"])] == [
        "fastapi.routing.APIRouter"
    ]
    assert "router" in result.scopes["fastapi.applications.FastAPI"].instance_attributes
    assert result.scopes["fastapi"].all_names is None or isinstance(
        result.scopes["fastapi"].all_names, tuple
    )
