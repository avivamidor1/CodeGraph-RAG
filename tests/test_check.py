import shutil
from pathlib import Path

import pytest

from codegraph.config import Settings
from codegraph.ingestion.check import CheckResult, ast_definitions, format_report, run_checks
from codegraph.ingestion.chunk import Chunk
from codegraph.ingestion.files import SourceFile, discover_files
from codegraph.ingestion.pipeline import chunk_files
from codegraph.ingestion.repo import head_commit, repo_name

FIXTURES = Path(__file__).parent / "fixtures" / "chunking"
COMMIT = "0124309edd2a59c8413716739e267c4f4e6e2d14"
INCLUDE = ["pkg/**/*.py", "docs_src/**/*.py", "docs/en/**/*.md"]
BUDGET = 100  # small, so the fixtures have split definitions, sections and skeletons


@pytest.fixture(scope="module")
def repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("check") / "repo"
    shutil.copytree(FIXTURES / "docs_repo", root)
    (root / "pkg").mkdir()
    shutil.copy(FIXTURES / "sample_defs.py", root / "pkg" / "sample_defs.py")
    shutil.copy(FIXTURES / "sample_large.py", root / "pkg" / "sample_large.py")
    return root


@pytest.fixture(scope="module")
def files(repo: Path) -> list[SourceFile]:
    return discover_files(repo, INCLUDE)


@pytest.fixture(scope="module")
def chunks(files: list[SourceFile]) -> list[Chunk]:
    return chunk_files(files, repo="pkg", commit=COMMIT, max_tokens=BUDGET).chunks


def failed(files: list[SourceFile], chunks: list[Chunk], **kwargs) -> dict[str, CheckResult]:
    results = run_checks(files, chunks, max_tokens=kwargs.pop("max_tokens", BUDGET), **kwargs)
    return {r.name: r for r in results if not r.passed}


def find(chunks: list[Chunk], chunk_id: str) -> int:
    return next(i for i, c in enumerate(chunks) if c.chunk_id == chunk_id)


def replace(chunks: list[Chunk], index: int, chunk: Chunk | None) -> list[Chunk]:
    out = list(chunks)
    if chunk is None:
        del out[index]
    else:
        out[index] = chunk
    return out


def test_a_good_run_passes_every_check(files: list[SourceFile], chunks: list[Chunk]) -> None:
    results = run_checks(files, chunks, max_tokens=BUDGET, second_run=list(chunks))
    assert [r.name for r in results] == [
        "exact_source",
        "skeleton_lines",
        "unique_ids",
        "parts",
        "ast_coverage",
        "module_chunks",
        "doc_coverage",
        "budget",
        "deterministic",
    ]
    assert all(r.passed and r.checked > 0 for r in results), format_report(results)
    assert any(c.part for c in chunks) and any(c.kind == "class" for c in chunks)


# Each check must catch the problem it is for.


def test_shifted_lines_fail_exact_source(files, chunks) -> None:
    i = find(chunks, "pkg.sample_defs.plain")
    shifted = chunks[i].model_copy(update={"start_line": chunks[i].start_line + 1})
    assert "exact_source" in failed(files, replace(chunks, i, shifted))


def test_an_invented_skeleton_line_fails(files, chunks) -> None:
    i = find(chunks, "pkg.sample_defs.Widget")
    bad = chunks[i].model_copy(update={"source": chunks[i].source + "    extra = 1\n"})
    assert "skeleton_lines" in failed(files, replace(chunks, i, bad))


def test_skeleton_lines_out_of_order_fail(files, chunks) -> None:
    i = find(chunks, "pkg.sample_defs.Widget")
    lines = chunks[i].source.splitlines(keepends=True)
    swapped = [lines[1], lines[0], *lines[2:]]  # docstring before the class line
    bad = chunks[i].model_copy(update={"source": "".join(swapped)})
    assert "skeleton_lines" in failed(files, replace(chunks, i, bad))


def test_a_duplicate_id_fails(files, chunks) -> None:
    assert "unique_ids" in failed(files, [*chunks, chunks[3]])


def test_a_missing_part_fails(files, chunks) -> None:
    i = next(i for i, c in enumerate(chunks) if c.part == 2 and c.kind == "function")
    assert "parts" in failed(files, replace(chunks, i, None))


def test_a_missing_definition_fails_ast_coverage(files, chunks) -> None:
    i = find(chunks, "pkg.sample_defs.Widget.value@2")
    result = failed(files, replace(chunks, i, None))
    assert "no chunk for pkg.sample_defs.Widget.value@2" in result["ast_coverage"].failures[0]


def test_a_wrong_name_fails_ast_coverage(files, chunks) -> None:
    i = find(chunks, "pkg.sample_defs.plain")
    renamed = chunks[i].model_copy(
        update={"qualified_name": "pkg.sample_defs.plane", "chunk_id": "pkg.sample_defs.plane"}
    )
    failures = failed(files, replace(chunks, i, renamed))["ast_coverage"].failures
    assert any("no chunk for pkg.sample_defs.plain" in f for f in failures)
    assert any("pkg.sample_defs.plane is not a definition" in f for f in failures)


def test_a_wrong_end_line_fails_ast_coverage(files, chunks) -> None:
    i = find(chunks, "pkg.sample_defs.fetch")
    longer = chunks[i].model_copy(update={"end_line": chunks[i].end_line + 1})
    failures = failed(files, replace(chunks, i, longer))["ast_coverage"].failures
    assert failures == ["pkg.sample_defs.fetch: lines 14-16, ast says 14-15"]


def test_a_missing_module_chunk_fails(files, chunks) -> None:
    without = [c for c in chunks if c.qualified_name != "pkg.sample_defs"]
    assert len(without) < len(chunks)
    assert "module_chunks" in failed(files, without)


def test_a_missing_doc_section_fails(files, chunks) -> None:
    i = next(i for i, c in enumerate(chunks) if c.kind == "doc_section" and c.start_line > 1)
    assert "doc_coverage" in failed(files, replace(chunks, i, None))


def test_an_oversized_chunk_fails_the_budget(files, chunks) -> None:
    assert "budget" in failed(files, chunks, max_tokens=20)


def test_a_different_second_run_fails(files, chunks) -> None:
    second = list(reversed(chunks))
    assert "deterministic" in failed(files, chunks, second_run=second)


def test_ast_definitions_follow_the_chunker_naming() -> None:
    source = (
        b"@d\ndef f():\n    def g(): pass\n\n"
        b"class A:\n    def m(self): pass\n    def m(self): pass\n"
    )
    assert ast_definitions(source, "m") == [
        ("m.f", 1, 3),
        ("m.f.<locals>.g", 3, 3),
        ("m.A", 5, 7),
        ("m.A.m", 6, 6),
        ("m.A.m@2", 7, 7),
    ]


def test_report_lists_failures() -> None:
    result = CheckResult("budget", checked=3, failures=["x: 9 tokens over 5"])
    report = format_report([result, CheckResult("unique_ids", checked=3)])
    assert "FAIL  budget" in report and "- x: 9 tokens over 5" in report
    assert "PASS  unique_ids" in report and report.endswith("1 of 2 checks passed")


# --- The real repo ------------------------------------------------------------------


@pytest.mark.repo
def test_every_check_passes_on_the_pinned_repo() -> None:
    settings = Settings()
    root = settings.repos_dir / repo_name(settings.target_repo_url)
    if head_commit(root) != settings.target_repo_commit:
        pytest.skip("target repo not cloned at the pinned commit (uv run codegraph repo clone)")
    found = discover_files(root, settings.index_include, settings.index_exclude)
    args = {
        "repo": "fastapi",
        "commit": settings.target_repo_commit,
        "max_tokens": settings.chunk_max_tokens,
    }
    first = chunk_files(found, **args).chunks
    second = chunk_files(found, **args).chunks
    results = run_checks(found, first, max_tokens=settings.chunk_max_tokens, second_run=second)
    assert all(r.passed for r in results), format_report(results)
