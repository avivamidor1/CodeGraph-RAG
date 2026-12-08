import json
import shutil
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from codegraph.cli import build_parser
from codegraph.ingestion.chunk import read_chunks
from codegraph.ingestion.pipeline import format_summary, output_paths, run_chunking

FIXTURES = Path(__file__).parent / "fixtures" / "chunking"
COMMIT = "0124309edd2a59c8413716739e267c4f4e6e2d14"
INCLUDE = ["pkg/**/*.py", "tests/**/*.py", "docs_src/**/*.py", "docs/en/**/*.md"]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A small repo: library code, a test file, a broken file, docs and examples."""
    root = tmp_path / "repo"
    shutil.copytree(FIXTURES / "docs_repo", root)
    (root / "pkg").mkdir()
    shutil.copy(FIXTURES / "sample_defs.py", root / "pkg" / "sample_defs.py")
    shutil.copy(FIXTURES / "sample_large.py", root / "pkg" / "sample_large.py")
    (root / "pkg" / "broken.py").write_text("def good():\n    return 1\n\nx = = 2\n")
    (root / "tests").mkdir()
    (root / "tests" / "test_x.py").write_text("def test_x():\n    assert True\n")
    return root


def run(repo: Path, out: Path, max_tokens: int = 1500, langfuse: Any = None):
    return run_chunking(
        repo,
        repo="pkg",
        commit=COMMIT,
        include=INCLUDE,
        exclude=[],
        max_tokens=max_tokens,
        chunks_dir=out,
        langfuse=langfuse,
    )


def test_writes_chunks_and_stats(repo: Path, tmp_path: Path) -> None:
    output = run(repo, tmp_path / "chunks")
    assert output.chunks_path == tmp_path / "chunks" / "pkg-0124309.jsonl"
    assert output.stats_path == tmp_path / "chunks" / "pkg-0124309.stats.json"
    chunks = read_chunks(output.chunks_path)
    stats = json.loads(output.stats_path.read_text())
    assert stats == output.stats
    assert stats["chunks"]["total"] == len(chunks)
    assert stats["files"]["total"] == 7
    assert stats["files"]["by_language"] == {"markdown": 1, "python": 6}
    assert stats["files"]["with_parse_issues"] == 1
    assert list(stats["parse_issues"]) == ["pkg/broken.py"]
    assert stats["chunks"]["over_budget"] == 0
    assert set(stats["chunks"]["by_kind"]) == {
        "class",
        "doc_section",
        "function",
        "method",
        "module",
    }
    assert all(c.header for c in chunks)
    assert all(c.commit == COMMIT and c.repo == "pkg" for c in chunks)


def test_chunks_come_in_path_order(repo: Path, tmp_path: Path) -> None:
    chunks = read_chunks(run(repo, tmp_path / "chunks").chunks_path)
    paths = [c.file_path for c in chunks]
    assert paths == sorted(paths)
    first_of_file = next(c for c in chunks if c.file_path == "pkg/sample_defs.py")
    assert first_of_file.kind == "module"


def test_two_runs_give_byte_identical_files(repo: Path, tmp_path: Path) -> None:
    first = run(repo, tmp_path / "a")
    second = run(repo, tmp_path / "b")
    assert first.chunks_path.read_bytes() == second.chunks_path.read_bytes()
    assert first.stats_path.read_bytes() == second.stats_path.read_bytes()


def test_a_smaller_budget_splits_more(repo: Path, tmp_path: Path) -> None:
    small = run(repo, tmp_path / "small", max_tokens=100).stats["chunks"]
    large = run(repo, tmp_path / "large", max_tokens=5000).stats["chunks"]
    assert small["parts"] > large["parts"] == 0
    assert small["total"] > large["total"]


class FakeLangfuse:
    """Records the spans the pipeline opens, in order, with their outputs."""

    def __init__(self) -> None:
        self.spans: list[dict[str, Any]] = []
        self.flushed = False

    @contextmanager
    def start_as_current_observation(self, *, as_type: str, name: str, **fields: Any):
        record = {"name": name, "as_type": as_type, **fields}
        self.spans.append(record)

        class Span:
            def update(self, **kwargs: Any) -> None:
                record.update(kwargs)

        yield Span()

    def get_current_trace_id(self) -> str:
        return "trace-1"

    def get_trace_url(self, *, trace_id: str) -> str:
        return f"http://localhost:3000/trace/{trace_id}"

    def flush(self) -> None:
        self.flushed = True


def test_run_is_traced_with_a_span_per_phase(repo: Path, tmp_path: Path) -> None:
    fake = FakeLangfuse()
    output = run(repo, tmp_path / "chunks", langfuse=fake)
    assert [s["name"] for s in fake.spans] == [
        "chunk-repo",
        "discover",
        "chunk-python",
        "chunk-markdown",
        "write",
    ]
    root = fake.spans[0]
    assert root["input"]["commit"] == COMMIT
    assert root["output"] == output.stats
    assert set(root["metadata"]["seconds"]) == {
        "discover",
        "chunk_python",
        "chunk_markdown",
        "write",
    }
    assert fake.spans[2]["output"]["files_with_parse_issues"] == 1
    assert fake.flushed
    assert output.trace_url == "http://localhost:3000/trace/trace-1"


def test_summary_mentions_the_key_numbers(repo: Path, tmp_path: Path) -> None:
    text = format_summary(run(repo, tmp_path / "chunks"))
    assert "Chunked 7 files of pkg@0124309" in text
    assert "files with parse issues: 1" in text
    assert "pkg-0124309.jsonl" in text


def test_output_paths_use_the_short_commit() -> None:
    assert output_paths(Path("data/chunks"), "fastapi", COMMIT) == (
        Path("data/chunks/fastapi-0124309.jsonl"),
        Path("data/chunks/fastapi-0124309.stats.json"),
    )


def test_cli_has_the_chunk_command() -> None:
    args = build_parser().parse_args(["chunk", "--no-trace"])
    assert args.no_trace is True
    assert build_parser().parse_args(["chunk"]).no_trace is False
