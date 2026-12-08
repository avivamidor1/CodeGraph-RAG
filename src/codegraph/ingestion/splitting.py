"""Split a range of source lines that is over the token budget into parts.

Parts always end on a line boundary, so every part keeps an exact ``file:line``
range. The question is which line boundaries to cut at. A cut is better the
shallower the syntax it breaks: for each boundary between line ``k`` and line
``k + 1``, the *depth* is the depth of the deepest node that spans it (a node
spans the boundary when it starts on or before line ``k`` and ends after it).

For a function, the boundary between the signature and the body has depth 0
(only the definition spans it), boundaries between parameters or between body
statements have depth 1, and a boundary inside one long statement is deeper still.
So the splitter:

1. cuts a range that is over the budget at all of its shallowest boundaries,
2. does the same again inside any piece that is still over the budget, and
3. packs the resulting pieces, in order, into parts of at most the budget.

A single line over the budget cannot be split and becomes a part on its own.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import accumulate

from tree_sitter import Node

from codegraph.ingestion.chunk import CHARS_PER_TOKEN

LineRange = tuple[int, int]  # 1-based, inclusive


class LineSizes:
    """Token estimates for any range of lines, from prefix sums of characters."""

    def __init__(self, line_lengths: Sequence[int]) -> None:
        # _prefix[i] = characters in lines 1..i
        self._prefix = [0, *accumulate(line_lengths)]

    @classmethod
    def from_lines(cls, lines: Sequence[str]) -> "LineSizes":
        return cls([len(line) for line in lines])

    def chars(self, start: int, end: int) -> int:
        return self._prefix[end] - self._prefix[start - 1]

    def tokens(self, start: int, end: int) -> int:
        return -(-self.chars(start, end) // CHARS_PER_TOKEN)  # ceiling, like estimate_tokens


def boundary_depths(root: Node, start_line: int, end_line: int) -> dict[int, int]:
    """Depth of the deepest node spanning each boundary ``k`` (between lines ``k``
    and ``k + 1``) for ``start_line <= k < end_line``. The root has depth 0."""
    depths = dict.fromkeys(range(start_line, end_line), 0)
    stack = [(root, 0)]
    while stack:
        node, depth = stack.pop()
        first = node.start_point.row + 1
        last = node.end_point.row + 1
        if node.end_point.column == 0 and last > first:
            last -= 1  # ends at the start of a line, so it does not span into it
        if last > first:
            for k in range(max(first, start_line), min(last, end_line)):
                if depths[k] < depth:
                    depths[k] = depth
            stack.extend((child, depth + 1) for child in node.children)
    return depths


def split_range(
    start: int, end: int, depths: dict[int, int], sizes: LineSizes, budget: int
) -> list[LineRange]:
    """Cut ``start..end`` into pieces of at most ``budget`` tokens where possible,
    cutting at the shallowest boundaries first. Pieces are in order and cover the
    range exactly."""
    if start == end or sizes.tokens(start, end) <= budget:
        return [(start, end)]
    shallowest = min(depths[k] for k in range(start, end))
    pieces: list[LineRange] = []
    piece_start = start
    for k in range(start, end):
        if depths[k] == shallowest:
            pieces.extend(split_range(piece_start, k, depths, sizes, budget))
            piece_start = k + 1
    pieces.extend(split_range(piece_start, end, depths, sizes, budget))
    return pieces


@dataclass(frozen=True)
class Piece:
    """A run of lines with its own text (for skeletons, the text is not the file's)."""

    start: int
    end: int
    tokens: int


def pack(pieces: Sequence[Piece], budget: int) -> list[list[Piece]]:
    """Group consecutive pieces into parts of at most ``budget`` tokens.

    A piece over the budget on its own becomes a part on its own. A piece of
    zero tokens (callers use that for blank lines) always joins the current part,
    so it never becomes a part by itself.
    """
    parts: list[list[Piece]] = []
    current: list[Piece] = []
    total = 0
    for piece in pieces:
        if current and piece.tokens and total + piece.tokens > budget:
            parts.append(current)
            current, total = [], 0
        current.append(piece)
        total += piece.tokens
    if current:
        parts.append(current)
    return parts


def split_node_lines(
    root: Node, start: int, end: int, sizes: LineSizes, budget: int
) -> list[LineRange]:
    """The line ranges of the parts of ``root``'s lines ``start..end``.

    One range (the whole) when it fits the budget or cannot be split.
    """
    if sizes.tokens(start, end) <= budget:
        return [(start, end)]
    depths = boundary_depths(root, start, end)
    pieces = [
        Piece(s, e, sizes.tokens(s, e)) for s, e in split_range(start, end, depths, sizes, budget)
    ]
    return [(group[0].start, group[-1].end) for group in pack(pieces, budget)]
