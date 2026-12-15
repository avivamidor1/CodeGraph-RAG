"""Stage 8.5: replaying the answer step on recorded contexts.

``codegraph eval replay --from RUN --variant NAME`` reruns only ``generate`` and
``grounding_check`` (with its one revision) for every question of a saved run, on the context
that run gave its answer: the same chunks in the same order, rebuilt from the chunk store, and
the graph tools' outlines. Retrieval, routing, grading and the loop are not run again, so a
change in the scores is the answer step's (the model, its settings, the context policy), and a
replay costs one answer per question. The output is an ordinary run file
(``replay-<variant>-<from>.json``), so ``eval judge``, ``agent-compare`` and ``agent-table`` work
on it; its cost is the answer step's alone.

``--round N`` replays the pool as it stood after the loop's round N was graded (irrelevant
chunks pruned, tool calls up to that round) instead of the final one: what the answer would
have been had the loop stopped there (8.8). The status is the one that round's grade gives:
answered when it was sufficient, partial when some chunk was relevant, refused when none was.

Variants live in ``evals/<dataset>/answer-variants.yaml``: the answer model's settings
(``ANSWER_LLM_*``) and the context policy (``ContextPolicy``, 8.6): which graded chunks go to
the answer (all, or only ``relevant`` ones, with ``partial`` ones added up to a token budget),
long test chunks cut to windows around the question's terms, and the graph outlines capped.

``--dry-run`` calls no model: it rebuilds every context, compares its size with the one the
run recorded (a check that the replay gives the model what the run gave it), and estimates
the cost from the configured prices.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from langchain_core.documents import Document
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict, Field

from codegraph.agent.answer import SourceLines, make_generate, render_context
from codegraph.agent.graph import Agent, AgentComponents, AgentConfig
from codegraph.agent.grounding import after_generate, after_grounding, make_grounding_check
from codegraph.agent.models import AgentOptions, Status, ToolCallRecord
from codegraph.agent.node import traced_node
from codegraph.agent.prompts import ANSWER_SYSTEM, answer_message
from codegraph.agent.state import AgentState, chunk_id, initial_state
from codegraph.decider import Prices
from codegraph.retrieval.bm25 import tokenize
from codegraph.retrieval.retriever import RetrievedChunk

VARIANTS_FILE = "answer-variants.yaml"
# The cost estimate, calibrated on 8.5's first replay (Haiku on agent-v2-dev: estimated
# $0.022 with the first figures, actual $0.051). Real input tokens are about 1.6 times the
# characters / 4 estimate (code with line numbers tokenizes densely); about one answer in five
# is revised, which sends the context again; Haiku wrote about 970 output tokens an answer
# (thinking included); Jev's grounding check costs about $0.0004 a check.
TOKENS_PER_ESTIMATED_TOKEN = 1.6
REVISION_SHARE = 0.2
EXPECTED_OUTPUT_TOKENS = 1000
GROUNDING_USD = 0.0004


class AnswerSettings(BaseModel):
    """``ANSWER_LLM_*`` for one variant; unset fields keep the configured ones."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str | None = None
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    thinking: Literal["adaptive", "between_tools"] | None = None
    max_tokens: int | None = Field(default=None, ge=1024)
    fallbacks: Literal["default", "none"] | None = None

    def settings_update(self) -> dict[str, Any]:
        fields = {
            "answer_llm_model": self.model,
            "answer_llm_effort": self.effort,
            "answer_llm_thinking": self.thinking,
            "answer_llm_max_tokens": self.max_tokens,
            "answer_llm_fallbacks": self.fallbacks,
        }
        return {k: v for k, v in fields.items() if v is not None}


class ContextPolicy(BaseModel):
    """What of the recorded context goes to the answer (8.6); the defaults change nothing.

    ``chunks``: ``all`` keeps the pool; ``relevant`` keeps the chunks the last grade labelled
    relevant (ungraded ones too: nothing says they are not), and adds ``partial`` ones in pool
    order while the chunks stay within ``budget_tokens`` (none without a budget). A pool with no
    relevant chunk is kept whole, since its answer has nothing else to stand on.
    ``test_max_lines``: a test chunk longer than this is cut to windows of ``test_window`` lines
    around the lines that hold one of the question's terms (its first lines, the test's name,
    always stay); with no such line, its first ``test_max_lines`` lines.
    ``outline_max_entries``: each graph outline keeps its header and this many entries; the rest
    are listed by name only.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    chunks: Literal["all", "relevant"] = "all"
    budget_tokens: int | None = Field(default=None, ge=0)
    test_max_lines: int | None = Field(default=None, ge=5)
    test_window: int = Field(default=3, ge=0)
    outline_max_entries: int | None = Field(default=None, ge=1)

    def model_post_init(self, _: Any) -> None:
        if self.budget_tokens is not None and self.chunks == "all":
            raise ValueError("budget_tokens needs chunks: relevant")


class Variant(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]*$")
    description: str = ""
    answer: AnswerSettings = AnswerSettings()
    context: ContextPolicy = ContextPolicy()


def variants_path(dataset_root: Path) -> Path:
    return dataset_root / VARIANTS_FILE


def read_variants(path: Path) -> dict[str, Variant]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    variants = [Variant.model_validate(v) for v in raw]
    names = [v.name for v in variants]
    if len(set(names)) != len(names):
        raise ValueError(f"{path}: variant names repeat")
    return {v.name: v for v in variants}


# --- rebuilding a recorded context ------------------------------------------------------------


@dataclass(frozen=True)
class Recorded:
    """What one question's answer step was given, rebuilt from its run record."""

    question: str
    route: str
    route_reason: str
    route_confidence: float | None
    chunk_ids: tuple[str, ...]
    tool_calls: tuple[ToolCallRecord, ...]
    status: Status
    context_tokens: int | None  # as the run recorded it (None before 8.1, or for a refusal)
    labels: Mapping[str, str] = field(default_factory=dict)  # the grade's labels, by chunk
    windows: Mapping[str, tuple[tuple[int, int], ...]] = field(default_factory=dict)  # 8.6


def recorded_context(
    record: Mapping[str, Any], round_: int | None = None, threshold: float | None = None
) -> Recorded:
    """The final context of ``record``, or the one after grading round ``round_``; with
    ``threshold``, that round counts as sufficient when its ``p_sufficient`` reaches it
    (8.8: a loop setting with another threshold) instead of as the run decided."""
    a = record["answer"]
    calls = tuple(ToolCallRecord.model_validate(c) for c in a.get("tool_calls") or ())
    grades = a.get("grades") or []
    if round_ is None:
        last = grades[-1] if grades else {}
        return Recorded(
            question=a["question"],
            route=a["route"],
            route_reason=a.get("route_reason", "decided"),
            route_confidence=a.get("route_confidence"),
            chunk_ids=tuple(a["chunk_ids"]),
            tool_calls=calls,
            status=a["status"],
            context_tokens=a.get("context_tokens"),
            labels=dict(last.get("labels") or {}),
        )
    if not 0 <= round_ < len(grades):
        raise ValueError(f"{record['id']}: no grading round {round_} (it has {len(grades)})")
    grade = grades[round_]
    if "pool" not in grade:
        raise ValueError(f"{record['id']}: the run file has no per-round pools (before 8.1)")
    labels = grade.get("labels") or {}
    kept = tuple(c for c in grade["pool"] if labels.get(c) != "irrelevant")
    if not kept:
        status: Status = "refused"
    elif (
        grade.get("sufficient")
        if threshold is None
        else (grade.get("p_sufficient") or 0.0) >= threshold
    ):
        status = "answered"
    elif grade.get("failed") or any(labels.get(c) == "relevant" for c in kept):
        status = "partial"
    else:
        status = "refused"
    return Recorded(
        question=a["question"],
        route=a["route"],
        route_reason=a.get("route_reason", "decided"),
        route_confidence=a.get("route_confidence"),
        chunk_ids=kept,
        tool_calls=tuple(c for c in calls if c.round <= round_),
        status=status,
        context_tokens=None,
        labels=dict(labels),
    )


def documents_for(
    chunk_ids: Sequence[str],
    chunks: Any,
    windows: Mapping[str, tuple[tuple[int, int], ...]] | None = None,
) -> list[Document]:
    """The chunks as the hybrid search gives them (header on), in the recorded order; a
    chunk with line windows carries them in ``line_windows`` (``WindowedLines`` reads them)."""
    documents = []
    for rank, cid in enumerate(chunk_ids, start=1):
        chunk = chunks.get(cid)
        if chunk is None:
            raise ValueError(f"chunk {cid!r} is not in the chunk store")
        hit = RetrievedChunk(chunk, rank, 0.0, {}, {}, rank, 0.0)
        document = hit.to_document(header=True)
        if windows and cid in windows:
            document.metadata["line_windows"] = windows[cid]
        documents.append(document)
    return documents


# --- the context policy (8.6) -----------------------------------------------------------------


class WindowedLines(SourceLines):
    """``SourceLines`` that shows only a document's ``line_windows`` (when it has them): the
    lines in them keep their numbers, and each gap becomes one ``...`` line."""

    def numbered(self, document: Document) -> list[tuple[int | None, str]]:
        lines = super().numbered(document)
        windows = document.metadata.get("line_windows")
        if not windows:
            return lines
        keep = set()
        for start, end in windows:
            keep.update(range(start, end + 1))
        shown: list[tuple[int | None, str]] = []
        gap = False
        for index, line in enumerate(lines):
            if index in keep:
                shown.append(line)
                gap = False
            elif not gap:
                shown.append((None, "    ..."))
                gap = True
        return shown


def question_terms(question: str) -> frozenset[str]:
    """The question's BM25 tokens of five characters or more (short ones match everywhere)."""
    return frozenset(t for t in tokenize(question) if len(t) >= 5)


def line_windows(
    source: str, terms: frozenset[str], max_lines: int, window: int
) -> tuple[tuple[int, int], ...] | None:
    """Index ranges (0-based, inclusive) to show of a long chunk, or None to show it all."""
    lines = source.splitlines()
    if len(lines) <= max_lines:
        return None
    hits = [i for i, line in enumerate(lines) if terms & set(tokenize(line))]
    if not hits:
        return ((0, max_lines - 1),)
    ranges = [(0, min(window, len(lines) - 1))]
    for i in hits:
        start, end = max(0, i - window), min(len(lines) - 1, i + window)
        if start <= ranges[-1][1] + 1:
            ranges[-1] = (ranges[-1][0], max(ranges[-1][1], end))
        else:
            ranges.append((start, end))
    return tuple(ranges)


def trim_outline(outline: str, max_entries: int) -> str:
    """An outline with its header lines and ``max_entries`` entries; the rest by name only.

    Entry lines are the indented lines after the header (``  name  path:line ...``); the
    header is the call, its start node and the depth line."""
    lines = outline.splitlines()
    head = [
        i
        for i, line in enumerate(lines)
        if line.startswith("  depth") or line.startswith("  start")
    ]
    first = (max(head) + 1) if head else 1
    entries = lines[first:]
    if len(entries) <= max_entries:
        return outline
    rest = [e.split()[0] for e in entries[max_entries:] if e.strip()]
    return "\n".join(
        [*lines[:first], *entries[:max_entries], f"  ... {len(rest)} more: {', '.join(rest)}"]
    )


def select_chunks(
    recorded: Recorded, policy: ContextPolicy, sizes: Mapping[str, int]
) -> tuple[str, ...]:
    """The chunk ids the policy keeps, in the recorded order."""
    ids = recorded.chunk_ids
    if policy.chunks == "all":
        return ids
    labels = recorded.labels
    keep = {c for c in ids if labels.get(c, "relevant") == "relevant"}
    if not any(labels.get(c) == "relevant" for c in ids):
        return ids
    if policy.budget_tokens is not None:
        used = sum(sizes[c] for c in keep)
        for c in ids:
            if (
                c not in keep
                and labels.get(c) == "partial"
                and used + sizes[c] <= policy.budget_tokens
            ):
                keep.add(c)
                used += sizes[c]
    return tuple(c for c in ids if c in keep)


def apply_policy(
    recorded: Recorded, policy: ContextPolicy, chunks: Any, lines: SourceLines
) -> tuple[Recorded, dict[str, tuple[tuple[int, int], ...]]]:
    """The recorded context as the policy gives it, and the line windows by chunk id."""
    sizes = {
        chunk_id(d): len(render_context([d], lines)) // 4
        for d in documents_for(recorded.chunk_ids, chunks)
    }
    kept = select_chunks(recorded, policy, sizes)
    windows: dict[str, tuple[tuple[int, int], ...]] = {}
    if policy.test_max_lines is not None:
        terms = question_terms(recorded.question)
        for cid in kept:
            chunk = chunks.get(cid)
            if getattr(chunk, "source_kind", None) != "test":
                continue
            found = line_windows(chunk.source, terms, policy.test_max_lines, policy.test_window)
            if found is not None:
                windows[cid] = found
    calls = recorded.tool_calls
    if policy.outline_max_entries is not None:
        calls = tuple(
            c.model_copy(update={"outline": trim_outline(c.outline, policy.outline_max_entries)})
            if c.outline
            else c
            for c in calls
        )
    changed = Recorded(
        question=recorded.question,
        route=recorded.route,
        route_reason=recorded.route_reason,
        route_confidence=recorded.route_confidence,
        chunk_ids=kept,
        tool_calls=calls,
        status=recorded.status,
        context_tokens=recorded.context_tokens if policy == ContextPolicy() else None,
        labels=recorded.labels,
        windows=windows,
    )
    return changed, windows


def replay_state(recorded: Recorded, chunks: Any) -> AgentState:
    state = initial_state(recorded.question)
    pool = {
        d.metadata["chunk_id"]: d
        for d in documents_for(recorded.chunk_ids, chunks, recorded.windows)
    }
    state.update(
        route=recorded.route,
        route_reason=recorded.route_reason,
        pool=pool,
        tool_calls=list(recorded.tool_calls),
        queries=[recorded.question],
        fixed_status=recorded.status,
    )
    return state


def context_size(recorded: Recorded, chunks: Any, lines: Any) -> int:
    """Estimated tokens of the rendered context, as ``generate`` counts them."""
    documents = documents_for(recorded.chunk_ids, chunks, recorded.windows)
    return len(render_context(documents, lines, recorded.tool_calls)) // 4


def estimate_cost(input_tokens: Sequence[int], model: str, prices: Prices) -> float | None:
    """The answer step's cost for these contexts, revisions and grounding checks included."""
    fixed = len(ANSWER_SYSTEM + answer_message("", "", "answered")) // 4
    calls = 1 + REVISION_SHARE
    total = 0.0
    for tokens in input_tokens:
        usage = {
            "input": round((tokens + fixed) * TOKENS_PER_ESTIMATED_TOKEN * calls),
            "output": round(EXPECTED_OUTPUT_TOKENS * calls),
        }
        cost = prices.cost(model, usage)
        if cost is None:
            return None
        total += cost + GROUNDING_USD * calls
    return total


# --- the replay -------------------------------------------------------------------------------


def compile_answer_step(
    components: AgentComponents,
    config: AgentConfig,
    *,
    prices: Prices,
    langfuse: Any = None,
    callbacks: list[Any] | None = None,
) -> Any:
    """``START -> generate -> grounding_check -> generate (one revision) | END``."""
    c = components
    nodes = {
        "generate": make_generate(
            c.answer_model,
            c.lines,
            commit=config.commit,
            callbacks=callbacks,
            configured_model=config.answer_model,
        ),
        "grounding_check": make_grounding_check(c.decider, config.supported_threshold),
    }
    inputs = {
        "generate": lambda s: {"chunk_ids": list(s.get("pool") or {})},
        "grounding_check": lambda s: {"answer": s["drafts"][-1].text if s.get("drafts") else None},
    }
    builder = StateGraph(AgentState, context_schema=AgentOptions)
    for name, fn in nodes.items():
        builder.add_node(
            name, traced_node(name, fn, prices=prices, langfuse=langfuse, inputs=inputs.get(name))
        )
    builder.add_edge(START, "generate")
    builder.add_conditional_edges("generate", after_generate, ["grounding_check", END])
    builder.add_conditional_edges("grounding_check", after_grounding, ["generate", END])
    return builder.compile()


class Replay(Agent):
    """The answer step on recorded contexts, behind the agent's interface: ``run(question)``
    looks the question's context up, so the eval runner works on it unchanged."""

    def __init__(
        self,
        components: AgentComponents,
        config: AgentConfig,
        contexts: Mapping[str, Recorded],
        *,
        variant: Variant,
        source: str,
        round_: int | None,
        prices: Prices,
        langfuse: Any = None,
        callbacks: list[Any] | None = None,
    ) -> None:
        self.contexts = dict(contexts)  # by question text
        self.variant = variant
        self.source = source
        self.round = round_
        self.system = f"replay {variant.name}"
        workflow = compile_answer_step(
            components, config, prices=prices, langfuse=langfuse, callbacks=callbacks
        )
        super().__init__(
            components,
            config,
            prices=prices,
            options=AgentOptions(),
            langfuse=langfuse,
            callbacks=callbacks,
            workflow=workflow,
        )

    def initial(self, question: str) -> AgentState:
        return replay_state(self.contexts[question], self.components.lines.chunks)

    def metadata(self, options: AgentOptions) -> dict[str, Any]:
        return {
            **super().metadata(options),
            "replay": {
                "from": self.source,
                "round": self.round,
                "variant": self.variant.model_dump(mode="json"),
            },
        }


def replay_name(
    variant: str, source: str, round_: int | None, threshold: float | None = None
) -> str:
    suffix = "" if round_ is None else f"-round{round_}"
    if threshold is not None:
        suffix += f"-t{threshold:.2f}"
    return f"replay-{variant}-{source}{suffix}"
