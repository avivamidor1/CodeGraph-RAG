import itertools
from pathlib import Path

import pytest

from codegraph.ingestion.files import SourceFile
from codegraph.ingestion.parser import parse_python
from codegraph.ingestion.python_chunker import (
    Definition,
    chunk_module_name,
    chunk_python_file,
    collect_definitions,
    is_private_name,
    line_text,
    split_lines,
)

FIXTURES = Path(__file__).parent / "fixtures" / "chunking"
SAMPLE = FIXTURES / "sample_defs.py"
COMMIT = "0124309edd2a59c8413716739e267c4f4e6e2d14"


def sample_definitions() -> dict[str, Definition]:
    parsed = parse_python(SAMPLE.read_bytes())
    assert not parsed.has_errors
    return {
        d.qualified_name: d for d in collect_definitions(parsed, "sample_defs", test_file=False)
    }


def source_file(path: str, abs_path: Path, source_kind: str = "library") -> SourceFile:
    module = path.removesuffix(".py").replace("/", ".")
    return SourceFile(path, abs_path, "python", module, source_kind)  # type: ignore[arg-type]


# --- Names, kinds and line ranges ---------------------------------------------------

EXPECTED = [
    # (qualified name, kind, start line, end line, parent class)
    ("sample_defs.plain", "function", 6, 11, None),
    ("sample_defs.fetch", "function", 14, 15, None),
    ("sample_defs.decorated", "function", 18, 28, None),
    ("sample_defs.Widget", "class", 31, 60, None),
    ("sample_defs.Widget.__init__", "method", 36, 37, "sample_defs.Widget"),
    ("sample_defs.Widget.value", "method", 39, 41, "sample_defs.Widget"),
    ("sample_defs.Widget.value@2", "method", 43, 45, "sample_defs.Widget"),
    ("sample_defs.Widget._helper", "method", 47, 52, "sample_defs.Widget"),
    ("sample_defs.Widget._helper.<locals>.inner", "function", 49, 50, None),
    ("sample_defs.Widget.__aenter__", "method", 54, 54, "sample_defs.Widget"),
    ("sample_defs.Widget.Config", "class", 56, 60, None),
    ("sample_defs.Widget.Config.describe", "method", 59, 60, "sample_defs.Widget.Config"),
    ("sample_defs.convert", "function", 63, 64, None),
    ("sample_defs.convert@2", "function", 65, 66, None),
    ("sample_defs.convert@3", "function", 67, 68, None),
    ("sample_defs.maybe", "function", 72, 72, None),
    ("sample_defs.maybe@2", "function", 74, 75, None),
    ("sample_defs.factory", "function", 78, 86, None),
    ("sample_defs.factory.<locals>.Made", "class", 79, 84, None),
    (
        "sample_defs.factory.<locals>.Made.method",
        "method",
        80,
        84,
        "sample_defs.factory.<locals>.Made",
    ),
    ("sample_defs.factory.<locals>.Made.method.<locals>.deepest", "function", 81, 82, None),
    ("sample_defs.__private_mangled", "function", 89, 89, None),
    ("sample_defs._private", "function", 92, 92, None),
    ("sample_defs.test_looks_like_a_test", "function", 95, 97, None),
    ("sample_defs.test_looks_like_a_test.<locals>.helper", "function", 96, 97, None),
    ("sample_defs.TestSuite", "class", 100, 102, None),
    ("sample_defs.TestSuite.check", "method", 101, 102, "sample_defs.TestSuite"),
]


def test_every_definition_is_found_in_source_order() -> None:
    found = [
        (d.qualified_name, d.kind, d.start_line, d.end_line, d.parent_class)
        for d in sample_definitions().values()
    ]
    assert found == EXPECTED


def test_parent_names_and_kinds() -> None:
    defs = sample_definitions()
    assert (defs["sample_defs.plain"].parent_name, defs["sample_defs.plain"].parent_kind) == (
        "sample_defs",
        "module",
    )
    inner = defs["sample_defs.Widget._helper.<locals>.inner"]
    assert (inner.parent_name, inner.parent_kind) == ("sample_defs.Widget._helper", "method")
    config = defs["sample_defs.Widget.Config"]
    assert (config.parent_name, config.parent_kind) == ("sample_defs.Widget", "class")


def test_a_decorated_definition_starts_at_its_first_decorator() -> None:
    defs = sample_definitions()
    assert defs["sample_defs.decorated"].start_line == 18  # @decorator_one, not the def line
    assert defs["sample_defs.decorated"].node.start_point.row + 1 == 22


# --- Metadata ----------------------------------------------------------------------


def test_signatures_are_one_line_without_comments() -> None:
    defs = sample_definitions()
    assert defs["sample_defs.plain"].signature == "def plain(x: int, y: int = 2) -> int"
    assert defs["sample_defs.fetch"].signature == "async def fetch(url: str) -> bytes"
    assert (
        defs["sample_defs.decorated"].signature
        == 'def decorated(a, b: "str" = "x", *args, **kwargs) -> None'
    )
    assert defs["sample_defs.Widget"].signature == "class Widget(Base, metaclass=Meta)"
    assert defs["sample_defs.Widget.Config"].signature == "class Config"


def test_decorators_are_one_line_without_comments() -> None:
    defs = sample_definitions()
    assert defs["sample_defs.decorated"].decorators == ("@decorator_one", '@decorator_two("arg")')
    assert defs["sample_defs.Widget.value@2"].decorators == ("@value.setter",)
    assert defs["sample_defs.plain"].decorators == ()


def test_docstrings() -> None:
    defs = sample_definitions()
    assert defs["sample_defs.plain"].docstring == "Add two numbers.\n\nReturns the sum."
    assert defs["sample_defs.decorated"].docstring == r"Raw docstring with \n kept."
    assert defs["sample_defs.Widget"].docstring == "A widget."
    assert defs["sample_defs.fetch"].docstring is None
    assert defs["sample_defs.Widget.Config.describe"].docstring is None  # an f-string


def test_async_flags() -> None:
    defs = sample_definitions()
    assert {name for name, d in defs.items() if d.is_async} == {
        "sample_defs.fetch",
        "sample_defs.Widget.__aenter__",
    }


@pytest.mark.parametrize(
    ("name", "private"),
    [("_x", True), ("__x", True), ("x_", False), ("__init__", False), ("__", True), ("x", False)],
)
def test_is_private_name(name: str, private: bool) -> None:
    assert is_private_name(name) is private


def test_private_flags() -> None:
    defs = sample_definitions()
    assert {name for name, d in defs.items() if d.is_private} == {
        "sample_defs.Widget._helper",
        "sample_defs.__private_mangled",
        "sample_defs._private",
    }


def test_test_flags_follow_pytest_names_and_are_inherited() -> None:
    defs = sample_definitions()
    assert {name for name, d in defs.items() if d.is_test} == {
        "sample_defs.test_looks_like_a_test",
        "sample_defs.test_looks_like_a_test.<locals>.helper",
        "sample_defs.TestSuite",
        "sample_defs.TestSuite.check",
    }


def test_everything_in_a_test_file_is_test_code() -> None:
    parsed = parse_python(SAMPLE.read_bytes())
    assert all(d.is_test for d in collect_definitions(parsed, "m", test_file=True))


# --- Chunks ------------------------------------------------------------------------


def sample_chunks(path: str = "pkg/sample_defs.py", source_kind: str = "library"):
    file = source_file(path, SAMPLE, source_kind)
    return chunk_python_file(file, parse_python(SAMPLE.read_bytes()), repo="r", commit=COMMIT)


def test_every_definition_gets_a_chunk_in_source_order() -> None:
    chunks = sample_chunks()
    expected = [("sample_defs", "module")] + [(name, kind) for name, kind, *_ in EXPECTED]
    assert [(c.chunk_id.removeprefix("pkg."), c.kind) for c in chunks] == expected


def test_chunk_source_is_the_exact_file_lines() -> None:
    lines = SAMPLE.read_text().splitlines(keepends=True)
    for chunk in sample_chunks():
        if chunk.kind not in ("class", "module"):  # skeletons; see test_splitting.py
            assert chunk.source == "".join(lines[chunk.start_line - 1 : chunk.end_line])
        assert chunk.chunk_id == chunk.qualified_name
        assert chunk.file_path == "pkg/sample_defs.py"
        assert chunk.module == "pkg.sample_defs"
        assert (chunk.repo, chunk.commit, chunk.language) == ("r", COMMIT, "python")


def test_chunk_carries_the_definition_metadata() -> None:
    chunk = {c.qualified_name: c for c in sample_chunks()}["pkg.sample_defs.decorated"]
    assert chunk.location == "pkg/sample_defs.py:18-28"
    assert chunk.source.startswith("@decorator_one\n")
    assert chunk.decorators == ["@decorator_one", '@decorator_two("arg")']
    assert chunk.signature == 'def decorated(a, b: "str" = "x", *args, **kwargs) -> None'
    assert chunk.parent_name == "pkg.sample_defs"
    assert chunk.source_kind == "library"


def test_test_functions_in_an_examples_file_are_marked() -> None:
    chunks = sample_chunks("docs_src/app_testing/tutorial001.py", "example")
    flagged = {c.qualified_name for c in chunks if c.is_test}
    assert "docs_src.app_testing.tutorial001.test_looks_like_a_test" in flagged
    assert "docs_src.app_testing.tutorial001.plain" not in flagged
    assert all(c.is_test for c in sample_chunks("tests/test_sample.py", "test"))


def test_a_file_with_a_syntax_error_still_gives_its_good_definitions(tmp_path: Path) -> None:
    path = tmp_path / "broken.py"
    path.write_bytes(b"def good():\n    return 1\n\n\nx = = 2\n\n\ndef also_good():\n    pass\n")
    parsed = parse_python(path.read_bytes())
    assert parsed.has_errors
    chunks = chunk_python_file(source_file("broken.py", path), parsed, repo="r", commit=COMMIT)
    assert [(c.qualified_name, c.start_line, c.end_line) for c in chunks] == [
        ("broken", 1, 9),  # the module chunk: `x = = 2` is top-level code
        ("broken.good", 1, 2),
        ("broken.also_good", 8, 9),
    ]


def test_unimportable_paths_get_a_safe_module_name(tmp_path: Path) -> None:
    file = SourceFile("my-scripts/run.py", tmp_path / "run.py", "python", None, "library")
    assert chunk_module_name(file) == "my_scripts.run"


# --- Line helpers ------------------------------------------------------------------


def test_split_lines_counts_only_newlines_like_tree_sitter() -> None:
    source = b"a\x0cb\nc\r\nd"  # a form feed is not a line break for tree-sitter
    assert split_lines(source) == ["a\x0cb\n", "c\r\n", "d"]
    assert split_lines(b"x\n") == ["x\n"]
    assert line_text(split_lines(b"one\ntwo\nthree\n"), 2, 3) == "two\nthree\n"


def test_line_numbers_agree_with_tree_sitter_on_odd_whitespace() -> None:
    source = b"x = 1\x0c\n\ndef f():\n    pass\n"
    parsed = parse_python(source)
    [definition] = collect_definitions(parsed, "m", test_file=False)
    assert line_text(split_lines(source), definition.start_line, definition.end_line) == (
        "def f():\n    pass\n"
    )


def test_short_signatures_keep_parameter_names_only() -> None:
    defs = sample_definitions()
    assert defs["sample_defs.plain"].short_signature == "def plain(x, y) -> int"
    assert (
        defs["sample_defs.decorated"].short_signature
        == "def decorated(a, b, *args, **kwargs) -> None"
    )
    assert defs["sample_defs.fetch"].short_signature == "async def fetch(url) -> bytes"
    assert defs["sample_defs.Widget"].short_signature == "class Widget(Base, metaclass=Meta)"
    assert defs["sample_defs.Widget.Config"].short_signature == "class Config"


def test_short_signature_keeps_separators() -> None:
    parsed = parse_python(b"def f(a, /, b: int = 1, *, c, **kw): pass\n")
    [definition] = collect_definitions(parsed, "m", test_file=False)
    assert definition.short_signature == "def f(a, /, b, *, c, **kw)"


# --- Module chunks -----------------------------------------------------------------


def test_module_chunk_is_a_skeleton_of_the_file() -> None:
    module = sample_chunks()[0]
    assert (module.chunk_id, module.kind) == ("pkg.sample_defs", "module")
    assert (module.start_line, module.end_line) == (1, 102)
    assert module.parent_name is None and module.signature is None
    assert module.docstring == (
        "A sample module for the chunker tests. Line numbers are asserted, so append only."
    )
    source = module.source
    assert source.startswith('"""A sample module')
    assert "from typing import TYPE_CHECKING, overload\n" in source
    assert "def plain(x: int, y: int = 2) -> int: ...\n" in source
    assert '@decorator_two("arg")\ndef decorated(' in source
    assert "class Widget(Base, metaclass=Meta): ...\n" in source
    assert "if TYPE_CHECKING:\n    def maybe() -> None: ...\nelse:\n" in source
    assert "return x + y" not in source  # bodies are stubbed
    assert "def value(" not in source  # methods belong to the class skeleton


def module_chunks(source: bytes, path: str, tmp_path: Path, max_tokens: int = 1500):
    file_path = tmp_path / path.replace("/", "_")
    file_path.write_bytes(source)
    module = path.removesuffix(".py").replace("/", ".").removesuffix(".__init__")
    kind = "test" if path.startswith("tests/") else "library"
    file = SourceFile(path, file_path, "python", module, kind)  # type: ignore[arg-type]
    chunks = chunk_python_file(
        file, parse_python(source), repo="r", commit=COMMIT, max_tokens=max_tokens
    )
    return [c for c in chunks if c.kind == "module"]


@pytest.mark.parametrize(
    "source",
    [b"", b"# only a comment\n", b"def f():\n    pass\n\n\nclass A:\n    pass\n"],
)
def test_no_module_chunk_without_docstring_or_top_level_code(source: bytes, tmp_path: Path) -> None:
    assert module_chunks(source, "pkg/empty.py", tmp_path) == []


def test_imports_alone_make_a_module_chunk(tmp_path: Path) -> None:
    [chunk] = module_chunks(
        b"from .routing import APIRouter as APIRouter\n", "pkg/__init__.py", tmp_path
    )
    assert (chunk.qualified_name, chunk.docstring) == ("pkg", None)
    assert chunk.source == "from .routing import APIRouter as APIRouter\n"


def test_module_flags(tmp_path: Path) -> None:
    [private] = module_chunks(b"X = 1\n", "pkg/_compat.py", tmp_path)
    assert private.is_private and not private.is_test
    [dunder] = module_chunks(b"X = 1\n", "pkg/__main__.py", tmp_path)
    assert not dunder.is_private
    [test] = module_chunks(b"X = 1\n", "tests/test_x.py", tmp_path)
    assert test.is_test


def test_a_long_module_is_split_into_contiguous_parts(tmp_path: Path) -> None:
    constants = b"".join(b"HTTP_%d_STATUS = %d\n" % (code, code) for code in range(100, 160))
    source = b'"""Status codes."""\n\n' + constants + b"\n\ndef helper():\n    return 1\n"
    parts = module_chunks(source, "pkg/status.py", tmp_path, max_tokens=100)
    assert len(parts) > 1
    assert [p.chunk_id for p in parts] == [f"pkg.status#part{i}" for i in range(1, len(parts) + 1)]
    assert parts[0].start_line == 1 and parts[-1].end_line == source.count(b"\n")
    assert all(b.start_line == a.end_line + 1 for a, b in itertools.pairwise(parts))
    assert all(p.token_estimate <= 100 for p in parts)
    assert parts[-1].source.endswith("def helper(): ...\n")
    assert all(p.docstring == "Status codes." for p in parts)
