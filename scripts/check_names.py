"""Ask the name lookup (R2) about everything the pinned FastAPI really has. Free.

    uv run python scripts/check_names.py [--part K --of N]

The pinned clone is imported beside this environment's Starlette and Pydantic, and every
parameter, attribute, model field and exported name it holds is asked about as a question
writes it: ``fastapi.APIRouter(prefix=1)``, ``request.is_disconnected``, ``Depends(use_cache=1)``.
All of them exist, so one ``absent`` is a false denial and fails the check. Parts can run side
by side.
"""

import argparse
import functools
import importlib
import inspect
import pkgutil
import sys
from collections import Counter
from collections.abc import Iterator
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--part", type=int, default=0)
    parser.add_argument("--of", type=int, default=1)
    args = parser.parse_args()
    settings = get_settings()
    toolkit = GraphToolkit.from_settings(settings, search=False)
    root = IndexTarget.evaluation(settings).source_root
    if root is None:
        parser.error("the pinned clone is missing: uv run codegraph repo clone")
    lookup = NameLookup(toolkit.store, toolkit.chunks)
    lookup._mentioned = functools.cache(lookup._mentioned)  # type: ignore[method-assign]
    sys.path.insert(0, str(root))
    asked = sorted(questions())[args.part :: args.of]
    verdicts: Counter[str] = Counter()
    denied = []
    for question in asked:
        findings = lookup.check(question)
        verdicts.update(f.verdict for f in findings)
        denied += [(question, f.text) for f in findings if f.verdict == "absent"]
    print(f"{len(asked)} real names asked; verdicts {dict(verdicts)}; false denials {len(denied)}")
    for question, text in denied[:20]:
        print(f"  {question}\n    {text}")
    return 1 if denied else 0


if __name__ == "__main__":
    raise SystemExit(main())
