"""Generate candidate questions with an LLM (Stage 2.4).

For each seed (``codegraph.evaluation.seeds``) the model gets the labeling guide and
the repo's public API in a cached system prompt, and the seed's chunks with their
file line numbers in the user message. It returns a ``CandidateDraft`` through
structured output. The draft is then checked the same way a hand-written question
is: it becomes an ``EvalQuestion`` and goes through the 2.3 build (gold resolves,
citations fall inside gold, every essential group is cited), plus checks for what
the generator in particular gets wrong: gold outside the chunks shown, private names
in the question, too many essential groups, a seed that is not in the gold. If any
problem remains the model gets one repair turn with the problems listed; whatever
comes back is kept, with its status, in ``candidates/<kind>.yaml`` for review (2.6).

Every candidate is a span in one ``eval-generate`` trace, and every model call a
generation with its token usage and estimated cost.
"""

import hashlib
import json
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from codegraph.evaluation.build import (
    BuildError,
    ChunkIndex,
    DatasetPaths,
    FileLines,
    build_items,
    line_numbers,
)
from codegraph.evaluation.candidates import (
    CandidateDraft,
    EvalCandidate,
    candidates_path,
    draft_to_question,
    next_candidate_id,
    read_candidates,
    write_candidates,
)
from codegraph.evaluation.dataset import read_questions
from codegraph.evaluation.seeds import SEED_KINDS, Seed, SeedArea, SeedKind, SeedPicker
from codegraph.ingestion.chunk import Chunk, split_chunk_id
from codegraph.tracing import traced_span

FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_TOKENS = 16000
ESSENTIAL_LIMITS = {"lookup": (1, 2), "explanation": (1, 3)}
# USD per million tokens, from the Claude API pricing table (cached 2026-11-03). Only
# used to report an estimated cost; a model that is not listed is reported without one.
PRICES_PER_MTOK: dict[str, dict[str, float]] = {
    "claude-sonnet-5-5": {
        "input": 2.00,
        "output": 10.00,
        "cache_read_input_tokens": 0.10,
        "cache_creation_input_tokens": 2.50,
    },
    "claude-opus-5-5": {
        "input": 4.00,
        "output": 20.00,
        "cache_read_input_tokens": 0.20,
        "cache_creation_input_tokens": 5.00,
    },
}

SYSTEM_PROMPT = """\
You write evaluation questions for CodeGraph RAG, a system that answers developers' \
questions about the {repo} codebase at commit {commit} and cites `file:line` ranges. \
Each question you write becomes a test case: the system has to retrieve the gold chunks \
and give an answer that agrees with your reference answer, so the question, the gold \
and the reference answer must be exactly right.

The labeling guide below defines every field. Follow it.

<labeling_guide>
{guide}
</labeling_guide>

<public_api>
Names a developer imports from the library, and the qualified name of each definition. \
Use these qualified names for entities.
{public_api}
</public_api>

How to write a candidate:
1. The user message shows chunks of the repo. The chunk with role="seed" is what the \
question must be about; the others are context you may also use as gold.
2. Picture a developer who builds apps with this library, or debugs one, or reads its \
source to understand a behaviour. Ask what that person would really ask, in their own \
words: what happens in a situation they care about, why they see a status code or error, \
what a default is, how two features interact, how to get a behaviour they want. Do not \
ask trivia about names or line numbers, do not restate the code as a question ("What \
does function X do?" when X is all the chunk shows), and do not ask yes/no questions \
whose answer is given away by the question.
3. Never put a private name (one starting with "_") into the question, nor the name of \
the function or class that is the answer. Public names a developer types are fine.
4. Gold uses only the chunk ids shown in the user message, written exactly as shown. A \
chunk id ending in "#partN" is one part of a split definition; name it when only that \
part holds the evidence. Chunks that hold the same evidence go in one group's any_of. A \
group is essential only if the answer is incomplete without it. Keep the set as small \
as the question allows.
5. The reference answer is 2 to 6 sentences that answer the question directly. Follow \
every claim with a citation `path:start-end` (or `path:line`) using the line numbers \
printed in the listing. Lines marked "~" are stubs and cannot be cited. Every citation \
must fall inside a gold chunk, and every essential group must be cited at least once. \
Claim nothing the gold chunks do not show, and ask nothing they do not answer in full: \
if part of the answer lives in code you were not shown (the value of a constant imported \
from elsewhere, the body of a helper the seed calls), narrow the question to what is \
shown. An answer that has to say something is not shown means the question asks too much.
6. entities lists the fully qualified names of repo symbols the question names (see \
public_api and the chunk ids); empty if it names none. A symbol defined outside the repo \
(such as Starlette's Request or Pydantic's BaseModel) is not an entity.
7. If the seed cannot support a question a developer would really ask (trivial code, \
pure plumbing with no visible effect, nothing to cite), set usable to false, say why in \
skip_reason, and leave the other fields empty.
8. notes: one or two sentences on why a developer would ask this question.
"""

KIND_TASKS: dict[SeedKind, str] = {
    "lookup": (
        "Write a lookup question about the seed chunk: one fact a developer needs, found "
        "in one place (1 or 2 essential groups), such as what happens in a specific "
        "situation, a default, the status code or error a developer will see, or a "
        "precondition. The seed chunk must be an essential gold group. Set category to "
        "lookup."
    ),
    "explanation": (
        "Write an explanation question about the behaviour the seed docs section "
        "describes: how or why it works the way it does (1 to 3 essential groups). "
        "Combine the section with the code it names when that code shows the mechanism; "
        "if the code shown adds nothing, the section and its example can answer on "
        "their own. The seed section must be in the gold. Set category to explanation."
    ),
    "test": (
        "Write a question whose answer the seed test in the repo's own test suite shows. "
        "Either the developer asks how a behaviour is tested or which test covers it "
        '("Which test checks that ...?", "How do the tests exercise ...?"; set '
        "about_tests to true), or asks about a behaviour that this test demonstrates "
        "most directly (about_tests false). Not a yes/no question. The seed test "
        "must be an essential gold group. Use category lookup for one fact and "
        "explanation for how or why."
    ),
}

REPAIR_PROMPT = """\
The draft has these problems:
{problems}
Return a corrected draft that fixes all of them, using only the chunks shown above. If \
the seed cannot support a good question after all, set usable to false."""

_PRIVATE_NAME = re.compile(r"(?<![\w.])_[A-Za-z]\w*")
_SENTENCE_END = re.compile(r"[.!?](?=\s|$)")
# The answer admits it is incomplete ("not shown in this chunk"). Narrow on purpose:
# "not shown in the docs" is a real FastAPI behaviour (include_in_schema=False).
_NOT_SHOWN = re.compile(
    r"\bnot (?:shown|visible|included|given)"
    r"(?: here\b| in (?:this|the|these) (?:chunks?|listing|excerpts?|snippets?)\b)"
    r"|\b(?:chunks?|listing|excerpts?) (?:does|do) not (?:show|include)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class GenerationConfig:
    model: str
    effort: str = "high"
    max_tokens: int = MAX_TOKENS
    max_attempts: int = 2  # the first draft plus one repair turn
    fallbacks: bool = True  # server-side fallback when a safety classifier declines


# --- Prompts -----------------------------------------------------------------------


def build_system_prompt(guide: str, public_api: dict[str, str], *, repo: str, commit: str) -> str:
    """The system prompt. It is the same for every call, so it is cached."""
    api = "\n".join(f"{name} -> {target}" for name, target in public_api.items()) or "(none)"
    return SYSTEM_PROMPT.format(repo=repo, commit=commit[:7], guide=guide.strip(), public_api=api)


def render_chunk(
    chunk: Chunk,
    file_lines: FileLines,
    role: str,
    stub_ranges: Sequence[tuple[int, int]] = (),
) -> str:
    """A chunk with its file line numbers; skeleton stub lines are marked ``~``."""
    lines = file_lines(chunk.file_path) if chunk.kind in ("class", "module") else ()
    numbers = line_numbers(chunk, lines, stub_ranges)
    body = []
    for number, text in zip(numbers, chunk.source.splitlines(), strict=True):
        label = f"{number:>5}" if number is not None else "    ~"
        body.append(f"{label} | {text}")
    attributes = (
        f'id="{chunk.chunk_id}" role="{role}" kind="{chunk.kind}" '
        f'source="{chunk.source_kind}" file="{chunk.file_path}" '
        f'lines="{chunk.start_line}-{chunk.end_line}"'
    )
    return f"<chunk {attributes}>\n" + "\n".join(body) + "\n</chunk>"


def build_user_prompt(seed: Seed, area: SeedArea, picker: SeedPicker, file_lines: FileLines) -> str:
    chunks = [
        render_chunk(
            picker.by_id[chunk_id],
            file_lines,
            "seed" if number == 0 else "context",
            picker.index.stub_ranges(picker.by_id[chunk_id]),
        )
        for number, chunk_id in enumerate(seed.chunk_ids)
    ]
    return (
        f"Seed kind: {seed.kind}\n"
        f"Area: {area.name}: {area.description}\n\n"
        f"{KIND_TASKS[seed.kind]}\n\n"
        "These chunks are all you may use. Line numbers are the file's own; a line marked "
        '"~" is a stub and cannot be cited. Use the chunk ids exactly as written.\n\n'
        + "\n\n".join(chunks)
    )


# --- Checks ------------------------------------------------------------------------


def check_draft(
    draft: CandidateDraft,
    seed: Seed,
    chunks: Sequence[Chunk],
    file_lines: FileLines,
    *,
    generator_model: str,
) -> tuple[list[str], list[str]]:
    """Problems (to repair) and flags (for the reviewer) for a usable draft."""
    flags: list[str] = []
    try:
        question = draft_to_question(draft, f"{draft.category}-000", generator_model)
    except ValidationError as err:
        return [_validation_message(error) for error in err.errors()], flags

    shown = set(seed.chunk_ids) | {split_chunk_id(c)[0] for c in seed.chunk_ids}
    problems = [
        f"gold reference {ref!r} is not one of the chunk ids shown"
        for group in draft.gold
        for ref in group.any_of
        if ref not in shown
    ]
    if problems:
        return problems, flags
    try:
        [item] = build_items([question], chunks, file_lines)
    except BuildError as err:
        prefix = f"{question.id}: "
        return [p.removeprefix(prefix) for p in err.problems], flags

    low, high = ESSENTIAL_LIMITS[draft.category]
    essential = question.essential_groups
    if not low <= len(essential) <= high:
        problems.append(
            f"a {draft.category} question has {low} to {high} essential groups; "
            f"this one has {len(essential)}"
        )
    private = sorted(set(_PRIVATE_NAME.findall(draft.question)))
    if private:
        problems.append(f"the question names private code: {', '.join(private)}")
    if _NOT_SHOWN.search(draft.reference_answer):
        problems.append(
            "the reference answer says part of the answer is not shown; narrow the question "
            "to what the gold chunks answer in full"
        )
    in_essential = any(
        seed.primary in group.match_ids for group in item.resolved_gold if group.role == "essential"
    )
    in_gold = any(seed.primary in group.match_ids for group in item.resolved_gold)
    if seed.kind == "explanation" and not in_gold:
        problems.append(f"the seed chunk {seed.primary!r} must be in the gold")
    elif seed.kind != "explanation" and not in_essential:
        problems.append(f"the seed chunk {seed.primary!r} must be an essential gold group")

    if item.name_leak:
        flags.append("name leak: the question names one of its own essential gold chunks")
    sentences = len(_SENTENCE_END.findall(draft.reference_answer))
    if not 2 <= sentences <= 6:
        flags.append(f"the reference answer has about {sentences} sentences (guide: 2 to 6)")
    return problems, flags


def _validation_message(error: Any) -> str:
    location = ".".join(str(part) for part in error.get("loc", ()))
    message = str(error.get("msg", "")).removeprefix("Value error, ")
    return f"{location}: {message}" if location else message


# --- The model call ----------------------------------------------------------------


def usage_details(usage: Any) -> dict[str, int]:
    details = {
        "input": getattr(usage, "input_tokens", 0) or 0,
        "output": getattr(usage, "output_tokens", 0) or 0,
        "cache_read_input_tokens": getattr(usage, "cache_read_input_tokens", 0) or 0,
        "cache_creation_input_tokens": getattr(usage, "cache_creation_input_tokens", 0) or 0,
    }
    return {key: value for key, value in details.items() if value}


def cost_details(model: str, usage: dict[str, int]) -> dict[str, float] | None:
    """USD per usage bucket plus ``total`` (sent explicitly: Langfuse leaves totalCost empty
    without it), or None for a model without a price."""
    prices = PRICES_PER_MTOK.get(model)
    if prices is None:
        return None
    costs = {key: usage[key] * prices[key] / 1_000_000 for key in usage if key in prices}
    return {**costs, "total": sum(costs.values())}


def call_model(
    client: Any,
    config: GenerationConfig,
    system: str,
    messages: list[dict[str, Any]],
    *,
    langfuse: Any = None,
    name: str = "draft",
) -> Any:
    """One structured-output call, traced as a Langfuse generation."""
    params: dict[str, Any] = {
        "model": config.model,
        "max_tokens": config.max_tokens,
        "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        "messages": messages,
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": config.effort},
        "output_format": CandidateDraft,
    }
    if config.fallbacks:
        params["betas"] = [FALLBACK_BETA]
        params["fallbacks"] = "default"
    with traced_span(
        langfuse,
        name,
        as_type="generation",
        model=config.model,
        input={"user": messages[-1]["content"]},
        model_parameters={"effort": config.effort, "max_tokens": config.max_tokens},
    ) as generation:
        response = client.beta.messages.parse(**params)
        usage = usage_details(response.usage)
        parsed = response.parsed_output
        generation.update(
            model=response.model,
            output=parsed.model_dump() if parsed is not None else None,
            usage_details=usage,
            cost_details=cost_details(response.model, usage),
            metadata={"stop_reason": response.stop_reason, "request_id": response.id},
        )
    return response


def _assistant_content(response: Any) -> list[Any]:
    """The response's blocks to send back unchanged (thinking blocks included)."""
    blocks = []
    for block in response.content:
        data = block.to_dict() if hasattr(block, "to_dict") else dict(block)
        data.pop("parsed_output", None)
        blocks.append(data)
    return blocks


@dataclass
class Usage:
    calls: int = 0
    tokens: dict[str, int] = field(default_factory=dict)
    cost: float = 0.0
    cost_known: bool = True

    def add(self, model: str, usage: dict[str, int]) -> None:
        self.calls += 1
        for key, value in usage.items():
            self.tokens[key] = self.tokens.get(key, 0) + value
        costs = cost_details(model, usage)
        if costs is None:
            self.cost_known = False
        else:
            self.cost += costs["total"]


def generate_candidate(
    client: Any,
    config: GenerationConfig,
    system: str,
    seed: Seed,
    user_prompt: str,
    *,
    candidate_id: str,
    chunks: Sequence[Chunk],
    file_lines: FileLines,
    langfuse: Any = None,
    usage: Usage | None = None,
) -> EvalCandidate:
    """Draft one candidate for ``seed``, with up to ``max_attempts - 1`` repair turns."""
    messages: list[dict[str, Any]] = [{"role": "user", "content": user_prompt}]
    draft: CandidateDraft | None = None
    problems: list[str] = []
    flags: list[str] = []
    status = "invalid"
    attempts = 0
    model_used = config.model
    trace_id = None
    with traced_span(
        langfuse,
        f"candidate {candidate_id}",
        input={"kind": seed.kind, "area": seed.area, "chunks": list(seed.chunk_ids)},
    ) as span:
        if langfuse is not None:
            trace_id = langfuse.get_current_trace_id()
        while attempts < config.max_attempts:
            attempts += 1
            response = call_model(
                client,
                config,
                system,
                messages,
                langfuse=langfuse,
                name="draft" if attempts == 1 else "repair",
            )
            model_used = response.model or config.model
            if usage is not None:
                usage.add(model_used, usage_details(response.usage))
            if response.stop_reason == "refusal":
                details = getattr(response, "stop_details", None)
                category = getattr(details, "category", None)
                problems = [f"the model declined (refusal, category {category})"]
                break
            if response.stop_reason == "max_tokens":
                problems = ["the response hit max_tokens before the draft was complete"]
                break
            draft = response.parsed_output
            if draft is None:
                problems = ["the response held no structured draft"]
                break
            if not draft.usable:
                status, problems, flags = "unusable", [], []
                break
            problems, flags = check_draft(
                draft, seed, chunks, file_lines, generator_model=model_used
            )
            if not problems:
                status = "pending"
                break
            messages.append({"role": "assistant", "content": _assistant_content(response)})
            messages.append(
                {
                    "role": "user",
                    "content": REPAIR_PROMPT.format(problems="\n".join(f"- {p}" for p in problems)),
                }
            )
        candidate = EvalCandidate(
            id=candidate_id,
            kind=seed.kind,
            area=seed.area,
            status=status,
            seed_chunks=seed.chunk_ids,
            generator_model=model_used,
            effort=config.effort,
            attempts=attempts,
            problems=tuple(problems),
            flags=tuple(flags),
            draft=draft,
            trace_id=trace_id,
        )
        span.update(
            output={
                "status": status,
                "attempts": attempts,
                "problems": problems,
                "flags": flags,
                "question": draft.question if draft else None,
            }
        )
    return candidate


# --- A run -------------------------------------------------------------------------


def used_chunk_ids(paths: DatasetPaths, chunks: Sequence[Chunk]) -> set[str]:
    """Seed chunks already used by a candidate of any kind, and every chunk that is gold
    in ``questions.yaml``, so a run never repeats a seed or a hand-written question."""
    used: set[str] = set()
    for kind in SEED_KINDS:
        used.update(c.primary for c in read_candidates(candidates_path(paths.root, kind)))
    if paths.questions.exists():
        index = ChunkIndex(chunks)
        for question in read_questions(paths.questions):
            for group in question.gold:
                for ref in group.any_of:
                    used.update(c.chunk_id for c in index.resolve(ref))
    return used


def plan_seeds(
    picker: SeedPicker,
    kind: SeedKind,
    n: int,
    *,
    seed: int,
    exclude: Iterable[str] = (),
    areas: Sequence[str] | None = None,
) -> list[Seed]:
    return list(islice(picker.iter_seeds(kind, seed=seed, exclude=exclude, areas=areas), n))


@dataclass
class GenerationRun:
    path: Path
    candidates: list[EvalCandidate]
    usage: Usage
    trace_url: str | None = None


def run_generation(
    client: Any,
    config: GenerationConfig,
    *,
    picker: SeedPicker,
    seeds: Sequence[Seed],
    paths: DatasetPaths,
    guide: str,
    repo: str,
    commit: str,
    file_lines: FileLines,
    langfuse: Any = None,
    on_candidate: Callable[[EvalCandidate], None] | None = None,
) -> GenerationRun:
    """Generate one candidate per seed, saving the candidates file after each one."""
    if not seeds:
        raise ValueError("no seeds to generate from")
    kind = seeds[0].kind
    path = candidates_path(paths.root, kind)
    existing = read_candidates(path)
    areas = {area.name: area for area in picker.areas}
    system = build_system_prompt(guide, picker.public, repo=repo, commit=commit)
    usage = Usage()
    new: list[EvalCandidate] = []
    trace_url = None
    with traced_span(
        langfuse,
        "eval-generate",
        input={"kind": kind, "seeds": len(seeds), "dataset": paths.name},
        metadata={
            "model": config.model,
            "effort": config.effort,
            "system_prompt_sha256": hashlib.sha256(system.encode()).hexdigest(),
            "system_prompt_chars": len(system),
        },
    ) as root:
        if langfuse is not None:
            trace_url = langfuse.get_trace_url(trace_id=langfuse.get_current_trace_id())
        for seed in seeds:
            candidate = generate_candidate(
                client,
                config,
                system,
                seed,
                build_user_prompt(seed, areas[seed.area], picker, file_lines),
                candidate_id=next_candidate_id(kind, existing),
                chunks=picker.chunks,
                file_lines=file_lines,
                langfuse=langfuse,
                usage=usage,
            )
            existing.append(candidate)
            new.append(candidate)
            write_candidates(path, existing)
            if on_candidate is not None:
                on_candidate(candidate)
        root.update(output=_summary(new, usage))
    return GenerationRun(path=path, candidates=new, usage=usage, trace_url=trace_url)


def _summary(candidates: Sequence[EvalCandidate], usage: Usage) -> dict[str, Any]:
    statuses: dict[str, int] = {}
    for candidate in candidates:
        statuses[candidate.status] = statuses.get(candidate.status, 0) + 1
    return {
        "candidates": len(candidates),
        "status": dict(sorted(statuses.items())),
        "flagged": sum(bool(c.flags) for c in candidates),
        "repaired": sum(c.attempts > 1 and c.status == "pending" for c in candidates),
        "calls": usage.calls,
        "tokens": usage.tokens,
        "estimated_cost_usd": round(usage.cost, 4) if usage.cost_known else None,
    }


def format_candidate_line(candidate: EvalCandidate) -> str:
    question = candidate.draft.question if candidate.draft else ""
    extra = f" ({len(candidate.problems)} problems)" if candidate.problems else ""
    flags = f" [flags: {len(candidate.flags)}]" if candidate.flags else ""
    return f"{candidate.id} {candidate.status}{extra}{flags} [{candidate.area}] {question}"


def format_run(run: GenerationRun) -> str:
    summary = _summary(run.candidates, run.usage)
    lines = [
        f"{summary['candidates']} candidates written to {run.path}",
        "status: " + ", ".join(f"{k} {v}" for k, v in summary["status"].items()),
        f"repaired after the first draft: {summary['repaired']}; flagged: {summary['flagged']}",
        f"model calls: {summary['calls']}; tokens: {json.dumps(summary['tokens'])}",
    ]
    if summary["estimated_cost_usd"] is not None:
        lines.append(f"estimated cost: ${summary['estimated_cost_usd']:.2f}")
    if run.trace_url:
        lines.append(f"trace: {run.trace_url}")
    return "\n".join(lines)


def format_seed(seed: Seed, picker: SeedPicker) -> str:
    tokens = sum(picker.by_id[c].token_estimate for c in seed.chunk_ids)
    lines = [f"[{seed.area}] {seed.primary} ({tokens} tokens with context)"]
    lines.extend(f"    + {chunk_id}" for chunk_id in seed.context)
    return "\n".join(lines)
