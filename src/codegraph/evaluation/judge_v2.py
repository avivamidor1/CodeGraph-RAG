"""judge-v2 (Eval 2, E2.4): four numbers per answer instead of one average.

- **fully_correct** (0 or 1): every essential point is stated and nothing in the answer is
  wrong: no contradicted point, no wrong claim, no ``must_not_claim`` entry asserted.
- **completeness**: the share of all key points stated, essential and supporting.
  ``essential_coverage`` (judge-v1's "correctness") is kept beside it.
- **wrong_claim** (0 or 1) and ``wrong_claims`` (how many).
- **unnecessary_not_found** (0 or 1): the answer says it could not find something that it
  states itself, that its context holds, or that the question does not need.

``invented`` marks an unanswerable question's answer that treats the missing feature as real.

**The model only marks; code checks and scores.** Every quote must be in the text it is said
to come from, a wrong claim needs evidence from the reference or the code, every "Not found in
the context" sentence must be marked, and a point cannot be stated by such a sentence. A reply
that fails a check is asked for once more with the problems listed. If only its "not found" marks
still fail, the rest is kept and that part is unscored; otherwise the answer is reported as
failed. Nothing is guessed, and every number says how many cases it covers.

**Refusals.** The agent's refusal is one fixed sentence, so for an unanswerable question code
scores it: it states the question's absence point and nothing else. Any other refusal is judged.

**The context** is rebuilt from the run record (``evaluation.replay``) and must have the size the
run recorded. The saved run file is never changed: judgments go into a file of their own, named
after the prompt version and the judge's model, so scores of different judges cannot mix. Batch
and direct requests are built by the same function, and a batch result goes into the same cache
under the same key.
"""

import hashlib
import itertools
import json
import re
import statistics
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import anthropic
from pydantic import BaseModel, TypeAdapter, ValidationError

from codegraph.agent.answer import SourceLines, render_context
from codegraph.agent.context import ContextTrim, trim_context
from codegraph.agent.prompts import NOT_FOUND, REFUSAL
from codegraph.decider import CallLog, Prices
from codegraph.decider.state import split_sentences
from codegraph.evaluation.dataset import EvalItem
from codegraph.evaluation.judge import (
    CACHE_FILE,
    Judge,
    JudgeError,
    JudgeModel,
    RepoLines,
    _usage,
)
from codegraph.evaluation.judge_prompts_v2 import JUDGE_V2_PROMPT_VERSION, JUDGE_V2_SYSTEM
from codegraph.evaluation.points_v2 import PointsV2, PointV2, digest
from codegraph.evaluation.replay import documents_for, recorded_context
from codegraph.evaluation.retrieval_metrics import bootstrap_ci
from codegraph.retrieval.cache import BytesCache, cache_key

JUDGMENTS_FORMAT = "judgments-v2"
METRICS_V2 = ("fully_correct", "completeness", "wrong_claim", "unnecessary_not_found")
BATCH_DISCOUNT = 0.5
CHARS_PER_TOKEN = 2.4  # counted on a sample of real requests (Haiku 5.5, Sonnet 5.6)
EXPECTED_OUTPUT_TOKENS = 1500  # thinking included
# What Phase 3 measured about a model, said beside its scores wherever they are printed.
KNOWN_LIMITS = {
    "claude-haiku-5-5": "the wrong-claim rate is likely an undercount: on the 48 graded answers "
    "this judge found 2 of the 5 with a wrong claim",
}

# --- What the model returns -------------------------------------------------------------------


class PointMark(BaseModel):
    index: int
    quote: str
    verdict: Literal["stated", "missing", "contradicted"]


class WrongClaim(BaseModel):
    quote: str
    evidence: str
    why: str


class ClaimMark(BaseModel):
    index: int
    quote: str
    asserted: bool


NotFoundVerdict = Literal["needed", "already_answered", "in_context", "not_asked"]


class NotFoundMark(BaseModel):
    quote: str
    verdict: NotFoundVerdict
    evidence: str


class JudgeV2Output(BaseModel):
    points: list[PointMark]
    wrong_claims: list[WrongClaim]
    must_not_claim: list[ClaimMark]
    not_found: list[NotFoundMark]


# --- What it is given -------------------------------------------------------------------------


@dataclass(frozen=True)
class JudgeInput:
    question: str
    reference: str
    points: PointsV2
    answer: str
    context: str = ""
    code: str = ""  # the reference's lines that the context does not hold
    asked_as: str | None = None  # a follow-up as the agent received it

    def render(self, problems: Sequence[str] = ()) -> str:
        parts = [("question", self.question)]
        if self.asked_as and self.asked_as != self.question:
            parts.append(("question_as_the_system_received_it", self.asked_as))
        parts.append(("reference_answer", self.reference))
        if self.code:
            parts.append(("reference_code", f"(The author never saw this.)\n{self.code}"))
        parts.append(("key_points", _numbered(p.text for p in self.points.points)))
        claims = _numbered(self.points.must_not_claim) or "(none: return an empty list)"
        parts.append(("must_not_claim", claims))
        parts.append(("agent_context", self.context or "(the author was given nothing)"))
        parts.append(("answer", self.answer))
        if problems:
            text = "\n".join(f"- {p}" for p in problems)
            parts.append(("problems_with_your_last_reply", f"Fix these and grade again:\n{text}"))
        return "\n\n".join(f"<{tag}>\n{text}\n</{tag}>" for tag, text in parts)


def _numbered(texts: Any) -> str:
    return "\n".join(f"{i}. {t}" for i, t in enumerate(texts))


# --- Checking a reply -------------------------------------------------------------------------

_CITATION = re.compile(r"\((?:[^()\s]+:\d+(?:-\d+)?(?:;\s*)?)+\)")
_LINE_NUMBER = re.compile(r"^\s*\d*\s*\| ?", re.MULTILINE)
_REFUSAL = re.compile(re.escape(REFUSAL).replace(re.escape("{commit}"), r"[0-9a-f]*"))


def normalized(text: str) -> str:
    """Words only: no citations, line numbers, punctuation, case or layout."""
    text = _LINE_NUMBER.sub("", _CITATION.sub(" ", text))
    return " ".join(re.sub(r"[\W_]+", " ", text).lower().split())


def quoted_in(quote: str, text: str) -> bool:
    """Whether every piece of ``quote`` (split at an ellipsis) is in ``text``, word for word."""
    pieces = [normalized(p) for p in re.split(r"\.\.\.|…", quote)]
    pieces = [p for p in pieces if p]
    haystack = f" {normalized(text)} "
    return bool(pieces) and all(f" {p} " in haystack for p in pieces)


_SOURCE_NOTE = re.compile(r"\([^()]*\.\w+:\d+[^()]*\)|^\s*[\w./-]+\.\w+:\d+(?:-\d+)?:?\s")


def proves(evidence: str, text: str) -> bool:
    """``quoted_in`` for evidence, where the judge may add where it read the words: a path with
    line numbers in front, or in parentheses."""
    return quoted_in(evidence, text) or quoted_in(_SOURCE_NOTE.sub(" ", evidence), text)


def absence_sentences(answer: str) -> list[str]:
    return [s for s in split_sentences(answer) if s.startswith(NOT_FOUND)]


_LIMITED = re.compile(r"\b(?:context|visible|shown)\b", re.IGNORECASE)


def limited_to_context(quote: str, answer: str) -> bool:
    """Whether a denial speaks only of what was seen (the user's rule, 2026-12-24): "FastAPI
    does not appear to provide this" says that the feature does not exist; "the context does
    not show it" does not. True when every clause of the answer that ``quote`` touches is
    limited: it says so itself, or an earlier clause of its sentence does and it does not go
    on to name FastAPI ("The context shows no X, so FastAPI does not appear to have X")."""
    pieces = [p for p in (normalized(x) for x in re.split(r"\.\.\.|…", quote)) if p]
    limits = []
    for sentence in split_sentences(answer):
        before = False
        for clause in re.split(r"[,;:]\s", _CITATION.sub("", sentence)):
            words, itself = normalized(clause), bool(_LIMITED.search(clause))
            if words and any(p in words or words in p for p in pieces):
                limits.append(itself or (before and "fastapi" not in words.split()))
            before = before or itself
    return bool(limits) and all(limits)


def is_fixed_refusal(answer: str) -> bool:
    return _REFUSAL.fullmatch(answer.strip()) is not None


def reply_problems(out: JudgeV2Output, given: JudgeInput) -> list[str]:
    """What stops a reply from being scored."""
    found = []
    points, claims = given.points.points, given.points.must_not_claim
    if [p.index for p in out.points] != list(range(len(points))):
        found.append(f"points: give exactly one entry per key point, 0 to {len(points) - 1}")
    if [c.index for c in out.must_not_claim] != list(range(len(claims))):
        found.append(f"must_not_claim: give exactly {len(claims)} entries, in order")
    absences = absence_sentences(given.answer)
    rest = " ".join(s for s in split_sentences(given.answer) if s not in absences)
    for p in out.points:
        if p.verdict == "missing":
            continue
        if not quoted_in(p.quote, given.answer):
            found.append(f"points {p.index}: the quote is not in the answer: {p.quote!r}")
        elif p.verdict == "stated" and not quoted_in(p.quote, rest):
            found.append(f"points {p.index}: a 'not found' sentence does not state a point")
        elif (
            p.verdict == "stated"
            and points[p.index].absence
            and limited_to_context(p.quote, given.answer)
        ):
            found.append(
                f"points {p.index}: {p.quote!r} speaks of the context, not of FastAPI, so it "
                "does not state that FastAPI lacks the feature; quote words that do, or mark "
                "the point missing"
            )
    proof = "\n".join(
        (given.reference, *(p.text for p in points), *claims, given.context, given.code)
    )
    for i, w in enumerate(out.wrong_claims):
        if not quoted_in(w.quote, given.answer):
            found.append(f"wrong_claims {i}: the quote is not in the answer: {w.quote!r}")
        if not proves(w.evidence, proof):
            found.append(
                f"wrong_claims {i}: the evidence is not in the reference or the code: "
                f"{w.evidence!r}; quote it exactly, or drop the claim"
            )
    for c in out.must_not_claim:
        if c.asserted and not quoted_in(c.quote, given.answer):
            found.append(f"must_not_claim {c.index}: the quote is not in the answer: {c.quote!r}")
    for i, n in enumerate(out.not_found):
        if not quoted_in(n.quote, given.answer):
            found.append(f"not_found {i}: the quote is not in the answer: {n.quote!r}")
        source = {"already_answered": given.answer, "in_context": given.context}.get(n.verdict)
        if source is not None and not proves(n.evidence, source):
            found.append(
                f"not_found {i}: the evidence for {n.verdict} is not in "
                f"{'the answer' if n.verdict == 'already_answered' else '<agent_context>'}: "
                f"{n.evidence!r}"
            )
    for sentence in absences:
        if not any(quoted_in(n.quote, sentence) for n in out.not_found):
            found.append(f"not_found: no entry for {sentence!r}")
    return found


def only_not_found(problems: Sequence[str]) -> bool:
    return all(p.startswith("not_found") for p in problems)


@dataclass(frozen=True)
class Marked:
    """A usable reply; ``unscored`` says why its "not found" marks are not used, if so."""

    out: JudgeV2Output
    unscored: tuple[str, ...] = ()


# --- Scoring (no model) -----------------------------------------------------------------------


def _merged(quotes: Sequence[str]) -> list[str]:
    """The quotes without repeats: one that lies inside another is the same claim."""
    kept: list[str] = []
    for quote in sorted(quotes, key=len, reverse=True):
        if not any(quoted_in(quote, k) for k in kept):
            kept.append(quote)
    return kept


def score(
    points: Sequence[PointV2],
    out: JudgeV2Output,
    *,
    answerable: bool,
    not_found_scored: bool = True,
) -> dict[str, Any]:
    verdicts = [p.verdict for p in out.points]
    essential = [v for p, v in zip(points, verdicts, strict=True) if p.role == "essential"]
    contradicted = [m for m in out.points if m.verdict == "contradicted"]
    asserted = [c for c in out.must_not_claim if c.asserted]
    wrong = _merged([m.quote for m in (*contradicted, *out.wrong_claims, *asserted)])
    unnecessary = [n for n in out.not_found if n.verdict != "needed"]
    stated_all = all(v == "stated" for v in essential)
    denied = any(points[m.index].absence for m in contradicted)
    return {
        "metrics": {
            "fully_correct": float(stated_all and not wrong),
            "completeness": verdicts.count("stated") / len(verdicts),
            "wrong_claim": float(bool(wrong)),
            "unnecessary_not_found": float(bool(unnecessary)) if not_found_scored else None,
            "essential_coverage": essential.count("stated") / len(essential),
            "invented": None if answerable else float(bool(asserted) or denied),
        },
        "label": "wrong claim" if wrong else "fully correct" if stated_all else "incomplete",
        "wrong": wrong,
        "not_found": {v: sum(n.verdict == v for n in out.not_found) for v in _verdicts()}
        if not_found_scored
        else None,
    }


def _verdicts() -> tuple[str, ...]:
    return NotFoundVerdict.__args__  # type: ignore[attr-defined,no-any-return]


def refusal_marks(points: Sequence[PointV2], claims: Sequence[str], answer: str) -> JudgeV2Output:
    """What the fixed refusal says: the feature is not provided, and nothing else."""
    marks = [
        PointMark(
            index=i,
            quote=answer if p.absence else "",
            verdict="stated" if p.absence else "missing",
        )
        for i, p in enumerate(points)
    ]
    none = [ClaimMark(index=i, quote="", asserted=False) for i in range(len(claims))]
    return JudgeV2Output(points=marks, wrong_claims=[], must_not_claim=none, not_found=[])


# --- The model --------------------------------------------------------------------------------


class JudgeV2Model(JudgeModel):
    """``JUDGE_V2_LLM_MODEL``. ``request`` is what a direct and a batched call both send."""

    @classmethod
    def from_settings(cls, settings: Any, model: str | None = None) -> "JudgeV2Model":
        client = anthropic.Anthropic(
            api_key=settings.require_secret("anthropic_api_key"),
            timeout=settings.judge_v2_timeout_s,
            max_retries=2,
        )
        return cls(
            client,
            model or settings.judge_v2_llm_model,
            effort=settings.judge_v2_llm_effort,
            max_tokens=settings.judge_v2_llm_max_tokens,
        )

    def request(self, system: str, user: str, output: type[BaseModel]) -> dict[str, Any]:
        schema = anthropic.transform_schema(TypeAdapter(output).json_schema())
        return {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": user}],
            "thinking": {"type": self.thinking},
            "output_config": {
                "effort": self.effort,
                "format": {"type": "json_schema", "schema": schema},
            },
        }

    def ask(self, calls: CallLog, method: str, system: str, user: str, output: Any) -> Any:
        try:
            message = self.client.messages.create(**self.request(system, user, output))
        except anthropic.APIError as err:
            raise JudgeError(f"{type(err).__name__}: {err}") from err
        return self.read(calls, method, user, message, output)

    def read(self, calls: CallLog, method: str, user: str, message: Any, output: Any) -> Any:
        """A response parsed and logged, whichever way it came. A reply that cannot be used is
        still logged first: it was paid for."""
        parameters = {"effort": self.effort, "thinking": self.thinking}
        texts = [b.text for b in message.content if b.type == "text"]
        with calls.generation(
            f"judge.{method}", model=self.model, input={"user": user}, model_parameters=parameters
        ) as gen:
            gen.record(
                model=message.model,
                usage=_usage(message.usage),
                output=texts[-1] if texts else None,
                request_id=message.id,
            )
        if message.stop_reason != "end_turn" or not texts:
            raise JudgeError(f"stopped: {message.stop_reason}")
        try:
            return output.model_validate_json(texts[-1])
        except ValidationError as err:
            raise JudgeError(f"the reply does not parse: {err}") from err


class JudgeV2(Judge):
    prompt_version = JUDGE_V2_PROMPT_VERSION

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.max_usd: float | None = None  # no direct call once this much is spent
        self._fresh: set[str] = set()  # keys a batch of this run paid for

    @classmethod
    def from_settings(  # type: ignore[no-untyped-def,override]
        cls, settings: Any, *, langfuse: Any = None, use_cache: bool = True, model=None
    ) -> "JudgeV2":
        return cls(
            JudgeV2Model.from_settings(settings, model),
            cache=BytesCache(settings.cache_dir / CACHE_FILE) if use_cache else None,
            langfuse=langfuse,
            prices=Prices(settings.llm_prices_per_mtok),
        )

    def key(self, user: str) -> str:
        identity = self.model.cache_identity
        return cache_key(2, "answer", identity, self.prompt_version, JUDGE_V2_SYSTEM, user)

    def _store(self, key: str, parsed: JudgeV2Output, log: CallLog, *, batch: bool) -> None:
        call = log.calls[-1]
        entry = {
            "output": parsed.model_dump(mode="json"),
            "model": call.model,
            "usage": call.usage,
            "cost_usd": call.cost_usd,
            "elapsed_ms": call.elapsed_ms,
            "batch": batch,
        }
        if self.cache is not None:
            self.cache.put_many({key: json.dumps(entry).encode("utf-8")})

    def _spent(self, log: CallLog) -> None:
        for call in log.calls:
            entry = {"cost_usd": call.cost_usd, "model": call.model, "elapsed_ms": call.elapsed_ms}
            self.spend.add(entry, cached=False)

    def _cached(self, key: str) -> dict[str, Any] | None:
        hit = self.cache.get_many([key]).get(key) if self.cache is not None else None
        return json.loads(hit) if hit is not None else None

    def _reply(self, user: str) -> JudgeV2Output:
        key = self.key(user)
        entry = self._cached(key)
        if entry is not None:
            if key not in self._fresh:  # a batch result of this run is already counted
                self.spend.add(entry, cached=True)
            return JudgeV2Output.model_validate(entry["output"])
        if self.max_usd is not None and self.spend.cost_usd >= self.max_usd:
            raise JudgeError(f"not asked: ${self.spend.cost_usd:.4f} of ${self.max_usd} is spent")
        log = CallLog(self.model.name, langfuse=self.langfuse, prices=self.prices)
        try:
            parsed = self.model.ask(log, "answer", JUDGE_V2_SYSTEM, user, JudgeV2Output)
        finally:
            self._spent(log)
        self._store(key, parsed, log, batch=False)
        return parsed

    def answer(self, given: JudgeInput) -> Marked:
        problems: list[str] = []
        usable: Marked | None = None  # the last reply whose other marks all passed
        for _ in range(2):
            out = self._reply(given.render(problems))
            problems = reply_problems(out, given)
            if not problems:
                return Marked(out)
            if only_not_found(problems):
                usable = Marked(out, tuple(problems))
        if usable is not None:
            return usable
        raise JudgeError("the reply failed its checks twice: " + "; ".join(problems))

    # --- a batch: the same requests at half the price, into the cache ---

    def second_requests(self, inputs: Sequence[JudgeInput]) -> list[str]:
        """What ``answer`` would ask again for: the cached first replies that fail a check."""
        texts = []
        for given in inputs:
            entry = self._cached(self.key(given.render()))
            if entry is not None:
                problems = reply_problems(JudgeV2Output.model_validate(entry["output"]), given)
                if problems:
                    texts.append(given.render(problems))
        return texts

    def batch(
        self,
        requests_text: Sequence[str],
        *,
        batch_id: str | None = None,
        poll_s: float = 30.0,
        say: Callable[[str], None] = print,
    ) -> str | None:
        """Send every request that is not cached in one batch, wait, and cache the replies.
        ``custom_id`` is the cache key, so ``batch_id`` can pick up a batch whose process
        stopped. Replies that errored are asked for directly afterwards by ``answer``."""
        if self.cache is None:
            raise JudgeError("a batch needs the cache: its replies are read from there")
        users = {self.key(u): u for u in requests_text}
        waiting = {k: u for k, u in users.items() if self._cached(k) is None}
        if not waiting:
            return None
        batches = self.model.client.messages.batches
        if batch_id is None:
            requests = [
                {"custom_id": k, "params": self.model.request(JUDGE_V2_SYSTEM, u, JudgeV2Output)}
                for k, u in waiting.items()
            ]
            batch_id = batches.create(requests=requests).id
            say(f"batch {batch_id}: {len(requests)} requests sent (--resume-batch {batch_id})")
        while (state := batches.retrieve(batch_id)).processing_status != "ended":
            say(f"  {state.request_counts.processing} still processing")
            time.sleep(poll_s)
        half = {
            model: {bucket: price * BATCH_DISCOUNT for bucket, price in buckets.items()}
            for model, buckets in self.prices.per_mtok.items()
        }
        for row in batches.results(batch_id):
            user = waiting.get(row.custom_id)
            if user is None:
                continue
            if row.result.type != "succeeded":
                say(f"  one request {row.result.type}: it will be sent directly")
                continue
            log = CallLog(self.model.name, langfuse=self.langfuse, prices=Prices(half))
            try:
                parsed = self.model.read(log, "answer", user, row.result.message, JudgeV2Output)
            except JudgeError as err:
                say(f"  one reply cannot be used ({err}): it will be asked for directly")
            else:
                self._store(row.custom_id, parsed, log, batch=True)
                self._fresh.add(row.custom_id)
            finally:
                self._spent(log)
        return batch_id


# --- Rebuilding what the answer was written from ----------------------------------------------


@dataclass
class Contexts:
    """The answer step's context and the reference's lines, from the chunk store and clone."""

    chunks: Any
    repo: RepoLines
    trim: ContextTrim = field(default_factory=ContextTrim)

    def __post_init__(self) -> None:
        self.lines = SourceLines(self.chunks)

    def context(self, record: Mapping[str, Any]) -> str:
        recorded = recorded_context(record)
        if not recorded.chunk_ids:
            return ""
        documents = documents_for(recorded.chunk_ids, self.chunks)
        shown, calls = trim_context(
            recorded.question, documents, recorded.tool_calls, self.chunks, self.trim
        )
        text = render_context(shown, self.lines, calls)
        if recorded.context_tokens is not None and len(text) // 4 != recorded.context_tokens:
            raise JudgeError(
                f"the rebuilt context has {len(text) // 4} tokens, the run recorded "
                f"{recorded.context_tokens}"
            )
        return text

    def code(self, record: Mapping[str, Any], item: EvalItem) -> str:
        have = set(record["answer"].get("chunk_ids") or ())
        spans: dict[str, None] = {}
        for group in item.resolved_gold:
            if group.citations:
                for c in group.citations:
                    spans[f"{c.file_path}:{c.start_line}-{c.end_line}"] = None
            else:
                for chunk in group.chunks:
                    if chunk.chunk_id not in have:
                        spans[f"{chunk.file_path}:{chunk.start_line}-{chunk.end_line}"] = None
        blocks = []
        for span in spans:
            path, _, lines = span.rpartition(":")
            start, end = (int(n) for n in lines.split("-"))
            blocks.append(f"## {span}\n{self.repo.excerpt(path, start, end)}")
        return "\n\n".join(blocks)

    def input(self, record: Mapping[str, Any], item: EvalItem, points: PointsV2) -> JudgeInput:
        answer = record["answer"]
        return JudgeInput(
            question=item.question,
            reference=points.reference or item.reference_answer,
            points=points,
            answer=answer["answer"],
            context=self.context(record),
            code=self.code(record, item),
            asked_as=answer["question"],
        )


def trim_of(run: Mapping[str, Any]) -> ContextTrim:
    """The context trim a run was made with (none before 8.12)."""
    config = (run.get("config") or {}).get("config") or {}
    return ContextTrim(**(config.get("context_trim") or {}))


# --- A saved run judged -----------------------------------------------------------------------


def cases_of(run: Mapping[str, Any], only: set[str] | None = None) -> list[Mapping[str, Any]]:
    """The scored records: a release run's references are not cases."""
    rows = [r for r in run["questions"] if r.get("release_category") != "reference"]
    return [r for r in rows if only is None or case_id(r) in only]


def case_id(record: Mapping[str, Any]) -> str:
    return str(record.get("case") or record["id"])


def category(record: Mapping[str, Any]) -> str:
    return str(record.get("release_category") or record["category"])


def by_rule(record: Mapping[str, Any], item: EvalItem, points: PointsV2) -> bool:
    return (
        not item.answerable
        and is_fixed_refusal(record["answer"]["answer"])
        and any(p.absence for p in points.points)
    )


def judge_saved(
    run: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]],
    items: Mapping[str, EvalItem],
    points: Mapping[str, PointsV2],
    judge: JudgeV2,
    contexts: Contexts,
    *,
    run_name: str,
    run_sha256: str,
    batch: bool = False,
    batch_id: str | None = None,
    on_case: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """The judgments of a saved run's ``records``; the run itself is not changed."""
    inputs = {
        case_id(r): contexts.input(r, items[r["id"]], points[r["id"]])
        for r in records
        if not by_rule(r, items[r["id"]], points[r["id"]])
    }
    batches: list[str | None] = []
    if batch or batch_id:
        given = list(inputs.values())
        batches.append(judge.batch([g.render() for g in given], batch_id=batch_id))
        batches.append(judge.batch(judge.second_requests(given)))
    rows = []
    for r in records:
        cid, item, kp = case_id(r), items[r["id"]], points[r["id"]]
        row: dict[str, Any] = {
            "case": cid,
            "id": r["id"],
            "category": category(r),
            "answerable": item.answerable,
            "status": r["answer"]["status"],
            "by": "judge" if cid in inputs else "rule",
        }
        try:
            if cid in inputs:
                marked = judge.answer(inputs[cid])
            else:
                text = r["answer"]["answer"]
                marked = Marked(refusal_marks(kp.points, kp.must_not_claim, text))
        except JudgeError as err:
            row["failed"] = str(err)
        else:
            row |= score(
                kp.points,
                marked.out,
                answerable=item.answerable,
                not_found_scored=not marked.unscored,
            )
            row["marks"] = marked.out.model_dump(mode="json")
            if marked.unscored:
                row["not_found_unscored"] = list(marked.unscored)
            row["absence_point"] = next((i for i, p in enumerate(kp.points) if p.absence), None)
        rows.append(row)
        if on_case is not None:
            on_case(row)
    return {
        "format": JUDGMENTS_FORMAT,
        "run": run_name,
        "run_sha256": run_sha256,
        "judge": {
            "prompt_version": judge.prompt_version,
            "model": judge.model.model,
            "settings": judge.model.cache_identity,
            "points_sha256": digest(points, [r["id"] for r in records]),
            "judged_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "batches": [b for b in batches if b],
            **judge.spend.as_dict(),
        },
        "summary": summarize(rows),
        "cases": rows,
    }


def _numbers(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"cases": len(rows)}
    if not rows:
        return out
    for name in (*METRICS_V2, "essential_coverage"):
        values = [100 * r["metrics"][name] for r in rows if r["metrics"][name] is not None]
        if not values:
            out[name] = {"cases": 0, "value": None, "interval": None}
            continue
        low, high = bootstrap_ci(values) if len(values) > 1 else (values[0], values[0])
        out[name] = {
            "cases": len(values),
            "value": round(statistics.mean(values), 1),
            "interval": [round(low, 1), round(high, 1)],
        }
    out["wrong_claims"] = sum(len(r["wrong"]) for r in rows)
    out["invented"] = sum(r["metrics"]["invented"] or 0 for r in rows)
    marked = [r["not_found"] for r in rows if r["not_found"] is not None]
    out["not_found"] = {v: sum(m[v] for m in marked) for v in _verdicts()}
    return out


def summarize(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    good = [r for r in rows if "failed" not in r]
    categories = dict.fromkeys(r["category"] for r in good)
    return {
        "failed": [r["case"] for r in rows if "failed" in r],
        "not_found_unscored": [r["case"] for r in good if "not_found_unscored" in r],
        "all": _numbers(good),
        "by_category": {c: _numbers([r for r in good if r["category"] == c]) for c in categories},
        # every unanswerable case, whatever its category (a release dialogue can be one)
        "unanswerable": _numbers([r for r in good if not r["answerable"]]),
    }


def format_summary(judgments: Mapping[str, Any]) -> str:
    s, j = judgments["summary"], judgments["judge"]
    lines = [
        f"{judgments['run']} by {j['prompt_version']} ({j['model']}); percent, 95% interval",
        f"{'':<16}{'n':>4}  {'fully correct':<22}{'completeness':<22}{'wrong claims':<22}"
        f"{'unneeded not found':<20}",
    ]
    rows = [("all", s["all"]), *s["by_category"].items(), ("unanswerable", s["unanswerable"])]
    for name, n in rows:
        if not n["cases"]:
            continue
        cells = [
            f"{n[m]['value']:>5.1f} [{n[m]['interval'][0]:.0f}, {n[m]['interval'][1]:.0f}]"
            f" n={n[m]['cases']}"
            if n[m]["cases"]
            else "-"
            for m in METRICS_V2
        ]
        lines.append(f"{name:<16}{n['cases']:>4}  " + "".join(f"{c:<22}" for c in cells))
    lines.append(
        f"wrong claims: {s['all'].get('wrong_claims')}; invented features: "
        f"{s['all'].get('invented')}; 'not found' items: {s['all'].get('not_found')}"
    )
    if (limit := KNOWN_LIMITS.get(j["model"])) is not None:
        lines.append(f"NOTE: {limit}")
    for row in judgments["cases"]:  # the words behind every missing feature, to read by eye
        if "marks" in row and row.get("absence_point") is not None:
            mark = row["marks"]["points"][row["absence_point"]]
            lines.append(f"  {row['case']}: absence {mark['verdict']}: {mark['quote']!r}")
    if s["not_found_unscored"]:
        lines.append(f"'not found' part not scored: {', '.join(s['not_found_unscored'])}")
    if s["failed"]:
        lines.append(f"NOT SCORED (the judge failed): {', '.join(s['failed'])}")
    lines.append(f"judge cost ${j['cost_usd']:.4f}, {j['calls']} calls, {j['cached']} cached")
    return "\n".join(lines)


def judgments_path(run_file: Path, model: str) -> Path:
    name = f"{run_file.stem}.{JUDGE_V2_PROMPT_VERSION}.{model}.json"
    return run_file.parent / "judgments" / name


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def estimate(inputs: Sequence[JudgeInput], model: str, prices: Prices, *, batch: bool) -> Any:
    """What judging would cost, before any call (one retry in ten answers)."""
    chars = sum(len(JUDGE_V2_SYSTEM) + len(i.render()) for i in inputs)
    usage = {
        "input": round(1.1 * chars / CHARS_PER_TOKEN),
        "output": round(1.1 * EXPECTED_OUTPUT_TOKENS * len(inputs)),
    }
    cost = prices.cost(model, usage)
    return {
        "answers": len(inputs),
        "model": model,
        "tokens": usage,
        "batch": batch,
        "cost_usd": None if cost is None else round(cost * (BATCH_DISCOUNT if batch else 1), 3),
    }


# --- v1 against v2, on the same answers -------------------------------------------------------


def _v1_marks(record: Mapping[str, Any], points: PointsV2) -> list[str]:
    """The saved v1 verdicts under v2's rules for a missing feature: a refusal states only the
    absence point, and a denial limited to the context does not state it."""
    marks = record["judge"]["correctness"]["points"]
    verdicts = [p["verdict"] for p in marks]
    absence = next((p.v1 for p in points.points if p.absence), None)
    if absence is None:
        return verdicts
    if record["judge"]["correctness"]["by"] == "rule":
        return ["covered" if i == absence else "missing" for i in range(len(verdicts))]
    if verdicts[absence] == "covered" and limited_to_context(
        marks[absence]["evidence"], record["answer"]["answer"]
    ):
        verdicts[absence] = "missing"
    return verdicts


def steps(
    record: Mapping[str, Any], v1_roles: Sequence[str], points: PointsV2, row: Mapping[str, Any]
) -> dict[str, bool]:
    """Fully correct or not, changing one thing at a time: judge-v1 as saved; its verdicts
    under v2's scoring rules; the same on v2's points; judge-v2's own verdicts."""
    correctness = record["judge"]["correctness"]
    marks = _v1_marks(record, points)
    clean = not correctness["errors"]

    def full(pairs: Sequence[tuple[str, str]]) -> bool:
        return (
            clean
            and all(v == "covered" for role, v in pairs if role == "essential")
            and all(v != "contradicted" for _, v in pairs)
        )

    out = {
        "v1": correctness["label"] == "correct",
        "rules": full(list(zip(v1_roles, marks, strict=True))),
        "points": full([(p.role, marks[p.v1]) for p in points.points if p.v1 is not None]),
    }
    if "metrics" in row:
        out["judge"] = bool(row["metrics"]["fully_correct"])
    return out


def changes(
    records: Sequence[Mapping[str, Any]],
    v1_roles: Mapping[str, Sequence[str]],
    points: Mapping[str, PointsV2],
    rows: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Every case with its steps, and what each step changed."""
    out = []
    for r in records:
        s = steps(r, v1_roles[r["id"]], points[r["id"]], rows[case_id(r)])
        names = list(s)
        flips = [b for a, b in itertools.pairwise(names) if s[a] != s[b]]
        out.append({"case": case_id(r), "category": category(r), **s, "changed_by": flips})
    return out


def format_changes(rows: Sequence[Mapping[str, Any]]) -> str:
    """Fully correct after each step, then every case a step changed."""
    names = [n for n in ("v1", "rules", "points", "judge") if any(n in r for r in rows)]
    said = {
        "v1": "judge-v1 as saved",
        "rules": "v2's scoring rules on v1's verdicts",
        "points": "and v2's key points",
        "judge": "judge-v2's own verdicts",
    }
    lines = ["Fully correct, changing one thing at a time:"]
    for n in names:
        known = [r[n] for r in rows if n in r]
        lines.append(f"  {said[n]:<38} {sum(known):>3} of {len(known)}")
    for r in rows:
        if r["changed_by"]:
            path = " -> ".join("yes" if r[n] else "no" for n in names if n in r)
            lines.append(
                f"  {r['case']:<18} {r['category']:<14} {path}  ({', '.join(r['changed_by'])})"
            )
    return "\n".join(lines)
