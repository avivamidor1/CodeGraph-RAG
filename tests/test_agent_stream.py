"""Stage 10.3: ``Agent.stream`` reports each node as it finishes and ends with the answer that
``Agent.run`` returns; trace links never fail a run, even with Langfuse unreachable."""

import copy
import time
import uuid
from typing import Any

import pytest

from codegraph.agent.models import AgentAnswer, AgentOptions, NodeEvent
from codegraph.tracing import TraceLinks
from tests.test_agent_e2e import QUESTION, check_trace, make_agent


def collect(agent, **options: Any) -> tuple[list[NodeEvent], AgentAnswer]:
    items = list(agent.stream(QUESTION, AgentOptions(**options) if options else None))
    *events, answer = items
    assert isinstance(answer, AgentAnswer)
    assert all(isinstance(e, NodeEvent) for e in events)
    return events, answer


def same_run(a: AgentAnswer, b: AgentAnswer) -> None:
    """Equal answers, apart from the timings."""
    skip = {"elapsed_ms", "steps"}
    assert a.model_dump(exclude=skip) == b.model_dump(exclude=skip)
    assert [s.model_dump(exclude={"elapsed_ms"}) for s in a.steps] == [
        s.model_dump(exclude={"elapsed_ms"}) for s in b.steps
    ]


SCENARIOS = {
    "lookup": {},
    "structural": {"route": "structural"},
    "both": {"route": "both"},
    "one loop": {
        "grades": [(0.4, {"x": "irrelevant"}, "jev"), (0.95, {}, "jev")],
        "rewrites": [("Q2", None)],
        "by_query": {QUESTION: ["h", "x"], "Q2": ["y"]},
    },
    "refused": {"grades": [(0.1, {"h": "partial", "x": "partial"}, "jev")], "checks": []},
}
OPTIONS = {"refused": {"max_rewrites": 0}}  # as test_agent_e2e's refusal


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_the_stream_ends_with_the_answer_run_returns(name: str) -> None:
    streamed, langfuse, _ = make_agent(**copy.deepcopy(SCENARIOS[name]))
    options = OPTIONS.get(name, {})
    events, answer = collect(streamed, **options)
    check_trace(langfuse, answer)  # one root, every node a child span: the same trace
    assert tuple(e.node for e in events) == answer.nodes
    assert [(e.node, e.round, e.error) for e in events] == [
        (s.node, s.round, s.error) for s in answer.steps
    ]
    ran, _, _ = make_agent(**copy.deepcopy(SCENARIOS[name]))
    same_run(answer, ran.run(QUESTION, AgentOptions(**options) if options else None))


def test_each_event_summarizes_its_node() -> None:
    agent, _, _ = make_agent(
        route="both",
        grades=[(0.4, {"x": "irrelevant"}, "jev"), (0.95, {}, "jev")],
        rewrites=[("Q2", None)],
        by_query={QUESTION: ["h", "x"], "Q2": ["y"]},
    )
    events, answer = collect(agent)
    by_node: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        by_node.setdefault(event.node, []).append(event.summary)
    assert by_node["route"] == [{"route": "both", "reason": "decided", "confidence": 0.9}]
    assert by_node["hybrid_search"][0]["query"] == QUESTION
    assert by_node["hybrid_search"][1]["query"] == "Q2"
    assert by_node["graph_search"][0]["tool_calls"] == [
        {"tool": "get_callers", "arguments": {"name": "f"}, "error": None}
    ]
    first, second = by_node["grade_context"]
    assert (first["p_sufficient"], first["sufficient"], first["next"]) == (
        0.4,
        False,
        "rewrite_query",
    )
    assert first["irrelevant"] == 1 and second["sufficient"] is True
    assert by_node["rewrite_query"] == [{"query": "Q2", "stopped": False}]
    assert by_node["generate"][-1]["status"] == answer.status
    assert by_node["grounding_check"] == [{"grounded": True, "unsupported": 0, "revise": False}]
    assert all(e.cost_usd is not None for e in events)


def test_a_stream_left_early_closes_its_spans() -> None:
    agent, langfuse, _ = make_agent()
    stream = agent.stream(QUESTION)
    first = next(stream)
    assert isinstance(first, NodeEvent) and first.node == "route"
    stream.close()  # a client that disconnected
    assert langfuse._stack.get() == ()  # no span left open
    assert langfuse.named("agent.run")[0].get("output") is None  # it never answered
    # The agent is still usable.
    assert agent.run(QUESTION).status == "answered"


def test_trace_attributes_go_to_langfuse(monkeypatch) -> None:
    import langfuse

    seen: list[dict[str, Any]] = []
    real = langfuse.propagate_attributes

    def spy(**kwargs: Any):
        seen.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(langfuse, "propagate_attributes", spy)
    agent, _, _ = make_agent()
    agent.run(
        QUESTION,
        trace_attributes={"user_id": "key-1", "session_id": "conv-1", "tags": ["source:api"]},
    )
    (kwargs,) = seen
    assert kwargs["user_id"] == "key-1" and kwargs["session_id"] == "conv-1"
    assert kwargs["tags"][0] == "agent" and kwargs["tags"][-1] == "source:api"
    with pytest.raises(ValueError, match="unknown trace attributes"):
        agent.run(QUESTION, trace_attributes={"question": "no"})


class Links:
    def __init__(self, fail: bool = False) -> None:
        self.fail, self.calls = fail, 0

    def get_trace_url(self, *, trace_id: str) -> str:
        self.calls += 1
        if self.fail:
            raise ConnectionError("Connection refused")
        return f"http://host.docker.internal:3000/project/p1/traces/{trace_id}"


def test_trace_links_are_for_the_browser_and_never_raise() -> None:
    client = Links()
    links = TraceLinks(
        client, base_url="http://host.docker.internal:3000/", public_url="http://localhost:3000"
    )
    assert links.url("t1") == "http://localhost:3000/project/p1/traces/t1"
    assert links.url(None) is None and TraceLinks(None).url("t1") is None

    known = TraceLinks(client, base_url="http://lf:3000", project_id="p9")
    assert known.url("t2") == "http://lf:3000/project/p9/traces/t2"
    assert client.calls == 1  # the project id was known: no call

    down = Links(fail=True)
    links = TraceLinks(down, base_url="http://lf:3000", retry_s=60)
    assert links.url("t3") is None and links.url("t4") is None
    assert down.calls == 1  # not asked again within the minute
    links = TraceLinks(down, base_url="http://lf:3000", retry_s=0)
    assert links.url("t5") is None and links.url("t6") is None and down.calls == 3


def test_the_agent_answers_with_langfuse_unreachable() -> None:
    """10.1's finding: a real Langfuse client pointed at a closed port used to fail every
    run (its trace URL lookup raised inside the run). Now the run answers, without a link."""
    from langfuse import Langfuse

    from codegraph.agent.graph import Agent

    client = Langfuse(
        public_key=f"pk-lf-{uuid.uuid4().hex}",
        secret_key="sk-lf-test",
        base_url="http://127.0.0.1:9",
        timeout=1,
        flush_at=1000,
    )
    try:
        fake, _, _ = make_agent(
            grades=[(0.95, {}, "jev")] * 3,
            checks=[[0.9]] * 3,
            answers=["It sends 422 (h.py:1-2)."] * 3,
        )
        agent = Agent(fake.components, fake.config, prices=fake_prices(), langfuse=client)
        started = time.perf_counter()
        answers = [agent.run(QUESTION) for _ in range(3)]
        assert time.perf_counter() - started < 10
        for answer in answers:
            assert answer.status == "answered"
            assert answer.trace_id and answer.trace_url is None
    finally:
        client.shutdown()


def fake_prices():
    from tests.test_agent_answer import PRICES

    return PRICES
