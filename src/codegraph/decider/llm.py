"""The Haiku backend: decisions from Claude with structured output (Stage 6.5).

Each decision is one ``client.messages.parse`` request on ``FAST_LLM_MODEL`` with a Pydantic
``output_format``: the system prompt holds the same label descriptions Jev gets
(``codegraph.decider.prompts``), and the user message holds the question, or the state as JSON
(with the answer's sentences numbered, for the grounding check). Haiku reports a confidence
from 0 to 1 itself; it has no label probabilities, so those stay empty.

``DECIDER_LLM_EFFORT`` and ``DECIDER_LLM_THINKING`` set the request (Haiku 5.5 thinks by
default at effort ``medium``; thinking can be disabled at ``high`` or below). The defaults,
``medium`` and ``adaptive``, were chosen on dev in 6.7 over ``low`` with thinking off, which
lost accuracy on sufficiency, grounding and routing. Both are part of the cache key.

An API error (after the SDK's own retries), a refusal, an answer cut off at ``max_tokens``,
an answer that does not parse, or a confidence outside [0, 1] becomes ``DeciderError``.
"""

import json
from collections.abc import Sequence
from typing import Any, Literal, TypeVar

import anthropic
from pydantic import BaseModel, Field, ValidationError

from codegraph.config import Settings
from codegraph.decider import prompts
from codegraph.decider.frame import CallLog, DeciderError
from codegraph.decider.models import (
    ChunkGrade,
    EntitiesAnswer,
    ExtractedEntity,
    GradeAnswer,
    GroundingAnswer,
    PlanAnswer,
    QueryAnswer,
    RouteDecision,
    SentenceVerdict,
    SufficiencyDecision,
    TestsDecision,
)
from codegraph.decider.state import ContextState

Effort = Literal["low", "medium", "high", "xhigh", "max"]
Thinking = Literal["adaptive", "disabled"]
Output = TypeVar("Output", bound=BaseModel)

# --- What Haiku is asked to return ----------------------------------------------------------
# Plain floats: the range is checked here, so a schema feature the API might not support is
# not relied on.


class PlanOutput(BaseModel):
    route: Literal["lookup", "structural", "both"]
    route_confidence: float
    tests: Literal["include", "exclude", "only"]
    tests_confidence: float


class GradeItem(BaseModel):
    index: int = Field(description="the chunk's number, from 0")
    label: Literal["relevant", "partial", "irrelevant"]
    confidence: float


class GradeOutput(BaseModel):
    grades: list[GradeItem]
    sufficient: bool
    sufficient_confidence: float


class VerdictItem(BaseModel):
    index: int = Field(description="the sentence's number, from 0")
    supported: bool
    confidence: float


class GroundingOutput(BaseModel):
    verdicts: list[VerdictItem]


class EntityItem(BaseModel):
    text: str
    kind: Literal["name", "description"]


class EntitiesOutput(BaseModel):
    entities: list[EntityItem]


class QueryOutput(BaseModel):
    query: str
    entity: str | None = Field(default=None, description="a code name to start from, or null")


def _usage(usage: Any) -> dict[str, int]:
    details = {
        "input": getattr(usage, "input_tokens", 0) or 0,
        "output": getattr(usage, "output_tokens", 0) or 0,
        "cache_read_input_tokens": getattr(usage, "cache_read_input_tokens", 0) or 0,
        "cache_creation_input_tokens": getattr(usage, "cache_creation_input_tokens", 0) or 0,
    }
    return {key: value for key, value in details.items() if value}


class LLMBackend:
    name = "llm"

    def __init__(
        self,
        client: anthropic.Anthropic,
        model: str,
        *,
        effort: Effort = "medium",
        thinking: Thinking = "adaptive",
        max_tokens: int = 4096,
    ) -> None:
        self.client = client
        self.model = model
        self.effort = effort
        self.thinking = thinking
        self.max_tokens = max_tokens

    @classmethod
    def from_settings(cls, settings: Settings) -> "LLMBackend":
        client = anthropic.Anthropic(
            api_key=settings.require_secret("anthropic_api_key"),
            timeout=settings.decider_timeout_s,
            max_retries=2,
        )
        return cls(
            client,
            settings.fast_llm_model,
            effort=settings.decider_llm_effort,
            thinking=settings.decider_llm_thinking,
            max_tokens=settings.decider_llm_max_tokens,
        )

    @property
    def cache_identity(self) -> str:
        return f"{self.model}|effort={self.effort}|thinking={self.thinking}|max={self.max_tokens}"

    # --- The request -------------------------------------------------------------------

    def _ask(
        self, calls: CallLog, method: str, system: str, user: str, output: type[Output]
    ) -> Output:
        parameters = {
            "effort": self.effort,
            "thinking": self.thinking,
            "max_tokens": self.max_tokens,
        }
        with calls.generation(
            f"llm.{method}", model=self.model, input={"user": user}, model_parameters=parameters
        ) as gen:
            try:
                response = self.client.messages.parse(
                    model=self.model,
                    max_tokens=self.max_tokens,
                    system=[
                        {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
                    ],
                    messages=[{"role": "user", "content": user}],
                    thinking={"type": self.thinking},
                    output_config={"effort": self.effort},
                    output_format=output,
                )
            except anthropic.APIError as err:
                raise DeciderError(f"{type(err).__name__}: {err}", backend=self.name) from err
            except ValidationError as err:
                raise DeciderError(f"the answer does not parse: {err}", backend=self.name) from err
            if response.stop_reason in ("refusal", "max_tokens"):
                raise DeciderError(f"stopped: {response.stop_reason}", backend=self.name)
            parsed = response.parsed_output
            if parsed is None:
                raise DeciderError("no structured answer in the response", backend=self.name)
            gen.record(
                model=response.model,
                usage=_usage(response.usage),
                output=parsed.model_dump(),
                request_id=response.id,
            )
        return parsed

    def _confidence(self, value: float, what: str) -> float:
        if not 0.0 <= value <= 1.0:
            raise DeciderError(f"{what}: confidence {value} is outside [0, 1]", backend=self.name)
        return value

    # --- The decisions -----------------------------------------------------------------

    def plan(self, question: str, calls: CallLog) -> PlanAnswer:
        out = self._ask(calls, "plan", prompts.PLAN_SYSTEM, f"Question: {question}", PlanOutput)
        return PlanAnswer(
            route=RouteDecision(
                label=out.route, confidence=self._confidence(out.route_confidence, "route")
            ),
            tests=TestsDecision(
                label=out.tests, confidence=self._confidence(out.tests_confidence, "tests")
            ),
        )

    def grade_context(self, question: str, state: ContextState, calls: CallLog) -> GradeAnswer:
        # Chunks are numbered and graded by number: copying long ids back was unreliable
        # (2 of 36 dev requests in 6.7 returned a list that did not match).
        payload = {
            "question": question,
            "chunks": [{"index": i, **c.payload()} for i, c in enumerate(state.chunks)],
        }
        user = json.dumps(payload, ensure_ascii=False)
        out = self._ask(calls, "grade_context", prompts.GRADE_SYSTEM, user, GradeOutput)
        by_index = {g.index: g for g in out.grades}
        if sorted(by_index) != list(range(len(state.ids))) or len(out.grades) != len(state.ids):
            raise DeciderError("not one grade per chunk", backend=self.name)
        grades = tuple(
            ChunkGrade(
                chunk_id=chunk_id,
                label=by_index[i].label,
                confidence=self._confidence(by_index[i].confidence, chunk_id),
            )
            for i, chunk_id in enumerate(state.ids)
        )
        return GradeAnswer(
            chunks=grades,
            sufficient=SufficiencyDecision(
                sufficient=out.sufficient,
                confidence=self._confidence(out.sufficient_confidence, "sufficient"),
            ),
        )

    def check_grounding(
        self,
        question: str,
        sentences: Sequence[str],
        state: ContextState,
        calls: CallLog,
    ) -> GroundingAnswer:
        payload = {
            **state.payload(),
            "answer_sentences": [{"index": i, "text": s} for i, s in enumerate(sentences)],
        }
        user = json.dumps(payload, ensure_ascii=False)
        out = self._ask(calls, "check_grounding", prompts.GROUNDING_SYSTEM, user, GroundingOutput)
        by_index = {v.index: v for v in out.verdicts}
        if sorted(by_index) != list(range(len(sentences))) or len(out.verdicts) != len(sentences):
            raise DeciderError("not one verdict per sentence", backend=self.name)
        return GroundingAnswer(
            sentences=tuple(
                SentenceVerdict(
                    index=i,
                    text=sentence,
                    supported=by_index[i].supported,
                    confidence=self._confidence(by_index[i].confidence, f"sentence {i}"),
                )
                for i, sentence in enumerate(sentences)
            )
        )

    # --- The query writer's requests (Stage 6.6) ----------------------------------------

    def extract_entities(self, question: str, calls: CallLog) -> EntitiesAnswer:
        out = self._ask(
            calls,
            "extract_entities",
            prompts.ENTITIES_SYSTEM,
            f"Question: {question}",
            EntitiesOutput,
        )
        seen: set[tuple[str, str]] = set()
        entities = []
        for item in out.entities:
            text = item.text.strip()
            if text and (text, item.kind) not in seen:
                seen.add((text, item.kind))
                entities.append(ExtractedEntity(text=text, kind=item.kind))
        return EntitiesAnswer(entities=tuple(entities))

    def rewrite_query(self, context: dict[str, Any], calls: CallLog) -> QueryAnswer:
        user = json.dumps(context, ensure_ascii=False)
        out = self._ask(calls, "rewrite_query", prompts.REWRITE_SYSTEM, user, QueryOutput)
        query = out.query.strip()
        if not query:
            raise DeciderError("an empty query", backend=self.name)
        entity = (out.entity or "").strip() or None
        return QueryAnswer(query=query, entity=entity)
