"""The condenser: a follow-up question made standalone for the agent (Stage 10.7, D7).

One Haiku call (structured output, effort low, thinking off, as 8.7's rewrite) sees the last
``APP_CONVERSATION_WINDOW`` turns (each turn's question, the question the agent answered, the
answer cut to a few hundred characters, and the qualified names it cited) and the new
question. When the model says the question is standalone, or when there is no history, the
user's question goes to the agent **byte for byte unchanged**, so the agent sees exactly what
the evaluation measured.

Tracing (10.1's option A): each call is its own short trace, named ``conversation.condense``,
with one generation, in the conversation's Langfuse session. The agent's trace keeps its
evaluated shape and carries the condense trace's id in its metadata.

A failed call never fails the turn: the user's question goes through as written, and the
error is reported in the result.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

import anthropic
from pydantic import BaseModel, Field, ValidationError

from codegraph.config import Settings
from codegraph.conversation.prompts import CONDENSE_SYSTEM, CONVERSATION_PROMPT_VERSION
from codegraph.decider import Prices
from codegraph.decider.llm import _usage
from codegraph.tracing import fresh_trace, traced_span

ANSWER_EXCERPT_CHARS = 400
TRACE_NAME = "conversation.condense"


class CondenseOutput(BaseModel):
    """condense-v3: the model lists the words that point back; the code decides."""

    references: list[str] = Field(default_factory=list, max_length=10)
    question: str
    entities: list[str] = Field(default_factory=list, max_length=5)


@dataclass(frozen=True)
class HistoryTurn:
    question: str
    interpreted_as: str
    answer: str
    cited: tuple[str, ...] = ()


class Condensation(BaseModel):
    """What the agent is asked, and how it came to be."""

    question: str  # the agent's question: the user's own when standalone
    standalone: bool
    called: bool = False  # False: no history, or the caller asked for the question as written
    entities: tuple[str, ...] = ()
    model: str | None = None
    usage: dict[str, int] = Field(default_factory=dict)
    cost_usd: float | None = None
    trace_id: str | None = None
    error: str | None = None
    source: Literal["model", "as_written"] = "as_written"
    references: tuple[str, ...] = ()  # the words of the question that point back (v3)


def render(history: Sequence[HistoryTurn], question: str) -> str:
    turns = [
        {
            "question": t.question,
            "answered_as": t.interpreted_as,
            "answer_excerpt": t.answer[:ANSWER_EXCERPT_CHARS],
            "cited": list(t.cited),
        }
        for t in history
    ]
    return json.dumps({"conversation": turns, "new_question": question}, ensure_ascii=False)


class Condenser:
    def __init__(
        self,
        client: anthropic.Anthropic,
        model: str,
        *,
        prices: Prices,
        effort: str = "low",
        thinking: str = "disabled",
        max_tokens: int = 1024,
        langfuse: Any = None,
    ) -> None:
        self.client, self.model, self.prices = client, model, prices
        self.effort, self.thinking, self.max_tokens = effort, thinking, max_tokens
        self.langfuse = langfuse

    @classmethod
    def from_settings(cls, settings: Settings, *, langfuse: Any = None) -> "Condenser":
        client = anthropic.Anthropic(
            api_key=settings.require_secret("anthropic_api_key"),
            timeout=settings.decider_timeout_s,
            max_retries=2,
        )
        return cls(
            client,
            settings.condense_llm_model,
            prices=Prices(settings.llm_prices_per_mtok),
            effort=settings.condense_llm_effort,
            thinking=settings.condense_llm_thinking,
            max_tokens=settings.condense_llm_max_tokens,
            langfuse=langfuse,
        )

    @property
    def record(self) -> dict[str, Any]:
        """What a conversation run file records (10.8's gate entry checks it)."""
        return {
            "prompt_version": CONVERSATION_PROMPT_VERSION,
            "model": self.model,
            "effort": self.effort,
            "thinking": self.thinking,
            "max_tokens": self.max_tokens,
        }

    def condense(
        self,
        question: str,
        history: Sequence[HistoryTurn],
        *,
        session_id: str | None = None,
        as_written: bool = False,
    ) -> Condensation:
        if as_written or not history:
            return Condensation(question=question, standalone=True)
        user = render(history, question)
        with fresh_trace():  # its own trace, whatever span the caller is in
            return self._call(question, user, session_id)

    def _call(self, question: str, user: str, session_id: str | None) -> Condensation:
        with (
            traced_span(
                self.langfuse,
                TRACE_NAME,
                as_type="generation",
                model=self.model,
                input={"user": user},
                model_parameters={"effort": self.effort, "thinking": self.thinking},
                metadata={"prompt_version": CONVERSATION_PROMPT_VERSION},
            ) as gen,
            _session(self.langfuse, session_id),
        ):
            trace_id = self.langfuse.get_current_trace_id() if self.langfuse else None
            try:
                response = self.client.messages.parse(
                    model=self.model,
                    max_tokens=self.max_tokens,
                    system=[
                        {
                            "type": "text",
                            "text": CONDENSE_SYSTEM,
                            "cache_control": {"type": "ephemeral"},
                        }
                    ],
                    messages=[{"role": "user", "content": user}],
                    thinking={"type": self.thinking},
                    output_config={"effort": self.effort},
                    output_format=CondenseOutput,
                )
            except (anthropic.APIError, ValidationError) as err:
                gen.update(level="ERROR", status_message=f"{type(err).__name__}: {err}"[:500])
                return Condensation(
                    question=question,
                    standalone=True,
                    called=True,
                    trace_id=trace_id,
                    error=f"{type(err).__name__}: {err}"[:300],
                )
            usage = _usage(response.usage)
            out = response.parsed_output
            cost = self.prices.cost(response.model, usage)
            gen.update(
                model=response.model,
                output=out.model_dump() if out else None,
                usage_details=usage,
                cost_details=self.prices.details(response.model, usage),
                metadata={"request_id": response.id},
            )
        # condense-v3: the question is a follow-up only if the model names words of it that point
        # back at the conversation; a listed word the question does not contain is dropped.
        # With none, the user's question goes through as written, whatever the model wrote.
        references = tuple(
            r.strip()
            for r in (out.references if out is not None else [])
            if r.strip() and r.strip().lower() in question.lower()
        )
        rewritten = out.question.strip() if out is not None else ""
        if (
            out is not None
            and not references
            and response.stop_reason
            not in (
                "refusal",
                "max_tokens",
            )
        ):
            rewritten = question  # no reference: nothing to rewrite
        if out is None or response.stop_reason in ("refusal", "max_tokens") or not rewritten:
            reason = response.stop_reason if out is not None else "no structured answer"
            return Condensation(
                question=question,
                standalone=True,
                called=True,
                model=response.model,
                usage=usage,
                cost_usd=cost,
                trace_id=trace_id,
                error=f"unusable answer ({reason})",
            )
        standalone = not references or rewritten == question
        return Condensation(
            question=question if standalone else rewritten,
            standalone=standalone,
            called=True,
            entities=tuple(e.strip() for e in out.entities if e.strip()),
            model=response.model,
            usage=usage,
            cost_usd=cost,
            trace_id=trace_id,
            source="as_written" if standalone else "model",
            references=references,
        )


class _NoSession:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *_: Any) -> None:
        return None


def _session(langfuse: Any, session_id: str | None) -> Any:
    if langfuse is None:
        return _NoSession()
    from langfuse import propagate_attributes

    return propagate_attributes(
        trace_name=TRACE_NAME,
        session_id=session_id,
        tags=["source:api", CONVERSATION_PROMPT_VERSION],
    )
