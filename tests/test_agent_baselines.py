"""Stage 8.4: the baselines (one search, then the agent's answer step) and the ablation options,
on fakes, each trace checked against the trace contract."""

from typing import Any

import pytest

from codegraph.agent.graph import AgentComponents, AgentConfig, Pipeline, build_pipeline
from codegraph.agent.models import AgentOptions
from codegraph.cli import _agent_options
from codegraph.config.settings import Settings
from codegraph.retrieval.retriever import RetrievalConfig
from tests.decider_support import RecordingLangfuse
from tests.test_agent_answer import LINES, PRICES
from tests.test_agent_e2e import ANSWER, QUESTION, Decider, Writer, check_trace, make_agent, run
from tests.test_agent_grounding import TwoAnswers
from tests.test_agent_loop import QueryRetriever
from tests.test_agent_retrieve import FakeToolkit, ScriptedPlanner

DENSE = RetrievalConfig(mode="dense")


class ConfigRetriever(QueryRetriever):
    """Remembers the configuration each search used."""

    def __init__(self, by_query: dict[str, list[str]]) -> None:
        super().__init__(by_query)
        self.configs: list[Any] = []

    def search(self, query, config, search_filter):  # type: ignore[no-untyped-def]
        self.configs.append(config)
        return super().search(query, config, search_filter)


def make_pipeline(checks: list | None = None, answers: list[str] | None = None):  # type: ignore[no-untyped-def]
    langfuse = RecordingLangfuse()
    retriever = ConfigRetriever({QUESTION: ["h", "x"]})
    parts = {
        # The pipeline asks the decider only for the grounding check: no plan, no grade.
        "decider": Decider(None, [], checks or [[0.9]]),
        "writer": Writer([]),
        "retriever": retriever,
        "toolkit": FakeToolkit({}),
        "planner": ScriptedPlanner([]),
        "answer_model": TwoAnswers(answers or [ANSWER, ANSWER]),
    }
    pipeline = Pipeline(
        AgentComponents(**parts, lines=LINES),
        AgentConfig(commit="0124309abc", top_k=10),
        "a-dense",
        DENSE,
        prices=PRICES,
        langfuse=langfuse,
    )
    return pipeline, langfuse, parts


def test_pipeline_searches_once_with_its_configuration_and_answers() -> None:
    pipeline, langfuse, parts = make_pipeline()
    answer = pipeline.run(QUESTION)
    check_trace(langfuse, answer)
    assert answer.nodes == ("hybrid_search", "generate", "grounding_check")
    assert (answer.status, answer.route, answer.route_reason) == ("answered", "lookup", "pipeline")
    assert answer.grounded is True and answer.grades == () and answer.rewrites == 0
    (config,) = parts["retriever"].configs
    assert config.mode == "dense" and config.top_k == 10
    assert pipeline.system == "pipeline a-dense"
    assert pipeline.metadata(pipeline.options)["pipeline"]["config"]["mode"] == "dense"


def test_pipeline_revises_once_like_the_agent() -> None:
    first = ANSWER + " It also logs it (fastapi/log.py:4)."
    pipeline, langfuse, _ = make_pipeline(checks=[[0.9, 0.2], [0.9]], answers=[first, ANSWER])
    answer = pipeline.run(QUESTION)
    check_trace(langfuse, answer)
    assert answer.revised and answer.nodes[-2:] == ("generate", "grounding_check")


def test_pipeline_with_nothing_found_refuses() -> None:
    pipeline, _, parts = make_pipeline()
    parts["retriever"].by_query[QUESTION] = []
    answer = pipeline.run(QUESTION)
    assert answer.status == "refused" and answer.nodes == ("hybrid_search", "generate")


def test_build_pipeline_uses_the_given_components() -> None:
    _, _, parts = make_pipeline()
    pipeline = build_pipeline(
        Settings(_env_file=None),
        "a-dense",
        DENSE,
        components=AgentComponents(**parts, lines=LINES),
    )
    assert pipeline.options == AgentOptions() and pipeline.retrieval is DENSE


# --- the ablations ----------------------------------------------------------------------------


def test_forced_route_keeps_the_plan_but_searches_as_told() -> None:
    agent, langfuse, _ = make_agent(route="structural")
    answer = run(agent, langfuse, force_route="lookup")
    assert (answer.route, answer.route_reason) == ("lookup", "forced")
    assert answer.route_confidence is not None  # the decided plan is still recorded
    assert "graph_search" not in answer.nodes and answer.tool_calls == ()


def test_grading_off_answers_whatever_was_found_without_a_loop() -> None:
    agent, langfuse, parts = make_agent(grades=[(0.1, {"h": "partial"}, "jev")])
    answer = run(agent, langfuse, grade=False)
    assert answer.status == "answered" and answer.rewrites == 0 and answer.grades == ()
    assert answer.nodes[:4] == ("route", "hybrid_search", "merge", "grade_context")
    assert parts["decider"].grader.seen == []  # the grader was never asked
    (span,) = langfuse.named("agent.grade_context")
    assert span["output"]["decision"]["graded"] is False


def test_revision_off_keeps_the_first_answer_flagged() -> None:
    first = ANSWER + " It also logs it (fastapi/log.py:4)."
    agent, langfuse, _ = make_agent(checks=[[0.9, 0.2]], answers=[first, ANSWER])
    answer = run(agent, langfuse, revise=False)
    assert not answer.revised and answer.grounded is False and answer.answer == first
    assert answer.nodes[-1] == "grounding_check"


# --- --option ---------------------------------------------------------------------------------


def test_options_parse_and_refuse_bad_values() -> None:
    settings = Settings(_env_file=None)
    options = _agent_options(
        settings,
        ["max_rewrites=0", "grade=false", "force_route=lookup", "route_fallback_confidence=0.6"],
    )
    assert (options.max_rewrites, options.grade, options.force_route) == (0, False, "lookup")
    assert options.route_fallback_confidence == 0.6 and options.revise is True
    assert _agent_options(settings, ["force_route=none"]).force_route is None
    weighted = _agent_options(settings, ["test_weight=0.85", "extract_entities=false"])
    assert weighted.test_weight == 0.85 and weighted.extract_entities is False
    assert _agent_options(settings, ["rerank_depth=25"]).rerank_depth == 25
    for bad in ("grade=maybe", "nope=1", "max_rewrites", "force_route=graph"):
        with pytest.raises(ValueError):
            _agent_options(settings, [bad])
