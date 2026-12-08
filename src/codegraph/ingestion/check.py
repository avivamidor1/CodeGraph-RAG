"""Validate a chunking run against the files it came from.

Each check returns how many items it looked at and the failures it found, with
enough detail to find them. The checks:

``exact_source``
    A function, method or doc chunk's ``source`` is exactly its file's lines
    ``start_line..end_line``.
``skeleton_lines``
    A class or module chunk (a skeleton) shows the file's own lines, in order and
    inside its range, except for stubs: decorator lines followed by a line ending
    in ``: ...``.
``unique_ids``
    No two chunks share a ``chunk_id``.
``parts``
    A split definition or section has parts 1..N with contiguous line ranges.
``ast_coverage``
    Every ``def``, ``async def`` and ``class`` that Python's own ``ast`` finds in
    the indexed files has a chunk with the same qualified name (``@2`` for repeats,
    ``<locals>`` for nested ones), start line (its first decorator) and end line;
    and every function, method or class chunk is such a definition.
``module_chunks``
    A Python file with a docstring or top-level code besides definitions has a
    module chunk covering the whole file.
``doc_coverage``
    A Markdown page's chunks cover every non-blank line, in order, with no overlap.
``budget``
    No chunk's ``source`` is over the token budget, unless it is a single line.
``deterministic``
    Chunking the same files twice gives the same chunk IDs, hashes and headers.
"""

import ast
import itertools
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from langfuse import Langfuse

from codegraph.ingestion.chunk import Chunk
from codegraph.ingestion.files import SourceFile
from codegraph.ingestion.lines import split_lines
from codegraph.ingestion.python_chunker import chunk_module_name

MAX_EXAMPLES = 10
CODE_DEFINITION_KINDS = ("function", "method", "class")


@dataclass
class CheckResult:
    name: str
    checked: int = 0
    failures: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.failures

    def fail(self, message: str) -> None:
        self.failures.append(message)


def run_checks(
    files: Sequence[SourceFile],
    chunks: Sequence[Chunk],
    *,
    max_tokens: int,
    second_run: Sequence[Chunk] | None = None,
) -> list[CheckResult]:
    """Every check over one chunking run (and a second run of the same files, if given)."""
    lines_by_path = {f.path: split_lines(f.read_bytes()) for f in files}
    by_file: dict[str, list[Chunk]] = defaultdict(list)
    for chunk in chunks:
        by_file[chunk.file_path].append(chunk)
    results = [
        check_exact_source(chunks, lines_by_path),
        check_skeleton_lines(chunks, lines_by_path),
        check_unique_ids(chunks),
        check_parts(chunks),
        check_ast_coverage(files, by_file, lines_by_path),
        check_module_chunks(files, by_file, lines_by_path),
        check_doc_coverage(files, by_file, lines_by_path),
        check_budget(chunks, max_tokens),
    ]
    if second_run is not None:
        results.append(check_deterministic(chunks, second_run))
    return results


def check_exact_source(chunks: Iterable[Chunk], lines_by_path: dict[str, list[str]]) -> CheckResult:
    result = CheckResult("exact_source")
    for chunk in chunks:
        if chunk.kind in ("class", "module"):
            continue
        result.checked += 1
        lines = lines_by_path[chunk.file_path]
        if chunk.source != "".join(lines[chunk.start_line - 1 : chunk.end_line]):
            result.fail(f"{chunk.chunk_id} ({chunk.location}): source differs from the file")
    return result


def check_skeleton_lines(
    chunks: Iterable[Chunk], lines_by_path: dict[str, list[str]]
) -> CheckResult:
    result = CheckResult("skeleton_lines")
    for chunk in chunks:
        if chunk.kind not in ("class", "module"):
            continue
        result.checked += 1
        problem = _skeleton_problem(chunk, lines_by_path[chunk.file_path])
        if problem:
            result.fail(f"{chunk.chunk_id} ({chunk.location}): {problem}")
    return result


def _skeleton_problem(chunk: Chunk, file_lines: list[str]) -> str | None:
    window = file_lines[chunk.start_line - 1 : chunk.end_line]
    shown = chunk.source.splitlines(keepends=True)
    cursor = 0  # verbatim lines must appear in file order
    pending_decorators: list[str] = []
    for line in shown:
        if line.rstrip("\n").endswith(": ..."):
            pending_decorators = []
            continue  # a stub signature line
        try:
            cursor = window.index(line, cursor) + 1
            pending_decorators = []
            continue
        except ValueError:
            pass
        if line.lstrip().startswith("@"):
            pending_decorators.append(line)  # a stub's one-line decorator
            continue
        return f"line {line.rstrip()!r} is neither in the file range nor a stub"
    if pending_decorators:
        return "decorator lines without a stub after them"
    return None


def check_unique_ids(chunks: Sequence[Chunk]) -> CheckResult:
    result = CheckResult("unique_ids", checked=len(chunks))
    for chunk_id, count in Counter(c.chunk_id for c in chunks).items():
        if count > 1:
            result.fail(f"{chunk_id} appears {count} times")
    return result


def check_parts(chunks: Iterable[Chunk]) -> CheckResult:
    result = CheckResult("parts")
    groups: dict[tuple[str, str], list[Chunk]] = defaultdict(list)
    for chunk in chunks:
        if chunk.part is not None:
            groups[(chunk.file_path, chunk.qualified_name)].append(chunk)
    for (_, name), parts in groups.items():
        result.checked += 1
        numbers = [p.part for p in parts]
        count = parts[0].part_count
        if numbers != list(range(1, len(parts) + 1)) or any(p.part_count != count for p in parts):
            result.fail(f"{name}: parts {numbers} of {count}")
            continue
        if count != len(parts):
            result.fail(f"{name}: {len(parts)} parts found, part_count says {count}")
        for before, after in itertools.pairwise(parts):
            if after.start_line != before.end_line + 1:
                result.fail(
                    f"{name}: gap or overlap between {before.location} and {after.location}"
                )
    return result


def ast_definitions(source: bytes, module: str) -> list[tuple[str, int, int]]:
    """``(qualified name, start line, end line)`` for every definition, by Python's ``ast``.

    Uses the same naming rules as the chunker (``<locals>``, ``@2`` in source order
    per scope), worked out independently from a different parser.
    """
    tree = ast.parse(source)
    found: list[tuple[str, int, int]] = []

    def visit(body: list[ast.stmt], scope: str, in_function: bool) -> None:
        seen: Counter[str] = Counter()

        def walk(statements: list[ast.stmt]) -> None:
            for node in statements:
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                    seen[node.name] += 1
                    name = node.name if seen[node.name] == 1 else f"{node.name}@{seen[node.name]}"
                    qualified = f"{scope}.<locals>.{name}" if in_function else f"{scope}.{name}"
                    start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
                    found.append((qualified, start, node.end_lineno or node.lineno))
                    visit(node.body, qualified, not isinstance(node, ast.ClassDef))
                    continue
                for attr in ("body", "orelse", "finalbody"):
                    nested = getattr(node, attr, None)
                    if isinstance(nested, list):
                        walk(nested)
                for handler in getattr(node, "handlers", []):
                    walk(handler.body)
                for case in getattr(node, "cases", []):
                    walk(case.body)

        walk(body)

    visit(tree.body, module, in_function=False)
    return found


def check_ast_coverage(
    files: Iterable[SourceFile],
    by_file: dict[str, list[Chunk]],
    lines_by_path: dict[str, list[str]],
) -> CheckResult:
    result = CheckResult("ast_coverage")
    for file in files:
        if file.language != "python":
            continue
        source = "".join(lines_by_path[file.path]).encode("utf-8")
        try:
            expected = ast_definitions(source, chunk_module_name(file))
        except SyntaxError as err:
            result.fail(f"{file.path}: Python's ast cannot parse it ({err.msg}, line {err.lineno})")
            continue
        ranges: dict[str, tuple[int, int]] = {}
        for chunk in by_file.get(file.path, []):
            if chunk.kind in CODE_DEFINITION_KINDS:
                start, end = ranges.get(chunk.qualified_name, (chunk.start_line, chunk.end_line))
                ranges[chunk.qualified_name] = (
                    min(start, chunk.start_line),
                    max(end, chunk.end_line),
                )
        expected_names = set()
        for name, start, end in expected:
            result.checked += 1
            expected_names.add(name)
            if name not in ranges:
                result.fail(f"{file.path}:{start}: no chunk for {name}")
            elif ranges[name] != (start, end):
                got = ranges[name]
                result.fail(f"{name}: lines {got[0]}-{got[1]}, ast says {start}-{end}")
        for name in sorted(set(ranges) - expected_names):
            result.fail(f"{file.path}: chunk {name} is not a definition ast knows")
    return result


def check_module_chunks(
    files: Iterable[SourceFile],
    by_file: dict[str, list[Chunk]],
    lines_by_path: dict[str, list[str]],
) -> CheckResult:
    result = CheckResult("module_chunks")
    for file in files:
        if file.language != "python":
            continue
        source = "".join(lines_by_path[file.path]).encode("utf-8")
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue  # reported by ast_coverage
        definitions = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        wants_module = any(not isinstance(node, definitions) for node in tree.body)
        modules = [c for c in by_file.get(file.path, []) if c.kind == "module"]
        result.checked += 1
        if wants_module and not modules:
            result.fail(f"{file.path}: has top-level code but no module chunk")
        elif not wants_module and modules:
            result.fail(f"{file.path}: has a module chunk but only definitions")
        elif modules:
            first, last = modules[0], modules[-1]
            total = len(lines_by_path[file.path])
            if (first.start_line, last.end_line) != (1, total):
                result.fail(
                    f"{file.path}: module chunk covers "
                    f"{first.start_line}-{last.end_line} of 1-{total}"
                )
    return result


def check_doc_coverage(
    files: Iterable[SourceFile],
    by_file: dict[str, list[Chunk]],
    lines_by_path: dict[str, list[str]],
) -> CheckResult:
    result = CheckResult("doc_coverage")
    for file in files:
        if file.language != "markdown":
            continue
        result.checked += 1
        lines = lines_by_path[file.path]
        covered = [False] * (len(lines) + 1)
        previous_end = 0
        for chunk in by_file.get(file.path, []):
            if chunk.start_line <= previous_end:
                result.fail(f"{chunk.chunk_id}: overlaps the chunk before it")
            previous_end = chunk.end_line
            for line in range(chunk.start_line, chunk.end_line + 1):
                covered[line] = True
        missed = [n for n in range(1, len(lines) + 1) if not covered[n] and lines[n - 1].strip()]
        if missed:
            result.fail(
                f"{file.path}: {len(missed)} non-blank lines in no chunk, first {missed[0]}"
            )
    return result


def check_budget(chunks: Iterable[Chunk], max_tokens: int) -> CheckResult:
    result = CheckResult("budget")
    for chunk in chunks:
        result.checked += 1
        if chunk.token_estimate > max_tokens and chunk.start_line != chunk.end_line:
            result.fail(f"{chunk.chunk_id}: {chunk.token_estimate} tokens over {max_tokens}")
    return result


def check_deterministic(first: Sequence[Chunk], second: Sequence[Chunk]) -> CheckResult:
    result = CheckResult("deterministic", checked=len(first))
    key = lambda c: (c.chunk_id, c.content_hash, c.header, c.start_line, c.end_line)  # noqa: E731
    a, b = [key(c) for c in first], [key(c) for c in second]
    if len(a) != len(b):
        result.fail(f"first run gave {len(a)} chunks, second run {len(b)}")
    for x, y in zip(a, b, strict=False):
        if x != y:
            result.fail(f"{x[0]} differs between runs (second run: {y[0]})")
    return result


def format_report(results: Sequence[CheckResult]) -> str:
    lines = []
    for r in results:
        status = "PASS" if r.passed else "FAIL"
        lines.append(f"{status}  {r.name:<15} {r.checked:>6} checked, {len(r.failures)} failed")
        for failure in r.failures[:MAX_EXAMPLES]:
            lines.append(f"        - {failure}")
        if len(r.failures) > MAX_EXAMPLES:
            lines.append(f"        ... and {len(r.failures) - MAX_EXAMPLES} more")
    passed = sum(r.passed for r in results)
    lines.append(f"{passed} of {len(results)} checks passed")
    return "\n".join(lines)


def check_chunks_file(
    repo_root: Path,
    chunks_path: Path,
    *,
    repo: str,
    commit: str,
    include: Sequence[str],
    exclude: Sequence[str],
    max_tokens: int,
    langfuse: Langfuse | None = None,
) -> list[CheckResult]:
    """Check a written chunks file against the repo, traced as one ``chunk-check`` trace.

    The file is read back (so it must parse as valid chunks), and the files are
    chunked once more in memory for the determinism check.
    """
    from codegraph.ingestion.chunk import read_chunks
    from codegraph.ingestion.files import discover_files
    from codegraph.ingestion.pipeline import chunk_files
    from codegraph.tracing import traced_span

    with traced_span(
        langfuse,
        "chunk-check",
        input={"chunks_path": str(chunks_path), "commit": commit},
        metadata={"stage": "1.9"},
    ) as span:
        written = read_chunks(chunks_path)
        files = discover_files(repo_root, include, exclude)
        again = chunk_files(files, repo=repo, commit=commit, max_tokens=max_tokens).chunks
        results = run_checks(files, written, max_tokens=max_tokens, second_run=again)
        span.update(
            output={
                r.name: {
                    "checked": r.checked,
                    "failed": len(r.failures),
                    "examples": r.failures[:3],
                }
                for r in results
            }
        )
    if langfuse is not None:
        langfuse.flush()
    return results
