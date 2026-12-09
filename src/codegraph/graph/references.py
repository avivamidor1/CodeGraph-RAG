"""Pass 3: INHERITS and CALLS edges.

**INHERITS.** Each class's bases are resolved in the scope the class statement
runs in. ``Generic[T]`` and ``Protocol[T]`` resolve to the subscripted name;
keyword arguments (``metaclass=``) and ``*bases`` are skipped. A base that is
not a class (a variable such as ``Base = declarative_base()``) is recorded as an
unresolved base. Each in-repo class then gets a method resolution order by C3
linearization over the resolved bases, with External classes as leaves (their
own bases are not known); a hierarchy C3 rejects falls back to a left-to-right,
depth-first order.

**CALLS.** Every ``call`` node is attributed to the scope it runs in and given a
context: ``body`` (a def's own body, not its nested defs), ``decorator``,
``signature`` (defaults, annotations, bases), ``class_body`` or ``module``. Its
callee is resolved by the first rule that applies:

high
    ``scope`` (a name bound by def, class or import, through re-exports and
    aliases), ``module_attribute``, ``class_attribute`` (including a member
    inherited through the MRO), ``self_mro`` (``self.m`` and ``cls.m``, and
    ``cls()``), ``super_mro`` (``super().m`` from the next class in the MRO).
    A member found on an External class in the MRO becomes an External target.
medium
    ``constructor_type`` or ``annotation_type``: the receiver's type comes, in
    one step, from a constructor assignment (``app = FastAPI()``,
    ``self.router = APIRouter()``) or an annotation (``request: Request``,
    ``self.router: routing.APIRouter``, ``Optional[X]``, ``X | None``,
    ``Annotated[X, ...]``, a quoted name).
low
    ``unique_method_name``: the receiver's type is unknown, but exactly one
    class in the repo defines a method of that name.

Builtins (``len``, ``super``, ``dict``) and methods called on literals
(``", ".join``) are counted, with no edge. Everything else is unresolved, with
one reason: ``dynamic_callable``, ``ambiguous_method``, ``unknown_receiver`` or
``unbound_name``.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Literal

from tree_sitter import Node as TSNode

from codegraph.graph.definitions import DefinitionsResult, ModuleInfo
from codegraph.graph.imports import Resolution, Resolver, ensure_external
from codegraph.graph.schema import CallContext, Site, UnresolvedCall, UnresolvedReason
from codegraph.graph.scopes import Binding

MAX_CALLEE_CHARS = 120
_LITERAL_TYPES = frozenset(
    {
        "string",
        "concatenated_string",
        "integer",
        "float",
        "list",
        "dictionary",
        "set",
        "tuple",
        "list_comprehension",
        "dictionary_comprehension",
        "set_comprehension",
        "true",
        "false",
        "none",
    }
)
_COMPREHENSIONS = frozenset(
    {"list_comprehension", "set_comprehension", "dictionary_comprehension", "generator_expression"}
)
_OPTIONAL_WRAPPERS = frozenset({"Optional", "Annotated", "Final", "ClassVar"})
# A value of one of these types has builtin methods (d.get, items.append, s.lower).
_BUILTIN_TYPES = frozenset(
    {"dict", "list", "set", "frozenset", "tuple", "str", "bytes", "int", "float", "bool"}
    | {"Dict", "List", "Set", "FrozenSet", "Tuple"}
)
_BUILTIN_LITERALS = _LITERAL_TYPES - {"none", "true", "false"}
# Methods of builtin types (keys, get, append, lower): a call by such a name on an
# unknown receiver may well be on a dict, list or str, so the name fallback refuses it.
BUILTIN_METHOD_NAMES = frozenset(
    name
    for builtin_type in (dict, list, str, set, frozenset, tuple, bytes, bytearray, int, float)
    for name in dir(builtin_type)
    if not name.startswith("__")
)
# Names that describe a value without being a class whose methods it has: a member
# looked up on them would be invented (Any.keys, ModuleType.dependency_c; Stage 4.7).
NOT_TYPES = frozenset(
    {
        "typing.Any",
        "typing_extensions.Any",
        "types.ModuleType",
        "typing.Callable",
        "collections.abc.Callable",
    }
)

BaseReason = Literal["not_a_class", "unbound", "dynamic"]

# What "Depends" and "Security" must resolve to for a call to declare a dependency: in
# FastAPI's own repo, its definitions; in an app that uses FastAPI, the External names.
DEPENDS_TARGETS: dict[str, str] = {
    "fastapi.Depends": "Depends",
    "fastapi.Security": "Security",
    "fastapi.param_functions.Depends": "Depends",
    "fastapi.param_functions.Security": "Security",
    "fastapi.params.Depends": "Depends",
    "fastapi.params.Security": "Security",
}


@dataclass(frozen=True)
class UnresolvedBase:
    """A base-class expression that is not a known class."""

    class_id: str
    file_path: str
    line: int
    base: str
    reason: BaseReason


@dataclass(frozen=True)
class Member:
    """What ``Class.name`` is: a node, an External, or a class-level binding."""

    kind: Literal["node", "external", "binding"]
    target: str | None = None
    binding: Binding | None = None
    scope: str | None = None


@dataclass
class ReferencesResult:
    """Counts and leftovers of pass 3, for stats and ``graph build --check``."""

    calls: Counter[str] = field(default_factory=Counter)  # "resolved", "builtin", "unresolved"
    calls_by_rule: Counter[str] = field(default_factory=Counter)
    # (source kind, outcome)
    calls_by_kind: Counter[tuple[str, str]] = field(default_factory=Counter)
    calls_by_file: Counter[str] = field(default_factory=Counter)  # every call seen, per file
    bases_by_file: Counter[str] = field(default_factory=Counter)  # every base seen, per file
    unresolved: list[UnresolvedCall] = field(default_factory=list)
    bases: int = 0
    resolved_bases: int = 0
    builtin_bases: int = 0
    unresolved_bases: list[UnresolvedBase] = field(default_factory=list)


@dataclass(frozen=True)
class _Callee:
    """A resolved call target and the rule that found it."""

    target: str
    rule: str


@dataclass(frozen=True)
class _Outcome:
    callee: _Callee | None = None
    builtin: bool = False
    reason: UnresolvedReason | None = None
    candidates: int = 0


class ReferenceBuilder:
    """Adds INHERITS and CALLS edges to the store, using pass 2's resolver."""

    def __init__(self, definitions: DefinitionsResult, resolver: Resolver) -> None:
        self.definitions = definitions
        self.store = definitions.store
        self.scopes = definitions.scopes
        self.resolver = resolver
        self.result = ReferencesResult()
        self.bases: dict[str, list[str]] = {}  # class -> resolved bases, in order
        # Depends(...) and Security(...) calls, by (file, node id): "Depends" or "Security"
        self.depends_calls: dict[tuple[str, int], str] = {}
        self._mro: dict[str, list[str]] = {}
        # method name -> {class: method node}; nodes come sorted, so "m@2" (the later
        # definition, which wins in Python) replaces "m"
        self._methods_by_name: dict[str, dict[str, str]] = defaultdict(dict)
        for node in self.store.nodes(kind="method"):
            parent = self.scopes[node.id].parent
            if parent is not None:
                self._methods_by_name[node.name][parent] = node.id
        # Names some class holds as a plain attribute (self.app = ..., app: ASGIApp): a
        # call through such a name may be a stored callable, not the one method.
        self._attribute_names: set[str] = set()
        for table in self.scopes.values():
            if table.kind == "class":
                self._attribute_names.update(table.instance_attributes)
                self._attribute_names.update(
                    name
                    for name, bs in table.bindings.items()
                    if any(b.kind == "assign" for b in bs)
                )

    # --- INHERITS --------------------------------------------------------------

    def build_inherits(self) -> None:
        for info in self.definitions.modules.values():
            for definition in info.definitions:
                if definition.kind == "class":
                    self._class_bases(info, definition.qualified_name, definition.node)

    def _class_bases(self, info: ModuleInfo, class_id: str, node: TSNode) -> None:
        resolved: list[str] = []
        self.bases[class_id] = resolved
        superclasses = node.child_by_field_name("superclasses")
        if superclasses is None:
            return
        outer = self.scopes[class_id].parent or info.module
        for base in superclasses.named_children:
            if base.type in ("keyword_argument", "list_splat", "dictionary_splat", "comment"):
                continue
            self.result.bases += 1
            self.result.bases_by_file[info.file.path] += 1
            line = base.start_point[0] + 1
            expression = base.child_by_field_name("value") if base.type == "subscript" else base
            dotted = dotted_name(expression) if expression is not None else None
            if dotted is None:
                self._unresolved_base(class_id, info, line, base, "dynamic")
                continue
            # Only the class's own table is used for Outer.Inner: MROs are not known yet.
            found = self.resolver.resolve(outer, dotted, line)
            target = found.target
            if found.kind == "builtin":
                self.result.builtin_bases += 1  # object, Exception, dict: no node, no edge
                continue
            if found.kind in ("unbound", "missing", "namespace"):
                self._unresolved_base(class_id, info, line, base, "unbound")
                continue
            if (
                not found.resolved
                or target is None
                or (found.kind == "node" and self.store.node(target).kind != "class")
            ):
                self._unresolved_base(class_id, info, line, base, "not_a_class")
                continue
            if found.kind == "external":
                ensure_external(self.store, target)
            self.store.add_site(class_id, target, "INHERITS", Site(line=line, rule=found.rule))
            resolved.append(target)
            self.result.resolved_bases += 1

    def _unresolved_base(
        self, class_id: str, info: ModuleInfo, line: int, base: TSNode, reason: BaseReason
    ) -> None:
        self.result.unresolved_bases.append(
            UnresolvedBase(class_id, info.file.path, line, _text(base)[:MAX_CALLEE_CHARS], reason)
        )

    def finish_inherits(self) -> None:
        self._mro.clear()  # nothing should have been computed early, but be sure

    def mro(self, class_id: str) -> list[str]:
        """The class's MRO over in-repo classes and External leaves (C3, else DFS)."""
        if class_id not in self._mro:
            self._mro[class_id] = [class_id]  # guards against cycles while computing
            self._mro[class_id] = self._linearize(class_id)
        return self._mro[class_id]

    def _linearize(self, class_id: str) -> list[str]:
        bases = self.bases.get(class_id, [])
        sequences = [self._base_mro(b) for b in bases] + [list(bases)]
        merged = _c3_merge([list(s) for s in sequences])
        if merged is None:
            merged = []
            for sequence in sequences:
                merged.extend(c for c in sequence if c not in merged)
        return [class_id, *(c for c in merged if c != class_id)]

    def _base_mro(self, base: str) -> list[str]:
        node = self.store.node(base)
        if node is None or node.kind == "external":
            return [base]
        return self.mro(base)

    def member(self, class_id: str, name: str, after: str | None = None) -> Member | None:
        """``name`` looked up along ``class_id``'s MRO (after ``after``, for super())."""
        order = self.mro(class_id)
        if after is not None:
            order = order[order.index(after) + 1 :] if after in order else []
        for owner in order:
            node = self.store.node(owner)
            if node is None or node.kind == "external":
                return Member("external", target=f"{owner}.{name}")
            table = self.scopes[owner]
            bindings = [b for b in table.lookup(name) if b.kind not in ("global", "nonlocal")]
            if not bindings:
                continue
            binding = self.resolver.pick(table, bindings, None)
            found = self.resolver.from_binding(table, binding, 0, frozenset())
            if found.kind in ("node", "external") and not found.rest:
                return Member(found.kind, target=found.target)
            return Member("binding", binding=binding, scope=owner)
        return None

    # --- types -----------------------------------------------------------------

    def effective(self, binding: Binding, scope: str) -> Binding:
        """``x += y`` keeps x's type: the binding before it that gave x its value (4.8)."""
        if not binding.data.get("augmented") or scope not in self.scopes:
            return binding
        earlier = [
            b
            for b in self.scopes[scope].lookup(binding.name)
            if b.line < binding.line
            and not b.data.get("augmented")
            and b.kind in ("assign", "parameter", "target")
        ]
        return earlier[-1] if earlier else binding

    def binding_type(self, binding: Binding, scope: str, depth: int = 0) -> tuple[str, str] | None:
        """(class or External, rule) for a binding's value, in one inference step."""
        binding = self.effective(binding, scope)
        if binding.annotation is not None:
            name = annotation_name(binding.annotation)
            if name is not None:
                found = self.resolver.resolve(scope, name, binding.line)
                if self._is_type(found):
                    return found.target, "annotation_type"  # type: ignore[return-value]
        value = binding.value
        if value is None:
            return None
        if value.type == "call":
            function = value.child_by_field_name("function")
            dotted = dotted_name(function) if function is not None else None
            if dotted is not None:
                found = self.resolver.resolve(scope, dotted, binding.line)
                # An External's kind is unknown: only a capitalized name (PEP 8's class
                # names) counts as a constructor, so copy.deepcopy(...) gives no type.
                external_function = found.kind == "external" and not _is_class_name(found.target)
                if self._is_type(found) and not external_function:
                    return found.target, "constructor_type"  # type: ignore[return-value]
            return None
        if value.type == "identifier" and depth == 0:
            # self.router = router, where the parameter is annotated
            found = self.resolver.resolve(scope, _text(value), binding.line)
            if found.kind == "binding" and found.binding is not None and found.scope is not None:
                return self.binding_type(found.binding, found.scope, depth + 1)
        return None

    def _is_type(self, found: Resolution) -> bool:
        if not found.resolved or found.target is None or found.target in NOT_TYPES:
            return False
        if found.kind == "external":
            return True
        node = self.store.node(found.target)
        return node is not None and node.kind == "class"

    def attribute_type(self, class_id: str, attr: str) -> tuple[str, str] | None:
        """The type of ``self.attr`` from annotations or constructor assignments."""
        for owner in self.mro(class_id):
            node = self.store.node(owner)
            if node is None or node.kind == "external":
                return None
            table = self.scopes[owner]
            candidates = [
                (b, str(b.data.get("scope", owner)))
                for b in table.instance_attributes.get(attr, [])
            ] + [(b, owner) for b in table.lookup(attr) if b.kind == "assign"]
            annotated = [c for c in candidates if c[0].annotation is not None]
            for binding, scope in annotated + [c for c in candidates if c not in annotated]:
                found = self.binding_type(binding, scope)
                if found is not None:
                    return found
        return None

    # --- CALLS -----------------------------------------------------------------

    def build_calls(self) -> None:
        for info in self.definitions.modules.values():
            ids = {d.node.id: d.qualified_name for d in info.definitions}
            _CallWalker(self, info, ids).walk(info.parsed.root, info.module, "module", frozenset())

    def record_call(
        self,
        info: ModuleInfo,
        call: TSNode,
        scope: str,
        context: CallContext,
        shadow: frozenset[str],
    ) -> None:
        line = call.start_point[0] + 1
        function = call.child_by_field_name("function")
        outcome = (
            self.resolve_call(function, scope, line, shadow)
            if function is not None
            else _Outcome(reason="dynamic_callable")
        )
        kind = info.file.source_kind
        self.result.calls_by_file[info.file.path] += 1
        if outcome.builtin:
            self.result.calls["builtin"] += 1
            self.result.calls_by_kind[kind, "builtin"] += 1
            return
        if outcome.callee is not None:
            target = outcome.callee.target
            if not self.store.has_node(target):
                if self.resolver.in_repo(target):
                    raise AssertionError(f"{target!r} looks in-repo but has no node")
                ensure_external(self.store, target)
            self.store.add_site(
                scope, target, "CALLS", Site(line=line, rule=outcome.callee.rule, context=context)
            )
            if target in DEPENDS_TARGETS:
                self.depends_calls[info.file.path, call.id] = DEPENDS_TARGETS[target]
            self.result.calls["resolved"] += 1
            self.result.calls_by_kind[kind, "resolved"] += 1
            self.result.calls_by_rule[outcome.callee.rule] += 1
            return
        assert outcome.reason is not None
        self.result.calls["unresolved"] += 1
        self.result.calls_by_kind[kind, "unresolved"] += 1
        self.result.unresolved.append(
            UnresolvedCall(
                scope=scope,
                file_path=info.file.path,
                line=line,
                callee=_text(function)[:MAX_CALLEE_CHARS] if function is not None else "",
                reason=outcome.reason,
                context=context,
                candidates=outcome.candidates,
            )
        )

    def resolve_call(
        self, function: TSNode, scope: str, line: int, shadow: frozenset[str]
    ) -> _Outcome:
        if function.type == "parenthesized_expression" and function.named_child_count == 1:
            function = function.named_children[0]
        if function.type == "attribute":
            receiver = function.child_by_field_name("object")
            attr = _text(function.child_by_field_name("attribute"))
            if receiver is not None and _is_super_call(receiver):
                return self._super_call(scope, attr)
            if receiver is not None and receiver.type in _LITERAL_TYPES:
                return _Outcome(builtin=True)
        dotted = dotted_name(function)
        if dotted is None:
            if function.type == "attribute":
                return self.by_name(_text(function.child_by_field_name("attribute")))
            return _Outcome(reason="dynamic_callable")
        first, *rest = dotted.split(".")
        if first in shadow:
            return self.by_name(rest[-1]) if rest else _Outcome(reason="dynamic_callable")
        receiver_class = self.receiver_class(scope, first)
        if receiver_class is not None:
            return self._self_call(receiver_class, rest)
        found = self.resolver.resolve(scope, dotted, line)
        return self._from_resolution(found)

    def _from_resolution(self, found: Resolution) -> _Outcome:
        kind, target, rest = found.kind, found.target, found.rest
        if kind == "builtin":
            return _Outcome(builtin=True)
        if kind in ("unbound", "missing", "namespace"):
            return _Outcome(reason="unbound_name")
        if kind == "external" and target is not None:
            return _Outcome(_Callee(target, found.rule))
        if kind == "node" and target is not None:
            node = self.store.node(target)
            if not rest:
                if node is not None and node.kind in ("class", "function", "method"):
                    return _Outcome(_Callee(target, found.rule))
                return _Outcome(reason="dynamic_callable")  # calling a module
            if node is not None and node.kind == "class" and len(rest) == 1:
                member = self.member(target, rest[0])
                outcome = self._from_member(member, "class_attribute")
                if outcome is not None:
                    return outcome
            return self.by_name(rest[-1])
        if kind == "binding" and found.binding is not None and found.scope is not None:
            if not rest:
                return _Outcome(reason="dynamic_callable")
            if len(rest) == 1:
                typed = self.binding_type(found.binding, found.scope)
                if typed is not None:
                    return self._typed_call(typed, rest[0])
                if _has_builtin_type(self.effective(found.binding, found.scope)):
                    return _Outcome(builtin=True)
            return self.by_name(rest[-1])
        return _Outcome(reason="unbound_name")

    def _typed_call(self, typed: tuple[str, str], name: str) -> _Outcome:
        type_id, rule = typed
        node = self.store.node(type_id)
        if node is None or node.kind == "external":
            return _Outcome(_Callee(f"{type_id}.{name}", rule))
        outcome = self._from_member(self.member(type_id, name), rule)
        return outcome if outcome is not None else self.by_name(name)

    def _from_member(self, member: Member | None, rule: str) -> _Outcome | None:
        if member is None:
            return None
        if member.kind in ("node", "external") and member.target is not None:
            if member.kind == "node":
                node = self.store.node(member.target)
                if node is None or node.kind not in ("class", "function", "method"):
                    return _Outcome(reason="dynamic_callable")
            return _Outcome(_Callee(member.target, rule))
        return _Outcome(reason="dynamic_callable")  # a class attribute holding a callable

    def receiver_class(self, scope: str, name: str) -> str | None:
        """The class whose method has ``name`` as its receiver, seen from ``scope``
        (a closure inside a method sees the method's ``self``)."""
        table = self.scopes.get(scope)
        while table is not None and table.kind in ("function", "method"):
            if table.kind == "method" and table.receiver == name:
                rebound = [b for b in table.lookup(name) if b.kind != "parameter"]
                return None if rebound else table.parent
            if table.binds(name):
                return None
            table = self.scopes.get(table.parent) if table.parent is not None else None
        return None

    def _self_call(self, class_id: str, rest: list[str]) -> _Outcome:
        if not rest:
            return _Outcome(_Callee(class_id, "self_mro"))  # cls(...)
        if len(rest) == 1:
            name = rest[0]
            member = self.member(class_id, name)
            if (member is None or member.kind == "external") and self._instance_attribute(
                class_id, name
            ):
                return _Outcome(reason="dynamic_callable")  # self.call = some_callable
            outcome = self._from_member(member, "self_mro")
            return outcome if outcome is not None else self.by_name(name)
        if len(rest) == 2:
            typed = self.attribute_type(class_id, rest[0])
            if typed is not None:
                return self._typed_call(typed, rest[1])
            if self._builtin_attribute(class_id, rest[0]):
                return _Outcome(builtin=True)
        return self.by_name(rest[-1])

    def _builtin_attribute(self, class_id: str, attr: str) -> bool:
        """``self.routes`` assigned a list, or annotated ``list[BaseRoute]``."""
        for owner in self.mro(class_id):
            node = self.store.node(owner)
            if node is None or node.kind == "external":
                return False
            table = self.scopes[owner]
            bindings = table.instance_attributes.get(attr, []) + [
                b for b in table.lookup(attr) if b.kind == "assign"
            ]
            if bindings:
                return any(_has_builtin_type(b) for b in bindings)
        return False

    def _instance_attribute(self, class_id: str, name: str) -> bool:
        return any(
            name in self.scopes[owner].instance_attributes
            for owner in self.mro(class_id)
            if owner in self.scopes
        )

    def _super_call(self, scope: str, name: str) -> _Outcome:
        class_id = self._enclosing_class(scope)
        if class_id is None:
            return self.by_name(name)
        member = self.member(class_id, name, after=class_id)
        if member is None:
            return _Outcome(builtin=True)  # object's own method, such as __init__
        outcome = self._from_member(member, "super_mro")
        return outcome if outcome is not None else self.by_name(name)

    def _enclosing_class(self, scope: str) -> str | None:
        table = self.scopes.get(scope)
        while table is not None:
            if table.kind == "method":
                return table.parent
            if table.kind in ("class", "module"):
                return None
            table = self.scopes.get(table.parent) if table.parent is not None else None
        return None

    def by_name(self, name: str) -> _Outcome:
        """The low-confidence fallback: one class in the repo defines ``name`` as a
        method, no class holds an attribute of that name, and no builtin type has a
        method of that name."""
        owners = self._methods_by_name.get(name, {})
        if owners and name in BUILTIN_METHOD_NAMES:
            # a builtin type is one more class defining the name (d.keys() on a dict)
            return _Outcome(reason="ambiguous_method", candidates=len(owners) + 1)
        if len(owners) == 1 and name not in self._attribute_names:
            (method,) = owners.values()
            return _Outcome(_Callee(method, "unique_method_name"))
        if owners:
            return _Outcome(reason="ambiguous_method", candidates=len(owners))
        return _Outcome(reason="unknown_receiver")


class _CallWalker:
    """Walks one file, tracking the scope and context each call runs in."""

    def __init__(self, builder: ReferenceBuilder, info: ModuleInfo, ids: dict[int, str]) -> None:
        self.builder = builder
        self.info = info
        self.ids = ids

    def walk(self, node: TSNode, scope: str, context: CallContext, shadow: frozenset[str]) -> None:
        kind = node.type
        if kind == "decorated_definition":
            for child in node.children:
                if child.type == "decorator":
                    self.walk(child, scope, "decorator", shadow)
            inner = node.child_by_field_name("definition")
            if inner is not None:
                self.definition(inner, scope, context, shadow)
            return
        if kind in ("function_definition", "class_definition"):
            self.definition(node, scope, context, shadow)
            return
        if kind == "lambda":
            params = node.child_by_field_name("parameters")
            names = _parameter_names(params) if params is not None else set()
            for child in node.children:
                self.walk(child, scope, context, shadow | names)
            return
        if kind in _COMPREHENSIONS:
            names = {
                name
                for clause in node.named_children
                if clause.type == "for_in_clause"
                for name in _target_names(clause.child_by_field_name("left"))
            }
            for child in node.children:
                self.walk(child, scope, context, shadow | names)
            return
        if kind == "call":
            self.builder.record_call(self.info, node, scope, context, shadow)
        for child in node.children:
            self.walk(child, scope, context, shadow)

    def definition(
        self, node: TSNode, scope: str, context: CallContext, shadow: frozenset[str]
    ) -> None:
        qualified_name = self.ids.get(node.id)
        for field_name in ("parameters", "return_type", "superclasses", "type_parameters"):
            sub = node.child_by_field_name(field_name)
            if sub is not None:
                self.walk(sub, scope, "signature", shadow)
        body = node.child_by_field_name("body")
        if body is None:
            return
        if qualified_name is None:  # a definition the chunker could not name
            self.walk(body, scope, context, shadow)
            return
        inner: CallContext = "class_body" if node.type == "class_definition" else "body"
        self.walk(body, qualified_name, inner, frozenset())


def build_references(definitions: DefinitionsResult, resolver: Resolver) -> ReferenceBuilder:
    """Run pass 3 (INHERITS, then CALLS) and return the builder with its results."""
    builder = ReferenceBuilder(definitions, resolver)
    builder.build_inherits()
    builder.finish_inherits()
    builder.build_calls()
    return builder


# --- helpers ---------------------------------------------------------------------


def annotation_name(node: TSNode) -> str | None:
    """The class an annotation names: ``Request``, ``routing.APIRouter``, the ``X`` of
    ``Optional[X]``, ``X | None``, ``Union[X, None]``, ``Annotated[X, ...]`` or ``"X"``."""
    kind = node.type
    if kind == "type" and node.named_child_count == 1:
        return annotation_name(node.named_children[0])
    if kind in ("identifier", "attribute"):
        return dotted_name(node)
    if kind == "string":
        content = "".join(_text(c) for c in node.named_children if c.type == "string_content")
        parts = content.strip().split(".")
        return content.strip() if all(p.isidentifier() for p in parts) else None
    if kind == "binary_operator":
        sides = [node.child_by_field_name("left"), node.child_by_field_name("right")]
        kept = [s for s in sides if s is not None and s.type != "none"]
        return annotation_name(kept[0]) if len(kept) == 1 else None
    if kind == "generic_type":
        head = next((c for c in node.named_children if c.type in ("identifier", "attribute")), None)
        params = next((c for c in node.named_children if c.type == "type_parameter"), None)
        arguments = list(params.named_children) if params is not None else []
        return _wrapped(head, arguments)
    if kind == "subscript":
        head = node.child_by_field_name("value")
        return _wrapped(head, node.children_by_field_name("subscript"))
    return None


def _wrapped(head: TSNode | None, arguments: list[TSNode]) -> str | None:
    if head is None:
        return None
    name = (dotted_name(head) or "").rsplit(".", 1)[-1]
    if name in _OPTIONAL_WRAPPERS and arguments:
        return annotation_name(arguments[0])
    if name == "Union":
        kept = [a for a in arguments if _text(a) != "None"]
        return annotation_name(kept[0]) if len(kept) == 1 else None
    return None


def _is_class_name(dotted: str | None) -> bool:
    last = (dotted or "").rsplit(".", 1)[-1]
    return last[:1].isupper()


def _has_builtin_type(binding: Binding) -> bool:
    """Whether a binding visibly holds a builtin type: a literal (``{}``, ``[]``,
    ``"x"``), a call such as ``dict()`` or ``list(x)``, or an annotation such as
    ``dict[str, Any]`` or ``list[str]`` (not shadowed names; a heuristic)."""
    if binding.annotation is not None:
        head = _annotation_head(binding.annotation)
        return head in _BUILTIN_TYPES
    value = binding.value
    if value is None:
        return False
    if value.type in _BUILTIN_LITERALS:
        return True
    if value.type == "call":
        function = value.child_by_field_name("function")
        return function is not None and _text(function) in _BUILTIN_TYPES
    return False


def _annotation_head(node: TSNode) -> str | None:
    """``dict`` for ``dict[str, Any]`` or ``typing.Dict[...]``; None for unions and the rest."""
    if node.type == "type" and node.named_child_count == 1:
        return _annotation_head(node.named_children[0])
    if node.type in ("identifier", "attribute"):
        return (dotted_name(node) or "").rsplit(".", 1)[-1]
    if node.type == "generic_type":
        head = next((c for c in node.named_children if c.type in ("identifier", "attribute")), None)
        return _annotation_head(head) if head is not None else None
    if node.type == "subscript":
        head = node.child_by_field_name("value")
        return _annotation_head(head) if head is not None else None
    return None


def _c3_merge(sequences: list[list[str]]) -> list[str] | None:
    result: list[str] = []
    sequences = [s for s in sequences if s]
    while sequences:
        for sequence in sequences:
            head = sequence[0]
            if not any(head in other[1:] for other in sequences):
                break
        else:
            return None  # no consistent order
        result.append(head)
        sequences = [[c for c in s if c != head] for s in sequences]
        sequences = [s for s in sequences if s]
    return result


def _is_super_call(node: TSNode) -> bool:
    if node.type != "call":
        return False
    function = node.child_by_field_name("function")
    return function is not None and _text(function) == "super"


def _parameter_names(params: TSNode) -> frozenset[str]:
    names: set[str] = set()
    for param in params.named_children:
        if param.type == "identifier":
            names.add(_text(param))
        elif param.type in ("default_parameter", "typed_default_parameter"):
            names.add(_text(param.child_by_field_name("name")))
        elif param.type in ("list_splat_pattern", "dictionary_splat_pattern", "typed_parameter"):
            names.update(_text(c) for c in param.named_children if c.type == "identifier")
    return frozenset(names)


def _target_names(node: TSNode | None) -> set[str]:
    if node is None:
        return set()
    if node.type == "identifier":
        return {_text(node)}
    names: set[str] = set()
    for child in node.named_children:
        names |= _target_names(child)
    return names


def dotted_name(node: TSNode | None) -> str | None:
    if node is None:
        return None
    if node.type == "identifier":
        return _text(node)
    if node.type == "attribute":
        base = dotted_name(node.child_by_field_name("object"))
        attr = node.child_by_field_name("attribute")
        return f"{base}.{_text(attr)}" if base is not None and attr is not None else None
    return None


def _text(node: TSNode | None) -> str:
    if node is None:
        return ""
    return (node.text or b"").decode("utf-8", errors="replace")
