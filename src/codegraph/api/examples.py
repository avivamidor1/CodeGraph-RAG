"""Recorded answers for visitors who have not signed in (12.8, D14).

``examples.json``, next to this file so it is in the image, holds a few answers of the judged
release run (Eval 1), converted exactly as the API converts a live answer, with the cited lines
embedded: showing them needs no index, no session and no money. It is written by
``codegraph serve examples`` from the committed run and the serving bundle, never by hand; a
unit test compares it with the run.

What is left out on purpose: the trace (it is in the evaluation's own Langfuse) and the cost
(the run reused cached decisions, so its figure is lower than a live answer's; its time is
still there, and no more a live answer's).
"""

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from codegraph.agent.models import AgentAnswer
from codegraph.api.convert import Served, answer_out, slice_lines
from codegraph.api.schemas import Example, Examples, SourceSlice, TraceRef
from codegraph.serving.bundle import Bundle

EXAMPLES_PATH = Path(__file__).with_name("examples.json")
RUN_PATH = Path("evals/fastapi-0124309/release/results/release-v1-dstar-fix1.json")
CONTEXT_LINES = 3

# The release run's case and what it shows. Chosen for variety among the cases judged correct;
# the run's average goes with them, so they are not taken for the norm.
CHOSEN = {
    "lookup-001": "A fact, and where it is written",
    "explanation-005": "Why, not only what",
    "structural-002": "Who builds on what, from the code graph",
    "multi_hop-012": "A path across files, and what it could not find",
    "F13": "How a mechanism works, end to end",
    "explanation-018": "A feature that does not exist",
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


def build_examples(run: dict[str, Any], bundle: Bundle, served: Served) -> Examples:
    if run["config"]["config"]["commit"] != served.commit:
        raise ValueError("the run and the bundle are of different commits")
    cases = {q["case"]: q for q in run["questions"]}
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
                correctness=record["metrics"]["correctness"],
                answer=answer,
                sources=_sources(answer, bundle, served),
            )
        )
    summary = run["summary"]
    return Examples(
        recorded_at=run["created_at"],
        questions=summary["cases"],
        average_correctness=round(summary["correctness"], 3),
        examples=examples,
    )


def render(examples: Examples) -> str:
    return json.dumps(examples.model_dump(mode="json"), indent=1, ensure_ascii=False) + "\n"


@lru_cache(maxsize=1)
def load_examples() -> Examples:
    return Examples.model_validate_json(EXAMPLES_PATH.read_text(encoding="utf-8"))
