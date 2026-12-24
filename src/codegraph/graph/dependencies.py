"""The names that a repository's locked dependencies define (R2, docs/stages/retrieval-v2.md).

The repository's own code cannot show whether ``request.is_disconnected`` or ``@app.cron`` exists:
the class it would sit on extends Starlette's. This reads the exact versions and hashes from the
repository's ``uv.lock``, fetches those wheels, and keeps only their **names**: modules, classes
with their bases, attributes and fields, and the parameters of functions and methods. No code and
no documentation of a dependency is kept or indexed, so a name can be confirmed or ruled out, but
what it does cannot be said from here.

Everything is read with ``ast``; no dependency is imported or run. A name is ruled out only where
that is certain: when the whole chain of base classes is known, with no ``__getattr__`` and no
metaclass on the way, and when a signature has no ``**kwargs``. Anything else is *unknown*.
"""

import ast
import functools
import importlib
import json
import re
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, Literal

FORMAT = 1
Answer = Literal["found", "absent", "unknown"]
Definition = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
# Decorators that leave a function's parameters, or a class's names, as written.
PLAIN = frozenset(
    {"property", "staticmethod", "classmethod", "overload", "deprecated", "abstractmethod"}
    | {"contextmanager", "asynccontextmanager", "wraps", "final", "override", "cached_property"}
    | {"cache", "lru_cache", "dataclass", "dataclass_transform", "runtime_checkable", "setter"}
)
# Metaclasses that add nothing a lookup would miss.
PLAIN_METACLASSES = frozenset({"ABCMeta", "EnumMeta", "EnumType"})
# Bases that have no constructor of their own.
WITHOUT_ARGUMENTS = frozenset({"typing.Generic", "typing.Protocol", "abc.ABC", "builtins.object"})
# Written as a base class, but not a class: what the class really is.
SPECIAL_BASES = {
    "NamedTuple": frozenset(dir(tuple))
    | {"_asdict", "_make", "_replace", "_fields", "_field_defaults"},
    "TypedDict": frozenset(dir(dict)),
}


class LockError(RuntimeError):
    """The lock file does not name a package, or its wheel could not be fetched."""


def dependencies_path(graph_path: Path) -> Path:
    """Beside the code graph: ``fastapi-0124309.dependencies.json``."""
    return graph_path.with_name(graph_path.name.removesuffix("graph.json") + "dependencies.json")


# --- reading the packages ---------------------------------------------------------------------


def locked(lock: Path, packages: Sequence[str]) -> dict[str, tuple[str, tuple[str, ...]]]:
    """Each package's version and the hashes of its wheels, from a ``uv.lock``."""
    entries = {p["name"]: p for p in tomllib.loads(lock.read_text(encoding="utf-8"))["package"]}
    found = {}
    for name in packages:
        wheels = tuple(w["hash"] for w in entries.get(name, {}).get("wheels", ()))
        if not wheels:
            raise LockError(f"{lock} has no wheel of {name!r}")
        found[name] = (entries[name]["version"], wheels)
    return found


def build(lock: Path, packages: Sequence[str]) -> dict[str, Any]:
    """The names of ``packages`` at the versions ``lock`` pins, checked against its hashes."""
    pins = locked(lock, packages)
    with tempfile.TemporaryDirectory() as folder:
        wanted = Path(folder) / "requirements.txt"
        wanted.write_text(
            "".join(
                f"{name}=={version} {' '.join(f'--hash={h}' for h in hashes)}\n"
                for name, (version, hashes) in pins.items()
            ),
            encoding="utf-8",
        )
        target = Path(folder) / "packages"
        command = ["uv", "pip", "install", "--quiet", "--no-deps", "--require-hashes"]
        command += ["--only-binary", ":all:", "--target", str(target), "-r", str(wanted)]
        done = subprocess.run(command, capture_output=True, text=True, check=False)
        if done.returncode:
            raise LockError(done.stderr.strip())
        modules: dict[str, Any] = {}
        for name in packages:
            modules |= read_package(target / name.replace("-", "_"))
    versions = {name: version for name, (version, _) in pins.items()}
    return {"format": FORMAT, "packages": versions, "modules": modules}


def read_package(root: Path) -> dict[str, Any]:
    found = {}
    for path in sorted(root.rglob("*.py")):
        parts = path.relative_to(root.parent).with_suffix("").parts
        package = parts[-1] == "__init__"
        name = ".".join(parts[:-1] if package else parts)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found[name] = _module(name, package, tree)
    return found


def _module(name: str, package: bool, tree: ast.Module) -> dict[str, Any]:
    parent = name if package else name.rpartition(".")[0]
    defs: dict[str, Any] = {}
    imports: dict[str, str] = {}
    stars: list[str] = []
    others: set[str] = set()
    exported: list[str] | None = None
    for item in _statements(tree.body):
        if isinstance(item, Definition):
            entry = _class(item) if isinstance(item, ast.ClassDef) else _function(item)
            stub = "overload" in entry["decorators"]
            known = defs.get(item.name)
            if known is None or known.get("stub"):
                defs[item.name] = {**entry, "stub": stub, "direct": item in tree.body}
            elif not stub:  # defined twice: which one is in use is not known
                defs[item.name] = {**entry, "stub": False, "direct": False}
        elif isinstance(item, ast.ImportFrom):
            base = _absolute(parent, item.level, item.module)
            for alias in item.names:
                if alias.name == "*":
                    stars.append(base)
                else:
                    imports[alias.asname or alias.name] = f"{base}.{alias.name}"
        elif isinstance(item, ast.Import):
            for alias in item.names:
                top = alias.name.split(".")[0]
                imports[alias.asname or top] = alias.name if alias.asname else top
        else:
            bound = {
                n.id
                for n in ast.walk(item)
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
            }
            others |= bound
            if "__all__" in bound and isinstance(item, ast.Assign):
                exported = [
                    c.value
                    for c in ast.walk(item.value)
                    if isinstance(c, ast.Constant) and isinstance(c.value, str)
                ]
    for entry in defs.values():
        del entry["stub"]
    out = {"defs": defs, "imports": imports, "stars": stars, "names": sorted(others)}
    return out if exported is None else {**out, "all": exported}


def _statements(body: Sequence[ast.stmt]) -> Iterator[ast.stmt]:
    """A module's or class's statements, those inside ``if``, ``try`` and ``with`` included."""
    for item in body:
        if isinstance(item, ast.If | ast.Try | ast.With):
            for part in ("body", "orelse", "finalbody"):
                yield from _statements(getattr(item, part, ()))
            for handler in getattr(item, "handlers", ()):
                yield from _statements(handler.body)
        else:
            yield item


def _absolute(parent: str, level: int, module: str | None) -> str:
    if not level:
        return module or ""
    base = parent.split(".")[: len(parent.split(".")) - level + 1]
    return ".".join([*base, *([module] if module else [])])


def _last(expression: ast.expr) -> str:
    if isinstance(expression, ast.Call | ast.Subscript):
        inner = expression.func if isinstance(expression, ast.Call) else expression.value
        return _last(inner)
    return expression.attr if isinstance(expression, ast.Attribute) else ast.unparse(expression)


def _function(tree: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, Any]:
    a = tree.args
    return {
        "kind": "function",
        "parameters": [arg.arg for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs)],
        "extra": a.kwarg.arg if a.kwarg else None,
        "decorators": [_last(d) for d in tree.decorator_list],
    }


def _class(tree: ast.ClassDef) -> dict[str, Any]:
    names: dict[str, None] = {}
    fields: list[str] = []
    methods: dict[str, Any] = {}
    for item in _statements(tree.body):
        if isinstance(item, Definition):
            names[item.name] = None
            if not isinstance(item, ast.ClassDef):
                entry = _function(item)
                if "overload" not in entry["decorators"]:
                    methods[item.name] = {**entry, "direct": item.name not in methods}
        elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            names[item.target.id] = None
            if _last(item.annotation) != "ClassVar":
                fields.append(item.target.id)
        elif isinstance(item, ast.Assign):
            names.update({n.id: None for t in item.targets for n in ast.walk(t) if _stored(n)})
    for part in ast.walk(tree):
        if (
            isinstance(part, ast.Attribute)
            and isinstance(part.ctx, ast.Store)
            and isinstance(part.value, ast.Name)
            and part.value.id in ("self", "cls")
        ):
            names[part.attr] = None
    return {
        "kind": "class",
        "bases": [ast.unparse(b.value if isinstance(b, ast.Subscript) else b) for b in tree.bases],
        "metaclass": next((_last(k.value) for k in tree.keywords if k.arg == "metaclass"), None),
        "names": list(names),
        "fields": fields,
        "methods": methods,
        "decorators": [_last(d) for d in tree.decorator_list],
    }


def _stored(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)


# --- asking -----------------------------------------------------------------------------------


class DependencyNames:
    """What ``build`` kept, asked by dotted name."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.packages: dict[str, str] = data["packages"]
        self.modules: dict[str, Any] = data["modules"]
        self._public: tuple[dict[str, set[str]], ...] | None = None

    @classmethod
    def load(cls, path: Path) -> "DependencyNames | None":
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(data) if data.get("format") == FORMAT else None

    def holds(self, dotted: str) -> bool:
        return dotted.split(".")[0].replace("_", "-") in self.packages or (
            dotted.split(".")[0] in self.packages
        )

    def version(self, dotted: str) -> str:
        """``Starlette 1.7.0`` for anything in Starlette."""
        top = dotted.split(".")[0]
        name = top if top in self.packages else top.replace("_", "-")
        return f"{name.capitalize()} {self.packages[name]}"

    def resolve(self, dotted: str, seen: frozenset[str] = frozenset()) -> str | None:
        """Where ``dotted`` is really defined (``pydantic.BaseModel`` is
        ``pydantic.main.BaseModel``), read through imports; None when it is not found."""
        if dotted in seen:
            return None
        if dotted in self.modules:
            return dotted
        owner, _, name = dotted.rpartition(".")
        module = self.modules.get(owner)
        if module is None:
            parent = self.resolve(owner, seen | {dotted}) if owner else None
            if parent is None or parent == owner:
                return None
            return self.resolve(f"{parent}.{name}", seen | {dotted})
        if name in module["defs"] or name in module["names"]:
            return dotted
        if name in module["imports"]:
            target = module["imports"][name]
            return self.resolve(target, seen | {dotted}) if self.holds(target) else target
        for star in module["stars"]:
            exported = self.modules.get(star, {}).get("all")
            if exported is None or name in exported:
                found = self.resolve(f"{star}.{name}", seen | {dotted})
                if found is not None:
                    return found
        return None

    def definition(self, dotted: str) -> tuple[str, dict[str, Any]] | None:
        """The class or function ``dotted`` leads to, with its own dotted name."""
        found = self.resolve(dotted)
        if found is None:
            return None
        owner, _, name = found.rpartition(".")
        entry = self.modules.get(owner, {}).get("defs", {}).get(name)
        return None if entry is None else (found, entry)

    def public(self, name: str) -> str | None:
        """The public class or function that a bare name means: what a package itself exports,
        else the only one in its public modules (an old copy such as ``pydantic.v1`` last)."""
        if self._public is None:
            self._public = ({}, {}, {})
            for module, entry in self.modules.items():
                parts = module.split(".")
                if any(part.startswith("_") for part in parts):
                    continue
                old = any(re.fullmatch(r"v\d+", part) for part in parts)
                rank = 0 if len(parts) == 1 else 2 if old else 1
                exported = entry["imports"] if rank == 0 else ()
                for n in (*entry["defs"], *entry.get("all", ()), *exported):
                    if not n.startswith("_") and (d := self.definition(f"{module}.{n}")):
                        self._public[rank].setdefault(n, set()).add(d[0])
        for names in self._public:
            if name in names:
                return next(iter(names[name])) if len(names[name]) == 1 else None
        return None

    # --- classes ---------------------------------------------------------------------------

    def family(self, dotted: str) -> tuple[list[tuple[str, dict[str, Any]]], list[set[str]], bool]:
        """A class and its bases here, the names of its standard-library bases, and whether
        that is all there is to know."""
        classes: list[tuple[str, dict[str, Any]]] = []
        outside: list[set[str]] = []
        complete, seen, queue = True, set(), [dotted]
        while queue:
            asked = queue.pop(0)
            found = self.definition(asked) if self.holds(asked) else None
            if found is None:
                names = standard_names(asked)
                complete &= names is not None
                outside.append(names or set())
                continue
            where, entry = found
            if where in seen or entry["kind"] != "class":
                complete &= entry["kind"] == "class"
                continue
            seen.add(where)
            classes.append(found)
            complete &= (
                entry["direct"]
                and entry["metaclass"] in {None, *PLAIN_METACLASSES}
                and "__getattr__" not in entry["names"]
                and "__getattribute__" not in entry["names"]
                and set(entry["decorators"]) <= PLAIN
            )
            module = where.rpartition(".")[0]
            queue += [self._written(module, base) for base in entry["bases"]]
        return classes, outside, complete

    def _written(self, module: str, name: str) -> str:
        """A base class as its module writes it, as a dotted name."""
        head, _, rest = name.partition(".")
        target = self.resolve(f"{module}.{head}") or f"builtins.{head}"
        return f"{target}.{rest}" if rest else target

    def attribute(self, dotted: str, name: str) -> tuple[Answer, str]:
        """Whether a class has ``name``, and the class that defines it."""
        classes, outside, complete = self.family(dotted)
        for where, entry in classes:
            if name in entry["names"]:
                return "found", where
        if any(name in names for names in outside):
            return "found", dotted
        return ("absent" if complete and classes else "unknown"), dotted

    # --- parameters --------------------------------------------------------------------------

    def signature(self, dotted: str) -> tuple[str, list[str], str | None, bool] | None:
        """(where it is defined, the parameters, the name of ``**kwargs``, whether an unknown
        keyword raises) of a function, a method or a class's constructor; None when unknown."""
        found = self.definition(dotted)
        if found is None:
            owner, _, name = dotted.rpartition(".")
            for where, entry in self.family(owner)[0] if owner else ():
                if name in entry["methods"]:
                    return self._call(f"{where}.{name}", entry["methods"][name], method=True)
                if name in entry["names"]:
                    return None
            return None
        where, entry = found
        if entry["kind"] == "function":
            return self._call(where, entry, method=False)
        classes, _, complete = self.family(where)
        if any("TypedDict" in base for _, e in classes for base in e["bases"]):
            keys = list(dict.fromkeys(f for _, e in classes for f in e["fields"]))
            return where, keys, None, False
        fields = list(dict.fromkeys(f for _, e in reversed(classes) for f in e["fields"]))
        generated = "dataclass" in entry["decorators"] or "NamedTuple" in entry["bases"]
        if generated and "__init__" not in entry["methods"]:
            return (where, fields, None, True) if complete else None
        return self._constructor(where)

    def _constructor(self, where: str) -> tuple[str, list[str], str | None, bool] | None:
        """The ``__init__`` that a class uses, its bases in the order written; None as soon as
        one that comes first is not known."""
        found = self.definition(where) if self.holds(where) else None
        if found is None or found[1]["kind"] != "class":
            return None
        where, entry = found
        if not entry["direct"] or "__new__" in entry["methods"] or entry["metaclass"]:
            return None
        if "__init__" in entry["methods"]:
            return self._call(f"{where}.__init__", entry["methods"]["__init__"], method=True)
        for base in entry["bases"]:
            asked = self._written(where.rpartition(".")[0], base)
            if asked not in WITHOUT_ARGUMENTS:
                return self._constructor(asked)
        return None

    def _call(
        self, where: str, entry: dict[str, Any], *, method: bool
    ) -> tuple[str, list[str], str | None, bool] | None:
        if not entry["direct"] or not set(entry["decorators"]) <= PLAIN:
            return None
        names = entry["parameters"]
        if method and names and "staticmethod" not in entry["decorators"]:
            names = names[1:]
        return where, names, entry["extra"], True


@functools.cache
def standard_names(dotted: str) -> frozenset[str] | None:
    """What a class of Python's standard library has; None for anything else."""
    module, _, name = dotted.rpartition(".")
    if not re.fullmatch(r"[\w.]+", dotted) or module.split(".")[0] not in sys.stdlib_module_names:
        return None
    if name in SPECIAL_BASES:
        return SPECIAL_BASES[name]
    try:
        found = getattr(importlib.import_module(module), name)
    except (ImportError, AttributeError):
        return None
    known = isinstance(found, type) or isinstance(getattr(found, "__origin__", None), type)
    return frozenset(dir(found)) if known else None
