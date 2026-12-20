"""The condenser (Stage 10.7): fakes for every edge, and real Haiku answers on recorded
responses (``tests/fixtures/llm/condense-v3.json``). To record them again (after a prompt or
request change), run with an Anthropic key:

    CODEGRAPH_RECORD_LLM=1 uv run pytest tests/test_conversation_condenser.py
"""

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest

from codegraph.config import Settings
from codegraph.conversation.condenser import (
    ANSWER_EXCERPT_CHARS,
    CondenseOutput,
    Condenser,
    HistoryTurn,
    render,
)
from codegraph.conversation.prompts import CONVERSATION_PROMPT_VERSION
from codegraph.decider import Prices
from tests.decider_support import RecordingLangfuse, Recordings

RECORDINGS = Path(__file__).parent / "fixtures" / "llm" / "condense-v3.json"
RECORD = os.environ.get("CODEGRAPH_RECORD_LLM") == "1"
MODEL = "claude-haiku-5-5"
PRICES = Prices(Settings(_env_file=None).llm_prices_per_mtok)

HISTORY = [
    HistoryTurn(
        question="What does get_dependant build?",
        interpreted_as="What does get_dependant build?",
        answer=(
            "`get_dependant` builds a `Dependant` for an endpoint or dependency: it reads "
            "the signature, sorts each parameter into path, query, header, cookie or body "
            "parameters, and recurses into sub-dependencies "
            "(fastapi/dependencies/utils.py:265-340)."
        ),
        cited=("fastapi.dependencies.utils.get_dependant",),
    )
]


class FakeMessages:
    def __init__(self, reply: Any) -> None:
        self.reply, self.calls = reply, []

    def parse(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def fake(output: CondenseOutput | None, *, stop: str = "end_turn") -> tuple[Condenser, Any]:
    reply = SimpleNamespace(
        parsed_output=output,
        stop_reason=stop,
        model="claude-haiku-5-5",
        id="msg_1",
        usage=SimpleNamespace(input_tokens=300, output_tokens=40),
    )
    messages = FakeMessages(reply)
    langfuse = RecordingLangfuse()
    condenser = Condenser(
        SimpleNamespace(messages=messages), MODEL, prices=PRICES, langfuse=langfuse
    )
    return condenser, (messages, langfuse)


def test_no_history_or_as_written_calls_nothing() -> None:
    condenser, (messages, _) = fake(CondenseOutput(references=["it"], question="x"))
    first = condenser.condense("Who calls it?", [])
    assert (first.question, first.standalone, first.called) == ("Who calls it?", True, False)
    kept = condenser.condense("  Who calls it? ", HISTORY, as_written=True)
    assert kept.question == "  Who calls it? " and not kept.called
    assert messages.calls == []


def test_a_follow_up_is_rewritten_and_traced() -> None:
    condenser, (messages, langfuse) = fake(
        CondenseOutput(
            references=["it"],
            question=" Which functions call fastapi.dependencies.utils.get_dependant? ",
            entities=["fastapi.dependencies.utils.get_dependant", " "],
        )
    )
    result = condenser.condense("Who calls it?", HISTORY, session_id="conv_1")
    assert result.question == "Which functions call fastapi.dependencies.utils.get_dependant?"
    assert result.standalone is False and result.called and result.source == "model"
    assert result.entities == ("fastapi.dependencies.utils.get_dependant",)
    assert result.cost_usd == pytest.approx(300 * 0.10 / 1e6 + 40 * 0.50 / 1e6)
    (call,) = messages.calls
    assert call["thinking"] == {"type": "disabled"} and call["output_config"] == {"effort": "low"}
    assert call["output_format"] is CondenseOutput
    (generation,) = langfuse.observations
    assert generation["name"] == "conversation.condense" and generation["as_type"] == "generation"
    assert generation["metadata"]["request_id"] == "msg_1"
    assert generation["usage_details"] == {"input": 300, "output": 40}
    assert result.trace_id == "trace-1"


def test_a_reference_the_question_does_not_contain_is_ignored() -> None:
    condenser, _ = fake(
        CondenseOutput(references=["that scheme"], question="Who calls pkg.a.f directly?")
    )
    result = condenser.condense("Who calls pkg.a.f?", HISTORY)
    assert result.question == "Who calls pkg.a.f?" and result.standalone
    assert result.references == () and result.error is None


def test_listed_references_make_a_follow_up_whatever_else_the_model_says() -> None:
    condenser, _ = fake(CondenseOutput(references=["them"], question="Who calls pkg.a.f?"))
    result = condenser.condense("Who calls them?", HISTORY)
    assert result.question == "Who calls pkg.a.f?" and not result.standalone
    assert result.references == ("them",)


def test_a_standalone_answer_keeps_the_users_question_byte_for_byte() -> None:
    condenser, _ = fake(CondenseOutput(references=[], question="How is CORS handled?"))
    question = "how does fastapi handle CORS??  "
    result = condenser.condense(question, HISTORY)
    assert result.question == question and result.standalone and result.called
    assert result.source == "as_written"


@pytest.mark.parametrize(
    ("output", "stop"),
    [
        (CondenseOutput(references=["it"], question="   "), "end_turn"),
        (None, "end_turn"),
        (CondenseOutput(references=["it"], question="cut"), "max_tokens"),
        (CondenseOutput(references=["it"], question="no"), "refusal"),
    ],
)
def test_an_unusable_answer_sends_the_question_as_written(output, stop) -> None:
    condenser, _ = fake(output, stop=stop)
    result = condenser.condense("Who calls it?", HISTORY)
    assert result.question == "Who calls it?" and result.standalone and result.error


def test_a_failed_call_never_fails_the_turn() -> None:
    error = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://x"))
    condenser, (_, langfuse) = fake(None)
    condenser.client.messages.reply = error
    result = condenser.condense("Who calls it?", HISTORY)
    assert result.question == "Who calls it?" and result.called and "APIConnection" in result.error
    assert langfuse.observations[0]["level"] == "ERROR"


def test_the_prompt_sees_short_answers_and_the_cited_names() -> None:
    long = HistoryTurn("q", "q", "a" * 5000, ("pkg.f",))
    text = render([long], "Who calls it?")
    assert "a" * ANSWER_EXCERPT_CHARS in text and "a" * (ANSWER_EXCERPT_CHARS + 1) not in text
    assert '"cited": ["pkg.f"]' in text and '"new_question": "Who calls it?"' in text


def test_the_record_names_the_prompt_and_settings() -> None:
    condenser, _ = fake(None)
    assert condenser.record == {
        "prompt_version": CONVERSATION_PROMPT_VERSION,
        "model": MODEL,
        "effort": "low",
        "thinking": "disabled",
        "max_tokens": 1024,
    }


# --- real Haiku answers, recorded ------------------------------------------------------------


@pytest.fixture(scope="module")
def recordings():  # type: ignore[no-untyped-def]
    store = Recordings(
        RECORDINGS, record=RECORD, how="record with CODEGRAPH_RECORD_LLM=1 and an Anthropic key"
    )
    yield store
    store.save()


def recorded_condenser(recordings: Recordings) -> Condenser:
    key = Settings().anthropic_api_key if RECORD else None
    client = anthropic.Anthropic(
        api_key=key.get_secret_value() if key else "test-key",
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(recordings.handle)),
        max_retries=0,
    )
    return Condenser(client, MODEL, prices=PRICES)


def test_haiku_resolves_a_pronoun_from_the_cited_names(recordings: Recordings) -> None:
    result = recorded_condenser(recordings).condense("Who calls it?", HISTORY)
    assert result.called and result.error is None and result.standalone is False
    assert "get_dependant" in result.question
    assert result.model.startswith("claude-haiku") and result.cost_usd > 0


def test_haiku_passes_a_topic_switch_through(recordings: Recordings) -> None:
    question = "How does FastAPI add CORS headers to responses?"
    result = recorded_condenser(recordings).condense(question, HISTORY)
    assert result.error is None and result.standalone is True and result.question == question


def test_haiku_keeps_a_follow_up_that_names_its_subject(recordings: Recordings) -> None:
    question = "Which tests cover fastapi.dependencies.utils.solve_dependencies?"
    result = recorded_condenser(recordings).condense(question, HISTORY)
    assert result.error is None and result.question == question and result.standalone


# condense-v2's two cases, from v1's misses on the dev conversation set (10.8)


def test_haiku_copies_a_complete_question_character_for_character(recordings: Recordings) -> None:
    history = [
        HistoryTurn(
            question="How do I run code at startup with a lifespan function in FastAPI?",
            interpreted_as="How do I run code at startup with a lifespan function in FastAPI?",
            answer="Pass an async context manager as lifespan= to FastAPI(...): the code before "
            "its yield runs at startup (fastapi/applications.py:1-2).",
            cited=("fastapi.applications.FastAPI.__init__",),
        )
    ]
    question = (
        'Can I use a lifespan function and @app.on_event("startup") handlers in the same app?'
    )
    result = recorded_condenser(recordings).condense(question, history)
    assert result.error is None and result.standalone and result.question == question


def test_haiku_resolves_them_in_an_otherwise_complete_question(recordings: Recordings) -> None:
    history = [
        HistoryTurn(
            question="How do FastAPI's API key security classes work?",
            interpreted_as="How do FastAPI's API key security classes work?",
            answer="APIKeyQuery, APIKeyHeader and APIKeyCookie read the key from a query "
            "parameter, a header or a cookie (fastapi/security/api_key.py:1-2).",
            cited=("fastapi.security.api_key.APIKeyHeader",),
        )
    ]
    question = "Can I turn on built-in rate limiting for routes that use them?"
    result = recorded_condenser(recordings).condense(question, history)
    assert result.error is None and result.standalone is False
    assert "apikey" in result.question.lower().replace(" ", "")


def test_entities_match_across_spelling() -> None:
    from codegraph.evaluation.conversation_eval import entities_kept

    assert entities_kept("protected by an APIKeyQuery dependency", ["API key"])
    assert entities_kept("who calls get-dependant?", ["get_dependant"])
    assert entities_kept("fastapi.routing.APIRouter.get", ["APIRouter"])
    assert not entities_kept("Can I rate limit routes?", ["API key"])
