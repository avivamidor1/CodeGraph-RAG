"""REFERENCES edges: what each ``Depends(...)`` and ``Security(...)`` points at.

Runs after CALLS, which already found every call whose name resolves to
``fastapi.param_functions.Depends`` or ``Security`` (or the ``fastapi.params``
classes), so a local function that happens to be named ``Depends`` never counts.
Each such call is read in one of these forms:

``default``
    a parameter default, ``user = Depends(get_user)``;
``annotated``
    ``user: Annotated[User, Depends(get_user)]``;
``alias``
    an annotation naming a module-level alias,
    ``CurrentUser = Annotated[User, Depends(get_user)]``, then ``user: CurrentUser``;
``no_argument``
    ``Depends()``, which points at the parameter's annotated class (combined with
    one of the forms above: the form recorded is ``no_argument``);
``dependencies``
    ``dependencies=[Depends(verify_token)]`` in any call: a route decorator,
    ``APIRouter(...)``, ``FastAPI(...)``, ``include_router(...)``.

The edge goes from the function whose parameter or decorator holds the call, or
from the scope where the router or app is built, to the dependency: a function,
method or class, an External, or, for a callable instance
(``Depends(oauth2_scheme)``, ``Depends(HTTPBearer403())``), its class's
``__call__``, found in one step like a call's receiver (``constructor_type`` or
``annotation_type``, medium). Each site records ``via``, ``form``, ``scopes``
(literal ``scopes=[...]`` of ``Security``) and ``use_cache=False``.

A ``Depends`` call in none of these positions (built for a test, say) is counted
as ``other``; one whose dependency cannot be resolved is listed with a reason.
"""

from collections import Counter
from dataclasses import dataclass, field
from typing import Literal

from tree_sitter import Node as TSNode

from codegraph.graph.definitions import ModuleInfo
from codegraph.graph.imports import ensure_external
from codegraph.graph.references import ReferenceBuilder, annotation_name, dotted_name
from codegraph.graph.schema import DependsForm, Site
from codegraph.graph.scopes import literal_strings, parameter_parts

ReferenceReason = Literal["unbound", "dynamic", "not_callable", "no_annotation"]


@dataclass(frozen=True)
class UnresolvedReference:
    """A ``Depends`` whose dependency could not be resolved."""

    source: str
    file_path: str
    line: int
    dependency: str
    reason: ReferenceReason


@dataclass
class DependsResult:
    calls: int = 0  # Depends and Security calls found by CALLS
    referenced: int = 0  # calls that became a REFERENCES site
    sites_by_form: Counter[str] = field(default_factory=Counter)
    unresolved: list[UnresolvedReference] = field(default_factory=list)

    @property
    def other(self) -> int:
        """Calls in no recognized position."""
        return self.calls - self.referenced - len(self.unresolved)


class DependsBuilder:
    def __init__(self, builder: ReferenceBuilder) -> None:
        self.builder = builder
        self.store = builder.store
        self.scopes = builder.scopes
        self.resolver = builder.resolver
        self.result = DependsResult(calls=len(builder.depends_calls))
        self._handled: set[tuple[str, int]] = set()

    def build(self) -> DependsResult:
        for info in self.builder.definitions.modules.values():
            ids = {d.node.id: d.qualified_name for d in info.definitions}
            for definition in info.definitions:
                if definition.kind in ("function", "method"):
                    self._parameters(info, definition.qualified_name, definition.node)
            self._keywords(info, info.parsed.root, info.module, ids)
        return self.result

    # --- parameters ------------------------------------------------------------

    def _parameters(self, info: ModuleInfo, function: str, node: TSNode) -> None:
        params = node.child_by_field_name("parameters")
        if params is None:
            return
        outer = self.scopes[function].parent or info.module  # where defaults and annotations run
        for param in params.named_children:
            _, annotation, default = parameter_parts(param)
            declared = annotation_name(annotation) if annotation is not None else None
            if annotation is not None:
                parts = _annotated_parts(annotation)
                form: DependsForm = "annotated"
                scope = outer
                if parts is None:
                    alias = self._alias(annotation, outer)
                    if alias is not None:
                        parts, scope = alias
                        form = "alias"
                if parts is not None:
                    base, extras = parts
                    declared = annotation_name(base)
                    # an alias may live in another file: its sites take the parameter's line
                    line = annotation.start_point[0] + 1 if form == "alias" else None
                    for extra in extras:
                        self._depends(info, function, extra, form, scope, declared, line)
            if default is not None:
                self._depends(info, function, default, "default", outer, declared)

    def _alias(
        self, annotation: TSNode, scope: str
    ) -> tuple[tuple[TSNode, list[TSNode]], str] | None:
        """``CurrentUser`` -> the parts of ``Annotated[User, Depends(...)]`` and its scope."""
        dotted = dotted_name(_unwrap(annotation))
        if dotted is None:
            return None
        found = self.resolver.resolve(scope, dotted)
        if found.kind != "binding" or found.binding is None or found.rest or found.scope is None:
            return None
        value = found.binding.value
        parts = _annotated_parts(value) if value is not None else None
        return (parts, found.scope) if parts is not None else None

    # --- dependencies=[...] ----------------------------------------------------

    def _keywords(
        self,
        info: ModuleInfo,
        node: TSNode,
        scope: str,
        ids: dict[int, str],
        source: str | None = None,
    ) -> None:
        """Find ``dependencies=[...]`` in calls; a decorator's belong to the function."""
        kind = node.type
        if kind == "decorated_definition":
            inner = node.child_by_field_name("definition")
            decorated = ids.get(inner.id) if inner is not None else None
            for child in node.children:
                if child.type == "decorator":
                    self._keywords(info, child, scope, ids, decorated or scope)
            if inner is not None:
                self._keywords(info, inner, scope, ids)
            return
        if kind in ("function_definition", "class_definition") and node.id in ids:
            for child in node.children:
                inner_scope = ids[node.id] if child.type == "block" else scope
                self._keywords(info, child, inner_scope, ids)
            return
        if kind == "keyword_argument" and _text(node.child_by_field_name("name")) == "dependencies":
            value = node.child_by_field_name("value")
            if value is not None and value.type in ("list", "tuple"):
                for element in value.named_children:
                    self._depends(info, source or scope, element, "dependencies", scope, None)
        for child in node.children:
            self._keywords(info, child, scope, ids, source)

    # --- one Depends call ------------------------------------------------------

    def _depends(
        self,
        info: ModuleInfo,
        source: str,
        call: TSNode,
        form: DependsForm,
        scope: str,
        declared: str | None,
        line: int | None = None,
    ) -> None:
        key = (self.scopes[scope].file_path, call.id)
        via = self.builder.depends_calls.get(key) if call.type == "call" else None
        if via is None:
            return
        line = line or call.start_point[0] + 1
        dependency, scopes, use_cache = _arguments(call)
        if dependency is None:
            form = "no_argument"
            if declared is None:
                self._unresolved(key, source, info, line, "", "no_annotation")
                return
            target = self._resolve_class(scope, declared)
            rule = "scope"
            if target is None:
                self._unresolved(key, source, info, line, declared, "unbound")
                return
        else:
            found = self._dependency(scope, dependency, line)
            if isinstance(found, str):
                self._unresolved(key, source, info, line, _text(dependency), found)  # type: ignore[arg-type]
                return
            target, rule = found
        if not self.store.has_node(target):
            ensure_external(self.store, target)
        site = Site(line=line, rule=rule, via=via, form=form, scopes=scopes, use_cache=use_cache)
        self.store.add_site(source, target, "REFERENCES", site)
        if key not in self._handled:
            self._handled.add(key)
            self.result.referenced += 1
        self.result.sites_by_form[form] += 1

    def _resolve_class(self, scope: str, dotted: str) -> str | None:
        found = self.resolver.resolve(scope, dotted)
        if found.resolved and found.target is not None:
            node = self.store.node(found.target)
            if found.kind == "external" or (node is not None and node.kind == "class"):
                return found.target
        return None

    def _dependency(self, scope: str, node: TSNode, line: int) -> tuple[str, str] | str:
        """(target, rule) of the dependency expression, or an unresolved reason."""
        if node.type == "call":
            # an instance built in place: Depends(HTTPBearer403())
            function = node.child_by_field_name("function")
            dotted = dotted_name(function)
            if dotted is None:
                return "dynamic"
            cls = self._resolve_class(scope, dotted)
            # not a class: a factory such as Depends(make_checker("x")), whose result is unknown
            return self._call_method(cls, "constructor_type") if cls is not None else "dynamic"
        dotted = dotted_name(node)
        if dotted is None:
            return "dynamic"  # a lambda, a subscript, a call result
        found = self.resolver.resolve(scope, dotted, line)
        if found.kind in ("unbound", "missing", "namespace"):
            return "unbound"
        if found.kind == "builtin":
            return "not_callable"
        if found.kind == "external" and found.target is not None:
            return found.target, found.rule
        if found.kind == "node" and found.target is not None:
            node_kind = self.store.node(found.target).kind
            if not found.rest:
                if node_kind in ("function", "method", "class"):
                    return found.target, found.rule
                return "not_callable"
            if node_kind == "class" and len(found.rest) == 1:
                member = self.builder.member(found.target, found.rest[0])
                if member is not None and member.kind in ("node", "external") and member.target:
                    return member.target, "class_attribute"
            return "dynamic"
        if found.kind == "binding" and found.binding is not None and found.scope is not None:
            if len(found.rest) > 1:
                return "dynamic"
            typed = self.builder.binding_type(found.binding, found.scope)
            if typed is None:
                return "dynamic"
            type_id, rule = typed
            name = found.rest[0] if found.rest else "__call__"  # obj.method, or the instance
            node = self.store.node(type_id)
            if node is None or node.kind == "external":
                return f"{type_id}.{name}", rule
            member = self.builder.member(type_id, name)
            if member is not None and member.kind in ("node", "external") and member.target:
                return member.target, rule
            return "not_callable"
        return "dynamic"

    def _call_method(self, cls: str, rule: str) -> tuple[str, str] | str:
        node = self.store.node(cls)
        if node is None or node.kind == "external":
            return f"{cls}.__call__", rule
        member = self.builder.member(cls, "__call__")
        if member is not None and member.kind in ("node", "external") and member.target:
            return member.target, rule
        return "not_callable"

    def _unresolved(
        self,
        key: tuple[str, int],
        source: str,
        info: ModuleInfo,
        line: int,
        dependency: str,
        reason: ReferenceReason,
    ) -> None:
        if key in self._handled:
            return
        self._handled.add(key)
        self.result.unresolved.append(
            UnresolvedReference(source, info.file.path, line, dependency[:120], reason)
        )


def build_depends(builder: ReferenceBuilder) -> DependsResult:
    """Add REFERENCES edges for every Depends and Security call CALLS found."""
    return DependsBuilder(builder).build()


# --- helpers ---------------------------------------------------------------------


def _unwrap(node: TSNode) -> TSNode:
    while node.type == "type" and node.named_child_count == 1:
        node = node.named_children[0]
    return node


def _annotated_parts(node: TSNode) -> tuple[TSNode, list[TSNode]] | None:
    """(base, extras) of ``Annotated[base, *extras]``, as an annotation or an expression."""
    node = _unwrap(node)
    if node.type == "generic_type":
        head = next((c for c in node.named_children if c.type in ("identifier", "attribute")), None)
        params = next((c for c in node.named_children if c.type == "type_parameter"), None)
        arguments = [_unwrap(c) for c in params.named_children] if params is not None else []
    elif node.type == "subscript":
        head = node.child_by_field_name("value")
        arguments = [_unwrap(c) for c in node.children_by_field_name("subscript")]
    else:
        return None
    name = (dotted_name(head) or "").rsplit(".", 1)[-1] if head is not None else ""
    if name != "Annotated" or len(arguments) < 2:
        return None
    return arguments[0], arguments[1:]


def _arguments(call: TSNode) -> tuple[TSNode | None, tuple[str, ...] | None, bool | None]:
    """(dependency, scopes, use_cache) of a Depends or Security call."""
    dependency: TSNode | None = None
    scopes: tuple[str, ...] | None = None
    use_cache: bool | None = None
    arguments = call.child_by_field_name("arguments")
    positional = 0
    for argument in arguments.named_children if arguments is not None else []:
        if argument.type == "keyword_argument":
            name = _text(argument.child_by_field_name("name"))
            value = argument.child_by_field_name("value")
            if name == "dependency":
                dependency = value
            elif name == "scopes":
                scopes = literal_strings(value)
            elif name == "use_cache" and _text(value) == "False":
                use_cache = False
        elif argument.type != "comment":
            if positional == 0:
                dependency = argument
            positional += 1
    if dependency is not None and dependency.type == "none":
        dependency = None
    return dependency, scopes, use_cache


def _text(node: TSNode | None) -> str:
    if node is None:
        return ""
    return (node.text or b"").decode("utf-8", errors="replace")
