"""Hand-written tool-call plans for evaluating the graph tools (Stage 5.1).

For each structural question, the plan gives the call or calls a good planner would make,
written from the question's text and the dataset's ``entities`` field only: names as the
question writes them, filters from the question's own words. A few chain-shaped multi-hop
questions get a ``get_path`` call, reported as a secondary result. The plans are committed
before any tool exists, so they cannot be fitted to results; this measures the tools and the
code graph with planning taken as given, and Stage 8 measures the planning the agent does.

A plan's calls are checked against ``codegraph.graph.tool_spec``, so a plan can only name a
call the tools will accept, and against the dataset, so every structural question has
exactly one plan.
"""

from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from codegraph.evaluation.build import DATASET_VERSION, DatasetPaths
from codegraph.evaluation.dataset import DatasetError, EvalQuestion
from codegraph.graph.schema import CallContext, Confidence, NodeKind
from codegraph.graph.tool_spec import (
    DEPTH,
    MAX_HOPS,
    MAX_LIMIT,
    REQUIRED_ARGUMENTS,
    TOOL_ARGUMENTS,
    CodeSourceKind,
    ToolName,
)

TOOL_PLANS_VERSION = "v1"


def tool_plans_path(paths: DatasetPaths) -> Path:
    return paths.root / "graph" / f"tool-plans-{TOOL_PLANS_VERSION}.yaml"


class ToolCall(BaseModel):
    """One call to a graph tool, with only the arguments the plan sets."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    tool: ToolName
    name: str | None = Field(default=None, min_length=1)
    source: str | None = Field(default=None, min_length=1)
    target: str | None = Field(default=None, min_length=1)
    kind: NodeKind | None = None
    depth: int | None = Field(default=None, ge=1)
    max_hops: int | None = Field(default=None, ge=1)
    min_confidence: Confidence | None = None
    contexts: tuple[CallContext, ...] | None = Field(default=None, min_length=1)
    source_kinds: tuple[CodeSourceKind, ...] | None = Field(default=None, min_length=1)
    within: str | None = Field(default=None, min_length=1)
    include_references: bool | None = None
    limit: int | None = Field(default=None, ge=1, le=MAX_LIMIT)

    @model_validator(mode="after")
    def _check_arguments(self) -> Self:
        given = self.arguments().keys()
        extra = sorted(given - TOOL_ARGUMENTS[self.tool])
        if extra:
            raise ValueError(f"{self.tool} takes no {', '.join(extra)}")
        missing = sorted(REQUIRED_ARGUMENTS[self.tool] - given)
        if missing:
            raise ValueError(f"{self.tool} needs {', '.join(missing)}")
        if self.depth is not None and self.depth > DEPTH[self.tool][1]:
            raise ValueError(f"{self.tool} depth is at most {DEPTH[self.tool][1]}")
        if self.max_hops is not None and self.max_hops > MAX_HOPS[1]:
            raise ValueError(f"get_path max_hops is at most {MAX_HOPS[1]}")
        return self

    def arguments(self) -> dict[str, Any]:
        """The arguments the plan sets, as the tool takes them."""
        return self.model_dump(exclude={"tool"}, exclude_none=True)


class QuestionPlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    question_id: str = Field(min_length=1)
    # False when the code graph does not hold what the answer needs; such a question's
    # calls are exploratory and left out of the done-when rule.
    graph_answerable: bool
    # Why these calls follow from the question's text, or why the graph cannot answer it.
    reason: str = Field(min_length=1)
    calls: tuple[ToolCall, ...] = Field(min_length=1)


class ToolPlans(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    version: Literal["v1"]
    dataset: str = Field(min_length=1)
    plans: tuple[QuestionPlan, ...]

    @model_validator(mode="after")
    def _check_unique(self) -> Self:
        seen: set[str] = set()
        repeated = sorted(
            {p.question_id for p in self.plans if p.question_id in seen or seen.add(p.question_id)}
        )
        if repeated:
            raise ValueError(f"more than one plan for {', '.join(repeated)}")
        return self

    def by_question(self) -> dict[str, QuestionPlan]:
        return {plan.question_id: plan for plan in self.plans}


def parse_tool_plans(text: str, source: str = "<tool plans>") -> ToolPlans:
    try:
        data = yaml.safe_load(text)
        return ToolPlans.model_validate(data)
    except (yaml.YAMLError, ValidationError) as error:
        raise DatasetError(f"{source}: {error}") from error


def read_tool_plans(path: Path) -> ToolPlans:
    return parse_tool_plans(path.read_text(encoding="utf-8"), str(path))


def check_tool_plans(plans: ToolPlans, questions: Iterable[EvalQuestion], dataset: str) -> None:
    """Every structural question has one plan; multi-hop questions only check ``get_path``;
    no other question has a plan. Raises ``DatasetError`` listing every problem."""
    by_id = {q.id: q for q in questions}
    problems: list[str] = []
    if plans.dataset != dataset:
        problems.append(f"plans are for {plans.dataset}, not {dataset}")
    planned = plans.by_question()
    for question_id, plan in planned.items():
        question = by_id.get(question_id)
        if question is None:
            problems.append(f"{question_id}: no such question")
        elif question.category == "multi_hop":
            if any(call.tool != "get_path" for call in plan.calls):
                problems.append(
                    f"{question_id}: a multi-hop question is only checked with get_path"
                )
        elif question.category != "structural":
            problems.append(f"{question_id}: a {question.category} question has no tool plan")
    for question in by_id.values():
        if question.category == "structural" and question.id not in planned:
            problems.append(f"{question.id}: structural question without a plan")
    if problems:
        raise DatasetError("tool plans:\n  " + "\n  ".join(problems))


def dataset_name(paths: DatasetPaths) -> str:
    """The Langfuse dataset the plans are written against, such as ``fastapi-0124309-v1``."""
    return f"{paths.name}-{DATASET_VERSION}"
