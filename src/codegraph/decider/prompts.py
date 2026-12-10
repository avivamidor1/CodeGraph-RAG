"""Every word a decider model sees, in one place, versioned (Stage 6.3).

Jev's prompts are its question instructions and label descriptions (``Choice`` criteria and
``Noul`` instructions); Haiku gets the same descriptions inside a short system prompt, so a
difference between the backends is the model's, not the wording's. Changing any text here
changes the decisions: bump ``PROMPT_VERSION``, which is part of every cache key and is
recorded with every decision and run file. Wording is tuned on the dev split only (6.7).
"""

PROMPT_VERSION = (
    "v3"  # v2 (6.6): entity names written in the question; v3 (6.7): Haiku grades by number
)

# --- The router -------------------------------------------------------------------------

ROUTE_INSTRUCTIONS = (
    "Which kind of search does this question about the FastAPI codebase need to be answered?"
)
ROUTE_LABELS: dict[str, str] = {
    "lookup": (
        "Find the code or docs that hold one fact or explain one mechanism: where something "
        "is, what it returns, a default, a status code, or how and why one thing behaves as "
        "it does."
    ),
    "structural": (
        "Follow relationships in the code to list a set: what calls a function, what it calls, "
        "which classes inherit from a class, what a change would affect, or where a dependency "
        "is used."
    ),
    "both": (
        "Trace a chain across several places in the code: how a value, a setting or a call "
        "travels from one function to another, reading what each step does."
    ),
}

# --- The test policy --------------------------------------------------------------------

TESTS_INSTRUCTIONS = (
    "Should the search over the FastAPI repository include FastAPI's own test suite?"
)
TESTS_LABELS: dict[str, str] = {
    "include": (
        "Search everything, tests included: the answer may be in library code, docs or tests, "
        "or the question is not clearly about library code alone."
    ),
    "exclude": (
        "Leave FastAPI's own tests out: the question is clearly about how FastAPI's library "
        "code or its documentation works, and nothing in it points to the tests."
    ),
    "only": (
        "Search only FastAPI's own tests: the question asks which test checks or shows "
        "something, or about the test suite itself."
    ),
}

# --- The context grader -----------------------------------------------------------------


def relevance_instructions(chunk_id: str) -> str:
    return (
        f"How useful is the chunk with id {chunk_id!r} for answering the question? "
        "Judge only that chunk, using the others only as context."
    )


RELEVANCE_LABELS: dict[str, str] = {
    "relevant": (
        "It holds evidence the answer needs: the code, test or docs text that a claim of a "
        "correct answer would rest on."
    ),
    "partial": (
        "It is about the same subject or mechanism and gives useful background, but no claim "
        "of a correct answer rests on it."
    ),
    "irrelevant": "It does not help answer the question.",
}

SUFFICIENT_INSTRUCTIONS = (
    "Do these chunks, taken together, hold all the evidence needed to answer the question "
    "fully and correctly, without guessing? If the question asks about something FastAPI does "
    "not have, answer yes only if the chunks show clearly that it does not have it."
)

# --- The grounding check ----------------------------------------------------------------


def supported_instructions(sentence: str) -> str:
    return (
        "Is every claim in this sentence of an answer about the FastAPI codebase supported by "
        "the chunks (the code, tests and docs given)? A claim the chunks contradict, or that "
        f"they do not show, is not supported. Citations count only if they point to a chunk "
        f"that holds the claim.\nSentence: {sentence}"
    )


# --- Haiku: the same descriptions, as system prompts ------------------------------------


def _labels(labels: dict[str, str]) -> str:
    return "\n".join(f"- {name}: {text}" for name, text in labels.items())


PLAN_SYSTEM = f"""You make two decisions about a question on the FastAPI codebase,
for a search system.

route: {ROUTE_INSTRUCTIONS}
{_labels(ROUTE_LABELS)}

tests: {TESTS_INSTRUCTIONS}
{_labels(TESTS_LABELS)}

For each decision give the label and your confidence from 0 to 1 that it is right."""

GRADE_SYSTEM = f"""You grade the chunks a search returned for a question on the FastAPI codebase.

For each chunk, by its index, choose one label:
{_labels(RELEVANCE_LABELS)}

Then decide sufficient: {SUFFICIENT_INSTRUCTIONS}

Give one grade for every chunk, by its index, each with your confidence from 0 to 1, and the
sufficiency verdict with its confidence."""

GROUNDING_SYSTEM = """You check an answer about the FastAPI codebase against the chunks it was
given.

For each numbered sentence of the answer, decide whether every claim in it is supported by
the chunks (the code, tests and docs given). A claim the chunks contradict, or that they do not
show, is not supported. Citations count only if they point to a chunk that holds the claim.

Give one verdict for every sentence, by its index, with your confidence from 0 to 1."""


# --- The query writer (Haiku only) ------------------------------------------------------

ENTITIES_SYSTEM = """You list the code a question about the FastAPI codebase names, for a code
graph that looks each one up.

Give each entity as the question writes it:
- kind "name": an identifier of FastAPI's own code that appears in the question's words,
  such as a function, class, method, module or attribute (solve_dependencies,
  OAuth2PasswordBearer, APIRouter.get, fastapi.security). Keep the dotted form the question
  uses; do not add a module path, call parentheses or arguments it does not write. Never
  add a name the question does not write, even one you know the answer involves.
- kind "description": words that describe one piece of FastAPI's code without naming it,
  when the question depends on finding it (for example "the function that checks whether a
  status code may have a body").

Leave out names that are not FastAPI's code (Python built-ins, Starlette or Pydantic classes,
the user's own functions in the question), general words such as "dependency" or "route",
HTTP terms, and values. Return an empty list when the question names no code."""

REWRITE_SYSTEM = """A search over the FastAPI repository (library code, its tests, the docs and
the docs' example apps) returned chunks that were graded not enough to answer a question.
You get the question, the queries already tried, and each chunk's id, qualified name and
grade.

Write one new search query that would find the missing evidence: name the specific function,
class, parameter, error, setting or docs topic the answer needs, in words that would appear in
that code or text. Do not repeat a query already tried, and do not search again for what the
relevant chunks already hold.

If the question asks about relationships in the code (callers, callees, subclasses, what a
change affects) and one code name is the clear place to start, also give it as entity,
written as in the code; otherwise leave entity empty."""
