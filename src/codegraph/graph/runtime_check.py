"""Check every INHERITS edge and resolved import in library code against the running code.

The pinned FastAPI is imported in a throwaway uv environment that holds only its
own dependencies (from the repo's ``pyproject.toml``), with the cloned repo first
on ``sys.path``; ``runtime_oracle.py`` reports each library class's
``__bases__`` and each imported name's object, as ``module.qualname``. The graph's
targets are put through the same function, so a re-export (``pydantic.BaseModel``
is ``pydantic.main.BaseModel``) compares equal to its definition.

This covers the whole population of the two edge types in library code, not a
sample. Not compared: classes defined inside functions (not reachable by
import), imports under ``TYPE_CHECKING`` (not run), imports whose module is not
installed (the guarded optional ones), and imports of values that are neither a
module, a class nor a function (variables: the graph points at their module).
Names that are defined twice resolve to the same ``module.qualname`` either way,
so this check cannot tell which of two same-named definitions the graph chose.
"""

import json
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from codegraph.graph.build import GraphBuild
from codegraph.graph.imports import ImportRecord, import_target

ORACLE = Path(__file__).with_name("runtime_oracle.py")
TIMEOUT_S = 600


@dataclass
class RuntimeReport:
    classes: int = 0
    classes_compared: int = 0
    bases_agree: int = 0
    bases_disagree: list[dict[str, Any]] = field(default_factory=list)
    imports: int = 0
    imports_compared: int = 0
    imports_agree: int = 0
    imports_disagree: list[dict[str, Any]] = field(default_factory=list)
    not_compared: dict[str, int] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    versions: dict[str, str] = field(default_factory=dict)
    python: str = ""

    def to_json(self) -> dict[str, Any]:
        return dict(vars(self))


def dependencies(repo_root: Path) -> list[str]:
    """The target repo's own runtime dependencies, as written in its pyproject.toml."""
    data = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    return list(data["project"]["dependencies"])


def build_request(build: GraphBuild) -> tuple[dict[str, Any], dict[str, Any]]:
    """The oracle's request, and what the graph says for each item."""
    store, scopes = build.store, build.definitions.scopes
    classes, expected_bases = [], {}
    names: set[str] = set()
    for node in store.nodes(kind="class"):
        if node.source_kind != "library" or "<locals>" in node.id or node.module is None:
            continue
        classes.append(
            {"id": node.id, "module": node.module, "qualname": node.id[len(node.module) + 1 :]}
        )
        unresolved = [b for b in build.calls.unresolved_bases if b.class_id == node.id]
        bases = build.references.bases.get(node.id, [])
        expected_bases[node.id] = {"bases": bases, "unresolved": [b.base for b in unresolved]}
        names.update(bases)
    imports, expected_imports = [], {}
    for number, record in enumerate(build.imports.records):
        file_path = scopes[record.scope].file_path
        library = build.source_kinds.get(file_path) == "library"
        if not library or record.type_checking or record.star:
            continue
        target, _ = import_target(build.resolver, record)
        if not target:
            continue
        key = f"{file_path}:{record.line}:{number}"
        module = record.from_module if record.from_module is not None else record.imported
        item: dict[str, Any] = {"key": key, "module": module, "name": record.name}
        variable = _variable(build, record)
        if variable is not None:
            item["defined_in"], item["variable"] = target, variable
        imports.append(item)
        expected_imports[key] = {
            "target": target,
            "imported": record.imported,
            "line": record.line,
            "variable": variable,
        }
        names.add(target)
    request = {"classes": classes, "names": sorted(names), "imports": imports}
    return request, {"bases": expected_bases, "imports": expected_imports}


def _variable(build: GraphBuild, record: ImportRecord) -> str | None:
    """The variable's name in its module, when the graph says the import is a variable."""
    if record.from_module is None or record.name is None:
        return None
    found = build.resolver.module_attribute(record.from_module, record.name)
    if found.kind == "binding" and found.binding is not None:
        return found.binding.name
    return None


def run_oracle(repo_root: Path, request: dict[str, Any], python: str = "3.12") -> dict[str, Any]:
    """Run the oracle in a throwaway environment with the repo's dependencies."""
    deps = dependencies(repo_root)
    request = {**request, "packages": [_package_name(d) for d in deps]}
    with tempfile.TemporaryDirectory() as tmp:
        request_path, result_path = Path(tmp) / "request.json", Path(tmp) / "result.json"
        request_path.write_text(json.dumps(request), encoding="utf-8")
        command = ["uv", "run", "--isolated", "--no-project", "--python", python]
        for dep in deps:
            command += ["--with", dep]
        command += [
            "python",
            str(ORACLE),
            str(repo_root.resolve()),
            str(request_path),
            str(result_path),
        ]
        completed = subprocess.run(
            command, cwd=tmp, capture_output=True, text=True, timeout=TIMEOUT_S, check=False
        )
        if completed.returncode != 0:
            raise RuntimeError(f"the oracle failed:\n{completed.stderr[-2000:]}")
        return json.loads(result_path.read_text(encoding="utf-8"))


def compare(expected: dict[str, Any], result: dict[str, Any]) -> RuntimeReport:
    report = RuntimeReport(
        errors=result["errors"],
        versions=result.get("versions", {}),
        python=result.get("python", ""),
    )
    names = result["names"]
    not_compared = {
        "class not importable": 0,
        "class replaced at runtime by another object": 0,
        "module not installed": 0,
        "a value from outside the repo, not a module, class or function": 0,
    }
    report.classes = len(expected["bases"])
    for class_id, graph in expected["bases"].items():
        found = result["bases"].get(class_id)
        if found is None:
            not_compared["class not importable"] += 1
            continue
        if found["class"] != _without_suffixes(class_id):
            # an "except ImportError:" fallback, say, when the import succeeded
            not_compared["class replaced at runtime by another object"] += 1
            continue
        report.classes_compared += 1
        ours = [names.get(b) for b in graph["bases"]]
        if ours == found["bases"] and not graph["unresolved"]:
            report.bases_agree += 1
        else:
            report.bases_disagree.append(
                {
                    "class": class_id,
                    "graph": graph["bases"],
                    "graph_canonical": ours,
                    "graph_unresolved": graph["unresolved"],
                    "runtime": found["bases"],
                }
            )
    report.imports = len(expected["imports"])
    for key, graph in expected["imports"].items():
        found = result["imports"].get(key)
        if found is None:
            not_compared["module not installed"] += 1
            continue
        if graph["variable"] is not None:
            agree = bool(found.get("same_object"))
        elif found["object"] is None:
            not_compared["a value from outside the repo, not a module, class or function"] += 1
            continue
        else:
            agree = names.get(graph["target"]) == found["object"]
        report.imports_compared += 1
        if agree:
            report.imports_agree += 1
        else:
            report.imports_disagree.append(
                {
                    "site": key,
                    "imported": graph["imported"],
                    "graph": graph["target"],
                    "graph_canonical": names.get(graph["target"]),
                    "runtime": found,
                }
            )
    report.not_compared = not_compared
    return report


def _without_suffixes(node_id: str) -> str:
    """``m.f@2`` -> ``m.f``: what ``module.qualname`` the object reports."""
    return ".".join(part.split("@", 1)[0] for part in node_id.split("."))


def run_runtime_check(build: GraphBuild, repo_root: Path) -> RuntimeReport:
    request, expected = build_request(build)
    return compare(expected, run_oracle(repo_root, request))


def format_runtime(report: RuntimeReport) -> str:
    lines = [
        f"Runtime check (Python {report.python}; "
        + ", ".join(f"{k} {v}" for k, v in sorted(report.versions.items()))
        + ")",
        f"  INHERITS: {report.bases_agree} of {report.classes_compared} library classes agree "
        f"({report.classes} in the graph)",
        f"  imports:  {report.imports_agree} of {report.imports_compared} library imported "
        "names agree "
        f"({report.imports} in the graph)",
        "  not compared: " + ", ".join(f"{k} {v}" for k, v in report.not_compared.items()),
    ]
    for item in report.bases_disagree:
        lines.append(
            f"  - {item['class']}: graph {item['graph_canonical']} "
            f"(unresolved {item['graph_unresolved']}), runtime {item['runtime']}"
        )
    for item in report.imports_disagree:
        lines.append(
            f"  - {item['site']} {item['imported']}: graph {item['graph']} "
            f"({item['graph_canonical']}), runtime {item['runtime']}"
        )
    return "\n".join(lines)


def _package_name(requirement: str) -> str:
    name = requirement
    for stop in "<>=!~[; ":
        name = name.split(stop, 1)[0]
    return name
