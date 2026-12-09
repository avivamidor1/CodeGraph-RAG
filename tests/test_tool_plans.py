from pathlib import Path

import pytest
from pydantic import ValidationError

from codegraph.evaluation.build import DatasetPaths
from codegraph.evaluation.dataset import DatasetError, read_items
from codegraph.evaluation.tool_plans import (
    ToolCall,
    check_tool_plans,
    dataset_name,
    parse_tool_plans,
    read_tool_plans,
    tool_plans_path,
)
from codegraph.graph.tool_spec import (
    DEPTH,
    REQUIRED_ARGUMENTS,
    TOOL_ARGUMENTS,
    TOOL_NAMES,
    within_matches,
)

ROOT = Path(__file__).resolve().parents[1]
PATHS = DatasetPaths(ROOT / "evals" / "fastapi-0124309")


def _plans(body: str, dataset: str = "fastapi-0124309-v1") -> str:
    return f"version: v1\ndataset: {dataset}\nplans:\n{body}"


ONE_PLAN = """
  - question_id: structural-001
    graph_answerable: true
    reason: callers
    calls:
      - tool: get_callers
        name: solve_dependencies
"""


# --- the spec ---------------------------------------------------------------------------


def test_every_tool_has_arguments_and_required_ones_it_takes() -> None:
    assert set(TOOL_ARGUMENTS) == set(TOOL_NAMES) == set(REQUIRED_ARGUMENTS)
    for tool in TOOL_NAMES:
        assert REQUIRED_ARGUMENTS[tool] <= TOOL_ARGUMENTS[tool]


def test_depth_defaults_fit_their_limits() -> None:
    for default, maximum in DEPTH.values():
        assert 1 <= default <= maximum


@pytest.mark.parametrize(
    ("name", "prefix", "expected"),
    [
        ("fastapi.security.http.HTTPBase", "fastapi.security", True),
        ("fastapi.security", "fastapi.security", True),
        ("fastapi.security_utils.x", "fastapi.security", False),
        ("fastapi.routing.APIRouter.get", "fastapi.routing.APIRouter", True),
        ("fastapi.routing.APIRoute", "fastapi.routing.APIRouter", False),
    ],
)
def test_within_matches_at_a_dot_boundary(name: str, prefix: str, expected: bool) -> None:
    assert within_matches(name, prefix) is expected


# --- one call ---------------------------------------------------------------------------


def test_call_arguments_are_only_those_set() -> None:
    call = ToolCall(tool="get_callers", name="x", source_kinds=("library",))
    assert call.arguments() == {"name": "x", "source_kinds": ("library",)}


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"tool": "get_callers"}, "needs name"),
        ({"tool": "get_path", "source": "a"}, "needs target"),
        ({"tool": "get_callers", "name": "x", "target": "y"}, "takes no target"),
        ({"tool": "find_entity", "name": "x", "depth": 1}, "takes no depth"),
        ({"tool": "get_subclasses", "name": "x", "contexts": ["body"]}, "takes no contexts"),
        ({"tool": "get_callers", "name": "x", "depth": 4}, "depth is at most 3"),
        ({"tool": "get_path", "source": "a", "target": "b", "max_hops": 9}, "at most 8"),
    ],
)
def test_call_arguments_are_checked_per_tool(fields: dict, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ToolCall.model_validate(fields)


@pytest.mark.parametrize(
    "fields",
    [
        {"tool": "get_everything", "name": "x"},
        {"tool": "get_callers", "name": "x", "min_confidence": "certain"},
        {"tool": "get_callers", "name": "x", "source_kinds": ["doc"]},
        {"tool": "get_callers", "name": "x", "contexts": ["anywhere"]},
        {"tool": "get_callers", "name": "x", "colour": "red"},
        {"tool": "get_callers", "name": ""},
    ],
)
def test_unknown_values_are_refused(fields: dict) -> None:
    with pytest.raises(ValidationError):
        ToolCall.model_validate(fields)


# --- the file ---------------------------------------------------------------------------


def test_parse_reads_plans() -> None:
    plans = parse_tool_plans(_plans(ONE_PLAN))
    plan = plans.by_question()["structural-001"]
    assert plan.calls[0].tool == "get_callers"
    assert plan.graph_answerable


def test_parse_refuses_a_repeated_question() -> None:
    with pytest.raises(DatasetError, match="more than one plan for structural-001"):
        parse_tool_plans(_plans(ONE_PLAN + ONE_PLAN))


def test_parse_refuses_a_plan_without_calls_or_reason() -> None:
    with pytest.raises(DatasetError):
        parse_tool_plans(
            _plans(
                "  - question_id: structural-001\n"
                "    graph_answerable: true\n"
                "    reason: x\n"
                "    calls: []\n"
            )
        )
    with pytest.raises(DatasetError):
        parse_tool_plans(_plans(ONE_PLAN.replace("    reason: callers\n", "")))


def test_check_lists_every_problem() -> None:
    items = read_items(PATHS.items)
    body = (
        ONE_PLAN
        + """
  - question_id: lookup-001
    graph_answerable: true
    reason: x
    calls:
      - tool: find_entity
        name: x
  - question_id: multi_hop-001
    graph_answerable: true
    reason: x
    calls:
      - tool: get_callers
        name: x
  - question_id: structural-999
    graph_answerable: true
    reason: x
    calls:
      - tool: find_entity
        name: x
"""
    )
    with pytest.raises(DatasetError) as error:
        check_tool_plans(parse_tool_plans(_plans(body, "other-v1")), items, "fastapi-0124309-v1")
    text = str(error.value)
    assert "plans are for other-v1" in text
    assert "lookup-001: a lookup question has no tool plan" in text
    assert "multi_hop-001: a multi-hop question is only checked with get_path" in text
    assert "structural-999: no such question" in text
    assert "structural-002: structural question without a plan" in text


# --- the committed plans ----------------------------------------------------------------


def test_committed_plans_cover_every_structural_question() -> None:
    plans = read_tool_plans(tool_plans_path(PATHS))
    items = read_items(PATHS.items)
    check_tool_plans(plans, items, dataset_name(PATHS))
    structural = {item.id for item in items if item.category == "structural"}
    assert structural <= plans.by_question().keys()
    assert len(structural) == 16
