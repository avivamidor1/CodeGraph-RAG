"""12.8: the recorded answers are the release run's own, and anyone with the UI's key reads them."""

import json

import pytest

from codegraph.api.examples import (
    CHOSEN,
    EXAMPLES_PATH,
    HEADLINE_JUDGMENTS,
    HEADLINE_RUN,
    JUDGMENTS_PATHS,
    RUN_PATH,
    build_headline,
    load_examples,
    render,
)
from tests.test_admin_api import AdminDemo
from tests.test_api import build_served, build_upstream, is_problem

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")


def test_the_examples_are_the_runs_answers_unchanged() -> None:
    run = json.loads(RUN_PATH.read_text(encoding="utf-8"))
    cases = {q["case"]: q for q in run["questions"]}
    judgments = json.loads(JUDGMENTS_PATHS[0].read_text(encoding="utf-8"))
    verdicts = {
        row["case"]: row["metrics"]["fully_correct"]
        for row in judgments["cases"]
        if "metrics" in row
    }
    examples = load_examples()
    assert [e.case for e in examples.examples] == list(CHOSEN)
    assert examples.recorded_at == run["created_at"]
    assert examples.questions == run["summary"]["cases"] == 102
    assert (examples.runs, examples.fully_correct) == (1, 0.663)
    second = JUDGMENTS_PATHS[0].with_name(
        JUDGMENTS_PATHS[0].name.replace("claude-haiku-5-5", "claude-sonnet-5-6")
    )
    stricter = {
        row["case"]: row["metrics"]["fully_correct"]
        for row in json.loads(second.read_text(encoding="utf-8"))["cases"]
    }
    for example in examples.examples:
        record, answer = cases[example.case], example.answer
        assert (answer.question, answer.answer, answer.status) == (
            record["answer"]["question"],
            record["answer"]["answer"],
            record["answer"]["status"],
        )
        assert verdicts[example.case] == stricter[example.case] == 1.0
        assert [c.text for c in answer.citations] == [
            c["text"] for c in record["answer"]["citations"]
        ]


def test_the_headline_is_the_saved_run_of_common_questions() -> None:
    run = json.loads(HEADLINE_RUN.read_text(encoding="utf-8"))
    judgments = json.loads(HEADLINE_JUDGMENTS.read_text(encoding="utf-8"))
    headline = load_examples().headline
    assert headline == build_headline(run, judgments, "0.165.2")
    assert (headline.questions, headline.answer_score, headline.no_wrong_claim) == (90, 91.7, 0.967)
    assert (headline.missing_features, headline.invented) == (12, 0)
    assert (headline.answered_by, headline.judged_by) == ("Claude Haiku 5.5", "Claude Sonnet 5.6")
    assert run["names_file"] is False and run["cache"] is False  # as the live site runs
    with pytest.raises(ValueError, match="another question file"):
        build_headline(run, {**judgments, "file_sha256": "x"}, "0.165.2")
    with pytest.raises(ValueError, match="not judged whole"):
        build_headline(run, {**judgments, "rows": judgments["rows"][1:]}, "0.165.2")


def test_each_citation_has_its_lines_and_nothing_private_is_left() -> None:
    for example in load_examples().examples:
        answer = example.answer
        assert len(example.sources) == len(answer.citations)
        for citation, piece in zip(answer.citations, example.sources, strict=True):
            assert piece.file_path == citation.file_path
            assert piece.highlight == (citation.start_line, citation.end_line)
            assert piece.commit == answer.index.commit
        assert (answer.trace.id, answer.trace.url, answer.debug) == (None, None, None)
        assert answer.usage.cost_usd is None
    text = EXAMPLES_PATH.read_text(encoding="utf-8")
    assert render(load_examples()) == text  # written by the command, not by hand
    assert "localhost:3000" not in text  # the evaluation's Langfuse


def test_a_visitor_reads_them_without_a_session(tmp_path_factory) -> None:
    upstream = build_upstream(tmp_path_factory)
    demo = AdminDemo(build_served(upstream, tmp_path_factory))
    try:
        body = demo.ui("/v1/examples", "get").json()
        assert [e["case"] for e in body["examples"]] == list(CHOSEN)
        is_problem(demo.client.get("/v1/examples"), 401, "unauthorized")
    finally:
        demo.close()
