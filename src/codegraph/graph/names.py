"""Exact lookup of the names a question writes (R2, docs/stages/retrieval-v2.md). No model.

A question can assume something that does not exist: a parameter, an attribute, a decorator, a
module. Search cannot show an absence, so this looks each written name up in the parsed source
and says what that proves:

- **found**: it is there. Nothing is reported to the answer.
- **absent**: it is not, and the place where it would be is complete: a signature without
  ``**kwargs``, a class whose bases are all in the repository, a module, a ``TypedDict``.
- **open**: not declared, but the callable takes any keyword (``**kwargs``).
- **outside**: not in the repository, and a dependency that is not indexed may define it: the
  class extends one of its classes, or the callable is defined there. This never says that the
  name does not exist.

When anything is unclear (a base that did not resolve, a decorator that may change the
signature, a second definition, a variable nobody binds), it reports ``outside`` or nothing,
never ``absent``. Names are read from calls (``app.get("/x", ttl=60)``), dotted names and
``name=value``; a variable such as ``app`` stands for the class the repository's own examples
bind it to. Words without code form ("rate limiting") are not looked up.
"""

import ast
import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Literal

from codegraph.graph.context import ChunkStore
from codegraph.graph.dependencies import DependencyNames, standard_names
from codegraph.graph.entities import EntityResolver
from codegraph.graph.schema import Node
from codegraph.graph.store import GraphStore

Verdict = Literal["found", "absent", "open", "outside"]
Definition = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef

# Where a mention is looked for, most telling first, and what to call it.
MENTIONED_IN = {
    "doc": "documentation",
    "library": "code",
    "example": "example code",
    "test": "tests",
}
MAX_LISTED = 40  # parameters, keys or names listed in a finding
BOUND_AT_LEAST = 2  # times the examples must bind a variable to a class
BOUND_SHARE = 0.5
# Decorators that leave a function's parameters as written.
PLAIN_DECORATORS = frozenset(
    {"property", "staticmethod", "classmethod", "overload", "deprecated", "abstractmethod"}
    | {"contextmanager", "asynccontextmanager", "wraps", "final", "override"}
    | {"cache", "lru_cache"}
)
_FILE_ENDINGS = frozenset(
    {"py", "md", "json", "txt", "html", "css", "js", "yml", "yaml", "toml"}
    | {"com", "org", "io", "dev"}
)
_WORD = r"[A-Za-z_]\w*"
_DOTTED = re.compile(rf"(?<![\w./:@-])@?({_WORD}(?:\.{_WORD})+)")
_CALL = re.compile(rf"(?<![\w./:-])@?({_WORD}(?:\.{_WORD})*)\(")
_ARGUMENT = re.compile(rf"(?<![\w.\]])({_WORD})=(?![=\s])")
_ASSIGNED = re.compile(rf"^\s*({_WORD})(?:\s*:[^=\n]+)?\s*=\s*({_WORD})\(", re.MULTILINE)
_ANNOTATED = re.compile(rf"\b({_WORD})\s*:\s*([A-Z]\w*)\b")


@dataclass(frozen=True)
class NameFinding:
    name: str  # as the question writes it
    role: Literal["parameter", "key", "attribute", "import"]
    verdict: Verdict
    text: str  # one sentence of fact, for the answer model
    # What may define it but was not searched; with "found", the repository only mentions it.
    dependency: str | None = None
    mention: str | None = None  # where the repository writes it: "documentation (docs/a.md:4)"
    defined_by: str | None = None  # the dependency that does define it: "Starlette 1.7.0"


@dataclass(frozen=True)
class _Call:
    target: str
    arguments: tuple[str, ...]
    keys: tuple[tuple[str, tuple[str, ...]], ...]  # a dict given to an argument, its keys


@dataclass(frozen=True)
class _Place:
    """What a dotted name leads to: a node of the graph, or only a dependency's name."""

    node: Node | None
    label: str
    outside: str | None = None
    guess: bool = False  # only a dependency has a class of this name; it may be the reader's own


@dataclass
class NameLookup:
    store: GraphStore
    chunks: ChunkStore
    dependencies: DependencyNames | None = None  # the names of the locked dependencies
    _trees: dict[str, ast.Module | None] = field(default_factory=dict, repr=False)
    _bound: dict[str, Node] | None = field(default=None, repr=False)
    _imports: dict[str, Node] | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self.resolver = EntityResolver(self.store, None)
        self.packages = {
            n.id for n in self.store.nodes("module") if "." not in n.id and _library(n)
        }

    def check(self, question: str) -> tuple[NameFinding, ...]:
        """Every name of the question that can be looked up, in the order written."""
        if self.chunks.repo_root is None:
            return ()
        findings: dict[str, NameFinding] = {}
        places: list[_Place] = []
        calls, rest = _calls(question)
        for call in calls:
            place = self._follow(call.target, findings)
            if place is None:
                continue
            places.append(place)
            for name in call.arguments:
                self._add(findings, self._parameter(place, name))
            for argument, keys in call.keys:
                for key in keys:
                    self._add(findings, self._key(place, argument, key))
        for match in _DOTTED.finditer(rest):
            maybe_file = match.group(1).rsplit(".", 1)[-1] in _FILE_ENDINGS
            seen: dict[str, NameFinding] = {}
            place = self._follow(match.group(1), seen)
            if maybe_file and any(f.verdict != "found" for f in seen.values()):
                continue  # app.py, openapi.json
            for finding in seen.values():
                self._add(findings, finding)
            if place is not None:
                places.append(place)
        for name in dict.fromkeys(_ARGUMENT.findall(rest)):
            options = [f for f in (self._parameter(p, name) for p in places) if f is not None]
            if options:
                order = ("found", "outside", "open", "absent")  # the least that all of them prove
                self._add(findings, min(options, key=lambda f: order.index(f.verdict)))
        return tuple(findings.values())

    @staticmethod
    def _add(findings: dict[str, NameFinding], finding: NameFinding | None) -> None:
        if finding is not None:
            findings.setdefault(finding.name, finding)

    # --- following a dotted name ---------------------------------------------------------

    def _follow(self, dotted: str, findings: dict[str, NameFinding]) -> _Place | None:
        """The callable or class ``dotted`` names; None when it is not the repository's or a
        dependency's, or when a part of it is missing (which is then a finding)."""
        head, *rest = dotted.split(".")
        if head in self.packages and rest:
            return self._import(dotted, findings)
        if rest and self.dependencies is not None and self.dependencies.holds(head):
            return self._dependency_import(dotted, findings)
        bound = self._variables().get(head)
        place = _place(bound, bound.name) if bound is not None else self._class_or_function(head)
        if bound is None:
            self._add(findings, self._defined(head, place))
        if place is None:
            return None
        for name in rest:
            finding, found = self._attribute(place, name)
            self._add(findings, finding)
            if found is None:
                return None
            place = found
        return place

    def _class_or_function(self, name: str) -> _Place | None:
        """The class or function a bare name means to the repository's users: what its package
        exports, else what its examples import, else the only one with that name. Several with
        one name and no import to choose by: None, since a guess could deny a real one."""
        exported = (self.resolver.resolve(f"{p}.{name}") for p in sorted(self.packages))
        for resolution in exported:
            if resolution.top is not None and resolution.matched_by in ("exact", "reexport"):
                return _callable_place(resolution.top.node, name)
        if name in self._imported():
            return _callable_place(self._imported()[name], name)
        nodes = [
            c.node
            for c in self.resolver.resolve(name).candidates
            if _library(c.node) or (c.node.kind == "external" and not self._is_method(c.node.id))
        ]
        if self.dependencies and nodes and all(n.kind == "external" for n in nodes):
            places = {self.dependencies.resolve(n.id) or n.id: n for n in nodes}
            nodes = list(places.values())  # one class can have two import paths
        if len(nodes) == 1:
            return _callable_place(nodes[0], name)
        found = self.dependencies.public(name) if self.dependencies and not nodes else None
        return _Place(None, name, found, guess=True) if found else None

    def _is_method(self, dotted: str) -> bool:
        """Whether a dependency's dotted name is an attribute of a class: a bare name is not."""
        owner = dotted.rpartition(".")[0]
        found = self.dependencies.definition(owner) if self.dependencies and owner else None
        return found is not None and found[1]["kind"] == "class"

    def _defined(self, name: str, place: _Place | None) -> NameFinding | None:
        """A class or function that a dependency defines, so that a refusal does not deny it."""
        if self.dependencies is None or (place is not None and place.outside is None):
            return None
        where = place.outside if place is not None else self.dependencies.public(name)
        if where is None or self.dependencies.definition(where) is None:
            return None
        version = self.dependencies.version(where)
        return NameFinding(name, "import", "found", "", where, defined_by=version)

    def _imported(self) -> dict[str, Node]:
        """What the examples' imports bind each name to, most often."""
        if self._imports is None:
            seen: dict[str, Counter[str]] = defaultdict(Counter)
            for module in self.store.nodes("module"):
                if module.source_kind == "example":
                    for name, target in self._bindings(module.id).items():
                        seen[name][target] += 1
            self._imports = {}
            for name, targets in seen.items():
                node = self.store.node(targets.most_common(1)[0][0])
                if node is not None and (node.kind == "external" or _library(node)):
                    self._imports[name] = node
        return self._imports

    def _bindings(self, module: str) -> dict[str, str]:
        return {
            site.alias or (site.as_written or edge.target).rsplit(".", 1)[-1]: edge.target
            for edge in self.store.out_edges(module, ["IMPORTS"])
            for site in edge.sites
            if not site.star
        }

    def _import(self, dotted: str, findings: dict[str, NameFinding]) -> _Place | None:
        parts = dotted.split(".")
        resolution = self.resolver.resolve(dotted)
        if resolution.candidates and (resolution.top or resolution.status == "tie"):
            place = _place(resolution.candidates[0].node, dotted)
            defined = self._defined(dotted, place) if place.outside else None
            self._add(findings, defined or _found(dotted, "import"))
            return place
        for cut in range(len(parts) - 1, 0, -1):
            prefix = ".".join(parts[:cut])
            owner = self.resolver.resolve(prefix)
            node = owner.candidates[0].node if owner.top else None
            if node is None:
                continue
            missing = parts[cut]
            if node.kind == "module":
                names, star = self._module_names(node)
                if missing in names:
                    self._add(findings, _found(dotted, "import"))
                    return None
                where = f"`{prefix}` ({node.file_path})"
                if star:
                    text = f"{where} does not define `{missing}`, but imports everything from "
                    text += f"`{star}`, whose code was not searched, so it may come from there."
                    self._add(findings, NameFinding(dotted, "import", "outside", text, star))
                else:
                    text = f"`{dotted}` does not exist: {where} has no `{missing}`."
                    self._add(findings, NameFinding(dotted, "import", "absent", text))
                return None
            place = _place(node, prefix)
            for name in parts[cut:]:
                finding, found = self._attribute(place, name)
                self._add(findings, finding)
                if found is None:
                    return None
                place = found
            return place
        return None

    def _dependency_import(self, dotted: str, findings: dict[str, NameFinding]) -> _Place | None:
        assert self.dependencies is not None
        parts = dotted.split(".")
        for cut in range(len(parts), 0, -1):
            prefix = ".".join(parts[:cut])
            found = self.dependencies.resolve(prefix)
            if found is None:
                continue
            version = self.dependencies.version(prefix)
            module = self.dependencies.modules.get(found)
            if cut < len(parts) and module is not None:
                sure = "__getattr__" not in module["defs"] and all(
                    self.dependencies.holds(star) for star in module["stars"]
                )
                if sure:
                    text = f"`{dotted}` does not exist: `{prefix}` ({version}) has no "
                    text += f"`{parts[cut]}`."
                    self._add(findings, NameFinding(dotted, "import", "absent", text))
                return None
            place = _Place(None, prefix, found)
            self._add(findings, self._defined(prefix, place))
            for name in parts[cut:]:
                finding, after = self._attribute(place, name)
                self._add(findings, finding)
                if after is None:
                    return None
                place = after
            return place
        return None

    # --- attributes ----------------------------------------------------------------------

    def _attribute(self, place: _Place, name: str) -> tuple[NameFinding | None, _Place | None]:
        label = f"{place.label}.{name}"
        if place.node is None or place.node.kind == "external":
            outside = place.outside or place.label
            settled = self._settled(place, name, [outside])
            if settled is not None:
                return settled
            if (mention := self._mention(name)) is not None:
                return _found(name, "attribute", outside, mention), _Place(
                    None, label, f"{outside}.{name}"
                )
            text = f"`{name}` is not mentioned in this repository's code or documentation. "
            text += f"`{outside}` belongs to a dependency whose code was not searched, so it may "
            text += "define it."
            return NameFinding(name, "attribute", "outside", text, outside), None
        if place.node.kind != "class":
            return None, None
        outside_bases: list[str] = []
        for cls in self._family(place.node, outside_bases):
            method = self.store.node(f"{cls.id}.{name}")
            if method is not None:
                return _found(name, "attribute"), _place(method, label)
            tree = self._definition(cls)
            if isinstance(tree, ast.ClassDef) and name in _class_names(tree):
                return _found(name, "attribute"), None
            if isinstance(tree, ast.ClassDef) and "__getattr__" in _class_names(tree):
                outside_bases.append(f"{cls.id}.__getattr__")
        where = f"`{place.node.id}` ({place.node.location})"
        if not outside_bases:
            text = f"`{name}` is not an attribute, method or decorator of {where}: neither the "
            text += "class nor its base classes, which were all searched, define it."
            return NameFinding(name, "attribute", "absent", text), None
        settled = self._settled(place, name, outside_bases)
        if settled is not None:
            return settled
        if (mention := self._mention(name)) is not None:
            base = outside_bases[0]
            found = _found(name, "attribute", base, mention)
            return found, _Place(None, label, f"{base}.{name}")
        text = f"`{name}` is not defined by {where}, and this repository's code and documentation "
        text += f"never mention it. The class extends `{outside_bases[0]}`, a dependency whose "
        text += "code was not searched, so it may come from there."
        return NameFinding(name, "attribute", "outside", text, outside_bases[0]), None

    def _settled(
        self, place: _Place, name: str, owners: list[str]
    ) -> tuple[NameFinding | None, _Place | None] | None:
        """What the dependencies' own names say about ``place``'s attribute ``name``, which its
        class in the repository (if any) does not define: ``owners`` are the classes outside."""
        if self.dependencies is None:
            return None
        versions: list[str] = []
        sure = True
        for owner in owners:
            if not self.dependencies.holds(owner):
                standard = standard_names(owner)
                sure &= standard is not None and name not in standard
                continue
            answer, where = self.dependencies.attribute(owner, name)
            version = self.dependencies.version(owner)
            if answer == "found":
                mention = self._mention(name)
                text = "" if mention else self._elsewhere(name, where, version)
                after = _Place(None, f"{place.label}.{name}", f"{where}.{name}", place.guess)
                return NameFinding(name, "attribute", "found", text, where, mention, version), after
            sure &= answer == "absent"
            versions.append(version)
        if not sure or not versions:
            return None
        if place.guess:
            return None, None
        if place.node is not None and place.node.kind != "external":
            text = f"`{name}` is not an attribute, method or decorator of `{place.node.id}` "
            text += f"({place.node.location}): neither the class nor its base classes, those in "
            text += f"{' and '.join(dict.fromkeys(versions))} included, define it."
        else:
            text = f"`{name}` is not an attribute or method of `{owners[0]}` ({versions[0]}): "
            text += "neither the class nor its base classes define it."
        return NameFinding(name, "attribute", "absent", text), None

    @staticmethod
    def _elsewhere(name: str, where: str, version: str) -> str:
        return (
            f"`{name}` exists: `{where}` ({version}) defines it. Only its name is known here; its "
            "code is not indexed."
        )

    def _family(self, node: Node, outside: list[str]) -> Iterator[Node]:
        """The class and its bases in the repository; bases outside it go into ``outside``."""
        seen, queue = set(), [node]
        while queue:
            cls = queue.pop(0)
            if cls.id in seen:
                continue
            seen.add(cls.id)
            if not self._only(cls):
                outside.append(f"another definition of {cls.id}")
            yield cls
            edges = list(self.store.out_edges(cls.id, ["INHERITS"]))
            tree = self._definition(cls)
            written = len(tree.bases) if isinstance(tree, ast.ClassDef) else len(edges) + 1
            if written > len(edges):  # a base the graph could not resolve
                outside.append("a base class that could not be resolved")
            for edge in edges:
                base = self.store.node(edge.target)
                if base is None or base.kind == "external":
                    outside.append(edge.target)
                else:
                    queue.append(base)

    def _bases(self, node: Node) -> list[Node | None]:
        return [self.store.node(e.target) for e in self.store.out_edges(node.id, ["INHERITS"])]

    # --- parameters ----------------------------------------------------------------------

    def _parameter(self, place: _Place, name: str) -> NameFinding | None:
        found = self._signature(place)
        if isinstance(found, str):
            settled = self._dependency_parameter(place, found, name)
            if settled is not None:
                return settled if settled.verdict == "found" or not place.guess else None
            text = f"`{name}` could not be checked as a parameter of `{place.label}`: its "
            text += f"parameters are defined in `{found}`, a dependency whose code was not "
            text += "searched. This does not show that the parameter is missing."
            return NameFinding(name, "parameter", "outside", text, found)
        if found is None:
            return None
        node, names, extra = found
        if name in names:
            return _found(name, "parameter")
        where = f"`{place.node.id if place.node else place.label}` ({node.file_path}:"
        where += f"{node.start_line})"
        listed = ", ".join(names[:MAX_LISTED]) or "none"
        text = f"`{name}` is not a parameter of {where}. Its parameters are: {listed}."
        if extra:
            text += f" It also takes any other keyword as `**{extra}`, so `{name}` is accepted "
            text += "there and handled as that code handles extra keywords."
            return NameFinding(name, "parameter", "open", text)
        text += f" It takes no others, so a call with `{name}` raises a `TypeError`."
        return NameFinding(name, "parameter", "absent", text)

    def _dependency_parameter(self, place: _Place, asked: str, name: str) -> NameFinding | None:
        if self.dependencies is None or not self.dependencies.holds(asked):
            return None
        found = self.dependencies.signature(asked)
        if found is None:
            return None
        where, names, extra, raises = found
        where = where.removesuffix(".__init__")
        version = self.dependencies.version(where)
        if name in names:
            text = self._elsewhere(name, where, version)
            return NameFinding(name, "parameter", "found", text, where, defined_by=version)
        listed = ", ".join(names[:MAX_LISTED]) or "none"
        if not raises:
            text = f"`{name}` is not a key of `{where}` ({version}). Its keys are: {listed}."
            return NameFinding(name, "key", "absent", text)
        text = (
            f"`{name}` is not a parameter of `{where}` ({version}). Its parameters are: {listed}."
        )
        if extra:
            text += f" It also takes any other keyword as `**{extra}`."
            return NameFinding(name, "parameter", "open", text)
        text += f" It takes no others, so a call with `{name}` raises a `TypeError`."
        return NameFinding(name, "parameter", "absent", text)

    def _signature(self, place: _Place) -> tuple[Node, list[str], str | None] | str | None:
        """(where it is defined, the parameter names, the name of ``**kwargs``), or the
        dependency that defines it, or None when the name is not callable."""
        node = place.node
        if node is None or node.kind == "external":
            return place.outside or place.label
        if node.kind in ("function", "method"):
            tree = self._definition(node)
            if not isinstance(tree, ast.FunctionDef | ast.AsyncFunctionDef):
                return None
            if not self._only(node):
                return f"another definition of {node.id}"
            if any(_last(d) not in PLAIN_DECORATORS for d in tree.decorator_list):
                return f"the decorators of {node.id}"
            return node, *_parameters(tree, method=node.kind == "method")
        if node.kind != "class":
            return None
        outside: list[str] = []
        fields: list[str] = []
        for cls in self._family(node, outside):
            tree = self._definition(cls)
            if not isinstance(tree, ast.ClassDef):
                return None
            for item in tree.body:
                if isinstance(item, ast.FunctionDef) and item.name == "__init__":
                    owner = self.store.node(f"{cls.id}.__init__") or cls
                    names, extra = _parameters(item, method=True)
                    return owner, [*names, *fields], extra
            fields += [
                item.target.id
                for item in tree.body
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)
            ]
            if outside:
                if any(b is not None and b.kind != "external" for b in self._bases(cls)):
                    return f"the bases of {cls.id}"  # which __init__ comes first is not followed
                break
        if outside:
            # Declared fields are parameters of a model or dataclass; the rest is unknown.
            return outside[0] if not fields else (node, fields, f"keywords of {outside[0]}")
        return node, fields, None

    def _key(self, place: _Place, argument: str, key: str) -> NameFinding | None:
        """A key of a dict given to an argument whose type is a ``TypedDict`` in the repo."""
        if place.node is None or place.node.kind == "external":
            return None
        node: Node | None = place.node
        if node.kind == "class":
            node = self.store.node(f"{node.id}.__init__")
        tree = self._definition(node) if node is not None else None
        if node is None or not isinstance(tree, ast.FunctionDef | ast.AsyncFunctionDef):
            return None
        every = [*tree.args.posonlyargs, *tree.args.args, *tree.args.kwonlyargs]
        annotation = next((a.annotation for a in every if a.arg == argument), None)
        for part in ast.walk(annotation) if annotation is not None else ():
            if not isinstance(part, ast.Name):
                continue
            found = self.resolver.resolve(f"{node.module}.{part.id}").top
            if found is None or found.node.kind != "class":
                continue
            outside: list[str] = []
            keys: list[str] = []
            for cls in self._family(found.node, outside):
                declared = self._definition(cls)
                if isinstance(declared, ast.ClassDef):
                    keys += [n for n in _class_names(declared) if n not in keys]
            if not outside or any(not o.endswith(".TypedDict") for o in outside):
                continue
            if key in keys:
                return _found(key, "key")
            text = f"`{key}` is not a key of `{found.node.id}` ({found.node.location}), the type "
            text += f"of `{argument}`. Its keys are: {', '.join(keys[:MAX_LISTED])}."
            return NameFinding(key, "key", "absent", text)
        return None

    # --- reading the source --------------------------------------------------------------

    def _tree(self, path: str) -> ast.Module | None:
        if path not in self._trees:
            assert self.chunks.repo_root is not None
            try:
                source = (self.chunks.repo_root / path).read_text(encoding="utf-8")
                self._trees[path] = ast.parse(source)
            except (OSError, SyntaxError):
                self._trees[path] = None
        return self._trees[path]

    def _definition(self, node: Node) -> Definition | None:
        tree = self._tree(node.file_path) if node.file_path else None
        if tree is None or node.start_line is None or node.end_line is None:
            return None
        inside = [
            d
            for d in ast.walk(tree)
            if isinstance(d, Definition)
            and d.name == node.name
            and node.start_line <= d.lineno <= node.end_line
        ]
        return min(inside, key=lambda d: d.lineno, default=None)

    def _only(self, node: Node) -> bool:
        """Whether the node is the one definition of its name: not repeated (overloads), and not
        inside an ``if`` or ``try`` of its module, where another may be used instead."""
        if "@" in node.id or self.store.node(f"{node.id}@2") is not None:
            return False
        tree = self._tree(node.file_path) if node.file_path else None
        if tree is None or node.id != f"{node.module}.{node.name}":
            return tree is not None
        return any(isinstance(d, Definition) and d.name == node.name for d in tree.body)

    def _module_names(self, node: Node) -> tuple[set[str], str | None]:
        """What a module binds at its top level, its submodules, and a dependency it imports
        everything from."""
        names = {
            n.id.removeprefix(f"{node.id}.").split(".")[0]
            for n in self.store.nodes("module")
            if n.id.startswith(f"{node.id}.")
        }
        star = None
        tree = self._tree(node.file_path) if node.file_path else None
        queue: list[ast.AST] = [tree] if tree is not None else []
        while queue:
            for item in ast.iter_child_nodes(queue.pop()):
                if isinstance(item, Definition):
                    names.add(item.name)
                elif isinstance(item, ast.Import | ast.ImportFrom):
                    for alias in item.names:
                        if alias.name == "*":
                            star = getattr(item, "module", None) or "another module"
                        names.add(alias.asname or alias.name.split(".")[0])
                elif isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store):
                    names.add(item.id)
                else:
                    queue.append(item)
        if "__getattr__" in names:
            star = star or f"{node.id}.__getattr__"
        return names, star

    def _variables(self) -> dict[str, Node]:
        """What the repository's examples bind a name to: ``app`` to its class, read through the
        imports of the file that binds it."""
        if self._bound is None:
            seen: dict[str, Counter[str]] = defaultdict(Counter)
            for chunk in self.chunks.all():
                if chunk.source_kind != "example" or chunk.module is None:
                    continue
                imported = self._bindings(chunk.module)
                for pattern in (_ASSIGNED, _ANNOTATED):
                    for name, cls in pattern.findall(chunk.source):
                        seen[name][imported.get(cls, "")] += 1
            self._bound = {}
            for name, classes in seen.items():
                target, count = classes.most_common(1)[0]
                node = self.store.node(target) if target else None
                if count < BOUND_AT_LEAST or count < BOUND_SHARE * classes.total() or node is None:
                    continue
                if (node.kind == "external" and not node.stdlib) or (
                    node.kind == "class" and _library(node)
                ):
                    self._bound[name] = node
        return self._bound

    def _mention(self, name: str) -> str | None:
        """Where the repository writes ``.name``, `` `name`` or a list entry ``- name``, as
        "documentation (path:line)"; None when nowhere. Not for an argument: its name elsewhere
        says nothing about this call."""
        word = re.escape(name)
        pattern = re.compile(rf"[.`]{word}\b|^\s*- {word}$", re.MULTILINE)
        found: dict[str, str] = {}
        for chunk in self.chunks.all():
            kind = str(chunk.source_kind)
            if kind in found or kind not in MENTIONED_IN or name not in chunk.source:
                continue
            if (match := pattern.search(chunk.source)) is not None:
                place = chunk.file_path
                if chunk.kind in (
                    "function",
                    "method",
                    "doc_section",
                ):  # verbatim, unlike skeletons
                    before = chunk.source.count("\n", 0, match.end())
                    place += f":{chunk.start_line + before}"
                found[kind] = f"{MENTIONED_IN[kind]} ({place})"
        return next((found[k] for k in MENTIONED_IN if k in found), None)


def _library(node: Node) -> bool:
    return node.source_kind == "library"


def _place(node: Node, label: str) -> _Place:
    return _Place(node, label, node.id if node.kind == "external" else None)


def _callable_place(node: Node, label: str) -> _Place | None:
    known = node.kind == "external" or (_library(node) and node.kind in ("class", "function"))
    return _place(node, label) if known else None


def _found(
    name: str,
    role: Literal["parameter", "key", "attribute", "import"],
    dependency: str | None = None,
    mention: str | None = None,
) -> NameFinding:
    return NameFinding(name, role, "found", "", dependency, mention)


def _last(decorator: ast.expr) -> str:
    if isinstance(decorator, ast.Call):
        decorator = decorator.func
    return decorator.attr if isinstance(decorator, ast.Attribute) else ast.unparse(decorator)


def _parameters(
    tree: ast.FunctionDef | ast.AsyncFunctionDef, *, method: bool
) -> tuple[list[str], str | None]:
    a = tree.args
    names = [arg.arg for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs)]
    if method and names and names[0] in ("self", "cls"):
        names = names[1:]
    return names, a.kwarg.arg if a.kwarg else None


def _class_names(tree: ast.ClassDef) -> list[str]:
    """What a class body defines, and what its methods set on ``self``."""
    names: dict[str, None] = {}
    for item in tree.body:
        if isinstance(item, Definition):
            names[item.name] = None
        elif isinstance(item, ast.Assign | ast.AnnAssign):
            targets = item.targets if isinstance(item, ast.Assign) else [item.target]
            names.update({t.id: None for t in targets if isinstance(t, ast.Name)})
    for item in ast.walk(tree):
        if (
            isinstance(item, ast.Attribute)
            and isinstance(item.ctx, ast.Store)
            and isinstance(item.value, ast.Name)
            and item.value.id == "self"
        ):
            names[item.attr] = None
    return list(names)


def _calls(question: str) -> tuple[list[_Call], str]:
    """The calls a question writes, and the question with them blanked out."""
    calls: list[_Call] = []
    rest = question
    for match in _CALL.finditer(question):
        end = _closing(question, match.end() - 1)
        if end is None or rest[match.start()] == "\0":
            continue
        text = question[match.start(1) : end + 1]
        try:
            tree = ast.parse(text, mode="eval")
        except SyntaxError:
            inside = question[match.end() : end]
            calls.append(_Call(match.group(1), tuple(_ARGUMENT.findall(inside)), ()))
        else:
            for call in ast.walk(tree):
                if isinstance(call, ast.Call):
                    calls.append(_read(call))
        rest = rest[: match.start()] + "\0" * (end + 1 - match.start()) + rest[end + 1 :]
    return calls, rest


def _read(call: ast.Call) -> _Call:
    keys = [
        (k.arg, tuple(x.value for x in k.value.keys if isinstance(x, ast.Constant)))
        for k in call.keywords
        if k.arg is not None and isinstance(k.value, ast.Dict)
    ]
    return _Call(
        ast.unparse(call.func),
        tuple(k.arg for k in call.keywords if k.arg is not None),
        tuple((a, tuple(k for k in ks if isinstance(k, str))) for a, ks in keys),
    )


def _closing(text: str, start: int) -> int | None:
    """The index of the bracket that closes the one at ``start``."""
    depth, quote = 0, ""
    for i in range(start, len(text)):
        c = text[i]
        if quote:
            quote = "" if c == quote else quote
        elif c in "\"'":
            quote = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                return i
    return None
