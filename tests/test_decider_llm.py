"""The Haiku backend on recorded responses (Stage 6.5).

Requests are answered from ``tests/fixtures/llm/recorded-v1.json``: real Anthropic responses
keyed by the request body. To record them again (after a prompt or request change), run with
an Anthropic key:

    CODEGRAPH_RECORD_LLM=1 uv run pytest tests/test_decider_llm.py
"""

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest

from codegraph.config import MissingSecretError, Settings
from codegraph.decider import Decider, DeciderError, Prices
from codegraph.decider.llm import LLMBackend
from tests.decider_contract import DeciderContract
from tests.decider_support import ANSWER, DOCUMENTS, QUESTION, RecordingLangfuse, Recordings

RECORDINGS = Path(__file__).parent / "fixtures" / "llm" / "recorded-v1.json"
RECORD = os.environ.get("CODEGRAPH_RECORD_LLM") == "1"
MODEL = "claude-haiku-5-5"


@pytest.fixture(scope="module")
def recordings():  # type: ignore[no-untyped-def]
    store = Recordings(
        RECORDINGS, record=RECORD, how="record with CODEGRAPH_RECORD_LLM=1 and an Anthropic key"
    )
    yield store
    store.save()


def _client(handler: Callable[[httpx2.Request], httpx2.Response]) -> anthropic.Anthropic:
    key = Settings().anthropic_api_key if RECORD else None
    return anthropic.Anthropic(
        api_key=key.get_secret_value() if key else "test-key",
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)),
        max_retries=0,
    )


def _backend(handler: Callable[[httpx2.Request], httpx2.Response]) -> LLMBackend:
    return LLMBackend(_client(handler), MODEL)


def _server_error(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(
        500, json={"type": "error", "error": {"type": "api_error", "message": "boom"}}
    )


class TestLLMContract(DeciderContract):
    @pytest.fixture
    def make_backend(self, recordings: Recordings):  # type: ignore[no-untyped-def]
        return lambda: _backend(recordings.handle)

    @pytest.fixture
    def make_failing_backend(self):  # type: ignore[no-untyped-def]
        return lambda: _backend(_server_error)


# --- Haiku-specific behaviour ----------------------------------------------------------------


def test_haiku_reports_its_model_tokens_and_settings(recordings: Recordings) -> None:
    langfuse = RecordingLangfuse()
    plan = Decider([_backend(recordings.handle)], langfuse=langfuse).plan(QUESTION)
    (call,) = plan.meta.calls
    assert call.model.startswith("claude-haiku") and call.usage["input"] > 0
    assert call.request_id and call.request_id.startswith("msg_")
    (generation,) = langfuse.of_type("generation")
    assert generation["name"] == "llm.plan"
    assert generation["model_parameters"] == {
        "effort": "medium",
        "thinking": "adaptive",
        "max_tokens": 4096,
    }
    assert plan.route.probabilities == {}  # Haiku reports a confidence only


def test_grounding_numbers_the_sentences(recordings: Recordings) -> None:
    langfuse = RecordingLangfuse()
    result = Decider([_backend(recordings.handle)], langfuse=langfuse).check_grounding(
        QUESTION, ANSWER, DOCUMENTS
    )
    (generation,) = langfuse.of_type("generation")
    sent = json.loads(generation["input"]["user"])["answer_sentences"]
    assert [s["index"] for s in sent] == [0, 1]
    assert [s.index for s in result.sentences] == [0, 1]


def _answering(
    output: dict[str, Any], stop_reason: str = "end_turn"
) -> Callable[[httpx2.Request], httpx2.Response]:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "id": "msg_test",
                "type": "message",
                "role": "assistant",
                "model": MODEL,
                "content": [{"type": "text", "text": json.dumps(output)}],
                "stop_reason": stop_reason,
                "stop_sequence": None,
                "usage": {"input_tokens": 50, "output_tokens": 20},
            },
        )

    return handler


PLAN = {"route": "lookup", "route_confidence": 0.9, "tests": "include", "tests_confidence": 0.7}


def test_a_crafted_plan_reads_back() -> None:
    plan = Decider([_backend(_answering(PLAN))]).plan(QUESTION)
    assert (plan.route.label, plan.route.confidence, plan.tests.label) == ("lookup", 0.9, "include")
    assert plan.meta.calls[0].usage == {"input": 50, "output": 20}


@pytest.mark.parametrize(
    ("output", "stop_reason", "message"),
    [
        ({**PLAN, "route_confidence": 1.5}, "end_turn", "outside"),
        (PLAN, "refusal", "stopped: refusal"),
        (PLAN, "max_tokens", "stopped: max_tokens"),
        ({**PLAN, "route": "somewhere"}, "end_turn", "does not parse"),
    ],
)
def test_unusable_answers_are_decider_errors(
    output: dict[str, Any], stop_reason: str, message: str
) -> None:
    with pytest.raises(DeciderError, match=message):
        Decider([_backend(_answering(output, stop_reason))]).plan(QUESTION)


def test_verdicts_must_cover_every_sentence() -> None:
    output = {"verdicts": [{"index": 0, "supported": True, "confidence": 0.8}]}
    with pytest.raises(DeciderError, match="one verdict per sentence"):
        Decider([_backend(_answering(output))]).check_grounding(QUESTION, ANSWER, DOCUMENTS)


def test_a_server_error_is_a_decider_error_with_its_cause() -> None:
    with pytest.raises(DeciderError, match="InternalServerError"):
        Decider([_backend(_server_error)]).plan(QUESTION)


def test_from_settings_needs_the_key_and_reads_the_settings() -> None:
    with pytest.raises(MissingSecretError):
        LLMBackend.from_settings(Settings(_env_file=None, anthropic_api_key=None))
    backend = LLMBackend.from_settings(
        Settings(
            _env_file=None,
            anthropic_api_key="k",
            decider_llm_effort="medium",
            decider_llm_thinking="adaptive",
        )
    )
    assert (backend.name, backend.model) == ("llm", "claude-haiku-5-5")
    assert backend.cache_identity == "claude-haiku-5-5|effort=medium|thinking=adaptive|max=4096"


# --- Against the real service ----------------------------------------------------------------


@pytest.fixture(scope="module")
def live_decider() -> Decider:
    settings = Settings()
    if settings.anthropic_api_key is None:
        pytest.skip("ANTHROPIC_API_KEY is not set")
    return Decider(
        [LLMBackend.from_settings(settings)], prices=Prices(settings.decider_prices_per_mtok)
    )


@pytest.mark.integration
def test_live_plan(live_decider: Decider) -> None:
    plan = live_decider.plan("Which functions call solve_dependencies?")
    assert plan.route.label == "structural"
    assert plan.meta.cost_usd is not None  # the reported model has a configured price


@pytest.mark.integration
def test_live_grade(live_decider: Decider) -> None:
    grade = live_decider.grade_context(QUESTION, DOCUMENTS)
    assert [c.chunk_id for c in grade.chunks] == [d.metadata["chunk_id"] for d in DOCUMENTS]


@pytest.mark.integration
def test_live_grounding(live_decider: Decider) -> None:
    result = live_decider.check_grounding(QUESTION, ANSWER, DOCUMENTS)
    assert len(result.sentences) == 2


@pytest.mark.parametrize(
    ("backend", "fallback", "expected"),
    [("jev", "llm", ["jev", "llm"]), ("llm", "jev", ["llm", "jev"]), ("llm", "none", ["llm"])],
)
def test_the_real_backends_switch_in_configuration(
    backend: str, fallback: str, expected: list[str], tmp_path: Path
) -> None:
    from codegraph.decider import make_decider
    from codegraph.decider.jev import JevBackend

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        typesafe_api_key="k",
        anthropic_api_key="k",
        decider_backend=backend,
        decider_fallback=fallback,
    )
    decider = make_decider(settings, use_cache=False)
    assert [b.name for b in decider.backends] == expected
    kinds = {"jev": JevBackend, "llm": LLMBackend}
    assert all(isinstance(b, kinds[b.name]) for b in decider.backends)
