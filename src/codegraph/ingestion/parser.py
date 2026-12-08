"""Parse Python source with tree-sitter.

tree-sitter keeps going on broken code: it returns a tree with ``ERROR`` and
``MISSING`` nodes instead of raising. ``parse_python`` turns those into
``SyntaxIssue`` records, so the chunker can still chunk a file with a syntax error
and the pipeline can report where the error is without stopping.

Positions are 1-based (line and column), like editors and ``file:line`` citations.
"""

from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

import tree_sitter_python
from tree_sitter import Language, Node, Parser, Tree


@dataclass(frozen=True)
class SyntaxIssue:
    """One place where the source does not parse."""

    kind: Literal["error", "missing"]
    line: int  # 1-based
    column: int  # 1-based
    end_line: int  # 1-based, inclusive
    detail: str  # for "missing", the expected token; for "error", the start of the bad text

    def __str__(self) -> str:
        if self.kind == "missing":
            return f"{self.line}:{self.column}: missing {self.detail!r}"
        return f"{self.line}:{self.column}-{self.end_line}: cannot parse {self.detail!r}"


@dataclass(frozen=True)
class ParsedFile:
    """A parsed Python file: the bytes, the tree and any syntax issues."""

    path: str
    source: bytes
    tree: Tree
    issues: tuple[SyntaxIssue, ...]

    @property
    def has_errors(self) -> bool:
        return bool(self.issues)

    @property
    def root(self) -> Node:
        return self.tree.root_node


@lru_cache(maxsize=1)
def python_language() -> Language:
    """The tree-sitter Python grammar, loaded once per process."""
    return Language(tree_sitter_python.language())


def parse_python(source: bytes, path: str = "<memory>") -> ParsedFile:
    """Parse Python source bytes. Never raises on a syntax error."""
    tree = Parser(python_language()).parse(source)
    issues = tuple(_find_issues(tree.root_node)) if tree.root_node.has_error else ()
    return ParsedFile(path=path, source=source, tree=tree, issues=issues)


def _find_issues(root: Node) -> list[SyntaxIssue]:
    """MISSING nodes, plus the innermost ERROR nodes, in source order."""
    issues: list[SyntaxIssue] = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node.is_missing:
            issues.append(_issue("missing", node, node.type))
            continue
        if node.is_error and not _contains_error(node):
            text = (node.text or b"").decode("utf-8", errors="replace")
            first_line = text.strip().splitlines()[0] if text.strip() else ""
            issues.append(_issue("error", node, first_line[:60]))
        if node.has_error:
            stack.extend(reversed(node.children))
    issues.sort(key=lambda issue: (issue.line, issue.column, issue.kind))
    return issues


def _contains_error(node: Node) -> bool:
    return any(
        child.is_error or _contains_error(child) for child in node.children if child.has_error
    )


def node_lines(node: Node) -> tuple[int, int]:
    """A node's 1-based, inclusive line range.

    A node that ends at column 0 stops at the end of the line before, not on the
    line where its end point is (tree-sitter end points are exclusive).
    """
    start, end = node.start_point, node.end_point
    end_line = end.row if end.column == 0 and end.row > start.row else end.row + 1
    return start.row + 1, end_line


def _issue(kind: Literal["error", "missing"], node: Node, detail: str) -> SyntaxIssue:
    line, end_line = node_lines(node)
    return SyntaxIssue(
        kind=kind,
        line=line,
        column=node.start_point.column + 1,
        end_line=end_line,
        detail=detail,
    )
