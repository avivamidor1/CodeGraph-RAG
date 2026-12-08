"""Turn a parsed Python file into definitions and chunks.

``collect_definitions`` walks the tree-sitter tree with a scope stack and finds
every function, async function, method and class, at any depth: inside ``if`` and
``try`` blocks, inside other functions (under ``<locals>``) and inside classes.
Each definition gets its qualified name by the rules in ``codegraph.ingestion.chunk``
and its metadata: signature, decorators, docstring, async, private and test flags.

``chunk_python_file`` turns the definitions into chunks:

- a function or method is its exact source lines;
- a class is a skeleton (see ``codegraph.ingestion.skeleton``): its fields and
  docstring as written, and each method as a one-line stub;
- anything over the token budget is split into ``#partN`` chunks at the
  shallowest syntax boundaries (see ``codegraph.ingestion.splitting``), each part
  with its exact line range.

- a module is a skeleton of the whole file: its docstring, imports, constants
  and other top-level code as written, and each top-level function or class as
  a one-line stub. A file with no docstring and nothing at top level besides
  definitions (an empty ``__init__.py``, say) gets no module chunk.
"""

import inspect
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from tree_sitter import Node

from codegraph.ingestion.chunk import (
    Chunk,
    NameDeduper,
    ScopeKind,
    child_qualified_name,
    make_chunk_id,
)
from codegraph.ingestion.files import SourceFile, is_test_path
from codegraph.ingestion.parser import ParsedFile, node_lines
from codegraph.ingestion.skeleton import make_stub, skeleton_units, statement_units
from codegraph.ingestion.splitting import LineSizes, Piece, pack, split_node_lines

DEFAULT_MAX_TOKENS = 1500  # the CHUNK_MAX_TOKENS default
SHORT_RETURN_MAX_CHARS = 60
SHORT_BASES_MAX_CHARS = 100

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
    signature: str  # one line, comments removed
    short_signature: str  # parameter names only, for headers and stubs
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
    file: SourceFile,
    parsed: ParsedFile,
    *,
    repo: str,
    commit: str,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> list[Chunk]:
    """The module chunk (if any), then function, method and class chunks, in source order."""
    module = chunk_module_name(file)
    test_file = is_test_path(file.path)
    definitions = collect_definitions(parsed, module, test_file=test_file)
    lines = split_lines(parsed.source)
    sizes = LineSizes.from_lines(lines)
    chunks: list[Chunk] = []
    if _has_module_content(parsed.root):
        pieces = _skeleton_pieces(
            parsed.root,
            parsed.root.children,
            1,
            len(lines),
            module,
            definitions,
            lines,
            sizes,
            max_tokens,
        )
        chunks.extend(
            _chunks(
                pieces,
                file=file,
                qualified_name=module,
                kind="module",
                module=module,
                repo=repo,
                commit=commit,
                docstring=_block_docstring(parsed.root),
                is_test=test_file,
                is_private=is_private_name(module.rsplit(".", 1)[-1]),
            )
        )
    for definition in definitions:
        if definition.kind == "class":
            body = definition.node.child_by_field_name("body")
            pieces = _skeleton_pieces(
                definition.outer_node,
                body.children if body is not None else [],
                definition.start_line,
                definition.end_line,
                definition.qualified_name,
                definitions,
                lines,
                sizes,
                max_tokens,
            )
        else:
            ranges = split_node_lines(
                definition.outer_node,
                definition.start_line,
                definition.end_line,
                sizes,
                max_tokens,
            )
            pieces = [(start, end, line_text(lines, start, end)) for start, end in ranges]
        chunks.extend(_definition_chunks(definition, pieces, file, module, repo, commit))
    return chunks


def _has_module_content(root: Node) -> bool:
    """A docstring or any top-level statement that is not a definition (imports count)."""
    return any(
        child.type not in ("comment", "decorated_definition", *_DEFINITION_TYPES)
        for child in root.named_children
    )


def _skeleton_pieces(
    root: Node,
    statements: Sequence[Node],
    start: int,
    end: int,
    owner: str,
    definitions: Sequence[Definition],
    lines: Sequence[str],
    sizes: LineSizes,
    budget: int,
) -> list[tuple[int, int, str]]:
    """The skeleton of a class or module (``owner``): one piece, or parts of at most
    ``budget`` tokens. The owner's direct definitions become stubs."""
    stubs = [
        make_stub(
            d.start_line,
            d.end_line,
            d.outer_node.start_point.column,
            d.decorators,
            d.signature,
            d.short_signature,
            lines,
        )
        for d in definitions
        if d.parent_name == owner
    ]
    units = statement_units(statements, start, end)
    skeleton = skeleton_units(root, units, stubs, lines, sizes, budget)
    groups = pack([Piece(u.start, u.end, u.tokens) for u in skeleton], budget)
    text_by_start = {u.start: u.text for u in skeleton}
    return [
        (group[0].start, group[-1].end, "".join(text_by_start[p.start] for p in group))
        for group in groups
    ]


def _definition_chunks(
    definition: Definition,
    pieces: Sequence[tuple[int, int, str]],
    file: SourceFile,
    module: str,
    repo: str,
    commit: str,
) -> list[Chunk]:
    return _chunks(
        pieces,
        file=file,
        qualified_name=definition.qualified_name,
        kind=definition.kind,
        module=module,
        repo=repo,
        commit=commit,
        parent_name=definition.parent_name,
        parent_class=definition.parent_class,
        signature=definition.signature,
        decorators=list(definition.decorators),
        docstring=definition.docstring,
        is_async=definition.is_async,
        is_test=definition.is_test,
        is_private=definition.is_private,
    )


def _chunks(
    pieces: Sequence[tuple[int, int, str]],
    *,
    file: SourceFile,
    qualified_name: str,
    kind: str,
    module: str,
    repo: str,
    commit: str,
    **metadata: object,
) -> list[Chunk]:
    """One chunk for a single piece, or one ``#partN`` chunk per piece."""
    count = len(pieces)
    return [
        Chunk.model_validate(
            {
                "chunk_id": make_chunk_id(qualified_name, index if count > 1 else None),
                "qualified_name": qualified_name,
                "kind": kind,
                "part": index if count > 1 else None,
                "part_count": count if count > 1 else None,
                "repo": repo,
                "commit": commit,
                "file_path": file.path,
                "start_line": start,
                "end_line": end,
                "language": "python",
                "source_kind": file.source_kind,
                "module": module,
                "source": text,
                **metadata,
            }
        )
        for index, (start, end, text) in enumerate(pieces, start=1)
    ]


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
            short_signature=_short_signature(node, source),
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


def _short_signature(node: Node, source: bytes) -> str:
    """Parameter names only, with the return type when it is short:
    ``def post(self, path, *, response_model) -> Callable``.

    FastAPI puts a long ``Doc()`` description on every parameter, so a full
    signature can run to hundreds of lines.
    """
    name = _text(node.child_by_field_name("name"))
    if node.type == "class_definition":
        bases = node.child_by_field_name("superclasses")
        if bases is None:
            return f"class {name}"
        text = _one_line(bases, bases.end_byte, source)
        return f"class {name}{text}" if len(text) <= SHORT_BASES_MAX_CHARS else f"class {name}(...)"
    params = node.child_by_field_name("parameters")
    children = params.named_children if params is not None else []
    names = [p for child in children if (p := _param_name(child))]
    prefix = "async def" if _is_async(node) else "def"
    text = f"{prefix} {name}({', '.join(names)})"
    returns = node.child_by_field_name("return_type")
    if returns is not None:
        annotation = _one_line(returns, returns.end_byte, source)
        if len(annotation) <= SHORT_RETURN_MAX_CHARS:
            text += f" -> {annotation}"
    return text


def _param_name(param: Node) -> str | None:
    """``x`` for ``x: int = 1``; ``*args``, ``**kwargs``, ``*`` and ``/`` as written."""
    if param.type in (
        "identifier",
        "list_splat_pattern",
        "dictionary_splat_pattern",
        "keyword_separator",
        "positional_separator",
    ):
        return _text(param)
    if param.type in ("default_parameter", "typed_default_parameter"):
        return _text(param.child_by_field_name("name")) or None
    if param.type == "typed_parameter" and param.named_child_count:
        return _text(param.named_children[0])
    return None  # comments and anything unexpected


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
    """A definition's docstring: a plain string literal as its body's first statement."""
    body = node.child_by_field_name("body")
    return _block_docstring(body) if body is not None else None


def _block_docstring(block: Node) -> str | None:
    """The docstring of a block or module: a plain string literal as the first
    statement (comments before it do not count as statements)."""
    statements = [c for c in block.named_children if c.type != "comment"]
    if not statements:
        return None
    first = statements[0]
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


def split_lines(source: bytes) -> list[str]:
    """Lines as tree-sitter counts them (split on ``\\n`` only), keeping the newline,
    decoded one by one (a UTF-8 character never spans a newline)."""
    lines = source.split(b"\n")
    out = [line + b"\n" for line in lines[:-1]]
    if lines[-1]:
        out.append(lines[-1])
    return [line.decode("utf-8", errors="replace") for line in out]


def line_text(lines: Sequence[str], start_line: int, end_line: int) -> str:
    """The exact text of lines ``start_line..end_line`` (1-based, inclusive)."""
    return "".join(lines[start_line - 1 : end_line])


def normalize_whitespace(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip()


def _text(node: Node | None) -> str:
    if node is None:
        return ""
    return (node.text or b"").decode("utf-8", errors="replace")
