"""The answer: its status, its context, and the ``generate`` node (Stage 7.5).

``answer_status`` reads the last grade: ``answered`` when the pool sufficed; ``partial`` when
it still did not after the loop but some chunk was graded relevant, or when the grade failed
(the pool goes to the answer ungraded); ``refused`` when nothing was graded relevant or
nothing was found. A refusal is a fixed sentence, written without a model call.

``render_context`` gives the answer model each chunk with its location and its lines
numbered as in the file, so it can cite exact ranges. Functions, methods and doc sections
hold their file's lines verbatim. Class and module chunks are skeletons (method bodies
replaced by stubs), so each skeleton line is matched, in order, to the file's lines and only
the lines found are numbered; without the cloned repo they are shown unnumbered. The graph
tools' outlines follow the chunks, since the pool's cap may have left out chunks the outline
names.

``generate`` calls ``ANSWER_LLM_MODEL`` with that context, parses and checks the citations
(``codegraph.agent.citations``) and appends a ``Draft``. A ``refusal`` stop (after the
server-side fallback, when it is on) or a ``max_tokens`` stop fails the run. On a second visit,
when the grounding check asked for a revision (7.6), it gets the same context and status, its
first answer, and the sentences and citations to fix or drop.
"""

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from langchain_core.documents import Document
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from codegraph.agent.citations import check_citations, parse_citations
from codegraph.agent.context import ContextTrim, show_windows, trim_context
from codegraph.agent.gaps import split_gaps
from codegraph.agent.models import Draft, GradeRecord, Status, ToolCallRecord
from codegraph.agent.node import NodeCall, NodeOutcome
from codegraph.agent.prompts import ANSWER_SYSTEM, answer_message, refusal, revision_message
from codegraph.agent.state import AgentState, chunk_id

NUMBERED_KINDS = ("function", "method", "doc_section")


class AnswerError(RuntimeError):
    """The answer model stopped without a usable answer."""


def answer_status(state: AgentState) -> Status:
    pool = state.get("pool") or {}
    grades: list[GradeRecord] = state.get("grades") or []
    if not pool:
        return "refused"
    if state.get("fixed_status"):
        return state["fixed_status"]
    last = grades[-1] if grades else None
    if last is None or last.failed:
        return "partial"
    if last.sufficient:
        return "answered"
    labels = {g.chunk_id: g.label for g in last.grade.chunks} if last.grade else {}
    if any(labels.get(cid) == "relevant" for cid in pool):
        return "partial"
    return "refused"


# --- the context ------------------------------------------------------------------------------


class SourceLines:
    """A chunk's source as numbered lines, read from the chunk store and the cloned repo."""

    def __init__(self, chunks: Any = None, repo_root: Path | None = None) -> None:
        self.chunks = chunks  # a ChunkStore (``get(chunk_id)``), or None
        self.repo_root = repo_root if repo_root is not None else getattr(chunks, "repo_root", None)
        self._files: dict[str, list[str]] = {}

    def _file(self, path: str) -> list[str] | None:
        if self.repo_root is None:
            return None
        if path not in self._files:
            try:
                text = (Path(self.repo_root) / path).read_text(encoding="utf-8")
            except OSError:
                return None
            self._files[path] = text.splitlines()
        return self._files[path]

    def numbered(self, document: Document) -> list[tuple[int | None, str]]:
        """(line number or None, text) for each line of the chunk's source; a trimmed chunk
        (``line_windows`` in its metadata, 8.6) shows only those lines."""
        return show_windows(self._numbered(document), document.metadata.get("line_windows"))

    def _numbered(self, document: Document) -> list[tuple[int | None, str]]:
        meta = document.metadata
        chunk = self.chunks.get(chunk_id(document)) if self.chunks is not None else None
        source = chunk.source if chunk is not None else document.page_content
        start = int(meta.get("start_line") or 0)
        lines = source.splitlines()
        kind = chunk.kind if chunk is not None else meta.get("kind")
        if chunk is not None and kind in NUMBERED_KINDS and start:
            return [(start + i, line) for i, line in enumerate(lines)]
        file_lines = self._file(str(meta.get("file_path"))) if chunk is not None else None
        if file_lines is None or not start:
            return [(None, line) for line in lines]
        end = int(meta.get("end_line") or len(file_lines))
        numbered: list[tuple[int | None, str]] = []
        cursor = start
        for line in lines:
            match = None
            for number in range(cursor, min(end, len(file_lines)) + 1):
                if file_lines[number - 1].rstrip() == line.rstrip() and line.strip():
                    match = number
                    break
            if match is None:
                numbered.append((None, line))
            else:
                numbered.append((match, line))
                cursor = match + 1
        return numbered


def _chunk_block(position: int, document: Document, lines: SourceLines) -> str:
    meta = document.metadata
    location = f"{meta.get('file_path')}:{meta.get('start_line')}-{meta.get('end_line')}"
    title = f"## [{position}] {location} · {meta.get('kind', '')} {meta.get('qualified_name', '')}"
    notes = [str(meta.get("source_kind", ""))]
    if meta.get("kind") in ("class", "module"):
        notes.append("skeleton: unnumbered lines are stubs for code not shown")
    body = []
    for number, text in lines.numbered(document):
        prefix = f"{number:>5} | " if number is not None else "      | "
        body.append(prefix + text)
    return f"{title} ({'; '.join(n for n in notes if n)})\n" + "\n".join(body)


def render_context(
    documents: Sequence[Document],
    lines: SourceLines,
    tool_calls: Sequence[ToolCallRecord] = (),
) -> str:
    parts = ["# Context: code and documentation chunks"]
    parts.extend(_chunk_block(i, d, lines) for i, d in enumerate(documents, start=1))
    outlines = [c for c in tool_calls if c.outline and not c.error]
    if outlines:
        parts.append("# Context: code graph results")
        for call in outlines:
            args = ", ".join(f"{k}={v!r}" for k, v in call.arguments.items())
            parts.append(f"## {call.tool}({args})\n{call.outline}")
    return "\n\n".join(parts)


# --- the node ---------------------------------------------------------------------------------


def make_generate(
    model: Any,
    lines: SourceLines,
    *,
    commit: str,
    callbacks: Sequence[Any] | None = None,
    configured_model: str | None = None,
    trim: ContextTrim | None = None,
    names: Any = None,
) -> Callable[[AgentState, NodeCall], NodeOutcome]:
    """``model`` is a LangChain chat model (``ANSWER_LLM_MODEL``); ``trim`` cuts long test
    chunks and graph outlines before the context is rendered (8.6, from 8.12). ``names``: a
    ``NameLookup`` (R2); what it does not find of the question's names goes to the model."""
    trim = trim or ContextTrim()

    def generate(state: AgentState, call: NodeCall) -> NodeOutcome:
        drafts = state.get("drafts") or []
        groundings = state.get("groundings") or []
        revising = bool(drafts) and bool(groundings) and groundings[-1].revise
        pool = state.get("pool") or {}
        if revising:  # 7.6: the same context and status, with the problems to fix
            previous = drafts[-1]
            status: Status = previous.status
            documents = [pool[cid] for cid in previous.chunk_ids if cid in pool]
        else:
            status = answer_status(state)
            documents = list(pool.values())
        ids = tuple(chunk_id(d) for d in documents)
        findings = names.check(state["question"]) if names is not None else ()
        facts = tuple(f.text for f in findings if f.verdict != "found")
        looked_up = [{"name": f.name, "role": f.role, "verdict": f.verdict} for f in findings]
        if status == "refused":
            outside = [(f.name, f.dependency, f.mention) for f in findings if f.dependency]
            draft = Draft(
                text=refusal(commit[:7], outside), status="refused", chunk_ids=ids, lookup=facts
            )
            return NodeOutcome(
                update={"drafts": [draft]},
                decision={"status": "refused", "model_call": False, "lookup": looked_up},
                chunk_ids=ids,
            )
        shown, calls = trim_context(
            state["question"], documents, state.get("tool_calls") or (), lines.chunks, trim
        )
        context = render_context(shown, lines, calls)
        messages: list[Any] = [
            SystemMessage(ANSWER_SYSTEM),
            HumanMessage(answer_message(state["question"], context, status, facts)),
        ]
        if revising:
            check = groundings[-1]
            problems = revision_message(list(check.unsupported), list(check.outside_context))
            messages += [AIMessage(previous.text), HumanMessage(problems)]
        reply = model.invoke(
            messages, config={"callbacks": list(callbacks or []), "run_name": "answer"}
        )
        cost = call.usage.add_message(reply)
        stop = (getattr(reply, "response_metadata", None) or {}).get("stop_reason")
        if stop in ("refusal", "max_tokens"):
            raise AnswerError(f"the answer model stopped with {stop!r}")
        text, gaps = split_gaps(reply.text)
        if not text:
            raise AnswerError("the answer model returned no text")
        if revising and gaps is None:
            gaps = previous.gaps
        citations = tuple(check_citations(parse_citations(text), documents))
        context_tokens = len(context) // 4
        draft = Draft(
            text=text,
            status=status,
            citations=citations,
            revision=revising,
            stop_reason=stop,
            chunk_ids=ids,
            context_tokens=context_tokens,
            gaps=gaps,
            lookup=facts,
        )
        outside = [c.text for c in draft.outside_context]
        return NodeOutcome(
            update={"drafts": [draft]},
            decision={
                "status": status,
                "revision": revising,
                "citations": len(citations),
                "outside_context": outside,
                "model": cost.model,
                "fallback": configured_model is not None and cost.model != configured_model,
                "stop_reason": stop,
                "context_tokens": context_tokens,
                "lookup": looked_up,
                "gaps": None if gaps is None else [g.model_dump(mode="json") for g in gaps],
            },
            confidence=(1 - len(outside) / len(citations)) if citations else None,
            chunk_ids=ids,
        )

    return generate


def make_answer_model(settings: Any) -> Any:
    """``ChatAnthropic`` for ``ANSWER_LLM_MODEL`` as configured (7.1): effort, thinking, the
    output budget, and Anthropic's server-side fallback on a refusal."""
    from langchain_anthropic import ChatAnthropic

    extra: dict[str, Any] = {}
    if settings.answer_llm_fallbacks == "default":
        extra = {
            "betas": ["server-side-fallback-2026-07-01"],
            "model_kwargs": {"fallbacks": "default"},
        }
    return ChatAnthropic(
        model=settings.answer_llm_model,
        effort=settings.answer_llm_effort,
        thinking={"type": settings.answer_llm_thinking},
        max_tokens=settings.answer_llm_max_tokens,
        api_key=settings.require_secret("anthropic_api_key"),
        **extra,
    )


def make_planner_model(settings: Any) -> Any:
    """``ChatAnthropic`` for the graph planner (``FAST_LLM_MODEL``)."""
    from langchain_anthropic import ChatAnthropic

    return ChatAnthropic(
        model=settings.fast_llm_model,
        effort=settings.agent_planner_effort,
        max_tokens=settings.agent_planner_max_tokens,
        api_key=settings.require_secret("anthropic_api_key"),
    )
