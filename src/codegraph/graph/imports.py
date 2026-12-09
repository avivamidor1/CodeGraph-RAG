"""Pass 2: imports, External nodes, IMPORTS edges and name resolution.

Every import statement is read from the parse trees pass 1 kept, in whatever
scope it appears (module, class, function), and becomes:

- an ``ImportRecord`` per imported name, with the absolute dotted name (relative
  dots resolved against the importing module's package), the alias, and flags
  for ``if TYPE_CHECKING:``, ``try/except ImportError`` and star imports;
- an ``import`` binding in the scope's table (a star import adds a star source
  to the module's table instead);
- an IMPORTS edge from the scope to what the name finally is: re-export chains
  (``fastapi.Depends`` -> ``fastapi.param_functions.Depends``) are followed
  across modules with a guard against cycles, and anything outside the repo
  becomes an External node named as written (``starlette.routing.Route``).
  Importing a module-level variable points the edge at the variable's module.

``Resolver`` answers "what does this name mean here?" for pass 3: Python's
scope rules (local, enclosing functions, module, builtins; class bodies are not
seen from their methods), ``global`` and ``nonlocal``, imports and re-exports,
simple aliases (``R = Router``), submodules, and star imports. Within the scope
where a name is used, the last binding at or before the line of use wins; a
binding in an ``except ImportError:`` handler loses to one in the ``try`` body.
"""

import builtins
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import Literal

from tree_sitter import Node as TSNode

from codegraph.graph.definitions import DefinitionsResult, ModuleInfo
from codegraph.graph.schema import Node, Site
from codegraph.graph.scopes import Binding, ScopeTable
from codegraph.graph.store import NetworkXGraphStore

ResolutionKind = Literal[
    "node", "external", "namespace", "binding", "builtin", "unbound", "missing"
]
StepRule = Literal["scope", "module_attribute", "class_attribute"]
ProblemReason = Literal["missing_module", "missing_name", "relative_beyond_top"]

MAX_HOPS = 20  # far more than any real re-export chain; stops pathological aliasing
_TYPE_CHECKING_CONDITIONS = frozenset({"TYPE_CHECKING", "typing.TYPE_CHECKING"})
_IMPORT_ERRORS = ("ImportError", "ModuleNotFoundError", "Exception", "BaseException")
_BUILTINS = frozenset(dir(builtins))
_DEFINITION_TYPES = frozenset({"function_definition", "class_definition"})


@dataclass(frozen=True)
class ImportRecord:
    """One imported name in one import statement."""

    scope: str  # the module, class or function the statement is in
    line: int
    imported: str  # absolute: "a.b" for "import a.b", "pkg.x.y" for "from .x import y"
    from_module: str | None  # the module of a from-import; None for a plain import
    name: str | None  # the imported attribute of a from-import
    bound: str | None  # the name bound in the scope; None for a star import
    alias: str | None = None
    star: bool = False
    type_checking: bool = False
    guarded: bool = False  # in a try body or an except handler that catches import errors
    fallback: bool = False  # in the except handler


@dataclass(frozen=True)
class ImportProblem:
    """An import of something in the repo that cannot be found."""

    scope: str
    file_path: str
    line: int
    imported: str
    reason: ProblemReason


@dataclass(frozen=True)
class Resolution:
    """What a (dotted) name means in a scope.

    ``node``: an in-repo node (``target``). ``external``: a name outside the repo
    (``target``, an External ID that may not be a node yet). ``namespace``: a
    folder of modules with no ``__init__.py`` (``docs_src``), which has no node.
    ``binding``: a
    variable, parameter or loop target (``binding`` in ``scope``), with the
    attributes still to resolve in ``rest``. ``builtin``, ``unbound`` and
    ``missing`` (inside the repo but not found) have no target.
    """

    kind: ResolutionKind
    target: str | None = None
    binding: Binding | None = None
    scope: str | None = None
    rest: tuple[str, ...] = ()
    rule: StepRule = "scope"  # how the last step was resolved
    hops: int = 0  # imports, re-exports and aliases followed after the first binding

    @property
    def resolved(self) -> bool:
        return self.kind in ("node", "external") and not self.rest


@dataclass
class ImportsResult:
    records: list[ImportRecord] = field(default_factory=list)
    problems: list[ImportProblem] = field(default_factory=list)
    edges: int = 0


def external_node(external_id: str) -> Node:
    package = external_id.split(".", 1)[0]
    return Node(
        id=external_id,
        kind="external",
        name=external_id.rsplit(".", 1)[-1],
        package=package,
        stdlib=package in sys.stdlib_module_names,
    )


def ensure_external(store: NetworkXGraphStore, external_id: str) -> None:
    if not store.has_node(external_id):
        store.add_node(external_node(external_id))


# --- the resolver ----------------------------------------------------------------


class Resolver:
    """Resolves names against pass 1's scope tables and pass 2's import bindings."""

    def __init__(self, definitions: DefinitionsResult) -> None:
        self.store = definitions.store
        self.scopes = definitions.scopes
        self.modules = definitions.modules
        self.top_packages = {name.split(".", 1)[0] for name in self.modules}
        self.namespaces = {
            ".".join(parts[:i])
            for name in self.modules
            for parts in [name.split(".")]
            for i in range(1, len(parts))
        } - set(self.modules)

    # -- modules --

    def in_repo(self, dotted: str) -> bool:
        """Whether a dotted module path belongs to the repo (its top package does)."""
        return dotted.split(".", 1)[0] in self.top_packages

    def module_exists(self, module: str) -> bool:
        return module in self.modules

    def _package_member(self, dotted: str, rule: StepRule, hops: int) -> Resolution | None:
        """A module or namespace folder named ``dotted``, if there is one."""
        if self.module_exists(dotted):
            return Resolution("node", target=dotted, rule=rule, hops=hops)
        if dotted in self.namespaces:
            return Resolution("namespace", target=dotted, rule=rule, hops=hops)
        return None

    # -- names --

    def resolve(self, scope_id: str, dotted: str, line: int | None = None) -> Resolution:
        """Resolve ``a.b.c`` as written in ``scope_id`` (at ``line``, if known)."""
        first, *attrs = dotted.split(".")
        result = self.resolve_name(scope_id, first, line)
        return self.follow(result, tuple(attrs))

    def resolve_name(self, scope_id: str, name: str, line: int | None = None) -> Resolution:
        table: ScopeTable | None = self.scopes[scope_id]
        first = True
        while table is not None:
            if first or table.kind != "class":
                bindings = [b for b in table.lookup(name) if b.kind != "global"]
                declared = [b for b in table.lookup(name) if b.kind == "global"]
                if declared:
                    return self._module_name(table.module, name)
                nonlocal_ = [b for b in bindings if b.kind == "nonlocal"]
                if nonlocal_:
                    table = self._parent(table)
                    first = False
                    continue
                if bindings:
                    binding = self.pick(table, bindings, line if first else None)
                    found = self.from_binding(table, binding, 0, frozenset())
                    return replace(found, rule="scope")  # however far the import went
            if table.kind == "module":
                return self._after_module(table, name)
            table = self._parent(table)
            first = False
        return Resolution("unbound")

    def _module_name(self, module: str, name: str) -> Resolution:
        table = self.scopes[module]
        bindings = [b for b in table.lookup(name) if b.kind not in ("global", "nonlocal")]
        if bindings:
            found = self.from_binding(table, self.pick(table, bindings, None), 0, frozenset())
            return replace(found, rule="scope")
        return self._after_module(table, name)

    def _after_module(self, table: ScopeTable, name: str) -> Resolution:
        found = self._from_stars(table, name, 0, frozenset())
        if found is not None:
            return replace(found, rule="scope")
        if name in _BUILTINS:
            return Resolution("builtin", target=name)
        return Resolution("unbound")

    def _parent(self, table: ScopeTable) -> ScopeTable | None:
        return self.scopes[table.parent] if table.parent is not None else None

    @staticmethod
    def pick(table: ScopeTable, bindings: list[Binding], line: int | None) -> Binding:
        """The binding in effect: the last one (before ``line`` when given), with
        ``except ImportError`` fallbacks losing to any other binding.

        Strictly before: in ``path = path.rstrip("/")`` the right side's ``path`` is
        the earlier binding, not the assignment being made on that line (4.8)."""
        preferred = [b for b in bindings if not table.is_fallback(b)] or bindings
        if line is not None:
            before = [b for b in preferred if b.line < line]
            if before:
                return before[-1]
        return preferred[-1]

    def from_binding(
        self, table: ScopeTable, binding: Binding, hops: int, seen: frozenset[tuple[str, str]]
    ) -> Resolution:
        if binding.kind in ("def", "class") and binding.target is not None:
            return Resolution("node", target=binding.target, hops=hops)
        if binding.kind == "import":
            record: ImportRecord = binding.data["record"]  # type: ignore[assignment]
            return self._from_import(record, hops, seen)
        alias = _alias_of(binding)
        if alias is not None and (table.id, binding.name) not in seen and hops < MAX_HOPS:
            seen = seen | {(table.id, binding.name)}
            first, *attrs = alias.split(".")
            if first == binding.name:
                return Resolution("binding", binding=binding, scope=table.id)
            inner = self._name_in(table, first, binding.line, hops + 1, seen)
            if inner.kind != "unbound":
                return self.follow(inner, tuple(attrs), seen)
        return Resolution("binding", binding=binding, scope=table.id, hops=hops)

    def _name_in(
        self, table: ScopeTable, name: str, line: int, hops: int, seen: frozenset[tuple[str, str]]
    ) -> Resolution:
        """Resolve ``name`` for an alias in ``table`` (no LEGB beyond the module)."""
        bindings = [b for b in table.lookup(name) if b.kind not in ("global", "nonlocal")]
        if bindings:
            return self.from_binding(table, self.pick(table, bindings, line), hops, seen)
        if table.kind != "module":
            return self.resolve_name(table.id, name, line)
        found = self._from_stars(table, name, hops, seen)
        return found if found is not None else Resolution("unbound")

    def _from_import(
        self, record: ImportRecord, hops: int, seen: frozenset[tuple[str, str]]
    ) -> Resolution:
        if record.from_module is None:
            # "import a.b" binds "a"; "import a.b as c" binds "c" to a.b
            module = record.imported if record.alias is not None else record.imported.split(".")[0]
            return self._module(module, hops)
        assert record.name is not None
        return self.module_attribute(record.from_module, record.name, hops, seen)

    def _module(self, module: str, hops: int) -> Resolution:
        if not self.in_repo(module):
            return Resolution("external", target=module, hops=hops)
        found = self._package_member(module, "scope", hops)
        return found if found is not None else Resolution("missing", target=module, hops=hops)

    def module_attribute(
        self,
        module: str,
        name: str,
        hops: int = 0,
        seen: frozenset[tuple[str, str]] = frozenset(),
    ) -> Resolution:
        """What ``module.name`` is, following re-exports."""
        submodule = f"{module}.{name}"
        if not self.in_repo(module):
            return Resolution("external", target=submodule, rule="module_attribute", hops=hops)
        if not self.module_exists(module) or (module, name) in seen or hops >= MAX_HOPS:
            # a namespace folder, whose only attributes are its modules and folders; or
            # a cycle, which is how "from . import m" inside a package means its submodule
            member = self._package_member(submodule, "module_attribute", hops)
            return member or Resolution(
                "missing", target=submodule, rule="module_attribute", hops=hops
            )
        seen = seen | {(module, name)}
        table = self.scopes[module]
        bindings = [b for b in table.lookup(name) if b.kind not in ("global", "nonlocal")]
        if bindings and not _imports_own_submodule(bindings, module, name):
            binding = self.pick(table, bindings, None)
            hop = 1 if binding.kind == "import" else 0
            found = self.from_binding(table, binding, hops + hop, seen)
            return replace(found, rule="module_attribute")
        member = self._package_member(submodule, "module_attribute", hops)
        if member is not None:
            return member
        found = self._from_stars(table, name, hops + 1, seen)
        if found is not None:
            return replace(found, rule="module_attribute")
        return Resolution("missing", target=submodule, rule="module_attribute", hops=hops)

    def _from_stars(
        self, table: ScopeTable, name: str, hops: int, seen: frozenset[tuple[str, str]]
    ) -> Resolution | None:
        for source in table.star_sources:
            if not self.in_repo(source) or not self.module_exists(source):
                continue  # names from an outside module cannot be listed
            exported = self.scopes[source].all_names
            if exported is not None:
                if name not in exported:
                    continue
            elif name.startswith("_"):
                continue
            found = self.module_attribute(source, name, hops, seen)
            if found.kind != "missing":
                return found
        return None

    def follow(
        self,
        result: Resolution,
        attrs: tuple[str, ...],
        seen: frozenset[tuple[str, str]] = frozenset(),
    ) -> Resolution:
        """Resolve attributes after a name, as far as modules, classes and Externals go."""
        attrs = result.rest + attrs
        result = replace(result, rest=())
        while attrs:
            attr, attrs = attrs[0], attrs[1:]
            step = self.attribute(result, attr, seen)
            if step is None:
                return replace(result, rest=(attr, *attrs))
            result = step
        return result

    def attribute(
        self, result: Resolution, attr: str, seen: frozenset[tuple[str, str]] = frozenset()
    ) -> Resolution | None:
        """One attribute step, or None when the step needs types (pass 3)."""
        if result.kind == "external" and result.target is not None:
            return Resolution(
                "external",
                target=f"{result.target}.{attr}",
                rule="module_attribute",
                hops=result.hops,
            )
        if result.kind == "namespace" and result.target is not None:
            found = self.module_attribute(result.target, attr, result.hops, seen)
            return found if found.kind != "missing" else None
        if result.kind != "node" or result.target is None:
            return None
        node = self.store.node(result.target)
        if node is None:
            return None
        if node.kind == "module":
            found = self.module_attribute(node.id, attr, result.hops, seen)
            return found if found.kind != "missing" else None
        if node.kind == "class":
            table = self.scopes[node.id]
            bindings = [b for b in table.lookup(attr) if b.kind not in ("global", "nonlocal")]
            if not bindings:
                return None  # inherited or dynamic: pass 3 looks through the MRO
            found = self.from_binding(table, self.pick(table, bindings, None), result.hops, seen)
            return replace(found, rule="class_attribute")
        return None


def _imports_own_submodule(bindings: list[Binding], module: str, name: str) -> bool:
    """``from . import routing`` in ``pkg.api``: the name is the package's own submodule."""
    for binding in bindings:
        record = binding.data.get("record")
        if not isinstance(record, ImportRecord):
            return False
        if record.from_module != module or record.name != name:
            return False
    return True


def _alias_of(binding: Binding) -> str | None:
    """``Router`` or ``routing.APIRouter`` when a binding is a plain alias of a name."""
    if binding.kind != "assign" or binding.data.get("augmented") or binding.value is None:
        return None
    if binding.annotation is not None:
        return None
    text = _dotted(binding.value)
    return text


def _dotted(node: TSNode) -> str | None:
    if node.type == "identifier":
        return _text(node)
    if node.type == "attribute":
        obj = node.child_by_field_name("object")
        attr = node.child_by_field_name("attribute")
        if obj is None or attr is None:
            return None
        base = _dotted(obj)
        return f"{base}.{_text(attr)}" if base is not None else None
    return None


# --- pass 2 ----------------------------------------------------------------------


def build_imports(definitions: DefinitionsResult) -> tuple[ImportsResult, Resolver]:
    """Run pass 2: bind imports in every scope and add IMPORTS edges and Externals."""
    result = ImportsResult()
    for info in definitions.modules.values():
        definition_ids = {d.node.id: d.qualified_name for d in info.definitions}
        for record in _records(info, definition_ids, result, definitions.scopes):
            table = definitions.scopes[record.scope]
            if record.star:
                if record.from_module is not None and record.from_module not in table.star_sources:
                    table.star_sources.append(record.from_module)
            elif record.bound is not None:
                table.bind(Binding(record.bound, "import", record.line, data={"record": record}))
            result.records.append(record)
    for table in definitions.scopes.values():
        table.sort_bindings()

    resolver = Resolver(definitions)
    store = definitions.store
    for record in result.records:
        target, rule = import_target(resolver, record)
        if target == "":
            continue  # a namespace folder: nothing to point at, nothing wrong
        if target is None:
            result.problems.append(
                ImportProblem(
                    scope=record.scope,
                    file_path=definitions.scopes[record.scope].file_path,
                    line=record.line,
                    imported=record.imported,
                    reason="missing_module"
                    if not resolver.module_exists(record.from_module or record.imported)
                    else "missing_name",
                )
            )
            continue
        if not store.has_node(target):
            ensure_external(store, target)
        store.add_site(
            record.scope,
            target,
            "IMPORTS",
            Site(
                line=record.line,
                rule=rule,
                as_written=record.imported,
                alias=record.alias,
                type_checking=record.type_checking or None,
                guarded=record.guarded or None,
                star=record.star or None,
            ),
        )
        result.edges += 1
    return result, resolver


def import_target(resolver: Resolver, record: ImportRecord) -> tuple[str | None, str]:
    """The IMPORTS edge's target and rule, or (None, ...) when it is missing."""
    if record.star or record.from_module is None:
        found = resolver._module(record.imported, 0)
    else:
        assert record.name is not None
        found = resolver.module_attribute(record.from_module, record.name)
    rule = "import" if found.hops == 0 else "reexport"
    if found.kind in ("node", "external"):
        return found.target, rule
    if found.kind == "namespace":
        return "", rule
    if found.kind == "binding" and found.scope is not None:
        # a variable: point at the module (or class) that defines it
        return found.scope, rule
    return None, rule


def _records(
    info: ModuleInfo,
    definition_ids: dict[int, str],
    result: ImportsResult,
    scopes: dict[str, ScopeTable],
) -> Iterator[ImportRecord]:
    module, file = info.module, info.file
    is_package = file.path.endswith("__init__.py")
    for statement in _import_statements(info.parsed.root):
        scope_id = _enclosing_scope(statement, module, definition_ids)
        type_checking, guarded, fallback = _flags(statement, scopes[scope_id])
        line = statement.start_point[0] + 1
        common: dict = {
            "scope": scope_id,
            "line": line,
            "type_checking": type_checking,
            "guarded": guarded,
            "fallback": fallback,
        }
        if statement.type == "import_statement":
            for name_node in statement.children_by_field_name("name"):
                dotted, alias = _name_and_alias(name_node)
                bound = alias if alias is not None else dotted.split(".")[0]
                yield ImportRecord(
                    imported=dotted, from_module=None, name=None, bound=bound, alias=alias, **common
                )
            continue
        base = _from_module(statement, module, is_package)
        if base is None:
            result.problems.append(
                ImportProblem(
                    scope=scope_id,
                    file_path=file.path,
                    line=line,
                    imported=_text(statement.child_by_field_name("module_name")),
                    reason="relative_beyond_top",
                )
            )
            continue
        if any(child.type == "wildcard_import" for child in statement.children):
            yield ImportRecord(
                imported=base, from_module=base, name=None, bound=None, star=True, **common
            )
            continue
        for name_node in statement.children_by_field_name("name"):
            name, alias = _name_and_alias(name_node)
            yield ImportRecord(
                imported=f"{base}.{name}",
                from_module=base,
                name=name,
                bound=alias if alias is not None else name,
                alias=alias,
                **common,
            )


def _import_statements(node: TSNode) -> Iterator[TSNode]:
    for child in node.children:
        if child.type in ("import_statement", "import_from_statement"):
            yield child
        elif child.named_child_count:
            yield from _import_statements(child)


def _enclosing_scope(node: TSNode, module: str, definition_ids: dict[int, str]) -> str:
    current = node.parent
    while current is not None:
        if current.type in _DEFINITION_TYPES and current.id in definition_ids:
            return definition_ids[current.id]
        current = current.parent
    return module


def _flags(statement: TSNode, table: ScopeTable) -> tuple[bool, bool, bool]:
    """(type_checking, guarded, fallback) from the blocks around an import."""
    type_checking = guarded = fallback = False
    child, current = statement, statement.parent
    while current is not None and current.type not in _DEFINITION_TYPES:
        if current.type == "if_statement":
            condition = current.child_by_field_name("condition")
            consequence = current.child_by_field_name("consequence")
            if (
                condition is not None
                and _text(condition) in _TYPE_CHECKING_CONDITIONS
                and consequence is not None
                and consequence.id == child.id
            ):
                type_checking = True
        elif current.type == "try_statement":
            handlers = [c for c in current.children if c.type == "except_clause"]
            catching = [h for h in handlers if _catches_import_error(h)]
            body = current.child_by_field_name("body")
            if catching and body is not None and body.id == child.id:
                guarded = True
                for handler in catching:
                    span = (handler.start_point[0] + 1, handler.end_point[0] + 1)
                    if span not in table.fallback_lines:
                        table.fallback_lines.append(span)
        elif current.type == "except_clause" and _catches_import_error(current):
            guarded = fallback = True
        child, current = current, current.parent
    return type_checking, guarded, fallback


def _catches_import_error(handler: TSNode) -> bool:
    caught = [c for c in handler.named_children if c.type not in ("block", "comment")]
    if not caught:
        return True  # a bare except
    text = _text(caught[0])
    return any(name in text for name in _IMPORT_ERRORS)


def _name_and_alias(node: TSNode) -> tuple[str, str | None]:
    if node.type == "aliased_import":
        name = node.child_by_field_name("name")
        alias = node.child_by_field_name("alias")
        return _text(name), _text(alias) if alias is not None else None
    return _text(node), None


def _from_module(statement: TSNode, module: str, is_package: bool) -> str | None:
    """The absolute module of a from-import, or None if relative dots go past the top."""
    node = statement.child_by_field_name("module_name")
    if node is None:
        return None
    if node.type != "relative_import":
        return _text(node)
    prefix = next((c for c in node.children if c.type == "import_prefix"), None)
    level = _text(prefix).count(".") if prefix is not None else 0
    rest = next((c for c in node.children if c.type == "dotted_name"), None)
    package = module.split(".") if is_package else module.split(".")[:-1]
    if level - 1 >= len(package):
        return None  # past the top-level package, an ImportError in Python
    base = package[: len(package) - (level - 1)]
    if rest is not None:
        base = [*base, *_text(rest).split(".")]
    return ".".join(base)


def _text(node: TSNode | None) -> str:
    if node is None:
        return ""
    return (node.text or b"").decode("utf-8", errors="replace")
