from pathlib import Path

from codegraph.graph.context import (
    MAX_OUTLINE_TOKENS,
    ChunkStore,
    path_context,
    resolution_context,
    traversal_context,
)
from codegraph.graph.entities import Candidate, EntityResolver, Resolution
from codegraph.graph.paths import PathFinder
from codegraph.graph.schema import Site
from codegraph.graph.store import NetworkXGraphStore
from codegraph.graph.traverse import TraversalFilters, traverse
from codegraph.ingestion.chunk import Chunk, estimate_tokens, make_chunk_id
from tests.test_graph_store import FINGERPRINT, definition, external, module

FILE = "lib/m.py"


def code_chunk(
    name: str, kind: str, start: int, end: int, *, part=None, parts=None, source_kind="library"
) -> Chunk:
    module_name = name.split(".")[0] + "." + name.split(".")[1]
    lines = [f"line {n} of {name}" for n in range(start, end + 1)]
    return Chunk(
        chunk_id=make_chunk_id(name, part),
        qualified_name=name,
        kind=kind,
        part=part,
        part_count=parts,
        repo="fastapi",
        commit="0124309",
        file_path=module_name.replace(".", "/") + ".py",
        start_line=start,
        end_line=end,
        language="python",
        source_kind=source_kind,
        module=module_name,
        parent_name=None if kind == "module" else name.rsplit(".", 1)[0],
        parent_class=name.rsplit(".", 1)[0] if kind == "method" else None,
        source="\n".join(lines),
    )


def _call(line: int, rule: str = "scope") -> Site:
    return Site(line=line, rule=rule, context="body")


def _setup() -> tuple[NetworkXGraphStore, ChunkStore]:
    """big (lines 1-40, two parts) calls target at line 30 and ext.Thing at line 5;
    small calls target at line 52; dep users reach target through Security."""
    store = NetworkXGraphStore(FINGERPRINT)
    store.add_node(module("lib.m", FILE, end=300))
    store.add_node(
        definition(
            "lib.m.big",
            "function",
            "lib.m",
            FILE,
            (1, 40),
            chunk_ids=("lib.m.big#part1", "lib.m.big#part2"),
        )
    )
    store.add_node(definition("lib.m.small", "function", "lib.m", FILE, (50, 55)))
    store.add_node(definition("lib.m.target", "function", "lib.m", FILE, (60, 65)))
    store.add_node(definition("lib.m.user", "function", "lib.m", FILE, (70, 75)))
    store.add_node(external("ext.Thing", "ext"))
    store.add_site("lib.m.big", "lib.m.target", "CALLS", _call(30))
    store.add_site("lib.m.big", "ext.Thing", "CALLS", _call(5))
    store.add_site("lib.m.small", "lib.m.target", "CALLS", _call(52, "constructor_type"))
    store.add_site(
        "lib.m.user",
        "lib.m.target",
        "REFERENCES",
        Site(line=71, rule="scope", via="Security", form="default", scopes=("me", "items")),
    )
    chunks = ChunkStore(
        [
            code_chunk("lib.m.big", "function", 1, 20, part=1, parts=2),
            code_chunk("lib.m.big", "function", 21, 40, part=2, parts=2),
            code_chunk("lib.m.small", "function", 50, 55),
            code_chunk("lib.m.target", "function", 60, 65),
            code_chunk("lib.m.user", "function", 70, 75),
            code_chunk("lib.m", "module", 1, 3),  # a skeleton: its lines are not the file's
        ]
    )
    return store, chunks


STORE, CHUNKS = _setup()


# --- the chunk store ------------------------------------------------------------------


def test_part_choice() -> None:
    big = STORE.node("lib.m.big")
    assert [c.chunk_id for c in CHUNKS.parts_with(big, [30])] == ["lib.m.big#part2"]
    assert [c.chunk_id for c in CHUNKS.parts_with(big, [5, 30])] == [
        "lib.m.big#part1",
        "lib.m.big#part2",
    ]
    assert [c.chunk_id for c in CHUNKS.parts_with(big, [99])] == ["lib.m.big#part1"]
    assert [c.chunk_id for c in CHUNKS.first_part(big)] == ["lib.m.big#part1"]
    assert CHUNKS.first_part(STORE.node("ext.Thing")) == []


def test_lines_from_a_function_chunk_or_the_repo(tmp_path: Path) -> None:
    assert CHUNKS.line(STORE.node("lib.m.big"), 30) == "line 30 of lib.m.big"
    # a module chunk is a skeleton: without the repo there is no line
    assert CHUNKS.line(STORE.node("lib.m"), 2) == ""
    (tmp_path / "lib").mkdir()
    (tmp_path / FILE).write_text("x = 1\n    security = HTTPDigest()   \n", encoding="utf-8")
    with_repo = ChunkStore([], repo_root=tmp_path)
    assert with_repo.line(STORE.node("lib.m"), 2) == "security = HTTPDigest()"
    assert with_repo.line(STORE.node("lib.m"), 9) == ""


def test_a_long_line_is_trimmed() -> None:
    chunk = code_chunk("lib.m.small", "function", 50, 50)
    long = Chunk(
        **{**chunk.model_dump(exclude={"content_hash", "token_estimate"}), "source": "y" * 300}
    )
    line = ChunkStore([long]).line(STORE.node("lib.m.small"), 50)
    assert len(line) == 100 and line.endswith("…")


# --- traversals -----------------------------------------------------------------------


def test_callers_outline_and_documents() -> None:
    traversal = traverse(STORE, "lib.m.target", "callers")
    context = traversal_context(traversal, CHUNKS, store=STORE, query="target")
    lines = context.content.splitlines()
    assert lines[0] == "get_callers('target')"
    assert lines[1] == "  start: lib.m.target (function, lib/m.py:60-65)"
    assert lines[2] == "  depth 1; min_confidence=medium. 3 callers."
    assert "  lib.m.big  lib/m.py:30  calls it [high, scope]: line 30 of lib.m.big" in lines
    assert any("lib.m.small  lib/m.py:52  calls it [medium, constructor_type]" in x for x in lines)
    assert any('depends on it (Security, scopes=["me", "items"])' in x for x in lines)
    # the start first, then the part of big that holds the call
    assert context.chunk_ids == ["lib.m.target", "lib.m.big#part2", "lib.m.small", "lib.m.user"]
    meta = context.documents[1].metadata
    assert meta["location"] == "lib/m.py:21-40"
    assert (meta["retrieval"], meta["rank"]) == ("graph", 2)
    assert meta["graph"] == [
        {
            "node": "lib.m.big",
            "relation": "callers",
            "distance": 1,
            "edge_type": "CALLS",
            "lines": [30],
            "confidence": "high",
        }
    ]
    assert context.documents[1].page_content.startswith("line 21 of lib.m.big")


def test_callees_bring_the_parts_that_hold_the_calls() -> None:
    traversal = traverse(STORE, "lib.m.big", "callees")
    context = traversal_context(traversal, CHUNKS, store=STORE, query="big")
    # both parts of big hold a call; the External has no chunk
    assert context.chunk_ids == ["lib.m.big#part1", "lib.m.big#part2", "lib.m.target"]
    assert any(
        x.startswith("  ext.Thing  lib/m.py:5  called [high, scope]  (outside the repo)")
        for x in context.content.splitlines()
    )


def test_summary_counts_and_resolution_header() -> None:
    resolution = EntityResolver(STORE).resolve("target")
    high = TraversalFilters(min_confidence="high")
    traversal = traverse(STORE, "lib.m.target", "callers", filters=high)
    context = traversal_context(
        traversal, CHUNKS, store=STORE, query="target", resolution=resolution
    )
    lines = context.content.splitlines()
    assert lines[1] == "  start → lib.m.target (function, lib/m.py:60-65), by short name"
    # small's only call is medium
    assert lines[2] == "  depth 1; min_confidence=high. 2 callers; 1 more at low confidence."
    within = TraversalFilters(within="lib.m.big", limit=1)
    narrow = traverse(STORE, "lib.m.target", "callers", filters=within)
    lines = traversal_context(narrow, CHUNKS, store=STORE, query="target").content.splitlines()
    assert lines[2] == (
        "  depth 1; min_confidence=medium, within=lib.m.big, limit=1. 1 callers; "
        "2 more found outside the filters."
    )


def test_an_empty_result_says_none() -> None:
    traversal = traverse(STORE, "lib.m.user", "callers")
    context = traversal_context(traversal, CHUNKS, store=STORE, query="user")
    assert context.content.splitlines()[-1] == "  none"
    assert context.chunk_ids == ["lib.m.user"]


def _many_tests_store(
    count: int, long_names: bool = False
) -> tuple[NetworkXGraphStore, ChunkStore]:
    store = NetworkXGraphStore(FINGERPRINT)
    store.add_node(module("lib.m", FILE))
    store.add_node(definition("lib.m.target", "function", "lib.m", FILE, (60, 65)))
    chunks = [code_chunk("lib.m.target", "function", 60, 65)]
    for i in range(count):
        mod = f"tests.t{i % 2}"
        store.add_node(module(mod, f"tests/t{i % 2}.py"))
        suffix = "_with_a_rather_long_descriptive_name" * 3 if long_names else ""
        name = f"{mod}.test_{i}{suffix}"
        store.add_node(
            definition(
                name, "function", mod, f"tests/t{i % 2}.py", (i + 1, i + 1), source_kind="test"
            )
        )
        store.add_site(name, "lib.m.target", "CALLS", _call(i + 1))
        chunks.append(code_chunk(name, "function", i + 1, i + 1, source_kind="test"))
    return store, ChunkStore(chunks)


def test_many_tests_are_summed_by_module() -> None:
    store, chunks = _many_tests_store(7)
    traversal = traverse(store, "lib.m.target", "callers")
    context = traversal_context(traversal, chunks, store=store, query="target")
    lines = context.content.splitlines()
    assert "  tests, by module (7):" in lines
    assert "    tests.t0: 4" in lines and "    tests.t1: 3" in lines
    assert not any(x.startswith("  tests.t0.test_") for x in lines)
    # the chunks are all still there for the generate step
    assert len(context.chunk_ids) == 8


def test_a_few_tests_are_named() -> None:
    store, chunks = _many_tests_store(3)
    context = traversal_context(
        traverse(store, "lib.m.target", "callers"), chunks, store=store, query="target"
    )
    assert "tests, by module" not in context.content
    assert sum(x.startswith("  tests.t") for x in context.content.splitlines()) == 3


def test_the_outline_is_capped() -> None:
    # 60 tests are summed by module, so the cap is reached through the library callers
    store, chunks = _many_tests_store(0)
    for i in range(120):
        name = f"lib.m.caller_{i}" + "_with_a_rather_long_descriptive_name" * 3
        store.add_node(definition(name, "function", "lib.m", FILE, (100 + i, 100 + i)))
        store.add_site(name, "lib.m.target", "CALLS", _call(100 + i))
    traversal = traverse(store, "lib.m.target", "callers", filters=TraversalFilters(limit=120))
    context = traversal_context(traversal, chunks, store=store, query="target")
    assert estimate_tokens(context.content) <= MAX_OUTLINE_TOKENS
    assert context.content.splitlines()[-1].endswith("more lines not shown (outline cap)")


# --- paths ----------------------------------------------------------------------------


def test_path_outline_and_documents() -> None:
    result = PathFinder(STORE).find("lib.m.big", "lib.m.target")
    context = path_context(result, CHUNKS, source_query="big", target_query="target")
    lines = context.content.splitlines()
    assert lines[0] == "get_path('big' → 'target')"
    assert lines[3] == "  at most 6 hops; min_confidence=medium. 1 shortest path."
    assert lines[4] == "  path 1 (1 hops):"
    assert lines[6] == (
        "    → lib.m.target  (called at lib/m.py:30 [high, scope]): line 30 of lib.m.big"
    )
    assert context.chunk_ids == ["lib.m.big#part2", "lib.m.target"]
    assert context.documents[0].metadata["graph"][0]["relation"] == "path"


def test_a_dependency_hop_names_its_scopes() -> None:
    result = PathFinder(STORE).find("lib.m.user", "lib.m.target")
    content = path_context(result, CHUNKS, source_query="user", target_query="target").content
    assert '(declared with Security, scopes=["me", "items"] at lib/m.py:71' in content


def test_no_path_hints() -> None:
    result = PathFinder(STORE).find(
        "lib.m.small", "lib.m.target", filters=TraversalFilters(min_confidence="high")
    )
    content = path_context(result, CHUNKS, source_query="small", target_query="target").content
    assert "No path within 6 hops at these filters." in content
    assert (
        "At low confidence the shortest has 1 hops: ask again with min_confidence=low." in content
    )
    none = PathFinder(STORE).find("lib.m.target", "lib.m.big")
    text = path_context(none, CHUNKS, source_query="t", target_query="b").content
    assert "None exists at any length or confidence in the code graph." in text


# --- resolution -----------------------------------------------------------------------


def _candidates(*names: str) -> tuple[Candidate, ...]:
    return tuple(Candidate(STORE.node(n), "short_name") for n in names)


def test_a_tie_lists_only_the_tied() -> None:
    resolution = Resolution(
        query="x",
        name="x",
        status="tie",
        candidates=_candidates("lib.m.big", "lib.m.small", "lib.m.user"),
        total=3,
        tied=2,
    )
    content = resolution_context("get_callers", resolution).content
    assert content.splitlines() == [
        "get_callers: name 'x' matches several nodes equally; "
        "call again with one of these qualified names:",
        "  1. lib.m.big (function, lib/m.py:1-40)",
        "  2. lib.m.small (function, lib/m.py:50-55)",
        "  and 1 more ranked lower",
    ]


def test_suggestions_not_found_and_find_entity() -> None:
    suggestions = Resolution(
        query="tagret",
        name="tagret",
        status="suggestions",
        candidates=_candidates("lib.m.target"),
        total=1,
    )
    assert (
        "is not in the graph. Closest by search"
        in resolution_context("get_path", suggestions, "target").content
    )
    missing = Resolution(
        query="x y", name="x y", status="not_found", search_error="ConnectionError: down"
    )
    assert resolution_context("get_callers", missing).content == (
        "get_callers: name 'x y' is not in the graph, and search found nothing. "
        "(search failed: ConnectionError: down)"
    )
    found = Resolution(
        query="target",
        name="target",
        status="resolved",
        candidates=_candidates("lib.m.target"),
        total=1,
    )
    assert resolution_context("find_entity", found).content.splitlines() == [
        "find_entity('target'): best match first.",
        "  1. lib.m.target (function, lib/m.py:60-65)",
    ]
    empty = Resolution(query="zz", name="zz", status="not_found")
    assert resolution_context("find_entity", empty).content == (
        "find_entity('zz'): nothing in the graph matches."
    )
