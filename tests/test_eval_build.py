import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from codegraph.cli import build_parser
from codegraph.evaluation.build import (
    BuildError,
    ChunkIndex,
    DatasetPaths,
    bare_name,
    build_dataset,
    build_items,
    name_leak,
    repo_file_lines,
    shown_lines,
)
from codegraph.evaluation.check import (
    CATEGORY_TARGETS,
    check_dataset,
    compute_mix,
    format_report,
    module_of,
    target_gaps,
)
from codegraph.evaluation.dataset import EvalQuestion, read_items, write_questions
from codegraph.ingestion.chunk import Chunk, read_chunks
from codegraph.ingestion.files import discover_files
from codegraph.ingestion.pipeline import chunk_files

ROOT = Path(__file__).resolve().parents[1]
REPO = Path(__file__).parent / "fixtures" / "eval_repo"
COMMIT = "0124309edd2a59c8413716739e267c4f4e6e2d14"
INCLUDE = ["pkg/**/*.py", "tests/**/*.py", "docs/en/**/*.md"]
DOC = "docs/en/docs/guide.md#guide"


def fixture_chunks(max_tokens: int = 1500) -> list[Chunk]:
    files = discover_files(REPO, include=INCLUDE)
    return chunk_files(files, repo="pkg", commit=COMMIT, max_tokens=max_tokens).chunks


@pytest.fixture(scope="module")
def chunks() -> list[Chunk]:
    return fixture_chunks()


def question(**overrides: Any) -> EvalQuestion:
    fields: dict[str, Any] = {
        "id": "lookup-001",
        "question": "What does the function that adds one return?",
        "category": "lookup",
        "gold_route": "lookup",
        "gold": [{"role": "essential", "any_of": ["pkg.core.work"]}],
        "reference_answer": "Its argument plus one (pkg/core.py:29).",
        "provenance": "hand",
    }
    fields.update(overrides)
    return EvalQuestion.model_validate(fields)


def build(chunks: list[Chunk], *questions: EvalQuestion):  # type: ignore[no-untyped-def]
    return build_items(questions, chunks, repo_file_lines(REPO))


# --- Resolution --------------------------------------------------------------------


def test_a_qualified_name_resolves_to_every_part_and_a_part_id_to_one() -> None:
    split = fixture_chunks(max_tokens=8)
    parted = next(c for c in split if c.part_count and c.part_count > 1)
    index = ChunkIndex(split)
    assert len(index.resolve(parted.qualified_name)) == parted.part_count
    assert [c.chunk_id for c in index.resolve(parted.chunk_id)] == [parted.chunk_id]
    assert index.resolve("pkg.core.missing") == []


def test_shown_lines_of_functions_and_skeletons(chunks: list[Chunk]) -> None:
    index = ChunkIndex(chunks)
    by_id = index.by_id
    lines = repo_file_lines(REPO)("pkg/core.py")
    assert shown_lines(by_id["pkg.core.helper"], lines) == set(range(20, 25))
    base_chunk = by_id["pkg.core.Base"]
    base = shown_lines(base_chunk, lines, index.stub_ranges(base_chunk))
    assert {8, 9} <= base and not base & {11, 12}  # the class line and docstring, not the stub
    module = shown_lines(by_id["pkg.core"], lines, index.stub_ranges(by_id["pkg.core"]))
    assert {1, 3, 5, 13, 14} <= module
    # Nothing inside a stubbed body: line 10 is a blank line inside Base, 23 inside helper.
    assert not module & {8, 10, 15, 20, 23, 27}


def test_build_derives_the_item_fields(chunks: list[Chunk]) -> None:
    [item] = build(chunks, question())
    [group] = item.resolved_gold
    assert [(c.chunk_id, c.start_line, c.end_line) for c in group.chunks] == [
        ("pkg.core.work", 27, 29)
    ]
    assert [str(c) for c in group.citations] == ["pkg/core.py:29"]
    assert group.equivalents == ()  # the module skeleton only shows a stub for work
    assert item.answer_source == "library"
    assert item.subject == "pkg.core"
    assert not item.name_leak


def test_a_nested_function_is_also_found_in_its_parent(chunks: list[Chunk]) -> None:
    [item] = build(
        chunks,
        question(
            id="structural-001",
            question="Which function calls work?",
            category="structural",
            gold_route="structural",
            entities=["pkg.core.work"],
            gold=[{"role": "essential", "any_of": ["pkg.core.helper.<locals>.inner"]}],
            reference_answer="The inner function of helper (pkg/core.py:22).",
        ),
    )
    group = item.resolved_gold[0]
    assert group.equivalents == ("pkg.core.helper",)
    assert group.match_ids == {"pkg.core.helper.<locals>.inner", "pkg.core.helper"}


def test_a_skeleton_counts_when_it_shows_the_cited_line(chunks: list[Chunk]) -> None:
    [item] = build(
        chunks,
        question(
            id="structural-002",
            question="Which class inherits from Base?",
            category="structural",
            gold_route="structural",
            entities=["pkg.core.Base"],
            gold=[{"role": "essential", "any_of": ["pkg.core.Child.run"]}],
            reference_answer="Child (pkg/core.py:16-17).",
        ),
    )
    # Child's skeleton shows the run stub, not its lines; only Child.run itself matches.
    assert item.resolved_gold[0].equivalents == ()
    [item] = build(
        chunks,
        question(
            id="structural-002",
            question="Which class inherits from Base?",
            category="structural",
            gold_route="structural",
            gold=[{"role": "essential", "any_of": ["pkg.core.Child"]}],
            reference_answer="Child (pkg/core.py:15).",
        ),
    )
    assert item.resolved_gold[0].equivalents == ()  # the module shows Child as a stub


def test_answer_source_and_subject(chunks: list[Chunk]) -> None:
    in_tests = question(
        id="lookup-002",
        about_tests=True,
        gold=[{"role": "essential", "any_of": ["tests.test_core.test_work_adds_one"]}],
        reference_answer="Yes (tests/test_core.py:4-5).",
    )
    mixed = question(
        id="explanation-001",
        category="explanation",
        gold=[
            {"role": "essential", "any_of": [DOC]},
            {"role": "essential", "any_of": ["pkg.core.work"]},
            {"role": "supporting", "any_of": ["tests.test_core.test_work_adds_one"]},
        ],
        reference_answer="It adds one (docs/en/docs/guide.md:7, pkg/core.py:29).",
    )
    doc_only = question(
        id="lookup-003",
        gold=[{"role": "essential", "any_of": [DOC]}],
        reference_answer="It adds one (docs/en/docs/guide.md:7).",
    )
    refusal = question(
        id="lookup-004", answerable=False, gold=[], reference_answer="There is no such feature."
    )
    items = build(chunks, in_tests, mixed, doc_only, refusal)
    assert [i.answer_source for i in items] == ["test", "mixed", "doc", None]
    assert [i.subject for i in items] == [
        "tests.test_core",
        DOC.split("#")[0],
        DOC.split("#")[0],
        None,
    ]


def test_alternatives_resolve_together_and_any_one_is_cited(chunks: list[Chunk]) -> None:
    [item] = build(
        chunks,
        question(
            gold=[{"role": "essential", "any_of": [DOC, "pkg.core.work"]}],
            reference_answer="It adds one (pkg/core.py:29).",
        ),
    )
    assert {c.chunk_id for c in item.resolved_gold[0].chunks} == {DOC, "pkg.core.work"}


def test_build_collects_every_problem(chunks: list[Chunk]) -> None:
    bad = [
        question(id="lookup-001", entities=["pkg.core.nothing"]),
        question(id="lookup-002", gold=[{"role": "essential", "any_of": ["pkg.core.gone"]}]),
        question(id="lookup-003", reference_answer="It adds one (pkg/core.py:29, pkg/core.py:3)."),
        question(
            id="lookup-004",
            gold=[
                {"role": "essential", "any_of": ["pkg.core.work"]},
                {"role": "essential", "any_of": ["pkg.core.helper"]},
            ],
        ),
    ]
    with pytest.raises(BuildError) as raised:
        build(chunks, *bad)
    problems = raised.value.problems
    assert len(problems) == 4
    assert "lookup-001: unknown entity 'pkg.core.nothing'" in problems[0]
    assert "lookup-002: unknown gold reference 'pkg.core.gone'" in problems[1]
    assert "lookup-003: citation pkg/core.py:3 is not inside any gold chunk" in problems[2]
    assert "lookup-004: essential group ['pkg.core.helper'] is not cited" in problems[3]


def test_a_supporting_group_need_not_be_cited(chunks: list[Chunk]) -> None:
    [item] = build(
        chunks,
        question(
            gold=[
                {"role": "essential", "any_of": ["pkg.core.work"]},
                {"role": "supporting", "any_of": ["pkg.core.helper"]},
            ]
        ),
    )
    assert item.resolved_gold[1].citations == ()


# --- Name leaks --------------------------------------------------------------------


def test_bare_name() -> None:
    assert bare_name("fastapi.routing.APIRoute.__init__#part7") == "__init__"
    assert bare_name("fastapi.routing.get_request_handler.<locals>.app") == "app"
    assert bare_name("fastapi.params.Depends@2") == "Depends"
    assert bare_name("docs/en/docs/tutorial/body.md#request-body") is None


@pytest.mark.parametrize(
    ("text", "gold", "leaks"),
    [
        ("What does work return?", "pkg.core.work", True),
        ("What does the helper return?", "pkg.core.work", False),
        ("Is network access needed?", "pkg.core.work", False),  # a whole word only
        ("What does pkg.core.work return?", "pkg.core.work", False),  # part of a dotted path
        ("How does the app start?", "pkg.core.helper.<locals>.app", False),  # too short
        ("What does __init__ do?", "pkg.core.Base.__init__", False),  # dunders are common
    ],
)
def test_name_leak(text: str, gold: str, leaks: bool) -> None:
    q = question(question=text, gold=[{"role": "essential", "any_of": [gold]}])
    assert name_leak(q) is leaks


def test_supporting_gold_names_are_not_leaks() -> None:
    q = question(
        question="What does work's caller, the helper, return?",
        gold=[
            {"role": "essential", "any_of": ["pkg.core.helper.<locals>.inner"]},
            {"role": "supporting", "any_of": ["pkg.core.work"]},
        ],
    )
    assert name_leak(q) is False


# --- Check and the mix -------------------------------------------------------------


@pytest.fixture
def paths(tmp_path: Path) -> DatasetPaths:
    return DatasetPaths.for_repo(tmp_path / "evals", "pkg", COMMIT)


def test_dataset_paths(paths: DatasetPaths, tmp_path: Path) -> None:
    assert paths.root == tmp_path / "evals" / "pkg-0124309"
    assert paths.questions.name == "questions.yaml"
    assert paths.items.name == "v1.jsonl"


def test_check_passes_once_built_and_fails_when_out_of_date(
    paths: DatasetPaths, chunks: list[Chunk]
) -> None:
    write_questions(paths.questions, [question()])
    file_lines = repo_file_lines(REPO)
    report = check_dataset(paths, chunks, file_lines)
    assert any("is missing" in p for p in report.problems)

    assert build_dataset(paths, chunks, file_lines) == 1
    assert [i.id for i in read_items(paths.items)] == ["lookup-001"]
    report = check_dataset(paths, chunks, file_lines)
    assert report.passed, report.problems
    assert report.warnings  # the targets are far from met
    assert "PASSED" in format_report(report)

    write_questions(paths.questions, [question(question="What does the adder return?")])
    report = check_dataset(paths, chunks, file_lines)
    assert any("out of date" in p for p in report.problems)
    assert "FAILED" in format_report(report)


def test_strict_check_turns_targets_into_problems(paths: DatasetPaths, chunks: list[Chunk]) -> None:
    write_questions(paths.questions, [question()])
    build_dataset(paths, chunks, repo_file_lines(REPO))
    report = check_dataset(paths, chunks, repo_file_lines(REPO), strict=True)
    assert not report.passed
    assert "lookup: 1 questions, target 20" in report.problems


def test_check_reports_schema_and_build_problems(paths: DatasetPaths, chunks: list[Chunk]) -> None:
    paths.root.mkdir(parents=True)
    paths.questions.write_text("- id: nope\n", encoding="utf-8")
    report = check_dataset(paths, chunks, repo_file_lines(REPO))
    assert len(report.problems) == 1 and "question nope" in report.problems[0]

    write_questions(paths.questions, [question(entities=["pkg.nothing"])])
    report = check_dataset(paths, chunks, repo_file_lines(REPO))
    assert report.problems == ["lookup-001: unknown entity 'pkg.nothing'"]


def test_missing_questions_file_is_a_problem(paths: DatasetPaths, chunks: list[Chunk]) -> None:
    report = check_dataset(paths, chunks, repo_file_lines(REPO))
    assert not report.passed


def test_compute_mix(chunks: list[Chunk]) -> None:
    items = build(
        chunks,
        question(),
        question(
            id="lookup-002",
            question="Which test checks work?",
            about_tests=True,
            provenance="llm",
            generator_model="claude-sonnet-5-5",
            gold=[{"role": "essential", "any_of": ["tests.test_core.test_work_adds_one"]}],
            reference_answer="test_work_adds_one (tests/test_core.py:4-5).",
        ),
        question(id="lookup-003", answerable=False, gold=[], reference_answer="No such thing."),
    )
    mix = compute_mix(items)
    assert mix["per_category"]["lookup"] == {
        "questions": 3,
        "answer_in_tests": 1,
        "unanswerable": 1,
        "about_tests": 1,
        "hand": 2,
        "name_leak": 0,
    }
    assert mix["answer_source"] == {"library": 1, "none": 1, "test": 1}
    assert mix["split"] == {"unassigned": 3}
    assert mix["library_modules"] == ["pkg.core"]
    assert mix["top_subject_share"] == pytest.approx(0.333)


def full_mix(**overrides: Any) -> dict[str, Any]:
    in_tests = {"lookup": 3, "explanation": 2, "structural": 2, "multi_hop": 1}
    unanswerable = {"lookup": 2, "explanation": 2, "structural": 0, "multi_hop": 1}
    mix: dict[str, Any] = {
        "questions": 70,
        "per_category": {
            category: {
                "questions": count,
                "answer_in_tests": in_tests[category],
                "unanswerable": unanswerable[category],
            }
            for category, count in CATEGORY_TARGETS.items()
        },
        "split": {"dev": 20, "test": 50},
        "provenance": {"hand": 40, "llm": 30},
        "library_modules": [f"fastapi.m{i}" for i in range(12)],
        "top_subject": "fastapi.routing",
        "top_subject_share": 0.2,
    }
    mix.update(overrides)
    return mix


def test_target_gaps_empty_when_every_target_is_met() -> None:
    assert target_gaps(full_mix()) == []


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"split": {"dev": 20, "test": 49, "unassigned": 1}}, "1 questions have no split yet"),
        ({"provenance": {"hand": 20, "llm": 50}}, "20 of 70 questions are hand-written"),
        ({"library_modules": ["fastapi.a"]}, "1 library modules touched, at least 10"),
        ({"top_subject_share": 0.4}, "fastapi.routing is the subject of 40%"),
    ],
)
def test_target_gaps(overrides: dict[str, Any], expected: str) -> None:
    assert any(expected in gap for gap in target_gaps(full_mix(**overrides)))


def test_module_of() -> None:
    assert module_of("fastapi/security/http.py") == "fastapi.security.http"
    assert module_of("fastapi/security/__init__.py") == "fastapi.security"


def test_cli_parses_the_eval_commands() -> None:
    args = build_parser().parse_args(["eval", "check", "--strict", "--no-trace"])
    assert (args.eval_command, args.strict, args.no_trace) == ("check", True, True)
    args = build_parser().parse_args(["eval", "build"])
    assert (args.eval_command, args.no_trace) == ("build", False)


# --- On the real repo --------------------------------------------------------------


@pytest.mark.repo
def test_guide_examples_build_on_the_real_repo() -> None:
    chunks_path = ROOT / "data" / "chunks" / "fastapi-0124309.jsonl"
    repo_root = ROOT / "data" / "repos" / "fastapi"
    if not chunks_path.exists() or not repo_root.exists():
        pytest.skip("needs 'codegraph repo clone' and 'codegraph chunk'")
    blocks = re.findall(r"```yaml\n(.*?)```", (ROOT / "evals" / "README.md").read_text(), re.S)
    questions = []
    for number, block in enumerate(blocks, start=1):
        data = yaml.safe_load(block)
        data = data[0] if isinstance(data, list) else data
        data.setdefault("id", f"{data['category']}-{number:03d}")
        data.setdefault("provenance", "hand")
        questions.append(EvalQuestion.model_validate(data))
    items = build_items(questions, read_chunks(chunks_path), repo_file_lines(repo_root))
    by_id = {item.id: item for item in items}
    callers = by_id["structural-005"].resolved_gold
    assert callers[0].equivalents == ("fastapi.routing.get_request_handler#part2",)
    assert callers[1].equivalents == ("fastapi.routing.get_websocket_app",)
    assert by_id["lookup-008"].answer_source == "test"
    assert by_id["explanation-003"].answer_source == "mixed"
    assert by_id["lookup-009"].answer_source is None


@pytest.mark.repo
def test_the_committed_dataset_checks_clean() -> None:
    chunks_path = ROOT / "data" / "chunks" / "fastapi-0124309.jsonl"
    repo_root = ROOT / "data" / "repos" / "fastapi"
    if not chunks_path.exists() or not repo_root.exists():
        pytest.skip("needs 'codegraph repo clone' and 'codegraph chunk'")
    paths = DatasetPaths.for_repo(ROOT / "evals", "fastapi", COMMIT)
    report = check_dataset(paths, read_chunks(chunks_path), repo_file_lines(repo_root))
    assert report.passed, report.problems
