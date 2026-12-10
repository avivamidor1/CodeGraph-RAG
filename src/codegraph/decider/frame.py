"""The frame every backend runs in: state, cache, tracing, cost and fallback (Stage 6.3).

``Decider`` takes an ordered list of backends: the first is the primary, the rest are
fallbacks, tried in order when one raises ``DeciderError`` (a timeout, a rate limit, a
server error, an answer that does not fit the question). A failed decision is never turned
into a silent default: when every backend fails, ``DeciderError`` reaches the caller.

**Cache.** Decisions are kept in ``data/cache/decider.sqlite``, keyed by the method, the
backend, its configuration (``cache_identity``), ``PROMPT_VERSION`` and the exact input (the
question, and the state after any cut). A cached decision keeps the latency and cost it had
when it was made and is marked ``cached``; latency is measured on uncached runs only.

**Tracing.** Each decision is one Langfuse span, ``decide.plan``, ``decide.grade_context`` or
``decide.check_grounding``: input the question and chunk ids (and sentences), output the
decision with its confidence, the backend, the reported model, cost and whether it came from
the cache or a fallback. A backend records each model request inside it as a ``generation``
through ``CallLog.generation``, with the reported model, tokens and cost; a request that
fails is recorded at level ERROR. The decider makes no LangChain model calls, so Stage 7's
LangChain handler cannot record the same request again.
"""

import json
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, TypeVar

from langchain_core.documents import Document
from pydantic import BaseModel

from codegraph.decider.models import (
    ContextGrade,
    DecisionMeta,
    GradeAnswer,
    GroundingAnswer,
    GroundingResult,
    ModelCall,
    PlanAnswer,
    RetrievalPlan,
)
from codegraph.decider.prompts import PROMPT_VERSION
from codegraph.decider.protocols import DeciderBackend
from codegraph.decider.state import ContextState, StateError, build_state, split_sentences
from codegraph.retrieval.cache import BytesCache, cache_key
from codegraph.tracing import traced_span

CACHE_FILE = "decider.sqlite"
_CACHE_FORMAT = 1

Answer = TypeVar("Answer", bound=BaseModel)
Result = TypeVar("Result", bound=BaseModel)


class DeciderError(RuntimeError):
    """A backend could not make a decision; the next backend is tried."""

    def __init__(self, message: str, *, backend: str = "") -> None:
        super().__init__(f"{backend}: {message}" if backend else message)
        self.backend = backend


# --- Cost --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Prices:
    """USD per million tokens, per usage bucket, keyed by the model a response reports."""

    per_mtok: Mapping[str, Mapping[str, float]] = field(default_factory=dict)

    def cost(self, model: str, usage: Mapping[str, int]) -> float | None:
        prices = self.per_mtok.get(model)
        if prices is None:
            return None
        if any(key not in prices for key, value in usage.items() if value):
            return None  # a bucket without a price: do not report a partial cost
        return sum(usage[key] * prices[key] / 1_000_000 for key in usage if key in prices)

    def details(self, model: str, usage: Mapping[str, int]) -> dict[str, float] | None:
        """Langfuse's cost_details: per bucket plus ``total``."""
        total = self.cost(model, usage)
        if total is None:
            return None
        prices = self.per_mtok[model]
        costs = {key: usage[key] * prices[key] / 1_000_000 for key in usage if key in prices}
        return {**costs, "total": total}


# --- The call log a backend writes to ----------------------------------------------------


class _Generation:
    def __init__(self, span: Any) -> None:
        self.span = span
        self.reported: dict[str, Any] | None = None

    def record(
        self,
        *,
        model: str,
        usage: Mapping[str, int],
        output: Any = None,
        request_id: str | None = None,
    ) -> None:
        """What the response reported: call this once the request has succeeded."""
        self.reported = {
            "model": model,
            "usage": {k: int(v) for k, v in usage.items() if v},
            "output": output,
            "request_id": request_id,
        }


class CallLog:
    """The model requests made for one decision, each traced as a Langfuse generation."""

    def __init__(self, backend: str, *, langfuse: Any = None, prices: Prices | None = None):
        self.backend = backend
        self.langfuse = langfuse
        self.prices = prices or Prices()
        self.calls: list[ModelCall] = []

    @contextmanager
    def generation(
        self,
        name: str,
        *,
        model: str,
        input: Any,
        model_parameters: Mapping[str, Any] | None = None,
    ) -> Iterator[_Generation]:
        started = time.perf_counter()
        fields: dict[str, Any] = {"model": model, "input": input}
        if model_parameters:
            fields["model_parameters"] = dict(model_parameters)
        with traced_span(self.langfuse, name, as_type="generation", **fields) as span:
            handle = _Generation(span)
            try:
                yield handle
            except Exception as err:
                span.update(level="ERROR", status_message=str(err)[:500])
                raise
            elapsed = (time.perf_counter() - started) * 1000
            if handle.reported is None:
                raise DeciderError(
                    "a generation finished without recording its response", backend=self.backend
                )
            reported = handle.reported
            cost = self.prices.cost(reported["model"], reported["usage"])
            span.update(
                model=reported["model"],
                output=reported["output"],
                usage_details=reported["usage"],
                cost_details=self.prices.details(reported["model"], reported["usage"]),
                metadata={"request_id": reported["request_id"], "backend": self.backend},
            )
            self.calls.append(
                ModelCall(
                    backend=self.backend,
                    model=reported["model"],
                    usage=reported["usage"],
                    cost_usd=cost,
                    elapsed_ms=round(elapsed, 1),
                    request_id=reported["request_id"],
                )
            )


# --- The decider -------------------------------------------------------------------------


class DecisionFrame:
    """Backends in order, the cache, tracing, cost and fallback; shared by ``Decider`` and
    the query writer (``codegraph.decider.writer``), which differ only in their methods."""

    span_prefix = "decide"

    def __init__(
        self,
        backends: Sequence[Any],
        *,
        cache: BytesCache | None = None,
        langfuse: Any = None,
        prices: Prices | None = None,
        state_budget_tokens: int = 24_000,
    ) -> None:
        if not backends:
            raise ValueError("a decision frame needs at least one backend")
        self.backends = tuple(backends)
        self.cache = cache
        self.langfuse = langfuse
        self.prices = prices or Prices()
        self.state_budget_tokens = state_budget_tokens

    @property
    def name(self) -> str:
        return "+".join(b.name for b in self.backends)

    # --- The machinery ---

    def _state(self, question: str, documents: Sequence[Document]) -> ContextState:
        return build_state(question, documents, self.state_budget_tokens)

    def _key(self, method: str, backend: Any, inputs: Mapping[str, Any]) -> str:
        identity = getattr(backend, "cache_identity", backend.model)
        text = json.dumps(inputs, sort_keys=True, ensure_ascii=False)
        return cache_key(_CACHE_FORMAT, method, backend.name, identity, PROMPT_VERSION, text)

    def _decide(
        self,
        method: str,
        *,
        inputs: Mapping[str, Any],
        trace_input: Mapping[str, Any],
        run: Callable[[Any, CallLog], Answer],
        answer_type: type[Answer],
        result_type: type[Result],
        check: Callable[[Answer], None],
        summary: Callable[[Result], Mapping[str, Any]],
        cut: tuple[str, ...] = (),
    ) -> Result:
        failed: list[str] = []
        errors: list[str] = []
        span_name = f"{self.span_prefix}.{method}"
        with traced_span(self.langfuse, span_name, input=dict(trace_input)) as span:
            for backend in self.backends:
                key = self._key(method, backend, inputs)
                hit = self._read(key)
                if hit is not None:
                    answer = answer_type.model_validate(hit["answer"])
                    meta = DecisionMeta.model_validate(hit["meta"]).model_copy(
                        update={"cached": True, "fallback_from": tuple(failed)}
                    )
                    break
                log = CallLog(backend.name, langfuse=self.langfuse, prices=self.prices)
                started = time.perf_counter()
                try:
                    answer = run(backend, log)
                    check(answer)
                except DeciderError as err:
                    failed.append(backend.name)
                    errors.append(str(err))
                    continue
                meta = DecisionMeta(
                    backend=backend.name,
                    model=log.calls[-1].model if log.calls else backend.model,
                    calls=tuple(log.calls),
                    elapsed_ms=round((time.perf_counter() - started) * 1000, 1),
                    fallback_from=tuple(failed),
                    prompt_version=PROMPT_VERSION,
                    cut_chunks=cut,
                )
                self._write(key, answer, meta.model_copy(update={"fallback_from": ()}))
                break
            else:
                span.update(level="ERROR", output={"errors": errors})
                raise DeciderError("every backend failed: " + "; ".join(errors))
            result = result_type.model_validate({**answer.model_dump(), "meta": meta})
            span.update(
                output={
                    **summary(result),
                    "backend": meta.backend,
                    "model": meta.model,
                    "cached": meta.cached,
                    "fallback_from": list(meta.fallback_from),
                    "errors": errors,
                    "cost_usd": meta.cost_usd,
                    "elapsed_ms": meta.elapsed_ms,
                },
                metadata={"prompt_version": PROMPT_VERSION},
            )
        return result

    def _read(self, key: str) -> dict[str, Any] | None:
        if self.cache is None:
            return None
        found = self.cache.get_many([key]).get(key)
        return json.loads(found) if found is not None else None

    def _write(self, key: str, answer: BaseModel, meta: DecisionMeta) -> None:
        if self.cache is None:
            return
        value = {"answer": answer.model_dump(mode="json"), "meta": meta.model_dump(mode="json")}
        self.cache.put_many({key: json.dumps(value).encode("utf-8")})


class Decider(DecisionFrame):
    """The agent's decisions, made by the first backend that succeeds."""

    backends: tuple[DeciderBackend, ...]

    # --- The four decisions (three methods: plan holds two) ---

    def plan(self, question: str) -> RetrievalPlan:
        return self._decide(
            "plan",
            inputs={"question": question},
            trace_input={"question": question},
            run=lambda backend, log: backend.plan(question, log),
            answer_type=PlanAnswer,
            result_type=RetrievalPlan,
            check=lambda answer: None,
            summary=lambda r: {
                "route": r.route.label,
                "route_confidence": r.route.confidence,
                "tests": r.tests.label,
                "tests_confidence": r.tests.confidence,
            },
        )

    def grade_context(self, question: str, documents: Sequence[Document]) -> ContextGrade:
        state = self._state(question, documents)

        def check(answer: GradeAnswer) -> None:
            if tuple(c.chunk_id for c in answer.chunks) != state.ids:
                raise DeciderError("the grades do not match the chunks given, one per chunk")

        return self._decide(
            "grade_context",
            inputs={"question": question, "state": state.payload()},
            trace_input={
                "question": question,
                "chunk_ids": list(state.ids),
                "cut": list(state.cut_ids),
            },
            run=lambda backend, log: backend.grade_context(question, state, log),
            answer_type=GradeAnswer,
            result_type=ContextGrade,
            check=check,
            summary=lambda r: {
                "grades": [[c.chunk_id, c.label, round(c.confidence, 3)] for c in r.chunks],
                "sufficient": r.sufficient.sufficient,
                "sufficient_confidence": r.sufficient.confidence,
            },
            cut=state.cut_ids,
        )

    def check_grounding(
        self, question: str, answer: str, documents: Sequence[Document]
    ) -> GroundingResult:
        sentences = split_sentences(answer)
        if not sentences:
            raise StateError("the answer has no sentences to check")
        state = self._state(question, documents)

        def check(result: GroundingAnswer) -> None:
            got = [(s.index, s.text) for s in result.sentences]
            if got != list(enumerate(sentences)):
                raise DeciderError("the verdicts do not match the sentences, one per sentence")

        return self._decide(
            "check_grounding",
            inputs={"question": question, "sentences": sentences, "state": state.payload()},
            trace_input={
                "question": question,
                "sentences": sentences,
                "chunk_ids": list(state.ids),
                "cut": list(state.cut_ids),
            },
            run=lambda backend, log: backend.check_grounding(question, sentences, state, log),
            answer_type=GroundingAnswer,
            result_type=GroundingResult,
            check=check,
            summary=lambda r: {
                "grounded": r.grounded,
                "verdicts": [[s.index, s.supported, round(s.confidence, 3)] for s in r.sentences],
            },
            cut=state.cut_ids,
        )
