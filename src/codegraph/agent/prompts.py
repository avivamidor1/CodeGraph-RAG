"""Every word the agent's own chat models see (Stage 7). The decider's prompts live in
``codegraph.decider.prompts``; this module holds the graph planner's (7.3) and the answer's
(7.5). ``AGENT_PROMPT_VERSION`` goes into every trace and run file, so a result can be traced
to the text that produced it. Change the version whenever any text here changes."""

from collections.abc import Sequence

from codegraph.decider.models import ResolvedEntity

AGENT_PROMPT_VERSION = "v1"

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
