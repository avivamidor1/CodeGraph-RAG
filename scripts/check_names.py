"""Ask the name lookup (R2) about everything that really exists. Free.

    uv run --with starlette==1.7.0 python scripts/check_names.py [--dependencies] [--part K --of N]

The pinned clone is imported beside the Starlette and Pydantic that its ``uv.lock`` names (the
script stops at any other version), and every parameter, attribute, model field and exported name
it holds is asked about as a question writes it: ``fastapi.APIRouter(prefix=1)``,
``request.is_disconnected``, ``Depends(use_cache=1)``. With ``--dependencies``, the public names
of Starlette and Pydantic themselves: ``SessionMiddleware(secret_key=1)``. All of them exist, so
one ``absent`` is a false denial and fails the check. ``silent`` counts the names about which the
lookup says nothing: nothing then stops a refusal from denying them. Parts can run side by side.
"""

import argparse
import functools
import importlib
import inspect
import pkgutil
import sys
from collections import Counter
from collections.abc import Iterator
from importlib.metadata import version
from typing import Any

from codegraph.config import get_settings
from codegraph.graph.names import NameLookup
from codegraph.graph.tools import GraphToolkit
from codegraph.target import IndexTarget

PACKAGES = ("fastapi", "starlette", "pydantic")
PUBLIC = ("fastapi", "fastapi.responses", "fastapi.security", "fastapi.sse", "pydantic")


def keywords(obj: Any, skip: int = 0) -> list[str]:
    try:
        parameters = list(inspect.signature(obj).parameters.values())[skip:]
    except (TypeError, ValueError):
        return []
    return [p.name for p in parameters if p.kind in (p.KEYWORD_ONLY, p.POSITIONAL_OR_KEYWORD)]


def of_class(path: str, cls: type) -> Iterator[str]:
    for name in dir(cls):
        if name.startswith("__"):
            continue
        yield f"What is {path}.{name}?"
        if inspect.isfunction(method := getattr(cls, name, None)):
            yield from (f"What does {path}.{name}({k}=1) do?" for k in keywords(method, 1))
    fields = {} if path.endswith("BaseModel") else getattr(cls, "model_fields", {})
    yield from (f"What does {path}({name}=1) do?" for name in fields)


def questions() -> set[str]:
    import fastapi

    asked: set[str] = set()
    modules = [fastapi]
    for found in pkgutil.walk_packages(fastapi.__path__, "fastapi."):
        if "__main__" in found.name or "cli" in found.name:
            continue
        try:
            modules.append(importlib.import_module(found.name))
        except Exception as err:
            print(f"skipped {found.name}: {err}", file=sys.stderr)
    for module in modules:
        for name, obj in vars(module).items():
            owner = (getattr(obj, "__module__", None) or "").split(".")[0]
            if name.startswith("_") or inspect.ismodule(obj) or owner not in PACKAGES:
                continue
            path = f"{module.__name__}.{name}"
            asked.add(f"What is {path}?")
            if callable(obj):
                asked |= {f"What does {path}({k}=1) do?" for k in keywords(obj)}
            if inspect.isclass(obj):
                asked |= set(of_class(path, obj))
    variables = {
        "app": fastapi.FastAPI(),
        "router": fastapi.APIRouter(),
        "request": fastapi.Request({"type": "http", "headers": [], "method": "GET", "path": "/"}),
        "response": fastapi.Response(),
        "background_tasks": fastapi.BackgroundTasks(),
    }
    for name, obj in variables.items():  # what __init__ sets counts too
        asked |= {f"What is {name}.{a}?" for a in dir(obj) if not a.startswith("__")}
        asked |= set(of_class(name, type(obj)))
    asked |= set(of_class("websocket", fastapi.WebSocket))
    for package in PUBLIC:
        module = importlib.import_module(package)
        for name in dir(module):
            if not name.startswith("_") and callable(obj := getattr(module, name, None)):
                asked |= {f"What does {name}({k}=1) do?" for k in keywords(obj)}
    config = importlib.import_module("pydantic").ConfigDict
    return asked | {f"What does ConfigDict({k}=1) do?" for k in config.__annotations__}


def dependency_questions() -> set[str]:
    """The public classes and functions of Starlette and Pydantic, with their public parameters,
    attributes and method parameters. Pydantic's v1 copy and private modules are left out."""
    asked: set[str] = set()
    for package in ("starlette", "pydantic"):
        root = importlib.import_module(package)
        modules = [root]
        for found in pkgutil.walk_packages(root.__path__, f"{package}."):
            parts = found.name.split(".")
            if any(p.startswith("_") for p in parts) or parts[1] in ("v1", "deprecated", "mypy"):
                continue
            try:
                modules.append(importlib.import_module(found.name))
            except Exception as err:
                print(f"skipped {found.name}: {err}", file=sys.stderr)
        for module in modules:
            for name in getattr(module, "__all__", None) or [
                n for n in vars(module) if not n.startswith("_")
            ]:
                obj = getattr(module, name, None)
                owner = getattr(obj, "__module__", None) or ""
                if inspect.ismodule(obj) or not callable(obj) or not owner.startswith(package):
                    continue
                asked.add(f"What does {name}() do?")
                asked |= {f"What does {name}({k}=1) do?" for k in _public(keywords(obj))}
                if not inspect.isclass(obj):
                    continue
                for attribute in _public(vars(obj)):
                    asked.add(f"What does {name}.{attribute} do?")
                    if inspect.isfunction(method := getattr(obj, attribute, None)):
                        asked |= {
                            f"What does {name}.{attribute}({k}=1) do?"
                            for k in _public(keywords(method, 1))
                        }
    config = importlib.import_module("pydantic").ConfigDict
    return asked | {f"What does ConfigDict({k}=1) do?" for k in config.__annotations__}


def _public(names: Any) -> list[str]:
    return [n for n in names if not n.startswith("_")]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dependencies", action="store_true", help="their own public names")
    parser.add_argument("--part", type=int, default=0)
    parser.add_argument("--of", type=int, default=1)
    args = parser.parse_args()
    settings = get_settings()
    toolkit = GraphToolkit.from_settings(settings, search=False)
    root = IndexTarget.evaluation(settings).source_root
    if root is None:
        parser.error("the pinned clone is missing: uv run codegraph repo clone")
    lookup = NameLookup(toolkit.store, toolkit.chunks)
    lookup._mention = functools.cache(lookup._mention)  # type: ignore[method-assign]
    if toolkit.dependencies is None:
        parser.error("no dependency names: uv run codegraph graph dependencies")
    for name, wanted in toolkit.dependencies.packages.items():
        if version(name) != wanted:
            parser.error(f"{name} {version(name)} is installed and {wanted} is locked")
    lookup.dependencies = toolkit.dependencies
    sys.path.insert(0, str(root))
    every = dependency_questions() if args.dependencies else questions()
    asked = sorted(every)[args.part :: args.of]
    verdicts: Counter[str] = Counter()
    denied, silent = [], []
    for question in asked:
        findings = lookup.check(question)
        verdicts.update(f.verdict for f in findings)
        if not findings:
            silent.append(question)
        denied += [(question, f.text) for f in findings if f.verdict == "absent"]
    print(
        f"{len(asked)} real names asked; false denials {len(denied)}; silent {len(silent)}; "
        f"verdicts {dict(verdicts)}"
    )
    for question, text in denied[:20]:
        print(f"  {question}\n    {text}")
    for question in silent[:: max(1, len(silent) // 12)]:
        print(f"  silent: {question}")
    return 1 if denied else 0


if __name__ == "__main__":
    raise SystemExit(main())
