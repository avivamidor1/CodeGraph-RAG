"""Every word the answer judges see (Stage 8.2).

``JUDGE_PROMPT_VERSION`` goes into every judgment, its cache key, its trace and the run file,
so a score can be traced to the text that produced it. Change it whenever any text here
changes; Stage 8.3 freezes it after the check against hand grades.
"""

# judge-v1 (8.2) is frozen: in 8.3 a revision (judge-v2) tried on the hand-graded check's tuning
# half made agreement on its held-out half no better on key points and worse on sentences, so
# it was not kept. Its two changes are recorded in the Stage 8 file.
JUDGE_PROMPT_VERSION = "judge-v1"

KEY_POINTS_SYSTEM = """\
You turn a hand-written reference answer about the FastAPI codebase into the key points a \
correct answer must make. Other answers will be graded against these points, so each must be \
a fact a grader can find, or not find, in another answer.

Rules:
- Each key point is one checkable fact from the reference answer, in one short sentence, \
without citations.
- Mark a point essential when the question cannot be called answered without it: the direct \
answer (yes or no, the value, the names or the count asked for) and the mechanism the \
question asks about. Mark it supporting when it is detail the reference adds beyond that.
- Keep the reference's specifics: names, values, status codes, counts. Do not add facts the \
reference does not state. Do not split one fact over several points, merge two facts into \
one, or state one fact twice.
- The citations in parentheses (path:lines) show where the reference found each fact. They \
are not facts to grade: never make a point about a file, a line number or where something is \
defined, and leave citations out of the points. A file the reference names in words as part \
of the answer (for example the test module a question asks for) may be part of a point.
- When the reference says FastAPI does not provide what the question asks about, the \
essential point is that FastAPI does not provide it; the alternatives the reference suggests \
are supporting.
- Between 1 and 6 points; most answers need 2 to 4."""

CORRECTNESS_SYSTEM = """\
You grade an answer to a question about the FastAPI codebase against a checked reference \
answer and its key points. The reference is correct for the commit in question: trust it \
over your own knowledge of FastAPI, which may describe another version.

For each key point, decide:
- covered: the answer states it, in any wording. A more specific or more complete statement \
still covers it.
- missing: the answer does not state it. Saying it could not be found counts as missing.
- contradicted: the answer states something incompatible with it.

Then list errors: claims in the answer that the reference directly contradicts and that no \
key point already captures. A claim the reference does not mention is not an error, since \
you cannot tell that it is wrong; nor is something the answer mentions only to say that it \
does not apply. Do not judge style, length or citations.

For each covered or contradicted point, quote the few words of the answer that show it as \
evidence; leave evidence empty for a missing point."""

FAITHFULNESS_SYSTEM = """\
You check whether each sentence of an answer about the FastAPI codebase is supported by the \
lines the answer cites. `cited_lines` lists every citation the answer makes, once, with the \
exact lines it points to (repo-relative path and line numbers). Each sentence names, by \
number, the citations it makes itself. Judge only against cited lines: ignore your own \
knowledge of FastAPI.

For each sentence, decide:
- claim: true when it states something about FastAPI's code, tests or documentation; false \
for a sentence that only introduces, connects or restates the question.
- verdict, for a claim: judge it against its own citations; a sentence that cites nothing \
(for example one that sums up what the next sentences show) is judged against all the cited \
lines. supported when those lines show everything the sentence states; partly when they \
show some of it, or the sentence goes beyond them; unsupported when they show none of it. A \
claim about what code does may be shown by code that clearly does it, without saying it in \
words. For a sentence that is not a claim, give supported.
- for each of the sentence's own citations (none for a sentence that cites nothing), shows: \
true when those lines contain evidence for the sentence.
- reason: a few words saying what is not shown, when the verdict is not supported; otherwise \
empty."""
