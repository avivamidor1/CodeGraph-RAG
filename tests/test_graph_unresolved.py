from pathlib import Path

import pytest

from codegraph.cli import build_parser
from codegraph.graph import unresolved

FIXTURE = Path(__file__).parent / "fixtures" / "graph_pkg"

STATS = {
    "repo": "pkg",
    "calls": {
        "by_source_kind": {
            "library/resolved": 70,
            "library/unresolved": 30,
            "library/builtin": 50,
            "test/resolved": 9,
            "test/unresolved": 1,
            "test/builtin": 0,
        }
    },
}


def call(path: str, line: int, callee: str, reason: str) -> dict:
    return {
        "scope": "pkg.x",
        "file_path": path,
        "line": line,
        "callee": callee,
        "reason": reason,
        "context": "body",
        "candidates": 0,
    }


CALLS = (
    [call("pkg/core.py", i, "d.get", "unknown_receiver") for i in range(1, 21)]
    + [call("pkg/core.py", 30 + i, "handler", "dynamic_callable") for i in range(10)]
    + [call("tests/test_core.py", 5, "x.y", "ambiguous_method")]
)


def test_shares_by_source_kind_and_reason() -> None:
    report = unresolved.unresolved_report(STATS, CALLS)
    library = report["by_source_kind"]["library"]
    assert (library["calls"], library["builtin"], library["unresolved"]) == (150, 50, 30)
    assert library["share"] == pytest.approx(30 / 100)
    # without dynamic_callable: 20 of the 90 calls that are not builtins or dynamic
    assert library["share_without_dynamic"] == pytest.approx(20 / 90)
    assert library["by_reason"]["dynamic_callable"] == {"calls": 10, "share": 0.1}
    assert report["by_source_kind"]["test"]["by_reason"]["ambiguous_method"]["calls"] == 1
    assert report["library_top"][0] == {"callee": "d.get", "calls": 20}
    assert all(t["callee"] != "x.y" for t in report["library_top"])  # tests are not library


def test_jedi_rule() -> None:
    report = unresolved.unresolved_report(STATS, CALLS)  # 22.2% without dynamic
    assert unresolved.jedi_decision(report, 0.9)["run_jedi"] is True
    low = {"by_source_kind": {"library": {"share_without_dynamic": 0.12}}}
    assert unresolved.jedi_decision(low, 0.855)["run_jedi"] is False
    assert unresolved.jedi_decision(low, 0.79)["run_jedi"] is True
    text = unresolved.format_report(report, unresolved.jedi_decision(report, 0.9))
    assert "run Jedi (4.9)" in text and "| library | 150 | 50 | 70 | 30 | 30.0 |" in text


def test_review_sample_is_seeded_and_library_only() -> None:
    calls = [call("pkg/calls.py", line, "x.m", "unknown_receiver") for line in range(20, 60)]
    calls.append(call("tests/test_core.py", 5, "y", "unbound_name"))
    first = unresolved.review_sample(calls, FIXTURE)
    assert first == unresolved.review_sample(calls, FIXTURE)
    assert len(first) == unresolved.REVIEW_SIZE
    assert all(r["file_path"] == "pkg/calls.py" for r in first)
    assert [r["id"] for r in first][:2] == ["U01", "U02"]
    assert first[0]["reason_correct"] is None and first[0]["text"]
    lines = [r["line"] for r in first]
    assert lines == sorted(lines)


def test_cli_has_the_unresolved_command() -> None:
    args = build_parser().parse_args(["graph", "unresolved"])
    assert args.handler.__name__ == "_graph_unresolved"
