import itertools
from collections.abc import Iterator
from pathlib import Path

import pytest
from tree_sitter import Node

from codegraph.ingestion.chunk import Chunk, estimate_tokens
from codegraph.ingestion.files import SourceFile
from codegraph.ingestion.parser import node_lines, parse_python
from codegraph.ingestion.python_chunker import chunk_python_file, split_lines
from codegraph.ingestion.skeleton import (
    make_stub,
    masked_text,
    statement_units,
)
from codegraph.ingestion.splitting import (
    LineSizes,
    Piece,
    boundary_depths,
    pack,
    split_range,
)

FIXTURES = Path(__file__).parent / "fixtures" / "chunking"
LARGE = FIXTURES / "sample_large.py"
SAMPLE = FIXTURES / "sample_defs.py"


def chunks_of(path: Path, max_tokens: int) -> list[Chunk]:
    file = SourceFile(path.name, path, "python", path.stem, "library")
    return chunk_python_file(
        file, parse_python(path.read_bytes()), repo="r", commit="c", max_tokens=max_tokens
    )


def by_name(chunks: list[Chunk]) -> dict[str, list[Chunk]]:
    out: dict[str, list[Chunk]] = {}
    for chunk in chunks:
        out.setdefault(chunk.qualified_name, []).append(chunk)
    return out


def walk(node: Node) -> Iterator[Node]:
    yield node
    for child in node.children:
        yield from walk(child)


# --- The splitter ------------------------------------------------------------------


def test_line_sizes_estimate_like_chunks_do() -> None:
    lines = ["abc\n", "defgh\n", "\n"]
    sizes = LineSizes.from_lines(lines)
    assert sizes.chars(1, 3) == 11
    assert sizes.tokens(1, 3) == estimate_tokens("".join(lines)) == 3
    assert sizes.tokens(2, 2) == estimate_tokens("defgh\n")


def test_boundary_depths_prefer_signature_then_statements() -> None:
    source = b"def f(\n    a,\n    b,\n):\n    x = 1\n    y = [\n        2,\n    ]\n"
    root = parse_python(source).root.children[0]
    depths = boundary_depths(root, 1, 8)
    # 1|2 and 2|3 and 3|4: inside the parameters; 4|5: signature to body;
    # 5|6: between statements; 6|7 and 7|8: inside the list
    assert depths[4] == 0
    assert depths[5] == 1
    assert depths[1] == depths[2] == depths[3] == 1
    assert depths[6] > depths[5] and depths[7] > depths[5]


def test_split_range_cuts_shallowest_first_and_covers_the_range() -> None:
    depths = {1: 2, 2: 0, 3: 1, 4: 2}
    sizes = LineSizes([40] * 5)  # 10 tokens a line
    assert split_range(1, 5, depths, sizes, budget=100) == [(1, 5)]
    assert split_range(1, 5, depths, sizes, budget=30) == [(1, 2), (3, 5)]
    assert split_range(1, 5, depths, sizes, budget=25) == [(1, 2), (3, 3), (4, 5)]
    assert split_range(1, 5, depths, sizes, budget=10) == [(1, 1), (2, 2), (3, 3), (4, 4), (5, 5)]


def test_pack_fills_parts_up_to_the_budget() -> None:
    pieces = [Piece(1, 1, 5), Piece(2, 2, 5), Piece(3, 3, 20), Piece(4, 4, 4)]
    assert [[p.start for p in g] for g in pack(pieces, 10)] == [[1, 2], [3], [4]]
    assert [[p.start for p in g] for g in pack(pieces, 100)] == [[1, 2, 3, 4]]


# --- Splitting definitions -----------------------------------------------------------


@pytest.mark.parametrize("budget", [20, 40, 80, 150, 400, 5000])
def test_parts_are_exact_contiguous_and_within_budget(budget: int) -> None:
    lines = split_lines(LARGE.read_bytes())
    for name, chunks in by_name(chunks_of(LARGE, budget)).items():
        if chunks[0].kind in ("class", "module"):
            continue  # skeleton text is not the file's text; tested below
        first, last = chunks[0], chunks[-1]
        if len(chunks) == 1:
            assert first.part is None and first.chunk_id == name
        else:
            assert [c.chunk_id for c in chunks] == [
                f"{name}#part{i}" for i in range(1, len(chunks) + 1)
            ]
            assert all(c.part_count == len(chunks) for c in chunks)
        for chunk in chunks:
            assert chunk.source == "".join(lines[chunk.start_line - 1 : chunk.end_line])
            assert chunk.token_estimate <= budget or chunk.start_line == chunk.end_line
        for before, after in itertools.pairwise(chunks):
            assert after.start_line == before.end_line + 1
        whole = "".join(lines[first.start_line - 1 : last.end_line])
        assert "".join(c.source for c in chunks) == whole


def test_a_definition_that_fits_is_not_split() -> None:
    names = by_name(chunks_of(LARGE, 5000))
    assert all(len(chunks) == 1 for chunks in names.values())


def test_cuts_never_break_a_node_that_would_fit() -> None:
    """Parameters and statements stay whole unless they are over the budget alone."""
    budget = 80
    parsed = parse_python(LARGE.read_bytes())
    sizes = LineSizes.from_lines(split_lines(parsed.source))
    nodes = [n for n in walk(parsed.root) if n.type not in ("module", "block")]
    for chunks in by_name(chunks_of(LARGE, budget)).values():
        if chunks[0].kind in ("class", "module"):
            continue
        for before in chunks[:-1]:
            cut = before.end_line  # the cut is between this line and the next
            for node in nodes:
                first, last = node_lines(node)
                if (
                    first <= cut < last
                    and first >= chunks[0].start_line
                    and last <= chunks[-1].end_line
                ):
                    assert sizes.tokens(first, last) > budget, (node.type, first, last, cut)


def test_a_long_signature_is_cut_between_parameters() -> None:
    parsed = parse_python(LARGE.read_bytes())
    post = next(
        n
        for n in walk(parsed.root)
        if n.type == "function_definition" and n.child_by_field_name("name").text == b"post"
    )
    params = post.child_by_field_name("parameters")
    param_ranges = [node_lines(p) for p in params.named_children]
    parts = by_name(chunks_of(LARGE, 120))["sample_large.Router.post"]
    assert len(parts) > 1
    for part in parts[:-1]:
        cut = part.end_line
        assert not any(first <= cut < last for first, last in param_ranges), cut


def test_one_huge_statement_is_split_inside_it() -> None:
    parts = by_name(chunks_of(LARGE, 80))["sample_large.test_openapi_schema"]
    assert len(parts) >= 3
    assert all(p.token_estimate <= 80 for p in parts)
    assert parts[0].start_line == 89


def test_a_single_line_over_the_budget_stays_whole() -> None:
    [chunk] = by_name(chunks_of(LARGE, 20))["sample_large.one_huge_line"]
    assert chunk.part is None
    assert chunk.token_estimate > 20
    assert chunk.start_line == chunk.end_line == 123


# --- Class skeletons -----------------------------------------------------------------


def test_class_skeleton_text() -> None:
    [widget] = by_name(chunks_of(SAMPLE, 1500))["sample_defs.Widget"]
    assert (widget.start_line, widget.end_line) == (31, 60)
    assert widget.kind == "class"
    assert widget.signature == "class Widget(Base, metaclass=Meta)"
    assert widget.source == (
        "class Widget(Base, metaclass=Meta):\n"
        '    """A widget."""\n'
        "\n"
        "    size: int = 1\n"
        "\n"
        "    def __init__(self, size: int) -> None: ...\n"
        "\n"
        "    @property\n"
        "    def value(self) -> int: ...\n"
        "\n"
        "    @value.setter\n"
        "    def value(self, new: int) -> None: ...\n"
        "\n"
        "    @staticmethod\n"
        "    def _helper() -> None: ...\n"
        "\n"
        "    async def __aenter__(self): ...\n"
        "\n"
        "    class Config: ...\n"
    )


def test_nested_class_skeleton_keeps_its_indentation() -> None:
    [config] = by_name(chunks_of(SAMPLE, 1500))["sample_defs.Widget.Config"]
    assert (
        config.source
        == "    class Config:\n        frozen = True\n\n        def describe(self): ...\n"
    )


def test_long_signatures_use_the_short_form_in_stubs() -> None:
    [router] = by_name(chunks_of(LARGE, 1500))["sample_large.Router"]
    assert (
        "    def post(self, path, *, response_model, status_code, tags) -> Any: ...\n"
        in router.source
    )
    assert "Doc(" not in router.source
    assert "    def small(self) -> None: ...\n" in router.source


def test_a_large_class_skeleton_is_split_into_contiguous_parts() -> None:
    parts = by_name(chunks_of(LARGE, 25))["sample_large.Router"]
    assert len(parts) > 1
    assert parts[0].start_line == 8 and parts[-1].end_line == 64
    for before, after in itertools.pairwise(parts):
        assert after.start_line == before.end_line + 1
    assert parts[0].source.startswith("class Router:\n")
    joined = "".join(p.source for p in parts)
    assert joined == by_name(chunks_of(LARGE, 1500))["sample_large.Router"][0].source


def test_statement_units_share_lines_and_absorb_gaps() -> None:
    parsed = parse_python(b"class A:\n    x = 1; y = 2\n\n    z = 3\n")
    body = parsed.root.children[0].child_by_field_name("body")
    assert statement_units(body.children, 1, 4) == [(1, 1), (2, 3), (4, 4)]


def test_masked_text_replaces_stubbed_lines() -> None:
    lines = ["class A:\n", "    def f(self):\n", "        pass\n", "    x = 1\n"]
    stub = make_stub(2, 3, 4, ["@dec"], "def f(self)", "def f(self)", lines)
    assert stub.text == "    @dec\n    def f(self): ...\n"
    assert (
        masked_text(1, 4, {2: stub}, lines)
        == "class A:\n    @dec\n    def f(self): ...\n    x = 1\n"
    )
