"""Stage 8.2: the answer judges, scoring an agent run's answers after the run.

Three scores per answer, added to the run file and to the answer's Langfuse trace:

- **Correctness** (judge model): the answer against the question's **key points**, facts taken
  once from the hand-written reference answer, reviewed, and kept in
  ``evals/<dataset>/judge/key-points-v1.yaml``, so every answer to a question is graded
  against the same list. Each point is ``covered``, ``missing`` or ``contradicted``, and the
  judge lists other claims the reference contradicts (``errors``). ``correctness`` is the
  share of essential points covered; the label is ``correct`` (every essential point covered,
  nothing contradicted, no error), ``incorrect`` (no essential point covered, or an essential
  one contradicted) or ``partly_correct``. Unanswerable questions have the same form: their
  essential point is that FastAPI does not provide the feature, so an answer is graded on
  what it says, not on its status. A refusal needs no model call: it covers an unanswerable
  question's points and misses an answerable one's.
- **Faithfulness** (judge model): each sentence against the lines it cites, read from the
  cloned repo (at most ``MAX_EXCERPT_LINES`` per citation). This is independent of the agent's
  grounding check, which reads the whole context. A sentence that makes a claim is
  ``supported`` (1), ``partly`` (0.5) or ``unsupported`` (0); ``faithfulness`` is their mean
  and ``faithful`` is 1 when no claim is unsupported (``partly`` is common for a citation a
  little narrower than its sentence, so "every claim fully supported" said little on dev).
  The judge also says, per citation, whether its lines show the sentence:
  ``citation_support``. A sentence that cites nothing
  (answers often open with a summary that the next sentences cite) is judged against all the
  lines the answer cites, and ``claims_cited`` is the share of claims with a citation of their
  own. A partial answer's closing sentence about what was not found states an absence and is
  not judged.
- **Citation accuracy** (in code): ``citation_gold_overlap``, the share of citations that
  overlap a line the reference answer cites, beside Stage 7's ``citations_in_gold`` (inside a
  gold chunk) and ``essential_cited``; and the median citation width in lines.

Judgments are cached in ``data/cache/judge.sqlite`` (keyed by the model and its settings,
``JUDGE_PROMPT_VERSION`` and the exact input), so judging a run again costs nothing. Each
question's judging is one trace (``judge``) with a generation per request; its scores go on
the agent's trace with a fixed score id, so judging again replaces them.
"""

import hashlib
import json
import statistics
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, TypeVar

import anthropic
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from codegraph.agent.citations import parse_citations
from codegraph.agent.prompts import NOT_FOUND
from codegraph.decider import CallLog, Prices
from codegraph.decider.state import split_sentences
from codegraph.evaluation.dataset import EvalItem
from codegraph.evaluation.judge_prompts import (
    CORRECTNESS_SYSTEM,
    FAITHFULNESS_SYSTEM,
    JUDGE_PROMPT_VERSION,
    KEY_POINTS_SYSTEM,
)
from codegraph.retrieval.cache import BytesCache, cache_key
from codegraph.tracing import traced_span

CACHE_FILE = "judge.sqlite"
_CACHE_FORMAT = 1
POINTS_FILE = "key-points-v1.yaml"
POINTS_FORMAT = 1
MAX_EXCERPT_LINES = 400  # 120 hid evidence from a 316-line citation on dev
TRACE_NAME = "judge"

JUDGE_METRICS = (
    "correctness",
    "correct",
    "faithfulness",
    "faithful",
    "citation_support",
    "claims_cited",
    "citation_gold_overlap",
)
SENTENCE_SCORES = {"supported": 1.0, "partly": 0.5, "unsupported": 0.0}

Output = TypeVar("Output", bound=BaseModel)
Role = Literal["essential", "supporting"]
Label = Literal["correct", "partly_correct", "incorrect"]


class JudgeError(RuntimeError):
    """The judge model gave no usable answer."""


# --- What the judge model returns -------------------------------------------------------------


class PointItem(BaseModel):
    text: str
    role: Role


class KeyPointsOutput(BaseModel):
    points: list[PointItem]


class PointVerdict(BaseModel):
    index: int = Field(description="the key point's number, from 0")
    verdict: Literal["covered", "missing", "contradicted"]
    evidence: str = Field(description="a short quote from the answer, or empty")


class CorrectnessOutput(BaseModel):
    points: list[PointVerdict]
    errors: list[str] = Field(description="claims the reference contradicts, beyond the points")


class CitationVerdict(BaseModel):
    index: int = Field(description="the citation's number in cited_lines")
    shows: bool


class SentenceItem(BaseModel):
    index: int = Field(description="the sentence's number, from 0")
    claim: bool
    verdict: Literal["supported", "partly", "unsupported"]
    citations: list[CitationVerdict]
    reason: str


class FaithfulnessOutput(BaseModel):
    sentences: list[SentenceItem]


# --- The key points file ----------------------------------------------------------------------


class KeyPoint(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Role
    text: str


class KeyPoints(BaseModel):
    """One question's key points, tied to the reference answer they were taken from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reference_sha256: str
    source: str  # the model and prompt version that proposed them
    reviewed_by: str | None = None  # who checked them against the reference and the code
    points: tuple[KeyPoint, ...] = Field(min_length=1)

    @property
    def essential(self) -> tuple[KeyPoint, ...]:
        return tuple(p for p in self.points if p.role == "essential")


def reference_sha256(item: EvalItem) -> str:
    return hashlib.sha256(item.reference_answer.encode("utf-8")).hexdigest()


def points_path(dataset_root: Path) -> Path:
    return dataset_root / "judge" / POINTS_FILE


def read_points(path: Path) -> dict[str, KeyPoints]:
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if raw.get("format") != POINTS_FORMAT:
        raise ValueError(f"{path}: format {raw.get('format')!r}, expected {POINTS_FORMAT}")
    return {qid: KeyPoints.model_validate(v) for qid, v in (raw.get("questions") or {}).items()}


POINTS_HEADER = """\
# Key points for the answer judge's correctness score (Stage 8.2).
# Proposed by the judge model from each question's reference answer (codegraph eval
# judge-points), then checked by hand against the reference and the code: `reviewed_by` says
# who. A point is `essential` when the question is not answered without it. An entry whose
# reference_sha256 no longer matches its reference answer is stale and must be redone.
"""


def write_points(
    path: Path,
    points: Mapping[str, KeyPoints],
    order: Sequence[str],
    *,
    header: str = POINTS_HEADER,
) -> None:
    ordered = {qid: points[qid] for qid in order if qid in points}
    ordered.update({qid: kp for qid, kp in sorted(points.items()) if qid not in ordered})
    data = {
        "format": POINTS_FORMAT,
        "questions": {qid: kp.model_dump(mode="json") for qid, kp in ordered.items()},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)
    path.write_text(header + text, encoding="utf-8")


def points_problems(
    items: Sequence[EvalItem], points: Mapping[str, KeyPoints], *, need_review: bool = True
) -> list[str]:
    """What stops these questions from being judged: missing, stale or unreviewed points."""
    problems = []
    for item in items:
        kp = points.get(item.id)
        if kp is None:
            problems.append(f"{item.id}: no key points")
        elif kp.reference_sha256 != reference_sha256(item):
            problems.append(f"{item.id}: key points are stale (the reference answer changed)")
        elif not kp.essential:
            problems.append(f"{item.id}: no essential key point")
        elif need_review and not kp.reviewed_by:
            problems.append(f"{item.id}: key points not reviewed")
    return problems


# --- The model --------------------------------------------------------------------------------


def _usage(usage: Any) -> dict[str, int]:
    details = {
        "input": getattr(usage, "input_tokens", 0) or 0,
        "output": getattr(usage, "output_tokens", 0) or 0,
        "cache_read_input_tokens": getattr(usage, "cache_read_input_tokens", 0) or 0,
        "cache_creation_input_tokens": getattr(usage, "cache_creation_input_tokens", 0) or 0,
    }
    return {key: value for key, value in details.items() if value}


class JudgeModel:
    """``JUDGE_LLM_MODEL`` with structured output, one request per judgment."""

    name = "judge"

    def __init__(
        self,
        client: anthropic.Anthropic,
        model: str,
        *,
        effort: str = "medium",
        thinking: str = "adaptive",
        max_tokens: int = 8192,
    ) -> None:
        self.client = client
        self.model = model
        self.effort = effort
        self.thinking = thinking
        self.max_tokens = max_tokens

    @classmethod
    def from_settings(cls, settings: Any) -> "JudgeModel":
        client = anthropic.Anthropic(
            api_key=settings.require_secret("anthropic_api_key"),
            timeout=settings.judge_timeout_s,
            max_retries=2,
        )
        return cls(
            client,
            settings.judge_llm_model,
            effort=settings.judge_llm_effort,
            thinking=settings.judge_llm_thinking,
            max_tokens=settings.judge_llm_max_tokens,
        )

    @property
    def cache_identity(self) -> str:
        return f"{self.model}|effort={self.effort}|thinking={self.thinking}|max={self.max_tokens}"

    def ask(self, calls: CallLog, method: str, system: str, user: str, output: type[Output]):  # type: ignore[no-untyped-def]
        parameters = {"effort": self.effort, "thinking": self.thinking}
        with calls.generation(
            f"judge.{method}", model=self.model, input={"user": user}, model_parameters=parameters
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
                raise JudgeError(f"{type(err).__name__}: {err}") from err
            except ValidationError as err:
                raise JudgeError(f"the answer does not parse: {err}") from err
            if response.stop_reason in ("refusal", "max_tokens", "schema_enforcement_failed"):
                raise JudgeError(f"stopped: {response.stop_reason}")
            parsed = response.parsed_output
            if parsed is None:
                raise JudgeError("no structured answer in the response")
            gen.record(
                model=response.model,
                usage=_usage(response.usage),
                output=parsed.model_dump(),
                request_id=response.id,
            )
        return parsed


@dataclass
class Spend:
    """What a judge's requests cost, cached ones at what they cost when made."""

    cost_usd: float = 0.0
    calls: int = 0
    cached: int = 0
    unpriced: int = 0
    elapsed_ms: float = 0.0
    models: set[str] = field(default_factory=set)

    def add(self, entry: Mapping[str, Any], *, cached: bool) -> None:
        self.calls += 1
        self.cached += int(cached)
        if entry.get("cost_usd") is None:
            self.unpriced += 1
        else:
            self.cost_usd += entry["cost_usd"]
        if not cached:
            self.elapsed_ms += entry.get("elapsed_ms") or 0.0
        if entry.get("model"):
            self.models.add(entry["model"])

    def as_dict(self) -> dict[str, Any]:
        return {
            "cost_usd": round(self.cost_usd, 6),
            "calls": self.calls,
            "cached": self.cached,
            "unpriced": self.unpriced,
            "elapsed_s": round(self.elapsed_ms / 1000, 1),
            "models": sorted(self.models),
        }


class Judge:
    prompt_version = JUDGE_PROMPT_VERSION  # judge-v2 (Eval 2) sets its own

    def __init__(
        self,
        model: Any,
        *,
        cache: BytesCache | None = None,
        langfuse: Any = None,
        prices: Prices | None = None,
    ) -> None:
        self.model = model
        self.cache = cache
        self.langfuse = langfuse
        self.prices = prices or Prices()
        self.spend = Spend()

    @classmethod
    def from_settings(cls, settings: Any, *, langfuse: Any = None, use_cache: bool = True):  # type: ignore[no-untyped-def]
        cache = BytesCache(settings.cache_dir / CACHE_FILE) if use_cache else None
        return cls(
            JudgeModel.from_settings(settings),
            cache=cache,
            langfuse=langfuse,
            prices=Prices(settings.llm_prices_per_mtok),
        )

    def _ask(
        self, method: str, system: str, payload: Mapping[str, Any], output: type[Output]
    ) -> Output:
        user = json.dumps(payload, ensure_ascii=False, indent=1)
        identity = getattr(self.model, "cache_identity", getattr(self.model, "model", "?"))
        # The system prompt is part of the key too, so a prompt edit is never served stale.
        key = cache_key(_CACHE_FORMAT, method, identity, self.prompt_version, system, user)
        if self.cache is not None:
            hit = self.cache.get_many([key]).get(key)
            if hit is not None:
                entry = json.loads(hit)
                self.spend.add(entry, cached=True)
                return output.model_validate(entry["output"])
        log = CallLog(self.model.name, langfuse=self.langfuse, prices=self.prices)
        started = time.perf_counter()
        parsed = self.model.ask(log, method, system, user, output)
        call = log.calls[-1]
        entry = {
            "output": parsed.model_dump(mode="json"),
            "model": call.model,
            "usage": call.usage,
            "cost_usd": call.cost_usd,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
        }
        if self.cache is not None:
            self.cache.put_many({key: json.dumps(entry).encode("utf-8")})
        self.spend.add(entry, cached=False)
        return parsed

    # --- The three requests ---

    def key_points(self, item: EvalItem) -> KeyPointsOutput:
        payload = {"question": item.question, "reference_answer": item.reference_answer}
        out = self._ask("key_points", KEY_POINTS_SYSTEM, payload, KeyPointsOutput)
        if not out.points or not any(p.role == "essential" for p in out.points):
            raise JudgeError("no essential key point")
        return out

    def correctness(
        self, item: EvalItem, points: Sequence[KeyPoint], answer: str
    ) -> CorrectnessOutput:
        payload = {
            "question": item.question,
            "reference_answer": item.reference_answer,
            "key_points": [
                {"index": i, "role": p.role, "text": p.text} for i, p in enumerate(points)
            ],
            "answer": answer,
        }
        out = self._ask("correctness", CORRECTNESS_SYSTEM, payload, CorrectnessOutput)
        if sorted(v.index for v in out.points) != list(range(len(points))):
            raise JudgeError("not one verdict per key point")
        return out

    def faithfulness(
        self,
        question: str,
        cited: Sequence["CitedLines"],
        sentences: Sequence["JudgedSentence"],
    ) -> FaithfulnessOutput:
        payload = {
            "question": question,
            "cited_lines": [
                {"index": i, "cites": c.ref, "lines": c.excerpt} for i, c in enumerate(cited)
            ],
            "sentences": [
                {"index": i, "text": s.text, "citations": list(s.citations)}
                for i, s in enumerate(sentences)
            ],
        }
        out = self._ask("faithfulness", FAITHFULNESS_SYSTEM, payload, FaithfulnessOutput)
        if sorted(v.index for v in out.sentences) != list(range(len(sentences))):
            raise JudgeError("not one verdict per sentence")
        for verdict in out.sentences:
            wanted = sorted(sentences[verdict.index].citations)
            if sorted(c.index for c in verdict.citations) != wanted:
                raise JudgeError(f"sentence {verdict.index}: not one verdict per own citation")
        return out


# --- The answer's sentences and the lines they cite -------------------------------------------


class RepoLines:
    """Files of the cloned repo as lines, read once each."""

    def __init__(self, root: Path | None) -> None:
        self.root = root
        self._files: dict[str, list[str] | None] = {}

    def lines(self, path: str) -> list[str] | None:
        if path not in self._files:
            try:
                text = (Path(self.root) / path).read_text(encoding="utf-8") if self.root else None
            except OSError:
                text = None
            self._files[path] = None if text is None else text.splitlines()
        return self._files[path]

    def excerpt(self, path: str, start: int, end: int) -> str:
        lines = self.lines(path)
        if lines is None:
            return "(file not found)"
        if start > len(lines):
            return f"(the file has only {len(lines)} lines)"
        last = min(end, len(lines), start + MAX_EXCERPT_LINES - 1)
        shown = [f"{n:>5} | {lines[n - 1]}" for n in range(start, last + 1)]
        if last < min(end, len(lines)):
            shown.append(f"      | ... ({min(end, len(lines)) - last} more lines not shown)")
        return "\n".join(shown)


@dataclass(frozen=True)
class CitedLines:
    ref: str
    excerpt: str


@dataclass(frozen=True)
class JudgedSentence:
    text: str
    citations: tuple[int, ...]  # its own citations, as numbers in the answer's cited lines


@dataclass(frozen=True)
class AnswerEvidence:
    cited: list[CitedLines]  # every citation in the answer, once, with its lines
    sentences: list[JudgedSentence]  # the sentences to judge
    absences: list[str]  # a partial answer's "not found" sentence, not judged


def answer_sentences(answer: str, repo: RepoLines) -> AnswerEvidence:
    """The answer's citations once each (by path and lines) with their lines, and its
    sentences, each naming its own citations; absence sentences are left out."""
    cited: list[CitedLines] = []
    numbers: dict[str, int] = {}
    judged, absences = [], []
    for sentence in split_sentences(answer):
        if sentence.startswith(NOT_FOUND):
            absences.append(sentence)
            continue
        own = []
        for c in parse_citations(sentence):
            key = f"{c.file_path}:{c.start_line}-{c.end_line}"
            if key not in numbers:
                numbers[key] = len(cited)
                excerpt = repo.excerpt(c.file_path, c.start_line, c.end_line)
                cited.append(CitedLines(c.text, excerpt))
            own.append(numbers[key])
        judged.append(JudgedSentence(sentence, tuple(dict.fromkeys(own))))
    return AnswerEvidence(cited, judged, absences)


# --- Scoring (no model calls) -----------------------------------------------------------------


def score_correctness(
    points: Sequence[KeyPoint], verdicts: Sequence[str], errors: Sequence[str]
) -> dict[str, Any]:
    """``verdicts[i]`` is point i's: covered, missing or contradicted."""
    essential = [v for p, v in zip(points, verdicts, strict=True) if p.role == "essential"]
    covered = sum(v == "covered" for v in essential)
    score = covered / len(essential)
    contradicted = [i for i, v in enumerate(verdicts) if v == "contradicted"]
    essential_contradicted = "contradicted" in essential
    if covered == len(essential) and not contradicted and not errors:
        label: Label = "correct"
    elif covered == 0 or essential_contradicted:
        label = "incorrect"
    else:
        label = "partly_correct"
    return {
        "score": score,
        "label": label,
        "completeness": sum(v == "covered" for v in verdicts) / len(verdicts),
        "contradicted": contradicted,
        "errors": list(errors),
    }


def score_faithfulness(
    verdicts: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """``verdicts``: each sentence's claim, verdict and per-citation ``shows``."""
    claims = [v for v in verdicts if v["claim"]]
    citations = [shows for v in verdicts for shows in v["shows"]]
    scores = [SENTENCE_SCORES[v["verdict"]] for v in claims]
    return {
        "score": sum(scores) / len(scores) if scores else None,
        # No claim the cited lines fail to show at all ("partly" allowed): no invented claim.
        "faithful": float(all(v["verdict"] != "unsupported" for v in claims)) if claims else None,
        "citation_support": sum(citations) / len(citations) if citations else None,
        "claims_cited": sum(bool(v["shows"]) for v in claims) / len(claims) if claims else None,
        "claims": len(claims),
        "unsupported": [v["text"] for v in claims if v["verdict"] != "supported"],
    }


def _overlaps(c: Mapping[str, Any], g: Any) -> bool:
    return (
        c["file_path"] == g.file_path
        and c["start_line"] <= g.end_line
        and g.start_line <= c["end_line"]
    )


def citation_metrics(item: EvalItem, citations: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    gold = [c for g in item.resolved_gold for c in g.citations]
    widths = [c["end_line"] - c["start_line"] + 1 for c in citations]
    overlap = None
    if citations and gold:
        overlap = sum(any(_overlaps(c, g) for g in gold) for c in citations) / len(citations)
    return {
        "gold_overlap": overlap,
        "width_p50": statistics.median(widths) if widths else None,
        "count": len(citations),
    }


# --- One answer judged ------------------------------------------------------------------------


def judge_record(
    record: Mapping[str, Any],
    item: EvalItem,
    points: KeyPoints,
    judge: Judge,
    repo: RepoLines,
) -> dict[str, Any]:
    """Every judgment for one question of a run: details and the metrics they give."""
    answer = record["answer"]
    text, status = answer["answer"], answer["status"]
    errors: list[str] = []
    correctness: dict[str, Any] | None = None
    if status == "refused":  # a fixed sentence: no model call needed
        verdict = "covered" if not item.answerable else "missing"
        correctness = {
            **score_correctness(points.points, [verdict] * len(points.points), []),
            "by": "rule",
            "points": [{"verdict": verdict, "evidence": ""} for _ in points.points],
        }
    else:
        try:
            out = judge.correctness(item, points.points, text)
        except JudgeError as err:
            errors.append(f"correctness: {err}")
        else:
            by_index = {v.index: v for v in out.points}
            verdicts = [by_index[i].verdict for i in range(len(points.points))]
            correctness = {
                **score_correctness(points.points, verdicts, out.errors),
                "by": "judge",
                "points": [
                    {"verdict": by_index[i].verdict, "evidence": by_index[i].evidence}
                    for i in range(len(points.points))
                ],
            }

    faithfulness: dict[str, Any] | None = None
    evidence = answer_sentences(text, repo) if status != "refused" else None
    if evidence is not None and evidence.sentences:
        try:
            out_f = judge.faithfulness(item.question, evidence.cited, evidence.sentences)
        except JudgeError as err:
            errors.append(f"faithfulness: {err}")
        else:
            by_index = {v.index: v for v in out_f.sentences}
            rows = []
            for i, sentence in enumerate(evidence.sentences):
                v = by_index[i]
                shows = {c.index: c.shows for c in v.citations}
                rows.append(
                    {
                        "text": sentence.text,
                        "claim": v.claim,
                        "verdict": v.verdict,
                        "citations": [evidence.cited[j].ref for j in sentence.citations],
                        "shows": [shows[j] for j in sentence.citations],
                        "reason": v.reason,
                    }
                )
            faithfulness = {
                **score_faithfulness(rows),
                "sentences": rows,
                "absences": evidence.absences,
            }

    citations = citation_metrics(item, answer["citations"])
    metrics = {
        "correctness": correctness["score"] if correctness else None,
        "correct": float(correctness["label"] == "correct") if correctness else None,
        "faithfulness": faithfulness["score"] if faithfulness else None,
        "faithful": faithfulness["faithful"] if faithfulness else None,
        "citation_support": faithfulness["citation_support"] if faithfulness else None,
        "claims_cited": faithfulness["claims_cited"] if faithfulness else None,
        "citation_gold_overlap": citations["gold_overlap"],
    }
    return {
        "correctness": correctness,
        "faithfulness": faithfulness,
        "citations": citations,
        "metrics": metrics,
        "errors": errors,
    }


# --- A run judged -----------------------------------------------------------------------------


def score_id(trace_id: str, name: str) -> str:
    """The same id every time a trace's score is written, so judging again replaces it."""
    return hashlib.sha256(f"{trace_id}|{name}|{JUDGE_PROMPT_VERSION}".encode()).hexdigest()[:32]


def _comment(judgment: Mapping[str, Any], points: KeyPoints) -> str:
    parts = []
    c = judgment["correctness"]
    if c:
        missed = [
            points.points[i].text
            for i, p in enumerate(c["points"])
            if p["verdict"] != "covered" and points.points[i].role == "essential"
        ]
        if missed:
            parts.append("essential points not covered: " + "; ".join(missed))
        if c["errors"]:
            parts.append("errors: " + "; ".join(c["errors"]))
    f = judgment["faithfulness"]
    if f and f["unsupported"]:
        parts.append(f"{len(f['unsupported'])} claim(s) not fully supported by their lines")
    return " | ".join(parts)[:1000]


def send_scores(
    langfuse: Any,
    record: Mapping[str, Any],
    judgment: Mapping[str, Any],
    points: KeyPoints,
    *,
    timestamp: datetime | None,
    judge_trace_id: str | None,
) -> int:
    """The judgment's scores on the agent's trace; returns how many were sent."""
    trace_id = record["answer"].get("trace_id")
    if langfuse is None or not trace_id:
        return 0
    metadata = {"judge_prompt_version": JUDGE_PROMPT_VERSION, "judge_trace_id": judge_trace_id}
    comment = _comment(judgment, points) or None
    sent = 0
    for name in JUDGE_METRICS:
        value = judgment["metrics"].get(name)
        if value is None:
            continue
        langfuse.create_score(
            name=name,
            value=float(value),
            trace_id=trace_id,
            score_id=score_id(trace_id, name),
            data_type="NUMERIC",
            comment=comment if name == "correctness" else None,
            metadata=metadata,
            timestamp=timestamp,
        )
        sent += 1
    c = judgment["correctness"]
    if c:
        langfuse.create_score(
            name="correct_label",
            value=c["label"],
            trace_id=trace_id,
            score_id=score_id(trace_id, "correct_label"),
            data_type="CATEGORICAL",
            metadata=metadata,
            timestamp=timestamp,
        )
        sent += 1
    return sent


def _timestamp(run: Mapping[str, Any]) -> datetime | None:
    try:
        return datetime.fromisoformat(str(run.get("created_at")))
    except ValueError:
        return None


def judge_run(
    run: dict[str, Any],
    items: Mapping[str, EvalItem],
    points: Mapping[str, KeyPoints],
    judge: Judge,
    repo: RepoLines,
    *,
    only: set[str] | None = None,
    on_question: Callable[[Mapping[str, Any], Mapping[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Judge every question of ``run`` (or those in ``only``), in place: each record gets
    ``judge`` (the details) and the judge metrics in ``metrics``. Returns the run's judge
    summary, also stored as ``run["judge"]``."""
    langfuse = judge.langfuse
    timestamp = _timestamp(run)
    failed: list[str] = []
    scores_sent = 0
    for record in run["questions"]:
        if only is not None and record["id"] not in only:
            continue
        item, kp = items[record["id"]], points[record["id"]]
        with (
            _trace_attributes(langfuse),
            traced_span(
                langfuse,
                "judge.answer",
                input={
                    "question_id": record["id"],
                    "question": item.question,
                    "answer": record["answer"]["answer"],
                    "agent_trace_id": record["answer"].get("trace_id"),
                },
                metadata={"judge_prompt_version": JUDGE_PROMPT_VERSION},
            ) as span,
        ):
            judgment = judge_record(record, item, kp, judge, repo)
            span.update(
                output={"metrics": judgment["metrics"], "errors": judgment["errors"]},
                level="ERROR" if judgment["errors"] else "DEFAULT",
            )
            judge_trace = langfuse.get_current_trace_id() if langfuse is not None else None
        if judgment["errors"]:
            failed.append(record["id"])
        record["judge"] = {k: v for k, v in judgment.items() if k != "metrics"}
        record["metrics"].update(judgment["metrics"])
        scores_sent += send_scores(
            langfuse, record, judgment, kp, timestamp=timestamp, judge_trace_id=judge_trace
        )
        if on_question is not None:
            on_question(record, judgment)
    model = getattr(judge.model, "model", None)
    summary = {
        "prompt_version": JUDGE_PROMPT_VERSION,
        "model": model,
        "settings": getattr(judge.model, "cache_identity", None),
        "points_sha256": points_digest(points),
        "judged_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "failed": failed,
        "scores_sent": scores_sent,
        **judge.spend.as_dict(),
    }
    run["judge"] = summary
    return summary


def points_digest(points: Mapping[str, KeyPoints]) -> str:
    text = json.dumps(
        {qid: kp.model_dump(mode="json") for qid, kp in sorted(points.items())}, sort_keys=True
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class _NoAttributes:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *_: Any) -> None:
        return None


def _trace_attributes(langfuse: Any) -> Any:
    if langfuse is None:
        return _NoAttributes()
    from langfuse import propagate_attributes

    return propagate_attributes(trace_name=TRACE_NAME, tags=["judge", JUDGE_PROMPT_VERSION])


# --- Proposing key points ---------------------------------------------------------------------


def propose_points(
    items: Sequence[EvalItem],
    existing: Mapping[str, KeyPoints],
    judge: Judge,
    *,
    redo: set[str] | None = None,
) -> dict[str, KeyPoints]:
    """Key points for every item that has none, or stale ones, or is in ``redo``. Points
    already there and current are kept as they are (with their review)."""
    out = dict(existing)
    source = f"{getattr(judge.model, 'model', '?')} ({JUDGE_PROMPT_VERSION})"
    for item in items:
        current = existing.get(item.id)
        if (
            current is not None
            and current.reference_sha256 == reference_sha256(item)
            and item.id not in (redo or set())
        ):
            continue
        proposed = judge.key_points(item)
        out[item.id] = KeyPoints(
            reference_sha256=reference_sha256(item),
            source=source,
            reviewed_by=None,
            points=tuple(KeyPoint(role=p.role, text=p.text.strip()) for p in proposed.points),
        )
    return out
