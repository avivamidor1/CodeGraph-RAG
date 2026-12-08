import itertools
from pathlib import Path

import pytest

from codegraph.ingestion.chunk import Chunk
from codegraph.ingestion.files import SourceFile
from codegraph.ingestion.lines import split_lines
from codegraph.ingestion.markdown_chunker import (
    chunk_markdown_file,
    parse_headings,
    resolve_references,
)

DOCS_REPO = Path(__file__).parent / "fixtures" / "chunking" / "docs_repo"
PAGE = "docs/en/docs/tutorial/body.md"
COMMIT = "0124309edd2a59c8413716739e267c4f4e6e2d14"


def page_chunks(max_tokens: int = 1500) -> list[Chunk]:
    file = SourceFile(PAGE, DOCS_REPO / PAGE, "markdown", None, "doc")
    return chunk_markdown_file(
        file, file.read_bytes(), repo="fastapi", commit=COMMIT, max_tokens=max_tokens
    )


def test_sections_ids_ranges_and_heading_paths() -> None:
    found = [(c.chunk_id, c.start_line, c.end_line, c.heading_path) for c in page_chunks()]
    assert found == [
        (PAGE, 1, 2, []),  # text before the first heading
        (f"{PAGE}#request-body", 3, 10, ["Request Body"]),  # the include-only H2 merged in
        (
            f"{PAGE}#create-your-data-model",
            11,
            24,
            ["Request Body", "Create your data model"],
        ),
        (
            f"{PAGE}#details",
            25,
            30,
            ["Request Body", "Create your data model", "Details"],
        ),
        (
            f"{PAGE}#create-your-data-model-2",  # a repeated anchor gets -2
            31,
            33,
            ["Request Body", "Create your data model"],
        ),
    ]


def test_chunks_are_exact_lines_and_cover_the_page() -> None:
    lines = split_lines((DOCS_REPO / PAGE).read_bytes())
    chunks = page_chunks()
    for chunk in chunks:
        assert chunk.source == "".join(lines[chunk.start_line - 1 : chunk.end_line])
        assert (chunk.kind, chunk.language, chunk.source_kind) == ("doc_section", "markdown", "doc")
        assert chunk.module is None and chunk.qualified_name == chunk.chunk_id
    assert chunks[0].start_line == 1 and chunks[-1].end_line == len(lines)
    assert all(b.start_line == a.end_line + 1 for a, b in itertools.pairwise(chunks))


def test_references_resolve_to_repo_paths() -> None:
    refs = {c.chunk_id: c.references for c in page_chunks()}
    assert refs[f"{PAGE}#request-body"] == ["docs_src/body/tutorial001.py"]
    # the {!> ...!} form is read too; a path that does not exist is dropped
    assert refs[f"{PAGE}#create-your-data-model"] == ["docs_src/body/tutorial002.py"]
    assert refs[PAGE] == []


def test_resolve_references_tries_folders_upward_and_stays_in_the_repo() -> None:
    text = (
        "{* ../../docs_src/body/tutorial001.py hl[2] *}\n"
        "{!../../docs_src/body/tutorial001.py!}\n"  # the same file once
        "{* ../../../../../../etc/passwd *}\n"
    )
    assert resolve_references(text, PAGE, DOCS_REPO) == ["docs_src/body/tutorial001.py"]


def test_headings_inside_code_fences_are_ignored() -> None:
    lines = [
        "# Title\n",
        "```python\n",
        "# a comment, not a heading\n",
        "````\n",  # a longer run of the same marker closes the fence
        "## Real { #real-one }\n",
        "~~~\n",
        "## inside a tilde fence\n",
        "~~~\n",
        "### Closing hashes ###\n",
    ]
    headings, fenced = parse_headings(lines)
    assert [(h.line, h.level, h.text, h.anchor) for h in headings] == [
        (1, 1, "Title", "title"),
        (5, 2, "Real", "real-one"),
        (9, 3, "Closing hashes", "closing-hashes"),
    ]
    assert fenced == {2, 3, 6, 7}  # opening lines and content, not closing lines


@pytest.mark.parametrize("budget", [20, 40, 80])
def test_large_sections_split_into_contiguous_parts(budget: int) -> None:
    lines = split_lines((DOCS_REPO / PAGE).read_bytes())
    chunks = page_chunks(budget)
    by_name: dict[str, list[Chunk]] = {}
    for chunk in chunks:
        by_name.setdefault(chunk.qualified_name, []).append(chunk)
    assert len(chunks) > 5
    for name, parts in by_name.items():
        if len(parts) > 1:
            assert [p.chunk_id for p in parts] == [
                f"{name}#part{i}" for i in range(1, len(parts) + 1)
            ]
        for part in parts:
            assert part.source == "".join(lines[part.start_line - 1 : part.end_line])
            assert part.source.strip(), "no part is only blank lines"
            single_line = len(part.source.rstrip("\n").splitlines()) == 1
            assert len(part.source.rstrip()) <= budget * 4 or single_line
        assert all(b.start_line == a.end_line + 1 for a, b in itertools.pairwise(parts))


def test_a_code_fence_is_not_split_when_it_fits() -> None:
    parts = [c for c in page_chunks(40) if c.qualified_name == f"{PAGE}#create-your-data-model"]
    fence = next(p for p in parts if "```Python" in p.source)
    assert fence.start_line <= 15 and fence.end_line >= 19  # the whole fence in one part


def test_empty_and_blank_pages_give_no_chunks(tmp_path: Path) -> None:
    for name, content in [("empty.md", b""), ("blank.md", b"\n\n  \n")]:
        path = tmp_path / name
        path.write_bytes(content)
        file = SourceFile(name, path, "markdown", None, "doc")
        assert chunk_markdown_file(file, content, repo="r", commit=COMMIT) == []
