"""The Jev backend: decisions from TypeSafe's System One model (Stage 6.4).

Each decision is one ``system_one`` request holding all its questions:

- ``plan``: two ``Choice`` questions, ``route`` and ``tests``, about the question text.
- ``grade_context``: one ``Choice`` per chunk (``chunk_0``, ``chunk_1``, ...) and one ``Noul``,
  ``sufficient``, about the state (the question and the chunks as JSON).
- ``check_grounding``: one ``Noul`` per sentence (``sentence_0``, ...) about the state plus the
  whole answer, each question quoting its sentence.

Confidence is the SDK's: a ``Choice``'s ``confidence`` ((p_max - 1/n) / (1 - 1/n)) and its
label probabilities; a ``Noul`` gives the probability p of yes, decided at 0.5, with confidence
|2p - 1|. Thresholds other than 0.5 are Stage 8's, on the kept probabilities.

Any SDK error (timeout, rate limit, server error, a refused request) and any answer that is
missing or outside the labels becomes ``DeciderError``, so the frame tries the fallback. The
SDK retries 408, 429 and 5xx itself (``RetryPolicy``, honouring ``retry-after``).
"""

from collections.abc import Mapping, Sequence
from typing import Any

from typesafe_sdk import (
    Choice,
    ChoiceAnswer,
    Noul,
    NoulAnswer,
    RetryPolicy,
    SystemOneResponse,
    TypeSafeClient,
    TypeSafeError,
)

from codegraph.config import Settings
from codegraph.decider import prompts
from codegraph.decider.frame import CallLog, DeciderError
from codegraph.decider.models import (
    ChunkGrade,
    GradeAnswer,
    GroundingAnswer,
    PlanAnswer,
    RouteDecision,
    SentenceVerdict,
    SufficiencyDecision,
    TestsDecision,
)
from codegraph.decider.state import ContextState

NOUL_THRESHOLD = 0.5


def _request_id(response: SystemOneResponse) -> str | None:
    try:
        return response.request_id
    except TypeSafeError:  # the header is missing: keep the answer, lose only the id
        return None


def _noul(probability: float) -> tuple[bool, float]:
    """The yes/no decision at 0.5 and its confidence |2p - 1|."""
    return probability >= NOUL_THRESHOLD, abs(2 * probability - 1)


class JevBackend:
    name = "jev"

    def __init__(self, client: TypeSafeClient, model: str) -> None:
        self.client = client
        self.model = model

    @classmethod
    def from_settings(cls, settings: Settings) -> "JevBackend":
        client = TypeSafeClient(
            api_key=settings.require_secret("typesafe_api_key"),
            model=settings.jev_model,
            timeout=settings.decider_timeout_s,
            retry=RetryPolicy(max_retries=2),
        )
        return cls(client, settings.jev_model)

    @property
    def cache_identity(self) -> str:
        return self.model

    # --- The request -------------------------------------------------------------------

    def _ask(
        self, calls: CallLog, method: str, state: Any, questions: Mapping[str, Any]
    ) -> SystemOneResponse:
        trace_input = {
            "questions": {name: q.model_dump() for name, q in questions.items()},
            "state_chars": len(state) if isinstance(state, str) else None,
        }
        if not isinstance(state, str):
            trace_input["state"] = state
        with calls.generation(f"jev.{method}", model=self.model, input=trace_input) as gen:
            try:
                response = self.client.system_one(state=state, questions=questions)
            except TypeSafeError as err:
                raise DeciderError(f"{type(err).__name__}: {err}", backend=self.name) from err
            missing = sorted(set(questions) - set(response.answers))
            if missing:
                raise DeciderError(f"no answer for {missing}", backend=self.name)
            gen.record(
                model=response.model,
                usage={
                    "input": response.usage.input_tokens or 0,
                    "output": response.usage.output_tokens or 0,
                },
                output={name: a.model_dump() for name, a in response.answers.items()},
                request_id=_request_id(response),
            )
        return response

    def _choice(
        self, response: SystemOneResponse, name: str, labels: Sequence[str]
    ) -> ChoiceAnswer:
        answer = response.answers[name]
        if not isinstance(answer, ChoiceAnswer) or answer.choice not in labels:
            raise DeciderError(f"{name}: not one of {list(labels)}: {answer}", backend=self.name)
        return answer

    def _noul_answer(self, response: SystemOneResponse, name: str) -> NoulAnswer:
        answer = response.answers[name]
        if not isinstance(answer, NoulAnswer):
            raise DeciderError(f"{name}: not a yes/no answer: {answer}", backend=self.name)
        return answer

    # --- The decisions -----------------------------------------------------------------

    def plan(self, question: str, calls: CallLog) -> PlanAnswer:
        questions = {
            "route": Choice(instructions=prompts.ROUTE_INSTRUCTIONS, criteria=prompts.ROUTE_LABELS),
            "tests": Choice(instructions=prompts.TESTS_INSTRUCTIONS, criteria=prompts.TESTS_LABELS),
        }
        response = self._ask(calls, "plan", question, questions)
        route = self._choice(response, "route", list(prompts.ROUTE_LABELS))
        tests = self._choice(response, "tests", list(prompts.TESTS_LABELS))
        return PlanAnswer(
            route=RouteDecision(
                label=route.choice,
                confidence=route.confidence,
                probabilities=dict(route.probabilities),
            ),
            tests=TestsDecision(
                label=tests.choice,
                confidence=tests.confidence,
                probabilities=dict(tests.probabilities),
            ),
        )

    def grade_context(self, question: str, state: ContextState, calls: CallLog) -> GradeAnswer:
        questions: dict[str, Any] = {
            f"chunk_{i}": Choice(
                instructions=prompts.relevance_instructions(chunk_id),
                criteria=prompts.RELEVANCE_LABELS,
            )
            for i, chunk_id in enumerate(state.ids)
        }
        questions["sufficient"] = Noul(instructions=prompts.SUFFICIENT_INSTRUCTIONS)
        response = self._ask(calls, "grade_context", state.payload(), questions)
        grades = []
        for i, chunk_id in enumerate(state.ids):
            answer = self._choice(response, f"chunk_{i}", list(prompts.RELEVANCE_LABELS))
            grades.append(
                ChunkGrade(
                    chunk_id=chunk_id,
                    label=answer.choice,
                    confidence=answer.confidence,
                    probabilities=dict(answer.probabilities),
                )
            )
        p = self._noul_answer(response, "sufficient").noul
        sufficient, confidence = _noul(p)
        return GradeAnswer(
            chunks=tuple(grades),
            sufficient=SufficiencyDecision(
                sufficient=sufficient, confidence=confidence, probability=p
            ),
        )

    def check_grounding(
        self,
        question: str,
        sentences: Sequence[str],
        state: ContextState,
        calls: CallLog,
    ) -> GroundingAnswer:
        questions = {
            f"sentence_{i}": Noul(instructions=prompts.supported_instructions(sentence))
            for i, sentence in enumerate(sentences)
        }
        payload = {**state.payload(), "answer": " ".join(sentences)}
        response = self._ask(calls, "check_grounding", payload, questions)
        verdicts = []
        for i, sentence in enumerate(sentences):
            p = self._noul_answer(response, f"sentence_{i}").noul
            supported, confidence = _noul(p)
            verdicts.append(
                SentenceVerdict(
                    index=i,
                    text=sentence,
                    supported=supported,
                    confidence=confidence,
                    probability=p,
                )
            )
        return GroundingAnswer(sentences=tuple(verdicts))
