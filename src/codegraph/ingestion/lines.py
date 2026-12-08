"""Lines of a source file, counted the way tree-sitter counts them."""

from collections.abc import Sequence

__all__ = ["line_text", "split_lines"]


def split_lines(source: bytes) -> list[str]:
    """Lines split on ``\\n`` only, keeping the newline, decoded one by one
    (a UTF-8 character never spans a newline)."""
    lines = source.split(b"\n")
    out = [line + b"\n" for line in lines[:-1]]
    if lines[-1]:
        out.append(lines[-1])
    return [line.decode("utf-8", errors="replace") for line in out]


def line_text(lines: Sequence[str], start_line: int, end_line: int) -> str:
    """The exact text of lines ``start_line..end_line`` (1-based, inclusive)."""
    return "".join(lines[start_line - 1 : end_line])
