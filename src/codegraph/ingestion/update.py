"""Incremental chunking: the chunks at a new commit from the chunks at an older one.

Chunks depend only on their own file, with one exception, so a file that did not
change keeps its chunks, with only ``commit`` moved to the new commit. The steps:

1. ``git_changes`` lists the files that differ between the two commits
   (``git diff --name-status -M -z``). A rename is its old path removed and its new
   path changed, since a chunk's qualified name holds its module path.
2. Unchanged files that still need re-chunking are added: Markdown pages whose
   include lines could now resolve to another file (the exception above).
   ``resolve_references`` takes the first existing file among an include line's
   candidate paths, indexed or not, so a page is re-chunked when any file appears
   or disappears at one of its candidates (``include_dependents``).
3. Those files are chunked again; every other file's chunks are carried from the
   old chunks file, and parse issues from its stats. Everything is put back in path
   order and written under the new commit's name, so the result is byte for byte
   what ``run_chunking`` writes at that commit (checked in the tests and in 9.1's
   survey of four FastAPI releases).

Carrying is only safe if the old chunks were made the same way, so the old stats
must name the same repo, base commit, chunker version, include and exclude globs and
token budget. Otherwise the whole repo is chunked again (about 1.2 s for FastAPI),
and the output says why.
"""

import json
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from langfuse import Langfuse

from codegraph.ingestion.chunk import Chunk, read_chunks
from codegraph.ingestion.files import SourceFile, discover_files
from codegraph.ingestion.markdown_chunker import include_candidates
from codegraph.ingestion.pipeline import (
    CHUNKER_VERSION,
    ChunkingResult,
    chunk_files,
    compute_stats,
    in_path_order,
    output_paths,
    write_output,
)
from codegraph.tracing import traced_span


class GitDiffError(RuntimeError):
    """``git diff`` failed, for example because a commit is not in the clone."""


@dataclass(frozen=True)
class FileChanges:
    """What ``git diff`` says changed between two commits, for every file in the repo."""

    base: str
    target: str
    changed: frozenset[str]  # added, modified, type-changed, or a rename's new path
    removed: frozenset[str]  # deleted, or a rename's old path
    # Paths whose existence changed (added, deleted, renamed either way, type-changed):
    # these can change which file an include line resolves to.
    appeared_or_vanished: frozenset[str]
    renames: tuple[tuple[str, str], ...] = ()

    @property
    def touched(self) -> frozenset[str]:
        return self.changed | self.removed


def parse_name_status(output: str, base: str = "", target: str = "") -> FileChanges:
    """Parse ``git diff --name-status -M -z`` output (NUL-separated fields)."""
    fields = output.split("\0")
    if fields and fields[-1] == "":
        fields.pop()
    changed: set[str] = set()
    removed: set[str] = set()
    existence: set[str] = set()
    renames: list[tuple[str, str]] = []
    i = 0
    while i < len(fields):
        status = fields[i]
        kind = status[:1]
        if kind in ("R", "C"):
            old, new = fields[i + 1], fields[i + 2]
            i += 3
            changed.add(new)
            existence.add(new)
            if kind == "R":
                removed.add(old)
                existence.add(old)
                renames.append((old, new))
            continue
        path = fields[i + 1]
        i += 2
        if kind == "D":
            removed.add(path)
            existence.add(path)
        elif kind in ("A", "M", "T"):
            changed.add(path)
            if kind != "M":
                existence.add(path)
        else:  # U (unmerged) or X (unknown) never appear between two commits
            raise GitDiffError(f"unexpected git status {status!r} for {path!r}")
    return FileChanges(
        base=base,
        target=target,
        changed=frozenset(changed),
        removed=frozenset(removed),
        appeared_or_vanished=frozenset(existence),
        renames=tuple(sorted(renames)),
    )


def git_changes(repo_root: Path, base: str, target: str = "HEAD") -> FileChanges:
    """The files that differ between two commits of the clone (or worktree) at ``repo_root``.

    Needs only the two commits' trees, so depth-1 fetches of both are enough.
    """
    command = ["git", "diff", "--no-ext-diff", "--name-status", "-M", "-z", base, target, "--"]
    try:
        result = subprocess.run(command, cwd=repo_root, check=True, capture_output=True)
    except subprocess.CalledProcessError as err:
        message = err.stderr.decode("utf-8", "replace").strip()
        raise GitDiffError(f"git diff {base} {target} failed: {message}") from err
    resolved = [_rev_parse(repo_root, ref) for ref in (base, target)]
    return parse_name_status(result.stdout.decode("utf-8"), *resolved)


def _rev_parse(repo_root: Path, ref: str) -> str:
    result = subprocess.run(
        ["git", "rev-parse", "--verify", f"{ref}^{{commit}}"],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def include_dependents(
    files: Sequence[SourceFile], appeared_or_vanished: frozenset[str]
) -> set[str]:
    """Markdown files whose include lines have a candidate path that appeared or vanished."""
    if not appeared_or_vanished:
        return set()
    dependents: set[str] = set()
    for file in files:
        if file.language != "markdown" or file.path in appeared_or_vanished:
            continue
        text = file.read_bytes().decode("utf-8", "replace")
        for candidates in include_candidates(text, file.path):
            if any(path in appeared_or_vanished for path in candidates):
                dependents.add(file.path)
                break
    return dependents


def base_mismatch(
    base_stats: dict[str, Any],
    *,
    repo: str,
    base_commit: str,
    include: Sequence[str],
    exclude: Sequence[str],
    max_tokens: int,
) -> str | None:
    """Why the old chunks cannot be carried, or None if they can."""
    expected = {
        "repo": repo,
        "commit": base_commit,
        "chunker_version": CHUNKER_VERSION,
        "include": list(include),
        "exclude": list(exclude),
        "max_tokens": max_tokens,
    }
    for key, value in expected.items():
        if key not in base_stats:
            return f"the base stats have no {key!r} (written before Stage 9: run 'codegraph chunk')"
        if base_stats[key] != value:
            return f"the base stats' {key} is {base_stats[key]!r}, not {value!r}"
    return None


@dataclass
class ChunkUpdate:
    """The chunks at the target commit, and how they were made."""

    result: ChunkingResult
    rechunked: list[str]  # paths chunked again, in path order
    include_dependents: list[str]  # unchanged doc pages among them
    carried_files: int
    full_reason: str | None  # set when the whole repo was chunked again
    timings: dict[str, float] = field(default_factory=dict)


def update_chunks(
    target_root: Path,
    *,
    base_chunks: Sequence[Chunk],
    base_stats: dict[str, Any],
    changes: FileChanges,
    repo: str,
    include: Sequence[str],
    exclude: Sequence[str],
    max_tokens: int,
) -> ChunkUpdate:
    """The chunks of ``target_root`` (checked out at ``changes.target``), reusing the base's."""
    commit = changes.target
    timings: dict[str, float] = {}
    start = time.perf_counter()
    files = discover_files(target_root, include, exclude)
    timings["discover"] = time.perf_counter() - start
    reason = base_mismatch(
        base_stats,
        repo=repo,
        base_commit=changes.base,
        include=include,
        exclude=exclude,
        max_tokens=max_tokens,
    )
    start = time.perf_counter()
    dependents = set() if reason else include_dependents(files, changes.appeared_or_vanished)
    dependents -= changes.changed
    redo = files if reason else [f for f in files if f.path in changes.changed | dependents]
    timings["dependents"] = time.perf_counter() - start

    start = time.perf_counter()
    fresh = chunk_files(redo, repo=repo, commit=commit, max_tokens=max_tokens)
    timings["chunk"] = time.perf_counter() - start

    redone = {f.path for f in redo}
    live = {f.path for f in files}
    carried = [
        c.model_copy(update={"commit": commit})
        for c in ([] if reason else base_chunks)
        if c.file_path in live and c.file_path not in redone
    ]
    issues = {
        path: list(found)
        for path, found in ({} if reason else base_stats.get("parse_issues", {})).items()
        if path in live and path not in redone
    }
    issues.update(fresh.parse_issues)
    result = ChunkingResult(
        chunks=in_path_order(carried + fresh.chunks, files),
        files=files,
        parse_issues=dict(sorted(issues.items())),
    )
    return ChunkUpdate(
        result=result,
        rechunked=sorted(redone),
        include_dependents=sorted(dependents),
        carried_files=len({c.file_path for c in carried}),
        full_reason=reason,
        timings={k: round(v, 3) for k, v in timings.items()},
    )


@dataclass(frozen=True)
class ChunkUpdateOutput:
    chunks_path: Path
    stats_path: Path
    stats: dict[str, Any]
    changes: FileChanges
    update: ChunkUpdate


def run_chunk_update(
    target_root: Path,
    *,
    base_commit: str,
    repo: str,
    include: Sequence[str],
    exclude: Sequence[str],
    max_tokens: int,
    chunks_dir: Path,
    langfuse: Langfuse | None = None,
) -> ChunkUpdateOutput:
    """Chunk ``target_root`` (a checkout of the target commit) from the base commit's chunks.

    Reads the base chunks file and its stats from ``chunks_dir``; if either is missing,
    the whole repo is chunked. Writes the target's chunks file and stats there, and
    traces one ``chunk-update`` span with the changes and what was re-chunked.
    """
    run_input = {"repo": repo, "base": base_commit, "target_root": str(target_root)}
    with traced_span(langfuse, "chunk-update", input=run_input) as span:
        with traced_span(langfuse, "git-diff") as diff_span:
            changes = git_changes(target_root, base_commit, "HEAD")
            diff_span.update(
                output={
                    "changed": len(changes.changed),
                    "removed": len(changes.removed),
                    "renames": len(changes.renames),
                }
            )
        base_chunks_path, base_stats_path = output_paths(chunks_dir, repo, changes.base)
        if base_chunks_path.exists() and base_stats_path.exists():
            base_stats = json.loads(base_stats_path.read_text(encoding="utf-8"))
            base_chunks = read_chunks(base_chunks_path)
        else:
            base_stats, base_chunks = {}, []
        update = update_chunks(
            target_root,
            base_chunks=base_chunks,
            base_stats=base_stats,
            changes=changes,
            repo=repo,
            include=include,
            exclude=exclude,
            max_tokens=max_tokens,
        )
        if not base_stats:
            update.full_reason = f"no chunks file for the base commit in {chunks_dir}"
        stats = compute_stats(
            update.result,
            repo=repo,
            commit=changes.target,
            max_tokens=max_tokens,
            include=include,
            exclude=exclude,
        )
        chunks_path, stats_path = output_paths(chunks_dir, repo, changes.target)
        write_output(chunks_path, stats_path, update.result.chunks, stats)
        span.update(
            output={
                "base": changes.base,
                "target": changes.target,
                "files_changed": len(changes.changed),
                "files_removed": len(changes.removed),
                "renames": [list(r) for r in changes.renames],
                "rechunked": len(update.rechunked),
                "include_dependents": update.include_dependents,
                "carried_files": update.carried_files,
                "chunks": len(update.result.chunks),
                "full_reason": update.full_reason,
                "seconds": update.timings,
                "chunks_path": str(chunks_path),
            }
        )
    return ChunkUpdateOutput(chunks_path, stats_path, stats, changes, update)
