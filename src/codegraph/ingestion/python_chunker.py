"""Turn a parsed Python file into definitions and chunks.

``collect_definitions`` walks the tree-sitter tree with a scope stack and finds
every function, async function, method and class, at any depth: inside ``if`` and
``try`` blocks, inside other functions (under ``<locals>``) and inside classes.
Each definition gets its qualified name by the rules in ``codegraph.ingestion.chunk``
and its metadata: signature, decorators, docstring, async, private and test flags.

``chunk_python_file`` turns the function and method definitions into chunks.
Class skeletons and the splitting of large definitions come in sub-task 1.4, and
module chunks in 1.5.
"""

import inspect
import re
from dataclasses import dataclass
from typing import Literal

from tree_sitter import Node

from codegraph.ingestion.chunk import (
    Chunk,
    NameDeduper,
    ScopeKind,
    child_qualified_name,
)
from codegraph.ingestion.files import SourceFile, is_test_path
from codegraph.ingestion.parser import ParsedFile, node_lines

DefinitionKind = Literal["class", "function", "method"]

_DEFINITION_TYPES = {"function_definition", "class_definition"}
_WHITESPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class Definition:
    """A ``def``, ``async def`` or ``class`` found in a file."""

    qualified_name: str
    name: str  # the name as written, without any @2 suffix
    kind: DefinitionKind
    node: Node  # the function_definition or class_definition node
    outer_node: Node  # the decorated_definition around it, or the node itself
    start_line: int  # 1-based, the first decorator's line when decorated
    end_line: int  # 1-based, inclusive
    parent_name: str  # qualified name of the enclosing module, class or function
    parent_kind: ScopeKind
    parent_class: str | None  # set for methods
    signature: str
    decorators: tuple[str, ...]
    docstring: str | None
    is_async: bool
    is_private: bool
    is_test: bool


@dataclass(frozen=True)
class _Scope:
    qualified_name: str
    kind: ScopeKind
    is_test: bool
    names: NameDeduper


def collect_definitions(parsed: ParsedFile, module: str, *, test_file: bool) -> list[Definition]:
    """Every definition in the file, in source order (a parent before its children)."""
    found: list[Definition] = []
    root_scope = _Scope(module, "module", test_file, NameDeduper())
    _visit_body(parsed.root, root_scope, parsed.source, found)
    return found


def chunk_python_file(
    file: SourceFile, parsed: ParsedFile, *, repo: str, commit: str
) -> list[Chunk]:
    """Function and method chunks for one file, in source order."""
    module = chunk_module_name(file)
    definitions = collect_definitions(parsed, module, test_file=is_test_path(file.path))
    lines = split_lines(parsed.source)
    chunks: list[Chunk] = []
    for definition in definitions:
        if definition.kind == "class":
            continue  # class skeletons: sub-task 1.4
        chunks.append(
            Chunk(
                chunk_id=definition.qualified_name,
                qualified_name=definition.qualified_name,
                kind=definition.kind,
                repo=repo,
                commit=commit,
                file_path=file.path,
                start_line=definition.start_line,
                end_line=definition.end_line,
                language="python",
                source_kind=file.source_kind,
                module=module,
                parent_name=definition.parent_name,
                parent_class=definition.parent_class,
                signature=definition.signature,
                decorators=list(definition.decorators),
                docstring=definition.docstring,
                is_async=definition.is_async,
                is_test=definition.is_test,
                is_private=definition.is_private,
                source=line_text(lines, definition.start_line, definition.end_line),
            )
        )
    return chunks


# --- Walking the tree -------------------------------------------------------------


def _visit_body(node: Node, scope: _Scope, source: bytes, found: list[Definition]) -> None:
    """Find the definitions directly in ``scope``, looking through ``if``, ``try``,
    ``with`` and other blocks, but not into other definitions' bodies."""
    for child in node.children:
        if child.type == "decorated_definition":
            inner = child.child_by_field_name("definition")
            if inner is not None and inner.type in _DEFINITION_TYPES:
                _visit_definition(inner, child, scope, source, found)
        elif child.type in _DEFINITION_TYPES:
            _visit_definition(child, child, scope, source, found)
        elif child.named_child_count:
            _visit_body(child, scope, source, found)


def _visit_definition(
    node: Node, outer: Node, scope: _Scope, source: bytes, found: list[Definition]
) -> None:
    name_node = node.child_by_field_name("name")
    if name_node is None or not name_node.text:
        return  # a broken definition tree-sitter could not name
    name = name_node.text.decode("utf-8")
    is_class = node.type == "class_definition"
    if is_class:
        kind: DefinitionKind = "class"
    else:
        kind = "method" if scope.kind == "class" else "function"
    qualified_name = child_qualified_name(
        scope.qualified_name, scope.kind, scope.names.assign(name)
    )
    is_test = scope.is_test or _is_test_name(name, is_class)
    start_line, _ = node_lines(outer)
    _, end_line = node_lines(node)

    found.append(
        Definition(
            qualified_name=qualified_name,
            name=name,
            kind=kind,
            node=node,
            outer_node=outer,
            start_line=start_line,
            end_line=end_line,
            parent_name=scope.qualified_name,
            parent_kind=scope.kind,
            parent_class=scope.qualified_name if kind == "method" else None,
            signature=_signature(node, source),
            decorators=_decorators(outer, source),
            docstring=_docstring(node),
            is_async=_is_async(node),
            is_private=is_private_name(name),
            is_test=is_test,
        )
    )
    body = node.child_by_field_name("body")
    if body is not None:
        inner_scope = _Scope(qualified_name, kind, is_test, NameDeduper())
        _visit_body(body, inner_scope, source, found)


# --- Metadata ---------------------------------------------------------------------


def is_private_name(name: str) -> bool:
    """A leading underscore, but not a dunder such as ``__init__``."""
    is_dunder = name.startswith("__") and name.endswith("__") and len(name) > 4
    return name.startswith("_") and not is_dunder


def _is_test_name(name: str, is_class: bool) -> bool:
    return name.startswith("Test") if is_class else name.startswith("test")


def _is_async(node: Node) -> bool:
    return node.type == "function_definition" and any(c.type == "async" for c in node.children)


def _decorators(outer: Node, source: bytes) -> tuple[str, ...]:
    if outer.type != "decorated_definition":
        return ()
    return tuple(
        _one_line(child, child.end_byte, source)
        for child in outer.children
        if child.type == "decorator"
    )


def _signature(node: Node, source: bytes) -> str:
    """``async def f(x: int) -> str`` or ``class A(B)``, without the body."""
    end_fields = ("return_type", "parameters", "type_parameters", "superclasses", "name")
    ends = [n.end_byte for f in end_fields if (n := node.child_by_field_name(f)) is not None]
    return _one_line(node, max(ends), source)


def _one_line(node: Node, end: int, source: bytes) -> str:
    """The text of ``node`` up to byte ``end`` as one line: comments removed and
    whitespace collapsed, so code spread over many lines reads as one line."""
    comments = sorted(
        (c.start_byte, c.end_byte) for c in _descendants(node, end) if c.type == "comment"
    )
    pieces, cursor = [], node.start_byte
    for comment_start, comment_end in comments:
        pieces.append(source[cursor:comment_start])
        cursor = comment_end
    pieces.append(source[cursor:end])
    text = normalize_whitespace(b"".join(pieces).decode("utf-8", errors="replace"))
    text = re.sub(r"([(\[]) ", r"\1", text)
    text = re.sub(r" ([)\],])", r"\1", text)
    return re.sub(r",([)\]])", r"\1", text)  # a trailing comma left from a multi-line list


def _descendants(node: Node, before_byte: int) -> list[Node]:
    """Every node under ``node`` that starts before ``before_byte``."""
    out: list[Node] = []
    stack = [c for c in node.children if c.start_byte < before_byte]
    while stack:
        current = stack.pop()
        out.append(current)
        stack.extend(c for c in current.children if c.start_byte < before_byte)
    return out


def _docstring(node: Node) -> str | None:
    """The docstring: a plain string literal as the body's first statement."""
    body = node.child_by_field_name("body")
    if body is None or body.named_child_count == 0:
        return None
    first = body.named_children[0]
    if first.type != "expression_statement" or first.named_child_count != 1:
        return None
    string = first.named_children[0]
    if string.type != "string":
        return None
    start = next((c for c in string.children if c.type == "string_start"), None)
    if start is None or "f" in _text(start).lower():
        return None  # an f-string is not a docstring
    content = "".join(_text(c) for c in string.children if c.type == "string_content")
    return inspect.cleandoc(content) or None


# --- Text helpers -----------------------------------------------------------------


def chunk_module_name(file: SourceFile) -> str:
    """The file's module name; for a path that is not importable, a safe stand-in."""
    if file.module is not None:
        return file.module
    parts = file.path.removesuffix(".py").split("/")
    return ".".join(re.sub(r"\W", "_", part) or "_" for part in parts)


def split_lines(source: bytes) -> list[bytes]:
    """Lines as tree-sitter counts them (split on ``\\n`` only), keeping the newline."""
    lines = source.split(b"\n")
    out = [line + b"\n" for line in lines[:-1]]
    if lines[-1]:
        out.append(lines[-1])
    return out


def line_text(lines: list[bytes], start_line: int, end_line: int) -> str:
    """The exact text of lines ``start_line..end_line`` (1-based, inclusive)."""
    return b"".join(lines[start_line - 1 : end_line]).decode("utf-8", errors="replace")


def normalize_whitespace(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip()


def _text(node: Node) -> str:
    return (node.text or b"").decode("utf-8", errors="replace")
