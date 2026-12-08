import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from codegraph.evaluation.dataset import (
    Citation,
    DatasetError,
    EvalItem,
    EvalQuestion,
    GoldChunk,
    GoldGroup,
    ResolvedGroup,
    dump_questions_yaml,
    parse_citations,
    parse_questions_yaml,
    read_items,
    read_questions,
    write_items,
    write_questions,
)

GUIDE = Path(__file__).resolve().parents[1] / "evals" / "README.md"
HANDLER = "fastapi.exception_handlers.request_validation_exception_handler"
DOC = "docs/en/docs/tutorial/handling-errors.md#override-request-validation-exceptions"


def question_fields(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "id": "lookup-001",
        "question": "What status code does FastAPI send when a request fails validation?",
        "category": "lookup",
        "gold_route": "lookup",
        "gold": [
            {"role": "essential", "any_of": [HANDLER]},
            {"role": "supporting", "any_of": [DOC]},
        ],
        "reference_answer": "It answers 422 (fastapi/exception_handlers.py:20-26).",
        "provenance": "hand",
        "verified_by": "claude",
    }
    fields.update(overrides)
    return fields


def make_question(**overrides: Any) -> EvalQuestion:
    return EvalQuestion.model_validate(question_fields(**overrides))


def make_item(**overrides: Any) -> EvalItem:
    question = question_fields(**overrides)
    resolved = [
        ResolvedGroup(
            role=group["role"],
            any_of=group["any_of"],
            chunks=[
                GoldChunk(
                    chunk_id=ref,
                    file_path=ref.split("#")[0] if ref.startswith("docs/") else "fastapi/x.py",
                    start_line=1,
                    end_line=30,
                    source_kind="doc" if ref.startswith("docs/") else "library",
                )
                for ref in group["any_of"]
            ],
        )
        for group in question["gold"]
    ]
    answerable = question.get("answerable", True)
    return EvalItem.model_validate(
        {
            **question,
            "resolved_gold": resolved,
            "answer_source": "library" if answerable else None,
            "subject": "fastapi.exception_handlers" if answerable else None,
        }
    )


# --- Citations ---------------------------------------------------------------------


def test_parse_citations_ranges_single_lines_and_doc_paths() -> None:
    text = (
        "Raised at (fastapi/routing.py:809-816), handled in `fastapi/exception_handlers.py:20`, "
        "documented in docs/en/docs/tutorial/body-multiple-params.md:120-160."
    )
    assert [str(c) for c in parse_citations(text)] == [
        "fastapi/routing.py:809-816",
        "fastapi/exception_handlers.py:20",
        "docs/en/docs/tutorial/body-multiple-params.md:120-160",
    ]


def test_parse_citations_ignores_text_without_line_numbers() -> None:
    assert parse_citations("see fastapi/routing.py and status 422: done") == []


def test_citation_range_must_not_end_before_it_starts() -> None:
    with pytest.raises(ValidationError):
        parse_citations("fastapi/routing.py:20-10")
    with pytest.raises(ValidationError):
        Citation(file_path="a.py", start_line=0, end_line=1)


# --- Question rules ----------------------------------------------------------------


def test_valid_question_and_its_properties() -> None:
    question = make_question()
    assert [g.any_of for g in question.essential_groups] == [(HANDLER,)]
    assert [str(c) for c in question.citations] == ["fastapi/exception_handlers.py:20-26"]
    assert question.answerable and not question.about_tests and question.split is None


def test_question_is_frozen_and_rejects_unknown_fields() -> None:
    question = make_question()
    with pytest.raises(ValidationError):
        question.id = "lookup-002"  # type: ignore[misc]
    with pytest.raises(ValidationError, match="Extra inputs"):
        make_question(difficulty="hard")


@pytest.mark.parametrize("bad_id", ["lookup-1", "lookup_001", "q-001", "lookup-0001", ""])
def test_id_format(bad_id: str) -> None:
    with pytest.raises(ValidationError, match="must look like"):
        make_question(id=bad_id)


def test_id_must_match_category() -> None:
    with pytest.raises(ValidationError, match="does not match category"):
        make_question(id="structural-001")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("category", "trivia"),
        ("gold_route", "graph"),
        ("provenance", "human"),
        ("split", "train"),
    ],
)
def test_enumerated_fields(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        make_question(**{field: value})


def test_text_fields_are_stripped_and_required() -> None:
    assert make_question(question="  Why?  \n").question == "Why?"
    with pytest.raises(ValidationError):
        make_question(question="   ")
    with pytest.raises(ValidationError):
        make_question(reference_answer="")


def test_answerable_question_needs_an_essential_group() -> None:
    with pytest.raises(ValidationError, match="needs an essential group"):
        make_question(gold=[])
    with pytest.raises(ValidationError, match="needs an essential group"):
        make_question(gold=[{"role": "supporting", "any_of": [DOC]}])


def test_unanswerable_question_has_no_gold_and_no_citations() -> None:
    refusal = "FastAPI has no built-in rate limiting at this release."
    question = make_question(answerable=False, gold=[], reference_answer=refusal)
    assert question.essential_groups == ()
    with pytest.raises(ValidationError, match="has no gold"):
        make_question(answerable=False, reference_answer=refusal)
    with pytest.raises(ValidationError, match="cites nothing"):
        make_question(
            answerable=False, gold=[], reference_answer="See fastapi/applications.py:1-5."
        )


def test_gold_groups_need_unique_non_empty_references() -> None:
    with pytest.raises(ValidationError):
        GoldGroup(role="essential", any_of=())
    with pytest.raises(ValidationError, match="listed twice in one group"):
        GoldGroup(role="essential", any_of=(HANDLER, HANDLER))
    with pytest.raises(ValidationError, match="without spaces"):
        GoldGroup(role="essential", any_of=("fastapi.routing get_request_handler",))
    with pytest.raises(ValidationError):
        GoldGroup(role="key", any_of=(HANDLER,))


def test_gold_accepts_qualified_names_part_ids_and_doc_ids() -> None:
    group = GoldGroup(
        role="essential",
        any_of=(
            "fastapi.applications.FastAPI.__init__#part7",
            "fastapi.routing.get_request_handler.<locals>.app#part1",
            DOC,
        ),
    )
    assert len(group.any_of) == 3


def test_a_chunk_belongs_to_one_group_only() -> None:
    gold = [
        {"role": "essential", "any_of": [HANDLER]},
        {"role": "supporting", "any_of": [DOC, HANDLER]},
    ]
    with pytest.raises(ValidationError, match="more than one gold group"):
        make_question(gold=gold)


def test_entities_are_unique_names() -> None:
    entity = "fastapi.security.oauth2.OAuth2PasswordBearer"
    assert make_question(entities=[entity]).entities == (entity,)
    with pytest.raises(ValidationError, match="listed twice"):
        make_question(entities=[entity, entity])
    with pytest.raises(ValidationError, match="without spaces"):
        make_question(entities=["OAuth2 Password Bearer"])


def test_generator_model_is_set_exactly_for_llm_questions() -> None:
    assert make_question(provenance="llm", generator_model="claude-sonnet-5-5").generator_model
    with pytest.raises(ValidationError, match="generator_model"):
        make_question(provenance="llm")
    with pytest.raises(ValidationError, match="generator_model"):
        make_question(generator_model="claude-sonnet-5-5")


def test_route_off_the_category_default_needs_a_note() -> None:
    with pytest.raises(ValidationError, match="say why in notes"):
        make_question(gold_route="both")
    question = make_question(gold_route="both", notes="The docs answer half; code the rest.")
    assert question.gold_route == "both"


# --- Built items -------------------------------------------------------------------


def test_item_keeps_the_question_and_adds_derived_fields() -> None:
    item = make_item()
    assert item.question_only() == make_question()
    assert item.resolved_gold[0].match_ids == frozenset({HANDLER})


def test_resolved_group_matches_its_chunks_and_equivalents() -> None:
    chunk = GoldChunk(
        chunk_id="fastapi.routing.get_request_handler.<locals>.app#part1",
        file_path="fastapi/routing.py",
        start_line=439,
        end_line=545,
        source_kind="library",
    )
    group = ResolvedGroup(
        role="essential",
        any_of=(chunk.chunk_id,),
        chunks=(chunk,),
        citations=(Citation(file_path="fastapi/routing.py", start_line=529, end_line=529),),
        equivalents=("fastapi.routing.get_request_handler#part2",),
    )
    assert group.match_ids == {chunk.chunk_id, "fastapi.routing.get_request_handler#part2"}
    with pytest.raises(ValidationError):
        ResolvedGroup(role="essential", any_of=(chunk.chunk_id,), chunks=())


def test_item_resolved_gold_must_follow_gold() -> None:
    item = make_item()
    data = item.model_dump()
    data["resolved_gold"] = data["resolved_gold"][:1]
    with pytest.raises(ValidationError, match="group by group"):
        EvalItem.model_validate(data)


def test_item_answer_source_is_set_exactly_when_answerable() -> None:
    data = make_item().model_dump()
    data["answer_source"] = None
    with pytest.raises(ValidationError, match="answer_source"):
        EvalItem.model_validate(data)
    refusal = make_item(answerable=False, gold=[], reference_answer="FastAPI has no ORM.")
    assert refusal.answer_source is None


# --- Files -------------------------------------------------------------------------


def test_questions_yaml_round_trip_keeps_order_and_multi_line_text(tmp_path: Path) -> None:
    questions = [
        make_question(
            reference_answer="First line (fastapi/exception_handlers.py:20-26).\nSecond line.",
            notes='grep -rn "solve_dependencies(" fastapi | grep -v "def "',
        ),
        make_question(id="lookup-002", question="yes"),
        make_question(id="lookup-003", answerable=False, gold=[], reference_answer="No: none."),
    ]
    path = tmp_path / "questions.yaml"
    assert write_questions(path, questions) == 3
    text = path.read_text(encoding="utf-8")
    assert read_questions(path) == questions
    assert "reference_answer: |-\n" in text
    first_keys = [line.split(":")[0] for line in text.split("\n- id:")[0].splitlines()]
    assert first_keys[:4] == ["- id", "  question", "  category", "  gold_route"]
    # Writing what was read gives the same bytes.
    write_questions(path, read_questions(path))
    assert path.read_text(encoding="utf-8") == text


def test_questions_yaml_reports_the_bad_question() -> None:
    text = yaml.safe_dump([question_fields(), question_fields(id="lookup-002", category="x")])
    with pytest.raises(DatasetError, match="question lookup-002"):
        parse_questions_yaml(text)


def test_questions_yaml_rejects_duplicates_bad_yaml_and_wrong_shape() -> None:
    with pytest.raises(DatasetError, match="duplicate question id"):
        parse_questions_yaml(yaml.safe_dump([question_fields(), question_fields()]))
    with pytest.raises(DatasetError, match="not valid YAML"):
        parse_questions_yaml("- id: [unclosed")
    with pytest.raises(DatasetError, match="must be a list"):
        parse_questions_yaml(yaml.safe_dump(question_fields()))
    assert parse_questions_yaml("") == []
    with pytest.raises(DatasetError, match="duplicate"):
        write_questions(Path("unused.yaml"), [make_question(), make_question()])


def test_yaml_one_point_one_booleans_do_not_become_text() -> None:
    # PyYAML reads a bare `no` as False; the schema must refuse it, not store "False".
    text = re.sub(r"(?m)^  question: .*$", "  question: no", dump_questions_yaml([make_question()]))
    with pytest.raises(DatasetError, match="question lookup-001"):
        parse_questions_yaml(text)


def test_items_json_lines_round_trip(tmp_path: Path) -> None:
    items = [make_item(), make_item(id="lookup-002")]
    path = tmp_path / "v1.jsonl"
    assert write_items(path, items) == 2
    assert read_items(path) == items
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2
    assert not (tmp_path / "v1.jsonl.tmp").exists()


def test_items_file_errors_name_the_line(tmp_path: Path) -> None:
    path = tmp_path / "v1.jsonl"
    write_items(path, [make_item()])
    path.write_text(path.read_text(encoding="utf-8") + '{"id": "broken"}\n', encoding="utf-8")
    with pytest.raises(DatasetError, match=r"v1\.jsonl:2"):
        read_items(path)


# --- The guide's worked examples follow the schema ----------------------------------


def test_labeling_guide_examples_are_valid_questions() -> None:
    blocks = re.findall(r"```yaml\n(.*?)```", GUIDE.read_text(encoding="utf-8"), re.S)
    assert len(blocks) == 9
    for number, block in enumerate(blocks, start=1):
        data = yaml.safe_load(block)
        if isinstance(data, list):
            [data] = data
        data.setdefault("id", f"{data['category']}-{number:03d}")
        data.setdefault("provenance", "hand")
        EvalQuestion.model_validate(data)
