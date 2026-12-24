"""Stage 7.6: the grounding check, the one revision, and the edges around them."""

from typing import Any

import pytest
from langchain_core.messages import AIMessage
from langgraph.graph import END, START, StateGraph

from codegraph.agent.answer import make_generate
from codegraph.agent.grounding import after_generate, after_grounding, make_grounding_check
from codegraph.agent.models import AgentAnswer, AgentOptions, Draft
from codegraph.agent.node import NodeCall, traced_node
from codegraph.agent.state import AgentState, initial_state
from codegraph.agent.usage import NodeUsage
from codegraph.decider import DeciderError
from codegraph.decider.models import DecisionMeta, GroundingResult, SentenceVerdict
from tests.decider_support import RecordingLangfuse
from tests.test_agent_answer import (
    COMMIT,
    LINES,
    PRICES,
    answer_state,
)


def node_call() -> NodeCall:
    return NodeCall("grounding_check", 0, AgentOptions(), NodeUsage(PRICES))


class ScriptedChecker:
    """Each check takes the next list of yes probabilities (None: every backend failed);
    a backend of "llm" reports a verdict and a confidence instead, like Haiku."""

    def __init__(self, script: list[list[float] | None], backend: str = "jev") -> None:
        self.script, self.backend = script, backend
        self.seen: list[tuple[str, list[str]]] = []

    def check_grounding(self, question: str, answer: str, documents: list[Any]):
        self.seen.append((answer, [d.metadata["chunk_id"] for d in documents]))
        ps = self.script.pop(0)
        if ps is None:
            raise DeciderError("every backend failed")
        sentences = []
        for i, p in enumerate(ps):
            if self.backend == "llm":
                verdict = SentenceVerdict(
                    index=i, text=f"S{i}.", supported=p >= 0.5, confidence=p if p >= 0.5 else 1 - p
                )
            else:
                verdict = SentenceVerdict(
                    index=i,
                    text=f"S{i}.",
                    supported=p >= 0.5,
                    confidence=abs(2 * p - 1),
                    probability=p,
                )
            sentences.append(verdict)
        meta = DecisionMeta(backend=self.backend, model="jev-1.14.0")
        return GroundingResult(sentences=tuple(sentences), meta=meta)


def drafted(
    text: str = "It sends 422 (fastapi/exception_handlers.py:20-26).",
    revision: bool = False,
    **state: Any,
) -> dict[str, Any]:
    from codegraph.agent.citations import check_citations, parse_citations

    base = answer_state({"h": "relevant"}, True)
    docs = list(base["pool"].values())
    draft = Draft(
        text=text,
        status="answered",
        revision=revision,
        citations=tuple(check_citations(parse_citations(text), docs)),
        chunk_ids=tuple(base["pool"]),
    )
    return {**base, "drafts": [draft], **state}


# --- the check --------------------------------------------------------------------------------


def test_grounded_draft_ends_the_run() -> None:
    checker = ScriptedChecker([[0.9, 0.7]])
    outcome = make_grounding_check(checker, 0.5)(drafted(), node_call())
    (record,) = outcome.update["groundings"]
    assert (record.grounded, record.unsupported, record.revise) == (True, (), False)
    assert outcome.confidence == 1.0 and checker.seen[0][1] == ["h", "x"]
    assert after_grounding({**drafted(), "groundings": [record]}) == END


def test_unsupported_sentence_asks_for_one_revision() -> None:
    outcome = make_grounding_check(ScriptedChecker([[0.9, 0.3]]), 0.5)(drafted(), node_call())
    (record,) = outcome.update["groundings"]
    assert (record.grounded, record.unsupported, record.revise) == (False, ("S1.",), True)
    assert outcome.confidence == 0.5
    assert after_grounding({**drafted(), "groundings": [record]}) == "generate"


def test_a_revision_is_never_revised_again() -> None:
    outcome = make_grounding_check(ScriptedChecker([[0.2]]), 0.5)(
        drafted(revision=True), node_call()
    )
    (record,) = outcome.update["groundings"]
    assert record.grounded is False and record.revise is False
    assert outcome.decision["revision_checked"] is True


def test_citation_outside_the_context_asks_for_a_revision() -> None:
    state = drafted("It logs (fastapi/logging.py:4).")
    outcome = make_grounding_check(ScriptedChecker([[0.9]]), 0.5)(state, node_call())
    (record,) = outcome.update["groundings"]
    assert record.grounded is True and record.outside_context == ("fastapi/logging.py:4",)
    assert record.revise is True


def test_haiku_confidence_becomes_a_yes_probability() -> None:
    # Haiku says unsupported with confidence 0.6: yes probability 0.4, under 0.5.
    outcome = make_grounding_check(ScriptedChecker([[0.4]], backend="llm"), 0.5)(
        drafted(), node_call()
    )
    assert outcome.update["groundings"][0].unsupported == ("S0.",)
    assert outcome.decision["sentences"][0]["p_supported"] == pytest.approx(0.4)


@pytest.mark.parametrize(
    ("text", "revise"),
    [("Fine (fastapi/exception_handlers.py:21).", False), ("Off (fastapi/zz.py:1).", True)],
)
def test_failed_check_leaves_the_draft_unchecked(text: str, revise: bool) -> None:
    outcome = make_grounding_check(ScriptedChecker([None]), 0.5)(drafted(text), node_call())
    (record,) = outcome.update["groundings"]
    assert record.grounded is None and record.revise is revise
    assert isinstance(outcome.error, DeciderError)


def test_refusal_is_not_checked() -> None:
    refused = Draft(text="No.", status="refused")
    assert after_generate({**initial_state("Q"), "drafts": [refused]}) == END
    assert after_generate(drafted()) == "grounding_check"


# --- the revision -----------------------------------------------------------------------------


class TwoAnswers:
    """A chat model whose first answer has an unsupported sentence and whose second drops it."""

    def __init__(self, texts: list[str]) -> None:
        self.texts = texts
        self.seen: list[list[Any]] = []

    def invoke(self, messages: list[Any], config: Any = None) -> AIMessage:
        self.seen.append(messages)
        return AIMessage(
            content=self.texts.pop(0),
            usage_metadata={"input_tokens": 3000, "output_tokens": 100, "total_tokens": 3100},
            response_metadata={"model_name": "claude-sonnet-5-5", "stop_reason": "end_turn"},
        )


def run(checks: list[list[float] | None], texts: list[str]) -> tuple[dict, TwoAnswers, Any]:
    langfuse = RecordingLangfuse()
    model, checker = TwoAnswers(texts), ScriptedChecker(checks)
    nodes = {
        "generate": make_generate(model, LINES, commit=COMMIT),
        "grounding_check": make_grounding_check(checker, 0.5),
    }
    builder = StateGraph(AgentState, context_schema=AgentOptions)
    for name, fn in nodes.items():
        builder.add_node(name, traced_node(name, fn, prices=PRICES, langfuse=langfuse))
    builder.add_edge(START, "generate")
    builder.add_conditional_edges("generate", after_generate, ["grounding_check", END])
    builder.add_conditional_edges("grounding_check", after_grounding, ["generate", END])
    state = {**answer_state({"h": "relevant"}, True), "route": "lookup"}
    final = builder.compile().invoke(state, context=AgentOptions())
    return final, model, langfuse


FIRST = "It sends 422 (fastapi/exception_handlers.py:20-26). It also logs it (fastapi/log.py:4)."
SECOND = "It sends 422 (fastapi/exception_handlers.py:20-26)."


def test_revision_fixes_the_answer() -> None:
    final, model, langfuse = run([[0.9, 0.2], [0.95]], [FIRST, SECOND])
    assert [s.node for s in final["steps"]] == [
        "generate",
        "grounding_check",
        "generate",
        "grounding_check",
    ]
    first, second = final["drafts"]
    assert not first.revision and second.revision and second.text == SECOND
    # The revision saw its first answer and what to fix.
    _, _, previous, problems = model.seen[1]
    assert previous.content == FIRST
    assert 'Not supported by the context: "S1."' in problems.content
    assert "Cites lines that are not in the context: fastapi/log.py:4" in problems.content
    answer = AgentAnswer.from_state(final)
    assert (answer.answer, answer.grounded, answer.revised) == (SECOND, True, True)
    assert len(langfuse.named("agent.generate")) == 2


def test_still_ungrounded_after_the_revision_is_returned_flagged() -> None:
    final, _, _ = run([[0.9, 0.2], [0.3]], [FIRST, FIRST])
    assert len(final["drafts"]) == 2  # no third draft
    answer = AgentAnswer.from_state(final)
    assert answer.grounded is False and answer.unsupported == ("S0.",) and answer.revised


def test_grounded_first_draft_needs_no_revision() -> None:
    final, model, _ = run([[0.9]], [SECOND])
    assert len(model.seen) == 1 and AgentAnswer.from_state(final).grounded is True


def test_not_found_sentence_is_left_out_of_the_check() -> None:
    from codegraph.agent.prompts import NOT_FOUND

    class Checker(ScriptedChecker):
        def check_grounding(self, question, answer, documents):
            result = super().check_grounding(question, answer, documents)
            last = result.sentences[-1].model_copy(update={"text": f"{NOT_FOUND} the tests."})
            return result.model_copy(update={"sentences": (*result.sentences[:-1], last)})

    outcome = make_grounding_check(Checker([[0.9, 0.1]]), 0.5)(drafted(), node_call())
    (record,) = outcome.update["groundings"]
    assert record.grounded is True and record.revise is False
    assert len(outcome.decision["sentences"]) == 1


def test_answer_records_each_grading_round() -> None:
    final, _, _ = run([[0.9]], [SECOND])
    answer = AgentAnswer.from_state(final)
    (grade,) = answer.grades
    assert grade["sufficient"] is True and grade["threshold"] == 0.9
    assert (grade["relevant"], grade["chunks"], grade["failed"]) == (1, 1, False)


def test_what_the_name_lookup_said_is_evidence_for_the_check() -> None:
    """R2: "FastAPI has no `ttl`" rests on the lookup, which no chunk holds."""
    seen: list[list[str]] = []

    class Checker(ScriptedChecker):
        def check_grounding(self, question, answer, documents):  # type: ignore[no-untyped-def]
            seen.append([d.page_content for d in documents])
            return super().check_grounding(question, answer, documents)

    for facts in ((), ("`ttl` is not a parameter of `get`.",)):
        state = drafted("FastAPI has no `ttl` parameter here.")
        state["drafts"] = [state["drafts"][-1].model_copy(update={"lookup": facts})]
        make_grounding_check(Checker([[0.9]]), 0.5)(state, node_call())
    assert len(seen[1]) == len(seen[0]) + 1 and "`ttl` is not a parameter" in seen[1][-1]
