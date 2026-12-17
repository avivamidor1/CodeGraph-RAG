"""The chunking pipeline: repo files in, a chunks file and its stats out.

``chunk_files`` chunks every discovered file in path order, so the same repo
commit always gives the same chunks in the same order. ``run_chunking`` adds
the file writing and the Langfuse trace: one ``chunk-repo`` trace with a span
per phase (discover, chunk Python, chunk Markdown, write) and the stats as its
output.

Outputs, under ``data/chunks/``:

- ``<repo>-<commit7>.jsonl``: one chunk per line (``codegraph.ingestion.chunk``);
- ``<repo>-<commit7>.stats.json``: counts and sizes, and what produced them (the
  chunker's version, the include and exclude globs, the token budget). It holds no
  timings, so it is as deterministic as the chunks file; timings go to the trace
  and the console.

An incremental update (``codegraph.ingestion.update``) carries unchanged files'
chunks from an earlier chunks file, so it only does so when that file's stats name
the same chunker version and settings. **Bump ``CHUNKER_VERSION`` when a change to
the chunker changes the chunks it writes.**
"""

import json
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from langfuse import Langfuse

from codegraph.ingestion.chunk import Chunk, estimate_tokens, write_chunks
from codegraph.ingestion.files import SourceFile, discover_files
from codegraph.ingestion.header import embedding_text
from codegraph.ingestion.markdown_chunker import chunk_markdown_file
from codegraph.ingestion.parser import parse_python
from codegraph.ingestion.python_chunker import chunk_python_file
from codegraph.tracing import traced_span

PERCENTILES = (50, 90, 99)
# Bump when a change to the chunker changes its output (see the module docstring).
# 1: the chunker of Stages 1-8.
CHUNKER_VERSION = 1


@dataclass
class ChunkingResult:
    chunks: list[Chunk]
    files: list[SourceFile]
    parse_issues: dict[str, list[str]] = field(default_factory=dict)  # path -> issues


@dataclass(frozen=True)
class ChunkingOutput:
    chunks_path: Path
    stats_path: Path
    stats: dict[str, Any]
    timings: dict[str, float]  # seconds per phase
    trace_url: str | None


def chunk_files(
    files: Sequence[SourceFile], *, repo: str, commit: str, max_tokens: int
) -> ChunkingResult:
    """Chunk the given files, in order. A file that does not parse is still chunked."""
    result = ChunkingResult(chunks=[], files=list(files))
    for file in files:
        source = file.read_bytes()
        if file.language == "python":
            parsed = parse_python(source, file.path)
            if parsed.issues:
                result.parse_issues[file.path] = [str(issue) for issue in parsed.issues]
            chunks = chunk_python_file(
                file, parsed, repo=repo, commit=commit, max_tokens=max_tokens
            )
        else:
            chunks = chunk_markdown_file(
                file, source, repo=repo, commit=commit, max_tokens=max_tokens
            )
        result.chunks.extend(chunks)
    return result


def compute_stats(
    result: ChunkingResult,
    *,
    repo: str,
    commit: str,
    max_tokens: int,
    include: Sequence[str],
    exclude: Sequence[str],
) -> dict[str, Any]:
    """Counts and sizes of a chunking run, and its settings. Deterministic: no timings."""
    chunks = result.chunks
    parts_by_name = Counter(c.qualified_name for c in chunks if c.part is not None)
    return {
        "repo": repo,
        "commit": commit,
        "chunker_version": CHUNKER_VERSION,
        "include": list(include),
        "exclude": list(exclude),
        "max_tokens": max_tokens,
        "files": {
            "total": len(result.files),
            "by_source_kind": _sorted_counts(f.source_kind for f in result.files),
            "by_language": _sorted_counts(f.language for f in result.files),
            "with_parse_issues": len(result.parse_issues),
        },
        "chunks": {
            "total": len(chunks),
            "by_kind": _sorted_counts(c.kind for c in chunks),
            "by_source_kind": _sorted_counts(c.source_kind for c in chunks),
            "split_definitions": len(parts_by_name),
            "parts": sum(parts_by_name.values()),
            "over_budget": sum(c.token_estimate > max_tokens for c in chunks),
        },
        "tokens": {
            "source": _size_summary([c.token_estimate for c in chunks]),
            "embedding_text": _size_summary([estimate_tokens(embedding_text(c)) for c in chunks]),
        },
        "parse_issues": dict(sorted(result.parse_issues.items())),
    }


def output_paths(chunks_dir: Path, repo: str, commit: str) -> tuple[Path, Path]:
    stem = f"{repo}-{commit[:7]}"
    return chunks_dir / f"{stem}.jsonl", chunks_dir / f"{stem}.stats.json"


def in_path_order(chunks: Sequence[Chunk], files: Sequence[SourceFile]) -> list[Chunk]:
    """Chunks ordered by their file's place in ``files``, keeping the order within a file."""
    order = {f.path: i for i, f in enumerate(files)}
    return sorted(chunks, key=lambda c: order[c.file_path])


def write_output(chunks_path: Path, stats_path: Path, chunks: Sequence[Chunk], stats: dict) -> None:
    chunks_path.parent.mkdir(parents=True, exist_ok=True)
    write_chunks(chunks_path, chunks)
    stats_path.write_text(json.dumps(stats, indent=2) + "\n", encoding="utf-8")


def run_chunking(
    repo_root: Path,
    *,
    repo: str,
    commit: str,
    include: Sequence[str],
    exclude: Sequence[str],
    max_tokens: int,
    chunks_dir: Path,
    langfuse: Langfuse | None = None,
) -> ChunkingOutput:
    """Discover, chunk and write, traced as one ``chunk-repo`` trace when ``langfuse`` is given."""
    timings: dict[str, float] = {}
    trace_url: str | None = None
    chunks_path, stats_path = output_paths(chunks_dir, repo, commit)
    run_input = {
        "repo": repo,
        "commit": commit,
        "include": list(include),
        "exclude": list(exclude),
        "max_tokens": max_tokens,
    }
    with traced_span(langfuse, "chunk-repo", input=run_input, metadata={"stage": "1.8"}) as root:
        if langfuse is not None:
            trace_url = langfuse.get_trace_url(trace_id=langfuse.get_current_trace_id())

        with _timed(timings, "discover"), traced_span(langfuse, "discover") as span:
            files = discover_files(repo_root, include, exclude)
            span.update(output={"files": len(files)})

        python = [f for f in files if f.language == "python"]
        markdown = [f for f in files if f.language == "markdown"]
        with _timed(timings, "chunk_python"), traced_span(langfuse, "chunk-python") as span:
            py_result = chunk_files(python, repo=repo, commit=commit, max_tokens=max_tokens)
            span.update(
                output={
                    "files": len(python),
                    "chunks": len(py_result.chunks),
                    "files_with_parse_issues": len(py_result.parse_issues),
                }
            )
        with _timed(timings, "chunk_markdown"), traced_span(langfuse, "chunk-markdown") as span:
            md_result = chunk_files(markdown, repo=repo, commit=commit, max_tokens=max_tokens)
            span.update(output={"files": len(markdown), "chunks": len(md_result.chunks)})

        # Back to path order across both languages, so the output does not depend
        # on how the work was grouped.
        result = ChunkingResult(
            chunks=in_path_order(py_result.chunks + md_result.chunks, files),
            files=files,
            parse_issues=py_result.parse_issues,
        )
        stats = compute_stats(
            result,
            repo=repo,
            commit=commit,
            max_tokens=max_tokens,
            include=include,
            exclude=exclude,
        )

        with _timed(timings, "write"), traced_span(langfuse, "write") as span:
            write_output(chunks_path, stats_path, result.chunks, stats)
            span.update(output={"chunks_path": str(chunks_path), "stats_path": str(stats_path)})

        root.update(output=stats, metadata={"stage": "1.8", "seconds": timings})
    if langfuse is not None:
        langfuse.flush()
    return ChunkingOutput(chunks_path, stats_path, stats, timings, trace_url)


def format_summary(output: ChunkingOutput) -> str:
    """A short console report of a chunking run."""
    s = output.stats
    chunks, files, tokens = s["chunks"], s["files"], s["tokens"]["source"]
    lines = [
        f"Chunked {files['total']} files of {s['repo']}@{s['commit'][:7]} "
        f"into {chunks['total']} chunks in {sum(output.timings.values()):.1f}s",
        "  files by kind:  " + _inline(files["by_source_kind"]),
        "  chunks by kind: " + _inline(chunks["by_kind"]),
        "  chunks by source: " + _inline(chunks["by_source_kind"]),
        f"  split definitions: {chunks['split_definitions']} into {chunks['parts']} parts; "
        f"over the {s['max_tokens']}-token budget: {chunks['over_budget']}",
        f"  source tokens: p50 {tokens['p50']}, p90 {tokens['p90']}, p99 {tokens['p99']}, "
        f"max {tokens['max']}",
        f"  files with parse issues: {files['with_parse_issues']}",
        f"  wrote {output.chunks_path} and {output.stats_path.name}",
    ]
    if output.trace_url:
        lines.append(f"  trace: {output.trace_url}")
    return "\n".join(lines)


class _timed:
    def __init__(self, timings: dict[str, float], name: str) -> None:
        self.timings, self.name = timings, name

    def __enter__(self) -> None:
        self.start = time.perf_counter()

    def __exit__(self, *_: object) -> None:
        self.timings[self.name] = round(time.perf_counter() - self.start, 3)


def _sorted_counts(values: Any) -> dict[str, int]:
    return dict(sorted(Counter(values).items()))


def _size_summary(sizes: list[int]) -> dict[str, int]:
    if not sizes:
        return {f"p{p}": 0 for p in PERCENTILES} | {"max": 0}
    ordered = sorted(sizes)
    summary = {f"p{p}": ordered[round(p / 100 * (len(ordered) - 1))] for p in PERCENTILES}
    return summary | {"max": ordered[-1]}


def _inline(counts: dict[str, int]) -> str:
    return ", ".join(f"{name} {count}" for name, count in counts.items())
