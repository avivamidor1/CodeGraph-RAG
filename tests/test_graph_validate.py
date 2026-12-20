import json
from pathlib import Path

import pytest

from codegraph.cli import build_parser
from codegraph.graph import validate
from codegraph.graph.build import build_graph
from codegraph.graph.runtime_check import (
    _package_name,
    build_request,
    compare,
    dependencies,
    format_runtime,
)
from codegraph.graph.schema import GraphFingerprint
from codegraph.graph.store import NetworkXGraphStore
from codegraph.ingestion.files import discover_files
from codegraph.ingestion.pipeline import chunk_files

FIXTURE = Path(__file__).parent / "fixtures" / "graph_pkg"
INCLUDE = ["pkg/**/*.py", "tests/**/*.py", "docs_src/**/*.py"]
FINGERPRINT = GraphFingerprint(
    builder_version=1, repo="pkg", commit="0" * 40, chunks_sha256="0" * 64
)


@pytest.fixture(scope="module")
def build():
    files = discover_files(FIXTURE, INCLUDE)
    chunks = chunk_files(files, repo="pkg", commit="0" * 40, max_tokens=1500).chunks
    return build_graph(files, chunks, FINGERPRINT)


# --- allocation and sampling -------------------------------------------------------


def sizes() -> dict[tuple[str, str, str], int]:
    return {(*stratum, group): 100 for stratum in validate.ALLOCATION for group in validate.GROUPS}


def test_allocation_splits_each_stratum_between_library_and_the_rest() -> None:
    plan = validate.allocate(sizes())
    assert sum(plan.values()) == 50
    assert plan[("CALLS", "high", "library")] == 5 and plan[("CALLS", "high", "other")] == 5
    assert plan[("INHERITS", "*", "library")] == 3 and plan[("INHERITS", "*", "other")] == 2


def test_allocation_moves_shortfalls() -> None:
    # no library REFERENCES (as in FastAPI): the other group makes up the rest
    plan = validate.allocate(sizes() | {("REFERENCES", "*", "library"): 0})
    assert plan[("REFERENCES", "*", "other")] == 10
    # only 4 low-confidence calls in all: the 6 missing go to CALLS medium
    short = sizes() | {("CALLS", "low", "library"): 1, ("CALLS", "low", "other"): 3}
    plan = validate.allocate(short)
    assert plan[("CALLS", "low", "library")] + plan[("CALLS", "low", "other")] == 4
    assert plan[("CALLS", "medium", "library")] + plan[("CALLS", "medium", "other")] == 16
    assert sum(plan.values()) == 50
    with pytest.raises(ValueError, match="too small"):
        validate.allocate({key: 1 for key in sizes()})


def test_sample_is_deterministic_and_refuses_to_overwrite(build, tmp_path: Path) -> None:
    # the fixture is small, so sample from a copy of its allocation scaled down
    store = build.store
    found = validate.populations(store)
    assert all(k[0] != "CONTAINS" for k in found)
    original = dict(validate.ALLOCATION)
    try:
        for key in validate.ALLOCATION:
            validate.ALLOCATION[key] = 1
        first, meta = validate.draw_sample(store, FIXTURE)
        second, _ = validate.draw_sample(store, FIXTURE)
    finally:
        validate.ALLOCATION.clear()
        validate.ALLOCATION.update(original)
    assert first == second
    assert [r["id"] for r in first] == [f"E{i:02d}" for i in range(1, len(first) + 1)]
    record = first[0]
    assert record["label"] is None and record["sites"][0]["text"]
    assert set(record) >= {
        "stratum",
        "group",
        "source",
        "target",
        "target_first_line",
        "sites_total",
    }
    assert meta["seed"] == validate.SAMPLE_SEED and meta["populations"]
    path = tmp_path / "edges-v1.jsonl"
    validate.write_sample(path, first, meta)
    records, read_meta = validate.read_sample(path)
    assert records == first and read_meta == meta
    with pytest.raises(FileExistsError):
        validate.write_sample(path, first, meta)


def test_rescore_drops_removed_edges_and_refuses_changed_ones(build) -> None:
    original = dict(validate.ALLOCATION)
    try:
        for key in validate.ALLOCATION:
            validate.ALLOCATION[key] = 1
        records, meta = validate.draw_sample(build.store, FIXTURE)
    finally:
        validate.ALLOCATION.clear()
        validate.ALLOCATION.update(original)
    kept, new_meta, dropped = validate.rescore(records, meta, build.store)
    assert kept == records and dropped == [] and new_meta["populations"] == meta["populations"]

    # a graph without the first sampled edge: it is dropped, and the counts follow
    data = build.store.to_node_link()
    first = records[0]
    data["edges"] = [
        e
        for e in data["edges"]
        if (e["source"], e["target"], e["key"]) != (first["source"], first["target"], first["type"])
    ]
    smaller = NetworkXGraphStore.from_node_link(data)
    kept, new_meta, dropped = validate.rescore(records, meta, smaller)
    assert dropped == [first["id"]] and len(kept) == len(records) - 1
    key = f"{first['stratum']}/{first['group']}"
    assert new_meta["populations"][key] == meta["populations"][key] - 1

    # a sampled edge whose sites changed needs a new label
    changed = [dict(r) for r in records]
    changed[1]["sites"] = [{**changed[1]["sites"][0], "line": 99999}]
    with pytest.raises(ValueError, match=changed[1]["id"]):
        validate.rescore(changed, meta, build.store)


# --- precision -------------------------------------------------------------------


def test_wilson_interval() -> None:
    low, high = validate.wilson(10, 10)
    assert high == 1.0 and round(low, 3) == 0.722
    low, high = validate.wilson(5, 10)
    assert round(low, 3) == 0.237 and round(high, 3) == 0.763
    assert validate.wilson(0, 0) == (0.0, 1.0)


def record(stratum: str, group: str, label: str, number: int) -> dict:
    edge_type = stratum.split("/")[0]
    return {
        "id": f"E{number:02d}",
        "stratum": stratum,
        "group": group,
        "type": edge_type,
        "source": "a",
        "target": "b",
        "sites": [{"line": 1, "rule": "scope"}],
        "label": label,
        "note": "a note" if label == "wrong" else "",
    }


def test_precision_is_weighted_by_population() -> None:
    records = [record("CALLS/high", "library", "correct", i) for i in range(5)]
    records += [record("CALLS/high", "other", "correct", 5 + i) for i in range(4)]
    records += [record("CALLS/high", "other", "wrong", 9)]
    meta = {"populations": {"CALLS/high/library": 100, "CALLS/high/other": 900}}
    report = validate.precision_report(records, meta)
    assert report["sub_strata"]["CALLS/high/library"]["precision"] == 1.0
    assert report["sub_strata"]["CALLS/high/other"]["precision"] == 0.8
    stratum = report["strata"]["CALLS/high"]
    assert stratum["precision"] == pytest.approx(0.1 * 1.0 + 0.9 * 0.8)
    assert stratum["low"] < stratum["precision"] < stratum["high"]
    low_lib, _ = validate.wilson(5, 5)
    low_other, high_other = validate.wilson(4, 5)
    assert stratum["low"] == pytest.approx(0.1 * low_lib + 0.9 * low_other)
    assert stratum["high"] == pytest.approx(0.1 * 1.0 + 0.9 * high_other)
    assert (stratum["correct"], stratum["n"]) == (9, 10)
    assert report["wrong"][0]["id"] == "E09"
    text = validate.format_precision(report)
    assert "| CALLS/high/other | 4/5 | 80.0 |" in text and "E09" in text
    # 99.97% is not 100%: a figure with a wrong edge never prints as 100.0
    report["overall"] = {"correct": 28, "n": 29, "precision": 0.9997, "low": 0.5, "high": 1.0}
    assert "| 28/29 | 99.9 |" in validate.format_precision(report)


def test_precision_needs_every_label() -> None:
    records = [
        record("CALLS/high", "library", "correct", 1),
        record("CALLS/high", "library", None, 2),
    ]
    with pytest.raises(ValueError, match="1 edges have no label: E02"):
        validate.precision_report(records, {"populations": {"CALLS/high/library": 2}})


# --- runtime check -----------------------------------------------------------------


def test_request_covers_library_classes_and_imports(build) -> None:
    request, expected = build_request(build)
    ids = {c["id"] for c in request["classes"]}
    assert "pkg.calls.Service" in ids and "pkg.core.outer.<locals>.Local" not in ids
    assert all(not c["id"].startswith("tests.") for c in request["classes"])
    assert expected["bases"]["pkg.calls.Service"]["bases"] == ["starlette.routing.Router"]
    assert expected["bases"]["pkg.calls.FromMissing"]["unresolved"] == ["NotDefined"]
    assert "starlette.routing.Router" in request["names"]
    keys = {i["module"] + ":" + str(i["name"]) for i in request["imports"]}
    assert "pkg.api:Router" in keys and "collections.abc:None" in keys
    assert not any(k.startswith("tests") for k in keys)
    # TYPE_CHECKING and star imports are left out
    consumer_base = [
        i
        for i in request["imports"]
        if i["key"].startswith("pkg/consumer.py:")
        and (i["module"], i["name"]) == ("pkg.core", "Base")
    ]
    assert len(consumer_base) == 1  # the guarded one (as Model), not the TYPE_CHECKING one


def test_compare_finds_agreements_and_disagreements() -> None:
    expected = {
        "bases": {
            "m.A": {"bases": ["pydantic.BaseModel"], "unresolved": []},
            "m.B": {"bases": ["m.A"], "unresolved": []},
            "m.C": {"bases": [], "unresolved": ["make()"]},
            "m.D": {"bases": [], "unresolved": []},
            "m.Color": {"bases": [], "unresolved": []},
        },
        "imports": {
            "m.py:1:0": {
                "target": "pydantic.BaseModel",
                "imported": "pydantic.BaseModel",
                "line": 1,
                "variable": None,
            },
            "m.py:2:1": {"target": "m.helper", "imported": "x.helper", "line": 2, "variable": None},
            "m.py:3:2": {"target": "m", "imported": "m.VALUE", "line": 3, "variable": "VALUE"},
            "m.py:4:3": {"target": "ujson", "imported": "ujson", "line": 4, "variable": None},
            "m.py:5:4": {"target": "t", "imported": "t.Alias", "line": 5, "variable": "Alias"},
            "m.py:6:5": {"target": "x.thing", "imported": "x.thing", "line": 6, "variable": None},
        },
    }
    result = {
        "names": {
            "pydantic.BaseModel": "pydantic.main.BaseModel",
            "m.A": "m.A",
            "m.helper": "m.helper",
        },
        "bases": {
            "m.A": {"class": "m.A", "bases": ["pydantic.main.BaseModel"]},
            "m.B": {"class": "m.B", "bases": ["m.Other"]},
            "m.C": {"class": "m.C", "bases": ["m.Base"]},
            # the except-ImportError fallback: at runtime the name holds pydantic's class
            "m.Color": {"class": "pydantic.color.Color", "bases": ["x.Representation"]},
        },
        "imports": {
            "m.py:1:0": {"object": "pydantic.main.BaseModel"},
            "m.py:2:1": {"object": "x.helper"},
            "m.py:3:2": {"object": None, "same_object": True},
            "m.py:5:4": {"object": "builtins.dict", "same_object": False},
            "m.py:6:5": {"object": None},
        },
        "errors": {"m.D": "ImportError: no"},
        "versions": {"pydantic": "2.12.0"},
        "python": "3.12.8",
    }
    report = compare(expected, result)
    assert (report.classes, report.classes_compared, report.bases_agree) == (5, 3, 1)
    assert [d["class"] for d in report.bases_disagree] == ["m.B", "m.C"]
    assert (report.imports, report.imports_compared, report.imports_agree) == (6, 4, 2)
    assert [d["site"] for d in report.imports_disagree] == ["m.py:2:1", "m.py:5:4"]
    assert report.not_compared == {
        "class not importable": 1,
        "class replaced at runtime by another object": 1,
        "module not installed": 1,
        "a value from outside the repo, not a module, class or function": 1,
    }
    text = format_runtime(report)
    assert "1 of 3 library classes agree" in text and "pydantic 2.12.0" in text


def test_dependencies_come_from_the_repo_pyproject(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[project]\n"
        'name = "x"\n'
        'dependencies = ["starlette>=1.6.0", "pydantic[email]>=2.9 ; python_version>\'3\'"]\n'
    )
    assert dependencies(tmp_path) == [
        "starlette>=1.6.0",
        "pydantic[email]>=2.9 ; python_version>'3'",
    ]
    assert [_package_name(d) for d in dependencies(tmp_path)] == ["starlette", "pydantic"]


def test_cli_has_the_validation_commands() -> None:
    parser = build_parser()
    assert parser.parse_args(["graph", "sample"]).version == "v1"
    assert parser.parse_args(["graph", "precision", "--version", "v2"]).version == "v2"
    assert parser.parse_args(["graph", "runtime-check"]).handler.__name__ == "_graph_runtime_check"


def test_oracle_runs_on_the_fixture_with_the_standard_library_only(tmp_path: Path) -> None:
    import subprocess
    import sys

    from codegraph.graph.runtime_check import ORACLE

    request = {
        "classes": [{"id": "pkg.core.Router", "module": "pkg.core", "qualname": "Router"}],
        "names": ["pkg.core.Base", "pkg.core.helper@2", "collections.abc.Mapping"],
        "imports": [
            {"key": "k1", "module": "pkg.api", "name": "Router"},
            {"key": "k2", "module": "pkg.sub", "name": "tools"},
            {
                "key": "k3",
                "module": "pkg.core",
                "name": "LIMIT",
                "defined_in": "pkg.core",
                "variable": "LIMIT",
            },
            {
                "key": "k4",
                "module": "pkg.api",
                "name": "helper",
                "defined_in": "pkg.core",
                "variable": "helper",
            },
        ],
    }
    (tmp_path / "request.json").write_text(json.dumps(request))
    subprocess.run(
        [
            sys.executable,
            "-I",
            str(ORACLE),
            str(FIXTURE),
            str(tmp_path / "request.json"),
            str(tmp_path / "out.json"),
        ],
        check=True,
        cwd=tmp_path,
    )
    out = json.loads((tmp_path / "out.json").read_text())
    assert out["bases"]["pkg.core.Router"] == {
        "class": "pkg.core.Router",
        "bases": ["pkg.core.Base"],
    }
    assert out["names"] == {
        "pkg.core.Base": "pkg.core.Base",
        "pkg.core.helper@2": "pkg.core.helper",
        "collections.abc.Mapping": "collections.abc.Mapping",
    }
    assert out["imports"] == {
        "k1": {"object": "pkg.core.Router"},
        "k2": {"object": "module:pkg.sub.tools"},
        "k3": {"object": None, "same_object": True},
        # pkg.api re-exports pkg.core's helper: the very same object
        "k4": {"object": "pkg.core.helper", "same_object": True},
    }


def test_oracle_runs_isolated_from_the_project_environment(monkeypatch, tmp_path: Path) -> None:
    """Stage 10 installs the ``fastapi`` package in the project's environment; the oracle must
    keep importing the pinned clone, so it runs in a throwaway environment without the project."""
    import subprocess

    from codegraph.graph import runtime_check

    (tmp_path / "pyproject.toml").write_text('[project]\ndependencies = ["starlette>=0.40"]\n')
    seen: list[list[str]] = []

    def fake_run(command: list[str], **_: object) -> subprocess.CompletedProcess:
        seen.append(command)
        Path(command[-1]).write_text("{}")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(runtime_check.subprocess, "run", fake_run)
    runtime_check.run_oracle(tmp_path, {"classes": [], "names": [], "imports": []})
    (command,) = seen
    assert command[:4] == ["uv", "run", "--isolated", "--no-project"]
    assert command[command.index("--with") + 1] == "starlette>=0.40"
    assert command[-4:-3] == [str(runtime_check.ORACLE)]
    assert command[-3] == str(tmp_path.resolve())


def test_oracle_imports_the_clone_before_an_installed_package_of_the_same_name(
    tmp_path: Path,
) -> None:
    """Even where a package of the clone's name is installed (``yaml`` here, as ``fastapi``
    will be from Stage 10), the clone comes first on ``sys.path``."""
    import subprocess
    import sys

    from codegraph.graph.runtime_check import ORACLE

    repo = tmp_path / "repo"
    (repo / "yaml").mkdir(parents=True)
    (repo / "yaml" / "__init__.py").write_text("class OnlyInTheClone:\n    pass\n")
    request = {
        "classes": [],
        "names": [],
        "imports": [{"key": "k", "module": "yaml", "name": "OnlyInTheClone"}],
    }
    (tmp_path / "request.json").write_text(json.dumps(request))
    subprocess.run(
        [
            sys.executable,
            "-I",
            str(ORACLE),
            str(repo),
            str(tmp_path / "request.json"),
            str(tmp_path / "out.json"),
        ],
        check=True,
        cwd=tmp_path,
    )
    out = json.loads((tmp_path / "out.json").read_text())
    assert out["errors"] == {}
    assert out["imports"]["k"] == {"object": "yaml.OnlyInTheClone"}
