"""Stage 7.7: the compiled agent end to end on fakes, one test per path, each trace checked
against the trace contract."""

from dataclasses import replace
from typing import Any

import pytest

from codegraph.agent.graph import Agent, AgentComponents, AgentConfig, build_agent
from codegraph.agent.models import AgentAnswer, AgentOptions
from codegraph.agent.node import CONTRACT_FIELDS, CONTRACT_METADATA, ROOT_SPAN
from codegraph.agent.prompts import AGENT_PROMPT_VERSION
from codegraph.config.settings import Settings
from codegraph.decider import DeciderError
from codegraph.target import IndexTarget
from tests.decider_support import RecordingLangfuse
from tests.test_agent_answer import LINES, PRICES
from tests.test_agent_grounding import ScriptedChecker, TwoAnswers
from tests.test_agent_loop import QueryRetriever, ScriptedDecider, ScriptedWriter
from tests.test_agent_retrieve import FakeToolkit, FakeWriter, ScriptedPlanner, plan, reply

QUESTION = "Q"
ANSWER = "It sends 422 (h.py:1-2)."


class Decider:
    def __init__(self, plan_result, grades, checks) -> None:
        self.plan_result = plan_result
        self.grader = ScriptedDecider(grades)
        self.checker = ScriptedChecker(checks)

    def plan(self, question: str):
        if self.plan_result is None:
            raise DeciderError("plan: every backend failed")
        return self.plan_result

    def grade_context(self, question, documents):
        return self.grader.grade_context(question, documents)

    def check_grounding(self, question, answer, documents):
        return self.checker.check_grounding(question, answer, documents)


class Writer:
    def __init__(self, rewrites) -> None:
        self.entities, self.rewriter = FakeWriter(), ScriptedWriter(rewrites)

    def extract_entities(self, question):
        return self.entities.extract_entities(question)

    def rewrite_query(self, question, grade, previous):
        return self.rewriter.rewrite_query(question, grade, previous)


def make_agent(
    *,
    route: str | None = "lookup",
    grades: list | None = None,
    checks: list | None = None,
    rewrites: list | None = None,
    by_query: dict[str, list[str]] | None = None,
    planner: list | None = None,
    answers: list[str] | None = None,
    tools: dict[str, list[str]] | None = None,
) -> tuple[Agent, RecordingLangfuse, dict[str, Any]]:
    langfuse = RecordingLangfuse()
    parts = {
        "decider": Decider(
            plan(route) if route else None, grades or [(0.95, {}, "jev")], checks or [[0.9]]
        ),
        "writer": Writer(rewrites or []),
        "retriever": QueryRetriever({QUESTION: ["h", "x"]} if by_query is None else by_query),
        "toolkit": FakeToolkit(tools or {"get_callers": ["g1", "h"]}),
        "planner": ScriptedPlanner(
            planner or [reply(("get_callers", {"name": "f"})), reply(text="done")]
        ),
        "answer_model": TwoAnswers(answers or [ANSWER, ANSWER]),
    }
    components = AgentComponents(**parts, lines=LINES)
    agent = Agent(components, AgentConfig(commit="0124309abc"), prices=PRICES, langfuse=langfuse)
    return agent, langfuse, parts


def check_trace(langfuse: RecordingLangfuse, answer: AgentAnswer) -> None:
    """The trace contract: one root, and every node visit a child span with every field."""
    (root,) = langfuse.named(ROOT_SPAN)
    assert root["parent"] is None and root["input"] == {"question": QUESTION}
    assert {"status", "grounded", "route", "cost_usd", "chunk_ids"} <= set(root["output"])
    assert root["metadata"]["agent_prompt_version"] == AGENT_PROMPT_VERSION
    nodes = [o for o in langfuse.observations if o["name"].startswith("agent.") and o is not root]
    assert [o["metadata"]["node"] for o in nodes] == list(answer.nodes)
    for span in nodes:
        assert span["parent"] == ROOT_SPAN, span["name"]
        assert set(CONTRACT_METADATA) <= set(span["metadata"])
        assert set(CONTRACT_FIELDS) <= set(span["output"]), span["name"]
        if span["output"]["error"] is not None:
            assert span["level"] == "ERROR"


def run(agent: Agent, langfuse: RecordingLangfuse, **options: Any) -> AgentAnswer:
    answer = agent.run(QUESTION, AgentOptions(**options) if options else None)
    check_trace(langfuse, answer)
    return answer


def test_lookup_answered_at_once() -> None:
    agent, langfuse, _ = make_agent()
    answer = run(agent, langfuse)
    assert (answer.status, answer.grounded, answer.route, answer.rewrites) == (
        "answered",
        True,
        "lookup",
        0,
    )
    assert answer.nodes == (
        "route",
        "hybrid_search",
        "merge",
        "grade_context",
        "generate",
        "grounding_check",
    )
    assert answer.citations[0].chunk_id == "h" and answer.cost_usd is not None
    assert answer.chunk_ids == ("h", "x")


def test_structural_uses_only_the_graph() -> None:
    agent, langfuse, parts = make_agent(route="structural")
    answer = run(agent, langfuse)
    assert answer.route == "structural" and "hybrid_search" not in answer.nodes
    assert [c.tool for c in answer.tool_calls] == ["get_callers"]
    assert answer.chunk_ids == ("g1", "h") and parts["retriever"].searches == []


def test_both_runs_the_searches_in_parallel() -> None:
    agent, langfuse, _ = make_agent(route="both")
    answer = run(agent, langfuse)
    assert set(answer.chunk_ids) == {"g1", "h", "x"}
    assert answer.nodes[1:3] in (
        ("hybrid_search", "graph_search"),
        ("graph_search", "hybrid_search"),
    )


def test_one_loop() -> None:
    agent, langfuse, _ = make_agent(
        grades=[(0.4, {"x": "irrelevant"}, "jev"), (0.95, {}, "jev")],
        rewrites=[("Q2", None)],
        by_query={QUESTION: ["h", "x"], "Q2": ["y"]},
    )
    answer = run(agent, langfuse)
    assert answer.rewrites == 1 and answer.queries == (QUESTION, "Q2")
    assert set(answer.chunk_ids) == {"h", "y"} and answer.status == "answered"


def test_partial_after_the_rewrites() -> None:
    agent, langfuse, _ = make_agent(
        grades=[(0.3, {"h": "relevant"}, "jev")] * 3,
        rewrites=[("Q2", None), ("Q3", None)],
        by_query={QUESTION: ["h"], "Q2": ["y"], "Q3": ["z"]},
    )
    answer = run(agent, langfuse, max_rewrites=2)  # two rounds, as before 8.12
    assert answer.status == "partial" and answer.rewrites == 2 and answer.grounded is True


def test_refused_without_relevant_chunks() -> None:
    agent, langfuse, parts = make_agent(
        grades=[(0.1, {"h": "partial", "x": "partial"}, "jev")], checks=[]
    )
    answer = run(agent, langfuse, max_rewrites=0)
    assert answer.status == "refused" and answer.grounded is None and answer.citations == ()
    assert answer.nodes[-1] == "generate" and parts["answer_model"].seen == []


def test_revised_once() -> None:
    first = ANSWER + " It also logs it (fastapi/log.py:4)."
    agent, langfuse, _ = make_agent(checks=[[0.9, 0.2], [0.9]], answers=[first, ANSWER])
    answer = run(agent, langfuse)
    assert answer.revised and answer.grounded is True and answer.answer == ANSWER
    assert answer.nodes[-4:] == ("generate", "grounding_check", "generate", "grounding_check")


def test_failed_plan_searches_both_and_answers() -> None:
    agent, langfuse, _ = make_agent(route=None)
    answer = run(agent, langfuse)
    assert (answer.route, answer.route_reason, answer.route_confidence) == (
        "both",
        "plan_failed",
        None,
    )
    assert [e.node for e in answer.errors] == ["route"] and answer.status == "answered"
    (span,) = langfuse.named("agent.route")
    assert span["level"] == "ERROR"


def test_failed_grade_answers_partial_from_the_ungraded_pool() -> None:
    agent, langfuse, _ = make_agent(grades=[None])
    answer = run(agent, langfuse)
    assert answer.status == "partial" and [e.node for e in answer.errors] == ["grade_context"]


def test_failed_grounding_leaves_the_answer_unchecked() -> None:
    agent, langfuse, _ = make_agent(checks=[None])
    answer = run(agent, langfuse)
    assert answer.grounded is None and not answer.revised
    assert [e.node for e in answer.errors] == ["grounding_check"]


def test_failed_search_fails_the_run_and_the_trace_says_so() -> None:
    agent, langfuse, _ = make_agent(by_query={})  # the retriever raises KeyError
    with pytest.raises(KeyError):
        agent.run(QUESTION)
    (root,) = langfuse.named(ROOT_SPAN)
    assert root["level"] == "ERROR" and root["output"]["error"]["type"] == "KeyError"
    (span,) = langfuse.named("agent.hybrid_search")
    assert span["level"] == "ERROR"


def test_build_agent_uses_settings_and_the_given_components() -> None:
    settings = Settings(_env_file=None, agent_max_rewrites=1, agent_hybrid_top_k=7)
    _, _, parts = make_agent()
    agent = build_agent(settings, components=AgentComponents(**parts, lines=LINES))
    assert agent.options == AgentOptions(max_rewrites=1)
    assert agent.config.top_k == 7 and agent.config.answer_model == "claude-haiku-5-5"
    assert agent.run(QUESTION).status == "answered"  # untraced


def refusing_agent(settings: Settings, target: IndexTarget | None = None) -> Agent:
    """``build_agent`` on fakes whose retrieved chunks are never relevant."""
    _, _, parts = make_agent(grades=[(0.1, {"h": "partial", "x": "partial"}, "jev")])
    return build_agent(
        settings,
        components=AgentComponents(**parts, lines=LINES),
        options=AgentOptions(max_rewrites=0),
        target=target,
    )


def test_a_refusal_names_the_commit_of_the_target() -> None:
    """The app serves a newer release than the evaluation's pin; a refusal is about that one."""
    settings = Settings(_env_file=None)
    served = "2d6a884" + "0" * 33
    target = replace(IndexTarget.evaluation(settings), collection="served", commit=served)
    agent = refusing_agent(settings, target)
    answer = agent.run(QUESTION)
    assert answer.status == "refused" and "(at commit 2d6a884)" in answer.answer
    assert settings.target_repo_commit[:7] not in answer.answer
    # only the commit differs from the configuration the evaluation records
    assert agent.config == replace(AgentConfig.from_settings(settings), commit=served)


def test_a_refusal_names_the_pinned_commit_by_default() -> None:
    settings = Settings(_env_file=None)
    evaluation = IndexTarget.evaluation(settings)
    for agent in (refusing_agent(settings), refusing_agent(settings, evaluation)):
        answer = agent.run(QUESTION)
        assert answer.status == "refused" and "(at commit 0124309)" in answer.answer
        assert agent.config == AgentConfig.from_settings(settings)


@pytest.mark.integration
@pytest.mark.repo
def test_real_agent_answers_a_lookup_question() -> None:
    """Every real service, once: Qdrant, Voyage, Jev, Haiku and Sonnet (not traced)."""
    from codegraph.config import get_settings

    agent = build_agent(get_settings())
    answer = agent.run(
        "What status code does FastAPI return by default when request validation fails?"
    )
    assert answer.status in ("answered", "partial")
    assert answer.citations and not answer.outside_context
    assert "422" in answer.answer and answer.cost_usd is not None


def test_a_separate_rewriter_writes_the_rewrites() -> None:
    """8.12: the rewrite has its own writer (its own effort); entities stay with the writer."""
    agent, langfuse, parts = make_agent(
        grades=[(0.3, {"h": "relevant"}, "jev"), (0.95, {"h": "relevant"}, "jev")],
        by_query={QUESTION: ["h"], "Q2": ["y"]},
    )
    rewriter = Writer([("Q2", None)])
    components = AgentComponents(**parts, lines=LINES, rewriter=rewriter)
    agent = Agent(components, AgentConfig(commit="0124309abc"), prices=PRICES, langfuse=langfuse)
    answer = run(agent, langfuse)
    assert answer.rewrites == 1 and answer.queries[-1] == "Q2"
    assert rewriter.rewriter.seen and not parts["writer"].rewriter.seen


def test_the_agent_metadata_is_json() -> None:
    """8.12: the run file records the configuration, the context trim included."""
    import json

    from codegraph.agent.context import ContextTrim

    agent, _, parts = make_agent()
    config = AgentConfig(commit="0124309abc", context_trim=ContextTrim(30, 3, 12))
    agent = Agent(AgentComponents(**parts, lines=LINES), config, prices=PRICES)
    meta = json.loads(json.dumps(agent.metadata(agent.options)))
    assert meta["config"]["context_trim"] == {
        "test_max_lines": 30,
        "test_window": 3,
        "outline_max_entries": 12,
    }
