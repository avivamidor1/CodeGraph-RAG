"""Scope tables: the names each module, class and function binds.

Pass 1 fills one ``ScopeTable`` per module, class, function and method with what
its own body binds: ``def`` and ``class`` statements, assignments (with their
annotation and value), parameters, loop, ``with`` and ``except`` targets,
walrus targets, and ``global`` and ``nonlocal`` declarations. A module's table
also holds its ``__all__``, and a class's table the instance attributes its
methods assign through ``self`` (``self.router = APIRouter(...)``). Pass 2 adds
import bindings; pass 3 resolves names against the tables.

A body is walked through ``if``, ``try``, ``with``, ``for`` and other blocks but
not into nested definitions, lambdas or comprehensions, which have scopes of
their own. Decorators belong to the enclosing scope, as in Python.

Bindings keep their tree-sitter nodes (annotation and value), so later passes
can read types, constructor calls and ``Annotated`` aliases without parsing
again. Tables live in memory only and are never saved.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from tree_sitter import Node

ScopeTableKind = Literal["module", "class", "function", "method"]
BindingKind = Literal[
    "def", "class", "assign", "parameter", "target", "global", "nonlocal", "import"
]

# Nodes that open a scope of their own: their bodies are not walked.
NESTED_SCOPE_TYPES = frozenset(
    {
        "function_definition",
        "class_definition",
        "lambda",
        "list_comprehension",
        "set_comprehension",
        "dictionary_comprehension",
        "generator_expression",
    }
)
_PATTERN_TYPES = frozenset(
    {
        "pattern_list",
        "tuple_pattern",
        "list_pattern",
        "tuple",
        "list",
        "expression_list",
        "parenthesized_expression",
    }
)
_SPLAT_TYPES = frozenset({"list_splat_pattern", "list_splat", "dictionary_splat_pattern"})


@dataclass(eq=False)
class Binding:
    """One statement that binds a name in a scope."""

    name: str
    kind: BindingKind
    line: int  # 1-based
    target: str | None = None  # the node ID, for def and class
    annotation: Node | None = None  # the type annotation, for assignments and parameters
    value: Node | None = None  # the assigned value, for a single-name assignment or a default
    data: dict[str, object] = field(default_factory=dict)  # pass 2's import details

    @property
    def annotation_text(self) -> str | None:
        return _text(self.annotation) if self.annotation is not None else None

    @property
    def value_text(self) -> str | None:
        return _text(self.value) if self.value is not None else None


@dataclass(eq=False)
class ScopeTable:
    """The names one module, class or function binds, in source order per name."""

    id: str  # the node ID
    kind: ScopeTableKind
    module: str
    file_path: str
    parent: str | None  # the lexically enclosing scope; None for a module
    node: Node  # the module root, or the function_definition / class_definition
    bindings: dict[str, list[Binding]] = field(default_factory=dict)
    all_names: tuple[str, ...] | None = None  # a module's __all__, when it is a literal
    receiver: str | None = None  # a method's first parameter ("self", "cls"), if any
    instance_attributes: dict[str, list[Binding]] = field(default_factory=dict)  # classes
    star_sources: list[str] = field(default_factory=list)  # modules of "from x import *" (pass 2)
    # Line ranges of "except ImportError:" handlers (pass 2): a name bound there is a
    # fallback, and a binding in the matching try body wins over it.
    fallback_lines: list[tuple[int, int]] = field(default_factory=list)

    def bind(self, binding: Binding) -> None:
        self.bindings.setdefault(binding.name, []).append(binding)

    def bind_attribute(self, binding: Binding) -> None:
        self.instance_attributes.setdefault(binding.name, []).append(binding)

    def lookup(self, name: str) -> list[Binding]:
        """Every binding of ``name`` in this scope, in source order."""
        return self.bindings.get(name, [])

    def binds(self, name: str) -> bool:
        return name in self.bindings

    def sort_bindings(self) -> None:
        """Put each name's bindings back in source order (pass 2 appends imports)."""
        for bindings in self.bindings.values():
            bindings.sort(key=lambda b: b.line)

    def is_fallback(self, binding: Binding) -> bool:
        return any(start <= binding.line <= end for start, end in self.fallback_lines)


def collect_bindings(
    body: Node,
    table: ScopeTable,
    definition_ids: dict[int, str],
    *,
    on_attribute: Callable[[Binding, Node], None] | None = None,
) -> None:
    """Fill ``table`` from ``body``'s statements, not looking into nested scopes.

    ``definition_ids`` maps a definition node's ``id`` to its qualified name.
    ``on_attribute`` receives each assignment to an attribute (``obj.name = ...``)
    with its object node, so a method can record its instance attributes.
    """
    _Collector(table, definition_ids, on_attribute).visit(body)


def collect_parameters(definition: Node, table: ScopeTable) -> None:
    """Bind a function's parameters, with their annotations and defaults."""
    params = definition.child_by_field_name("parameters")
    if params is None:
        return
    for param in params.named_children:
        name_node, annotation, default = _parameter_parts(param)
        if name_node is None:
            continue
        table.bind(
            Binding(
                name=_text(name_node),
                kind="parameter",
                line=name_node.start_point[0] + 1,
                annotation=annotation,
                value=default,
                data={"splat": _is_splat(param)},
            )
        )


def first_parameter(definition: Node) -> str | None:
    """The name of a function's first plain parameter, if it has one."""
    params = definition.child_by_field_name("parameters")
    if params is None:
        return None
    for param in params.named_children:
        if param.type in ("keyword_separator", "positional_separator", "comment"):
            return None
        name_node, _, _ = _parameter_parts(param)
        if name_node is None or _is_splat(param):
            return None
        return _text(name_node)
    return None


def literal_strings(node: Node | None) -> tuple[str, ...] | None:
    """``["a", 'b']`` or ``("a",)`` as a tuple of strings; None if not such a literal."""
    if node is None or node.type not in ("list", "tuple"):
        return None
    out: list[str] = []
    for child in node.named_children:
        if child.type == "comment":
            continue
        if child.type != "string":
            return None
        parts = [c for c in child.named_children if c.type == "string_content"]
        if any(c.type == "interpolation" for c in child.named_children):
            return None
        out.append("".join(_text(p) for p in parts))
    return tuple(out)


class _Collector:
    def __init__(
        self,
        table: ScopeTable,
        definition_ids: dict[int, str],
        on_attribute: Callable[[Binding, Node], None] | None,
    ) -> None:
        self.table = table
        self.definition_ids = definition_ids
        self.on_attribute = on_attribute

    def visit(self, node: Node) -> None:
        for child in node.children:
            self.statement(child)

    def statement(self, node: Node) -> None:
        kind = node.type
        if kind == "decorated_definition":
            for child in node.children:
                if child.type == "decorator":
                    self.visit(child)  # walrus targets in a decorator, rare but legal
            inner = node.child_by_field_name("definition")
            if inner is not None:
                self.definition(inner)
            return
        if kind in ("function_definition", "class_definition"):
            self.definition(node)
            return
        if kind in NESTED_SCOPE_TYPES:
            return
        if kind == "assignment":
            self.assignment(node)
            return
        if kind == "augmented_assignment":
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            if left is not None and left.type == "identifier":
                self.table.bind(
                    Binding(
                        _text(left), "assign", _line(left), value=right, data={"augmented": True}
                    )
                )
            self.visit_field(node, "right")
            return
        if kind == "for_statement":
            left = node.child_by_field_name("left")
            if left is not None:
                self.targets(left, "target")
            for child in node.children:
                if child is not left:
                    self.statement(child)
            return
        if kind == "as_pattern":
            alias = node.child_by_field_name("alias")
            if alias is not None:
                self.targets(alias, "target")
            for child in node.children:
                if child is not alias:
                    self.statement(child)
            return
        if kind == "named_expression":
            name = node.child_by_field_name("name")
            value = node.child_by_field_name("value")
            if name is not None:
                self.table.bind(Binding(_text(name), "assign", _line(name), value=value))
            if value is not None:
                self.statement(value)
            return
        if kind in ("global_statement", "nonlocal_statement"):
            binding_kind: BindingKind = "global" if kind == "global_statement" else "nonlocal"
            for child in node.named_children:
                if child.type == "identifier":
                    self.table.bind(Binding(_text(child), binding_kind, _line(child)))
            return
        if kind in ("import_statement", "import_from_statement", "future_import_statement"):
            return  # pass 2
        self.visit(node)

    def visit_field(self, node: Node, name: str) -> None:
        child = node.child_by_field_name(name)
        if child is not None:
            self.statement(child)

    def definition(self, node: Node) -> None:
        name = node.child_by_field_name("name")
        target = self.definition_ids.get(node.id)
        if name is None or target is None:
            return
        kind: BindingKind = "class" if node.type == "class_definition" else "def"
        self.table.bind(Binding(_text(name), kind, _line(name), target=target))
        # Defaults, annotations, bases and decorators run in this scope: look for walrus.
        for field_name in ("parameters", "superclasses", "return_type"):
            sub = node.child_by_field_name(field_name)
            if sub is not None:
                self.walrus_only(sub)

    def walrus_only(self, node: Node) -> None:
        if node.type == "named_expression":
            self.statement(node)
            return
        if node.type in NESTED_SCOPE_TYPES:
            return
        for child in node.children:
            self.walrus_only(child)

    def assignment(self, node: Node) -> None:
        # a = b = value: the chain nests in "right"
        lefts: list[Node] = []
        annotation: Node | None = None
        current: Node | None = node
        while current is not None and current.type == "assignment":
            left = current.child_by_field_name("left")
            if left is not None:
                lefts.append(left)
            annotation = current.child_by_field_name("type") or annotation
            current = current.child_by_field_name("right")
        value = current
        if annotation is not None and annotation.named_child_count == 1:
            annotation = annotation.named_children[0]  # unwrap tree-sitter's "type" node
        for left in lefts:
            single = left.type in ("identifier", "attribute")
            self.targets(
                left,
                "assign",
                annotation=annotation if single else None,
                value=value if single else None,
            )
        if value is not None:
            self.statement(value)

    def targets(
        self,
        node: Node,
        kind: BindingKind,
        *,
        annotation: Node | None = None,
        value: Node | None = None,
    ) -> None:
        if node.type == "identifier":
            self.table.bind(
                Binding(_text(node), kind, _line(node), annotation=annotation, value=value)
            )
        elif node.type == "attribute":
            obj = node.child_by_field_name("object")
            attr = node.child_by_field_name("attribute")
            if obj is not None and attr is not None and self.on_attribute is not None:
                binding = Binding(
                    _text(attr), kind, _line(attr), annotation=annotation, value=value
                )
                self.on_attribute(binding, obj)
        elif (
            node.type in _PATTERN_TYPES
            or node.type in _SPLAT_TYPES
            or node.type == "as_pattern_target"
        ):
            for child in node.named_children:
                self.targets(child, kind)
        # subscripts and anything else bind no name


def _parameter_parts(param: Node) -> tuple[Node | None, Node | None, Node | None]:
    """(name node, annotation, default) of one parameter."""
    kind = param.type
    if kind == "identifier":
        return param, None, None
    if kind in ("list_splat_pattern", "dictionary_splat_pattern"):
        inner = next((c for c in param.named_children if c.type == "identifier"), None)
        return inner, None, None
    if kind in ("default_parameter", "typed_default_parameter"):
        annotation = param.child_by_field_name("type")
        return (
            param.child_by_field_name("name"),
            _unwrap_type(annotation),
            param.child_by_field_name("value"),
        )
    if kind == "typed_parameter":
        first = param.named_children[0] if param.named_child_count else None
        annotation = _unwrap_type(param.child_by_field_name("type"))
        if first is not None and first.type in ("list_splat_pattern", "dictionary_splat_pattern"):
            first, _, _ = _parameter_parts(first)
        return first, annotation, None
    return None, None, None


def _is_splat(param: Node) -> bool:
    if param.type in ("list_splat_pattern", "dictionary_splat_pattern"):
        return True
    return param.type == "typed_parameter" and any(
        c.type in ("list_splat_pattern", "dictionary_splat_pattern") for c in param.named_children
    )


def _unwrap_type(node: Node | None) -> Node | None:
    if node is not None and node.type == "type" and node.named_child_count == 1:
        return node.named_children[0]
    return node


def _line(node: Node) -> int:
    return node.start_point[0] + 1


def _text(node: Node | None) -> str:
    if node is None:
        return ""
    return (node.text or b"").decode("utf-8", errors="replace")
