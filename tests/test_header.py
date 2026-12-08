from pathlib import Path
from typing import Any

from codegraph.ingestion.chunk import Chunk
from codegraph.ingestion.files import SourceFile
from codegraph.ingestion.header import embedding_text, render_header
from codegraph.ingestion.markdown_chunker import chunk_markdown_file
from codegraph.ingestion.parser import parse_python
from codegraph.ingestion.python_chunker import chunk_python_file

FIXTURES = Path(__file__).parent / "fixtures" / "chunking"
COMMIT = "0124309edd2a59c8413716739e267c4f4e6e2d14"


def python_chunks(name: str, path: str, max_tokens: int = 1500) -> dict[str, Chunk]:
    module = path.removesuffix(".py").replace("/", ".")
    kind: Any = "test" if path.startswith("tests/") else "library"
    file = SourceFile(path, FIXTURES / name, "python", module, kind)
    source = (FIXTURES / name).read_bytes()
    chunks = chunk_python_file(
        file, parse_python(source), repo="r", commit=COMMIT, max_tokens=max_tokens
    )
    return {c.chunk_id: c for c in chunks}


def test_method_header() -> None:
    chunk = python_chunks("sample_defs.py", "pkg/sample_defs.py")["pkg.sample_defs.Widget.value@2"]
    assert chunk.header == (
        "# pkg/sample_defs.py:43-45\n"
        "# method Widget.value@2 in module pkg.sample_defs\n"
        "# def value(self, new) -> None\n"
        "# decorators: @value.setter"
    )


def test_function_header_with_summary_and_decorators() -> None:
    chunk = python_chunks("sample_defs.py", "pkg/sample_defs.py")["pkg.sample_defs.plain"]
    assert chunk.header == (
        "# pkg/sample_defs.py:6-11\n"
        "# function plain in module pkg.sample_defs\n"
        "# def plain(x, y) -> int\n"
        "# summary: Add two numbers."
    )
    decorated = python_chunks("sample_defs.py", "pkg/sample_defs.py")["pkg.sample_defs.decorated"]
    assert '# decorators: @decorator_one @decorator_two("arg")' in decorated.header


def test_nested_function_and_class_headers() -> None:
    chunks = python_chunks("sample_defs.py", "pkg/sample_defs.py")
    inner = chunks["pkg.sample_defs.Widget._helper.<locals>.inner"]
    assert inner.header.splitlines()[1] == (
        "# function Widget._helper.<locals>.inner in module pkg.sample_defs"
    )
    widget = chunks["pkg.sample_defs.Widget"]
    assert widget.header == (
        "# pkg/sample_defs.py:31-60\n"
        "# class Widget in module pkg.sample_defs\n"
        "# class Widget(Base, metaclass=Meta)\n"
        "# summary: A widget."
    )


def test_module_header() -> None:
    module = python_chunks("sample_defs.py", "pkg/sample_defs.py")["pkg.sample_defs"]
    assert module.header == (
        "# pkg/sample_defs.py:1-102\n"
        "# module pkg.sample_defs\n"
        "# summary: A sample module for the chunker tests. Line numbers are asserted, so append "
        "only."
    )


def test_part_header_says_which_part() -> None:
    chunks = python_chunks("sample_large.py", "pkg/sample_large.py", max_tokens=120)
    part = chunks["pkg.sample_large.Router.post#part2"]
    count = part.part_count
    assert part.header.splitlines()[0] == f"# {part.location} (part 2 of {count})"
    assert part.header.splitlines()[2] == (
        "# def post(self, path, *, response_model, status_code, tags) -> Any"
    )
    assert "# summary: Add a *path operation* using an HTTP POST operation." in part.header


def test_test_code_is_marked() -> None:
    chunks = python_chunks("sample_defs.py", "tests/test_sample.py")
    assert chunks["tests.test_sample.plain"].header.endswith("\n# test code")


def test_long_lines_are_truncated() -> None:
    chunk = python_chunks("sample_defs.py", "pkg/sample_defs.py")["pkg.sample_defs.plain"]
    long = chunk.model_copy(
        update={
            "short_signature": "def f(" + ", ".join(f"p{i}" for i in range(200)) + ")",
            "decorators": ["@x(" + "a" * 300 + ")"],
            "docstring": "word " * 100,
        }
    )
    lines = render_header(long).splitlines()
    assert all(len(line) <= 2 + 300 for line in lines)
    assert lines[2].endswith("…") and lines[3].endswith("…") and lines[4].endswith("…")


def test_doc_header() -> None:
    repo = FIXTURES / "docs_repo"
    page = "docs/en/docs/tutorial/body.md"
    file = SourceFile(page, repo / page, "markdown", None, "doc")
    chunks = chunk_markdown_file(file, file.read_bytes(), repo="r", commit=COMMIT)
    assert chunks[0].header == f"Doc: {page}:1-2"
    assert chunks[2].header == (
        f"Doc: {page}:11-24\nSection: Request Body > Create your data model"
    )


def test_embedding_text_with_and_without_header() -> None:
    chunk = python_chunks("sample_defs.py", "pkg/sample_defs.py")["pkg.sample_defs.plain"]
    assert embedding_text(chunk) == chunk.header + "\n" + chunk.source
    assert embedding_text(chunk, with_header=False) == chunk.source
    assert embedding_text(chunk.with_header("")) == chunk.source


def test_header_does_not_change_the_hash() -> None:
    chunk = python_chunks("sample_defs.py", "pkg/sample_defs.py")["pkg.sample_defs.plain"]
    assert chunk.header and chunk.with_header("").content_hash == chunk.content_hash
