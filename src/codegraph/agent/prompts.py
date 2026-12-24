"""Every word the agent's own chat models see (Stage 7). The decider's prompts live in
``codegraph.decider.prompts``; this module holds the graph planner's (7.3) and the answer's
(7.5). ``AGENT_PROMPT_VERSION`` goes into every trace and run file, so a result can be traced
to the text that produced it. Change the version whenever any text here changes."""

from collections.abc import Iterable, Sequence
from typing import Any

from codegraph.decider.models import ResolvedEntity

# v1: 7.3 and 7.5; v2: the answer rules changed in 7.8 (dev); v3 (R1, retrieval-v2): "not found"
# only for a real gap, and the gaps as a hidden list; v4 (R2): what does not exist is said as a
# fact; v5: and what the real thing does, in one sentence; v6: names that a dependency defines
AGENT_PROMPT_VERSION = "v6"

PLANNER_SYSTEM = """\
You collect code from FastAPI's code graph so that another model can answer a question about \
the FastAPI codebase. You do not answer the question yourself.

Call the graph tools to find the functions, methods and classes the answer needs: who calls \
something, what it calls, its subclasses or bases, what a change would affect, or the call \
chain from one thing to another. Pick the tool from the question's wording, and use the \
question's own scope words as filters (for example `within` for "FastAPI's security classes", \
`source_kinds: ["library"]` for "FastAPI functions"). Write names as the question writes them; \
the tools resolve them. When a name is ambiguous the result lists the candidates: call again \
with a dotted name or a `kind`.

You may make several calls at once. You have a budget of {budget} tool calls in total over at \
most {rounds} rounds; after each round you see the results. When you have what the question \
needs, or the graph cannot help (for example a question about configuration values or \
documentation), stop by replying with one short sentence and no tool call."""

ROUND_NOTE = (
    "Round {round} of {rounds}: {left} tool call(s) left. Call more tools only if the results "
    "so far miss something the question needs."
)
BUDGET_SPENT = "Not run: the tool-call budget is spent."
ALREADY_RUN = (
    "Not run: this exact call was already made for this question, and its results are in the "
    "context. Call something else, or stop."
)


def _entity_line(entity: ResolvedEntity) -> str:
    if entity.kind == "description":
        return f"- described: {entity.text!r} (no name; the tools can search for it)"
    if entity.status == "resolved":
        return f"- {entity.text!r} is {entity.resolved_to}"
    if entity.status == "tie":
        return f"- {entity.text!r} could be any of: {', '.join(entity.candidates)}"
    if entity.status == "not_found":
        return f"- {entity.text!r} was not found in the code graph by name"
    return f"- {entity.text!r}"


def planner_message(
    question: str,
    entities: Sequence[ResolvedEntity] = (),
    *,
    query: str | None = None,
    entity: str | None = None,
) -> str:
    """The planner's first message: the question, the names found in it and, on a later
    round, the rewritten query and the entity it suggests starting from."""
    parts = [f"Question: {question}"]
    if entities:
        parts.append("Names in the question, as the code graph resolved them:")
        parts.extend(_entity_line(e) for e in entities)
    else:
        parts.append("No code names were found in the question.")
    if query is not None:
        parts.append(
            "The context collected so far was not enough. What is still missing, as a search "
            f"query: {query!r}."
        )
    if entity is not None:
        parts.append(f"Start from: {entity!r}.")
    return "\n".join(parts)


# --- The answer (7.5) -------------------------------------------------------------------------

ANSWER_SYSTEM = """\
You answer questions about the FastAPI codebase at one fixed commit, using only the context \
you are given: chunks of FastAPI's code, tests, documentation and example apps, and sometimes \
results from its code graph (who calls what, subclasses, call chains).

Rules:
- Use only the context. Do not add facts from memory, even true ones.
- Cite every claim with the lines that show it, as `path:start-end` (or `path:line` for one \
line), using the repo-relative paths and the line numbers shown in the context, in parentheses \
at the end of the sentence, for example (fastapi/routing.py:120-134). Cite the narrowest range \
that shows the claim. Several citations go in one bracket, separated by semicolons.
- Cite only lines shown with a number in the context. Code graph results name lines too; cite \
those only through the chunk that holds the line.
- Code graph results help you find the relevant code. Do not make a claim that rests on them \
alone, and do not mention them in the answer: state what the code shows, cited to its lines.
- Write plain prose: short sentences, each making one claim with its own citations, no \
headings, no bullet or numbered lists, no code blocks. When you name several things, give each \
its own sentence or a short group of a few, not one long list. Put code names in backticks.
- Answer the question that was asked, directly, in as few sentences as it needs.
- If FastAPI does not have what the question assumes, say so first, as a fact about FastAPI \
("FastAPI has no ...", "`f` takes no `x`"), then, in one sentence, what the real thing does \
instead. Do not say that the context does not show it. You can tell that it does not exist when \
the context holds the whole definition without it (every parameter, every key, or a fixed \
constant where a setting would be), or when the name lookup says that it is not there.
- You cannot tell when only part of a definition is shown, or when the name lookup says that the \
name may come from a dependency. Then never say that it does not exist. Say that FastAPI itself \
does not define it, and name the dependency that may. When the lookup says that a dependency \
defines the name, it exists: say so.
- What the name lookup says needs no citation. Do not mention the lookup itself."""

# A partial answer's closing sentence about what is missing. It states an absence, which no
# chunk can support, so the grounding check leaves it out (7.8).
NOT_FOUND = "Not found in the context:"

ANSWER_TASKS = {
    "answered": "Answer the question from the context.",
    "partial": (
        "The search may have missed part of what the question needs. Answer the question as "
        "fully as the context allows, and do not fill a gap from memory.\n"
        "Then compare your answer with the question. Only if a part of the question is still "
        "unanswered because the context does not hold it, end with one sentence that begins "
        f"exactly '{NOT_FOUND}' and names that part. Otherwise leave the sentence out. Nowhere in "
        "the answer mention code, tests or details that you could not see when the question does "
        "not ask about them.\n"
        "Last, on its own line after the answer, write <gaps>[...]</gaps>: a JSON list for the "
        "search, which the reader does not see. Give one object for each piece of code or "
        "documentation, at most 5, that the context refers to but does not show and that would "
        'make the answer more complete or more certain: {"missing": what it is, "names": [the '
        'code names to look for, as written], "asked": true if the question asks for it, else '
        "false}. Write <gaps>[]</gaps> when there is none."
    ),
}

REFUSAL = (
    "FastAPI (at commit {commit}) does not appear to provide this: the code and documentation "
    "searched hold nothing that answers the question."
)


LOOKUP_HEAD = (
    "Every code name in the question was looked up exactly, in the repository's source and among "
    "the names its locked dependencies define. What that shows:"
)


def lookup_block(facts: Sequence[str]) -> str:
    return "\n".join([LOOKUP_HEAD, *(f"- {fact}" for fact in facts)])


# R2: what the plain refusal must not deny, because a dependency may define it.
REFUSAL_OUTSIDE = (
    "FastAPI itself (at commit {commit}) does not define {names}: its own code and documentation "
    "searched hold nothing that answers the question. {names} may come from {dependencies}, whose "
    "code was not searched, so this does not show that it does not exist."
)


# A name that the repository writes but takes from a dependency. Nobody looked inside the
# dependency, so where the name comes from is said as it appears, and nothing about what it does.
REFUSAL_MENTIONED = (
    "The search found nothing that answers the question. FastAPI's {mention} names {name} (at "
    "commit {commit}). {name} appears to come from {dependency}, whose code was not searched, so I "
    "cannot say what it does."
)


# A name that a locked dependency's own names confirm (``codegraph.graph.dependencies``).
REFUSAL_DEFINED = (
    "The search found nothing that answers the question. {names} {verb} defined by {package}, "
    "which FastAPI uses, not by FastAPI itself (at commit {commit}). Only the names in {package} "
    "were looked up, not its code, so I cannot say more."
)


def refusal(commit: str, findings: Sequence[Any] = ()) -> str:
    """The fixed refusal. ``findings``: the name lookup's (``NameFinding``). A name that a
    dependency defines or may define is not denied; what each sentence says is what is known."""
    elsewhere = [f for f in findings if f.dependency]
    if not elsewhere:
        return REFUSAL.format(commit=commit)

    def listed(names: Iterable[str]) -> str:
        return " and ".join(f"`{n}`" for n in dict.fromkeys(names))

    parts = []
    for package in dict.fromkeys(f.defined_by for f in elsewhere if f.defined_by):
        names = list(dict.fromkeys(f.name for f in elsewhere if f.defined_by == package))
        verb = "is" if len(names) == 1 else "are"
        parts.append(
            REFUSAL_DEFINED.format(names=listed(names), verb=verb, package=package, commit=commit)
        )
    parts += [
        REFUSAL_MENTIONED.format(
            commit=commit, mention=f.mention, name=f"`{f.name}`", dependency=f"`{f.dependency}`"
        )
        for f in elsewhere
        if f.mention and not f.defined_by
    ]
    unknown = [f for f in elsewhere if not f.mention and not f.defined_by]
    if unknown:
        text = REFUSAL_OUTSIDE.format(
            commit=commit,
            names=listed(f.name for f in unknown),
            dependencies=listed(f.dependency for f in unknown),
        )
        parts.append(text)
    parts += [f.text for f in findings if f.verdict == "absent"]
    return "\n\n".join(parts)


def answer_message(question: str, context: str, status: str, facts: Sequence[str] = ()) -> str:
    lookup = f"\n\n# Name lookup\n{lookup_block(facts)}" if facts else ""
    return f"{context}\n\n# Question\n{question}{lookup}\n\n# Task\n{ANSWER_TASKS[status]}"


REVISION_TASK = (
    "A check of your answer against the context found problems:\n"
    "{problems}\n"
    "Rewrite the answer. Fix each sentence listed so that the context's numbered lines "
    "support it and its citations point at those lines, or drop it if the context does not "
    "support it. Keep the rest as it is. Follow the same rules, and give only the new answer."
)


def revision_message(unsupported: list[str], outside: list[str]) -> str:
    problems = [f'- Not supported by the context: "{s}"' for s in unsupported]
    problems += [f"- Cites lines that are not in the context: {c}" for c in outside]
    return REVISION_TASK.format(problems="\n".join(problems))
