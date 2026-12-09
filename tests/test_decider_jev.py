"""The Jev backend on recorded responses (Stage 6.4).

Every request the tests make is answered from ``tests/fixtures/jev/recorded-v1.json``: real
Jev responses, keyed by the request body. To record them again (after a prompt or request
change), run with a TypeSafe key:

    CODEGRAPH_RECORD_JEV=1 uv run pytest tests/test_decider_jev.py

A request with no recording fails and says so, so a changed request is never answered with
a stale response.
"""

import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from typesafe_sdk import RetryPolicy, TypeSafeClient

from codegraph.config import MissingSecretError, Settings
from codegraph.decider import Decider, DeciderError, Prices
from codegraph.decider.jev import JevBackend, _noul
from tests.decider_contract import DeciderContract
from tests.decider_support import ANSWER, DOCUMENTS, QUESTION, RecordingLangfuse

RECORDINGS = Path(__file__).parent / "fixtures" / "jev" / "recorded-v1.json"
RECORD = os.environ.get("CODEGRAPH_RECORD_JEV") == "1"
MODEL = "jev-latest"


def _key(request: httpx2.Request) -> str:
    body = json.loads(request.content or b"{}")
    text = request.url.path + "\n" + json.dumps(body, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Recordings:
    """Recorded responses by request; in record mode, real requests fill it."""

    def __init__(self) -> None:
        self.entries: dict[str, Any] = (
            json.loads(RECORDINGS.read_text(encoding="utf-8")) if RECORDINGS.exists() else {}
        )
        self.real = httpx2.HTTPTransport() if RECORD else None
        self.changed = False

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        key = _key(request)
        if self.real is not None and key not in self.entries:
            response = self.real.handle_request(request)
            response.read()
            self.entries[key] = {
                "status": response.status_code,
                "request_id": response.headers.get("x-typesafe-request-id"),
                "body": json.loads(response.content),
            }
            self.changed = True
        entry = self.entries.get(key)
        if entry is None:
            pytest.fail(
                "no recorded Jev response for this request: "
                "record with CODEGRAPH_RECORD_JEV=1 and a TypeSafe key"
            )
        headers = {"content-type": "application/json"}
        if entry["request_id"]:
            headers["x-typesafe-request-id"] = entry["request_id"]
        return httpx2.Response(entry["status"], json=entry["body"], headers=headers)

    def save(self) -> None:
        if self.changed:
            RECORDINGS.parent.mkdir(parents=True, exist_ok=True)
            RECORDINGS.write_text(
                json.dumps(self.entries, indent=1, sort_keys=True, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )


@pytest.fixture(scope="module")
def recordings():  # type: ignore[no-untyped-def]
    store = Recordings()
    yield store
    store.save()


def _client(handler: Callable[[httpx2.Request], httpx2.Response]) -> TypeSafeClient:
    key = Settings().typesafe_api_key if RECORD else None
    return TypeSafeClient(
        api_key=key.get_secret_value() if key else "test-key",
        model=MODEL,
        transport=httpx2.MockTransport(handler),
        compression=False,
        retry=RetryPolicy(max_retries=0),
    )


def _server_error(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(500, json={"detail": "boom"})


class TestJevContract(DeciderContract):
    @pytest.fixture
    def make_backend(self, recordings: Recordings):  # type: ignore[no-untyped-def]
        return lambda: JevBackend(_client(recordings.handle), MODEL)

    @pytest.fixture
    def make_failing_backend(self):  # type: ignore[no-untyped-def]
        return lambda: JevBackend(_client(_server_error), MODEL)


# --- Jev-specific behaviour ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("p", "decision", "confidence"),
    [(0.9, True, 0.8), (0.5, True, 0.0), (0.2, False, 0.6), (0.0, False, 1.0)],
)
def test_a_noul_is_decided_at_one_half(p: float, decision: bool, confidence: float) -> None:
    got = _noul(p)
    assert got[0] is decision and got[1] == pytest.approx(confidence)


def test_jev_reports_its_model_tokens_and_request_id(recordings: Recordings) -> None:
    langfuse = RecordingLangfuse()
    decider = Decider([JevBackend(_client(recordings.handle), MODEL)], langfuse=langfuse)
    plan = decider.plan(QUESTION)
    (call,) = plan.meta.calls
    assert call.model.startswith("jev-") and call.model != MODEL  # the concrete version
    assert call.usage["input"] > 0
    assert call.request_id
    (generation,) = langfuse.of_type("generation")
    assert generation["name"] == "jev.plan"
    assert set(generation["input"]["questions"]) == {"route", "tests"}
    assert set(plan.route.probabilities) == {"lookup", "structural", "both"}


def test_grading_asks_one_choice_per_chunk_and_one_noul(recordings: Recordings) -> None:
    langfuse = RecordingLangfuse()
    decider = Decider([JevBackend(_client(recordings.handle), MODEL)], langfuse=langfuse)
    grade = decider.grade_context(QUESTION, DOCUMENTS)
    (generation,) = langfuse.of_type("generation")
    questions = generation["input"]["questions"]
    assert list(questions) == ["chunk_0", "chunk_1", "chunk_2", "sufficient"]
    assert questions["chunk_0"]["type"] == "choice" and questions["sufficient"]["type"] == "noul"
    assert grade.sufficient.probability is not None
    assert grade.chunks[0].label == "relevant"  # the handler that returns the 422


def test_grounding_asks_one_noul_per_sentence(recordings: Recordings) -> None:
    langfuse = RecordingLangfuse()
    decider = Decider([JevBackend(_client(recordings.handle), MODEL)], langfuse=langfuse)
    result = decider.check_grounding(QUESTION, ANSWER, DOCUMENTS)
    (generation,) = langfuse.of_type("generation")
    assert list(generation["input"]["questions"]) == ["sentence_0", "sentence_1"]
    assert generation["input"]["state"]["answer"].startswith("No. The validation error handler")
    assert all(s.probability is not None for s in result.sentences)


def _answering(answers: dict[str, Any]) -> Callable[[httpx2.Request], httpx2.Response]:
    def handler(request: httpx2.Request) -> httpx2.Response:
        body = {
            "model": "jev-1.14.0",
            "usage": {"input_tokens": 10, "output_tokens": 2},
            "answers": answers,
        }
        return httpx2.Response(200, json=body)

    return handler


def _choice(label: str) -> dict[str, Any]:
    return {"type": "choice", "choice": label, "confidence": 0.5, "probabilities": {label: 0.7}}


def test_a_missing_answer_is_a_decider_error() -> None:
    backend = JevBackend(_client(_answering({"route": _choice("lookup")})), MODEL)
    with pytest.raises(DeciderError, match=r"jev: no answer for \['tests'\]"):
        Decider([backend]).plan(QUESTION)


def test_an_answer_of_the_wrong_kind_is_a_decider_error() -> None:
    answers = {"route": _choice("lookup"), "tests": {"type": "noul", "noul": 0.4}}
    backend = JevBackend(_client(_answering(answers)), MODEL)
    with pytest.raises(DeciderError, match="tests: not one of"):
        Decider([backend]).plan(QUESTION)


def test_a_server_error_is_a_decider_error_with_its_cause() -> None:
    backend = JevBackend(_client(_server_error), MODEL)
    with pytest.raises(DeciderError, match="TypeSafeInternalServerError"):
        Decider([backend]).plan(QUESTION)


def test_from_settings_needs_the_typesafe_key() -> None:
    settings = Settings(_env_file=None, typesafe_api_key=None)
    with pytest.raises(MissingSecretError):
        JevBackend.from_settings(settings)
    backend = JevBackend.from_settings(
        Settings(_env_file=None, typesafe_api_key="k", jev_model="jev-preview")
    )
    assert (backend.name, backend.model, backend.cache_identity) == ("jev", *("jev-preview",) * 2)


# --- Against the real service ----------------------------------------------------------------


@pytest.fixture(scope="module")
def live_decider() -> Decider:
    settings = Settings()
    if settings.typesafe_api_key is None:
        pytest.skip("TYPESAFE_API_KEY is not set")
    return Decider(
        [JevBackend.from_settings(settings)],
        prices=Prices(settings.decider_prices_per_mtok),
    )


@pytest.mark.integration
def test_live_plan(live_decider: Decider) -> None:
    plan = live_decider.plan("Which functions call solve_dependencies?")
    assert plan.route.label == "structural"
    assert plan.meta.model.startswith("jev-") and plan.meta.calls[0].request_id


@pytest.mark.integration
def test_live_grade(live_decider: Decider) -> None:
    grade = live_decider.grade_context(QUESTION, DOCUMENTS)
    assert [c.chunk_id for c in grade.chunks] == [d.metadata["chunk_id"] for d in DOCUMENTS]
    assert grade.meta.cost_usd is not None  # the reported model has a configured price


@pytest.mark.integration
def test_live_grounding(live_decider: Decider) -> None:
    result = live_decider.check_grounding(QUESTION, ANSWER, DOCUMENTS)
    assert len(result.sentences) == 2
