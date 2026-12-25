"""Recorded answers for visitors who have not signed in (12.8, D14).

``examples.json``, next to this file so it is in the image, holds a few answers of a judged
release run (retrieval-v2's final run), converted exactly as the API converts a live answer,
with the cited lines embedded: showing them needs no index, no session and no money. It is
written by ``codegraph serve examples`` from the committed run, its judgments and the serving
bundle, never by hand; a unit test compares it with the run.

The headline above them comes from another run, of 90 common developer questions
(``evals/fastapi-0124309/typical``), and is worked out here from its saved judgments.

What is left out on purpose: the trace (it is in the evaluation's own Langfuse) and the cost (a
visitor is not charged for them).
"""

import json
import statistics
from functools import lru_cache
from pathlib import Path
from typing import Any

from codegraph.agent.models import AgentAnswer
from codegraph.api.convert import Served, answer_out, slice_lines
from codegraph.api.schemas import Example, Examples, Headline, SourceSlice, TraceRef
from codegraph.serving.bundle import Bundle

EXAMPLES_PATH = Path(__file__).with_name("examples.json")
RESULTS = Path("evals/fastapi-0124309/release/results")
RUN_PATH = RESULTS / "release-v2-final.json"
# As Haiku 5.5 judged it: one file for each run that the share of fully correct answers covers.
JUDGMENTS_PATHS = (RESULTS / "judgments/release-v2-final.judge-v2.1.claude-haiku-5-5.json",)
TYPICAL = Path("evals/fastapi-0124309/typical/results")
HEADLINE_RUN = TYPICAL / "live.json"
HEADLINE_JUDGMENTS = TYPICAL / "judgments.claude-sonnet-5-6.json"
MODEL_NAMES = {"claude-haiku-5-5": "Claude Haiku 5.5", "claude-sonnet-5-6": "Claude Sonnet 5.6"}
CONTEXT_LINES = 3

# The run's case and what it shows. Selected for variety among the cases that both judges of that
# run (Haiku 5.5 and Sonnet 5.6) found fully correct, and that read the same without the names file
# (retrieval-v2), which the live site does not have. The page says that they are chosen from the
# best answers, so they are not taken for the norm.
CHOSEN = {
    "lookup-015": "A surprise explained, and where it comes from",
    "explanation-010": "Why something does not work, and the fix",
    "structural-002": "Who builds on what, from the code graph",
    "multi_hop-004": "A setting followed across files",
    "F02": "A rule, its default and its exception",
    "lookup-028": "A feature that does not exist, and what to do instead",
}


def served_from_bundle(bundle: Bundle) -> Served:
    """What conversion needs, from the bundle's files alone (no Qdrant)."""
    from codegraph.config import Settings
    from codegraph.graph.tools import GraphToolkit

    m = bundle.manifest
    toolkit = GraphToolkit.from_settings(
        Settings(_env_file=None), search=False, target=bundle.target("examples")
    )
    return Served(
        store=toolkit.store,
        chunks=toolkit.chunks,
        repo=m.repo,
        repo_url=m.repo_url,
        commit=m.commit,
        release=m.release,
    )


def _sources(answer: Any, bundle: Bundle, served: Served) -> list[SourceSlice]:
    """The lines of each citation, in the citations' order."""
    slices = []
    for c in answer.citations:
        file = bundle.source_file(c.file_path)
        if file is None:
            raise ValueError(f"{c.file_path} is cited but not in the bundle")
        slices.append(
            slice_lines(file, served, c.file_path, c.start_line, c.end_line, CONTEXT_LINES)
        )
    return slices


def build_headline(run: dict[str, Any], judgments: dict[str, Any], release: str) -> Headline:
    """The headline's numbers, from one saved run and its judgments."""
    from codegraph.evaluation.baseline import answer_score

    if judgments["file_sha256"] != run["file_sha256"]:
        raise ValueError("the headline's judgments are of another question file")
    rows = judgments["rows"]
    if len(rows) != len(run["questions"]) or any("metrics" not in row for row in rows):
        raise ValueError("the headline's run is not judged whole")
    metrics = [row["metrics"] for row in rows]
    return Headline(
        questions=len(rows),
        answer_score=round(100 * statistics.mean(map(answer_score, metrics)), 1),
        no_wrong_claim=round(1 - statistics.mean(m["wrong_claim"] for m in metrics), 3),
        missing_features=sum(not row["answerable"] for row in rows),
        invented=sum(bool(m["invented"]) for m in metrics),
        answered_by=MODEL_NAMES[run["config"]["config"]["answer_model"]],
        judged_by=MODEL_NAMES[judgments["judge"]["model"]],
        measured_on=release,
    )


def build_examples(
    run: dict[str, Any],
    judgments: list[dict[str, Any]],
    bundle: Bundle,
    served: Served,
    headline: Headline,
) -> Examples:
    if run["config"]["config"]["commit"] != served.commit:
        raise ValueError("the run and the bundle are of different commits")
    cases = {q["case"]: q for q in run["questions"]}
    verdicts = {row["case"]: row["metrics"] for row in judgments[0]["cases"] if "metrics" in row}
    wrong = [case for case in CHOSEN if not verdicts[case]["fully_correct"]]
    if wrong:
        raise ValueError(f"not judged fully correct: {', '.join(wrong)}")
    examples = []
    for case, about in CHOSEN.items():
        record = cases[case]
        answer = answer_out(
            AgentAnswer.model_validate(record["answer"]), served, request_id=case, trace_link=False
        ).model_copy(update={"id": case, "trace": TraceRef()})
        answer = answer.model_copy(
            update={"usage": answer.usage.model_copy(update={"cost_usd": None})}
        )
        examples.append(
            Example(
                case=case,
                about=about,
                answer=answer,
                sources=_sources(answer, bundle, served),
            )
        )
    shares = [
        statistics.mean(r["metrics"]["fully_correct"] for r in j["cases"] if "metrics" in r)
        for j in judgments
    ]
    return Examples(
        recorded_at=run["created_at"],
        questions=len(run["questions"]),
        runs=len(shares),
        fully_correct=round(statistics.mean(shares), 3),
        headline=headline,
        examples=examples,
    )


def render(examples: Examples) -> str:
    return json.dumps(examples.model_dump(mode="json"), indent=1, ensure_ascii=False) + "\n"


@lru_cache(maxsize=1)
def load_examples() -> Examples:
    return Examples.model_validate_json(EXAMPLES_PATH.read_text(encoding="utf-8"))
