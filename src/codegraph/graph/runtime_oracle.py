"""Ask the running code what the graph's names are. Standard library only.

Run by ``codegraph.graph.runtime_check`` in a throwaway uv environment that has
FastAPI's own dependencies but not FastAPI, with the cloned repo first on
``sys.path``. Usage::

    python runtime_oracle.py REPO_ROOT REQUEST.json RESULT.json

The request lists classes (``{"id", "module", "qualname"}``), names to
canonicalize (graph targets: in-repo IDs or External import paths) and imports
(``{"key", "module", "name"}``, plus ``defined_in`` and ``variable`` when the
graph says the name is a variable of that module). The result gives, as
canonical ``module.qualname`` strings (``module:NAME`` for a module, ``None``
for a value that is neither): each class's own name and its bases as written
(``__orig_bases__`` when present, builtins left out), each name's object, each
import's object (and, for a variable, whether the graph's module holds that
very object), plus errors and the versions of the dependencies installed.
"""

import importlib
import importlib.metadata
import json
import sys
import types
import typing
from typing import Any


def canonical(obj: Any) -> str | None:
    if isinstance(obj, types.ModuleType):
        return f"module:{obj.__name__}"
    module = getattr(obj, "__module__", None)
    qualname = getattr(obj, "__qualname__", None)
    if isinstance(module, str) and isinstance(qualname, str):
        return f"{module}.{qualname}"
    return None


def written_bases(cls: type) -> list[str | None]:
    """The bases as written (``__orig_bases__`` keeps ``TypedDict`` and ``Generic[T]``,
    which ``__bases__`` replaces), as canonical names, builtins left out."""
    bases = cls.__dict__.get("__orig_bases__", cls.__bases__)
    out = []
    for base in bases:
        base = typing.get_origin(base) or base
        if getattr(base, "__module__", "") != "builtins":
            out.append(canonical(base))
    return out


def resolve(dotted: str) -> Any:
    """Import the longest module prefix of ``dotted``, then get the rest as attributes."""
    parts = dotted.split(".")
    for cut in range(len(parts), 0, -1):
        try:
            obj = importlib.import_module(".".join(parts[:cut]))
        except ImportError:
            continue
        for attr in parts[cut:]:
            obj = getattr(obj, attr.split("@", 1)[0])
        return obj
    raise ImportError(f"no importable prefix of {dotted}")


def main(repo_root: str, request_path: str, result_path: str) -> None:
    sys.path.insert(0, repo_root)
    with open(request_path, encoding="utf-8") as handle:
        request = json.load(handle)
    result: dict[str, Any] = {"bases": {}, "names": {}, "imports": {}, "errors": {}}
    for item in request["classes"]:
        try:
            cls = resolve(f"{item['module']}.{item['qualname']}")
            result["bases"][item["id"]] = {"class": canonical(cls), "bases": written_bases(cls)}
        except Exception as err:  # every failure is reported, not raised
            result["errors"][item["id"]] = f"{type(err).__name__}: {err}"
    for name in request["names"]:
        try:
            result["names"][name] = canonical(resolve(name))
        except Exception as err:
            result["errors"][name] = f"{type(err).__name__}: {err}"
    for item in request["imports"]:
        try:
            module = importlib.import_module(item["module"])
            if item["name"] is None:
                obj = module
            elif hasattr(module, item["name"]):
                obj = getattr(module, item["name"])
            else:
                obj = importlib.import_module(f"{item['module']}.{item['name']}")
            found: dict[str, Any] = {"object": canonical(obj)}
            if item.get("defined_in"):
                # a variable or alias: is it that module's own attribute of that name?
                owner = importlib.import_module(item["defined_in"])
                found["same_object"] = getattr(owner, item["variable"], object()) is obj
            result["imports"][item["key"]] = found
        except Exception as err:
            result["errors"][item["key"]] = f"{type(err).__name__}: {err}"
    result["versions"] = {
        name: importlib.metadata.version(name) for name in request.get("packages", [])
    }
    result["python"] = sys.version.split()[0]
    with open(result_path, "w", encoding="utf-8") as out:
        json.dump(result, out, indent=1, sort_keys=True)


if __name__ == "__main__":
    main(*sys.argv[1:4])
