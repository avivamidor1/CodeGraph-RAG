"""Skeletons: a block of code with its definitions shown as one-line stubs.

A class chunk is a skeleton of the class: its decorators, the ``class`` line, the
docstring, the class-level fields and comments as written, and each method (or
nested class) as a stub such as ``def get(self, path, ...) -> Callable: ...``.
The methods have chunks of their own, so the skeleton shows the class's shape
without repeating their bodies. Module chunks (sub-task 1.5) use the same idea.

The skeleton is built from *units*: runs of lines, one per statement in the
block (statements that share a line share a unit), with the blank lines after a
statement in its unit. A unit's text is its lines as written, except that each
stubbed definition's lines are replaced by its stub. Units over the budget that
hold no stub are split further with ``codegraph.ingestion.splitting``.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from tree_sitter import Node

from codegraph.ingestion.chunk import estimate_tokens
from codegraph.ingestion.parser import node_lines
from codegraph.ingestion.splitting import LineSizes, split_node_lines

STUB_SIGNATURE_MAX_CHARS = 200  # longer signatures use the short form in stubs


@dataclass(frozen=True)
class Stub:
    """A definition shown as stub lines in a skeleton."""

    start_line: int  # the definition's first line (its first decorator)
    end_line: int
    text: str  # decorators and signature, ending in ": ...\n"


@dataclass(frozen=True)
class SkeletonUnit:
    start: int  # 1-based, inclusive
    end: int
    text: str
    tokens: int


def make_stub(
    start_line: int,
    end_line: int,
    column: int,
    decorators: Sequence[str],
    signature: str,
    short_signature: str,
    lines: Sequence[str],
) -> Stub:
    """Stub lines for a definition, indented as the definition is."""
    indent = lines[start_line - 1][:column]
    if indent.strip():
        indent = " " * column  # something else before it on the line; keep the width
    shown = signature if len(signature) <= STUB_SIGNATURE_MAX_CHARS else short_signature
    text = "".join(f"{indent}{d}\n" for d in decorators) + f"{indent}{shown}: ...\n"
    return Stub(start_line, end_line, text)


def masked_text(start: int, end: int, stubs: dict[int, Stub], lines: Sequence[str]) -> str:
    """Lines ``start..end`` as written, with each stubbed definition replaced by its stub."""
    out: list[str] = []
    line = start
    while line <= end:
        stub = stubs.get(line)
        if stub is not None and stub.end_line <= end:
            out.append(stub.text)
            line = stub.end_line + 1
        else:
            out.append(lines[line - 1])
            line += 1
    return "".join(out)


def statement_units(statements: Iterable[Node], start: int, end: int) -> list[tuple[int, int]]:
    """Cut ``start..end`` into units, one per statement.

    Each unit starts where a statement starts (the first one at ``start``, so a
    class header joins the first unit) and runs to the line before the next
    unit. Statements that share a line share a unit.
    """
    cuts = [start]
    last_end = start
    for statement in statements:
        first, last = node_lines(statement)
        if first > last_end and first > cuts[-1]:
            cuts.append(first)
        last_end = max(last_end, last)
    return [(cut, (cuts[i + 1] - 1) if i + 1 < len(cuts) else end) for i, cut in enumerate(cuts)]


def skeleton_units(
    root: Node,
    units: Sequence[tuple[int, int]],
    stubs: Sequence[Stub],
    lines: Sequence[str],
    sizes: LineSizes,
    budget: int,
) -> list[SkeletonUnit]:
    """The units' masked text, with stub-free units over the budget split further."""
    by_start = {stub.start_line: stub for stub in stubs}
    out: list[SkeletonUnit] = []
    for start, end in units:
        has_stub = any(start <= s.start_line <= end for s in stubs)
        ranges = [(start, end)] if has_stub else split_node_lines(root, start, end, sizes, budget)
        for s, e in ranges:
            text = masked_text(s, e, by_start, lines)
            out.append(SkeletonUnit(s, e, text, estimate_tokens(text)))
    return out
