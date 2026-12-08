import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from codegraph.cli import build_parser
from codegraph.evaluation.build import (
    ChunkIndex,
    DatasetPaths,
    line_numbers,
    repo_file_lines,
)
from codegraph.evaluation.candidates import (
    CandidateDraft,
    EvalCandidate,
    candidates_path,
    draft_to_question,
    next_candidate_id,
    read_candidates,
    write_candidates,
)
from codegraph.evaluation.dataset import DatasetError, EvalQuestion, write_questions
from codegraph.evaluation.generate import (
    FALLBACK_BETA,
    GenerationConfig,
    Usage,
    build_system_prompt,
    build_user_prompt,
    check_draft,
    cost_details,
    format_run,
    generate_candidate,
    plan_seeds,
    render_chunk,
    run_generation,
    usage_details,
    used_chunk_ids,
)
from codegraph.evaluation.seeds import (
    AreaError,
    Seed,
    SeedArea,
    SeedPicker,
    is_doc_heavy,
    load_areas,
    public_api,
)
from codegraph.ingestion.chunk import Chunk
from codegraph.ingestion.files import discover_files
from codegraph.ingestion.pipeline import chunk_files

REPO = Path(__file__).parent / "fixtures" / "eval_repo"
COMMIT = "0124309edd2a59c8413716739e267c4f4e6e2d14"
MODEL = "claude-sonnet-5-5"
DESCRIBE_DOC = "docs/en/docs/guide.md#describe"
LONG_TEST = "tests.test_core.test_work_on_every_number_adds_one_to_each_value_in_the_list"
AREAS = [
    SeedArea(
        name="core",
        description="The tiny library.",
        library=("pkg/*.py",),
        docs=("docs/en/docs/*.md",),
        tests=("tests/*.py",),
    ),
    SeedArea(
        name="helpers",
        description="Only the helper.",
        library=({"path": "pkg/core.py", "names": ("helper.*", "describe")},),  # type: ignore[arg-type]
    ),
]


@pytest.fixture(scope="module")
def chunks() -> list[Chunk]:
    files = discover_files(REPO, include=["pkg/**/*.py", "tests/**/*.py", "docs/en/**/*.md"])
    return chunk_files(files, repo="pkg", commit=COMMIT, max_tokens=1500).chunks


@pytest.fixture(scope="module")
def picker(chunks: list[Chunk]) -> SeedPicker:
    return SeedPicker(chunks, AREAS)


def file_lines():  # type: ignore[no-untyped-def]
    return repo_file_lines(REPO)


def lookup_seed() -> Seed:
    return Seed(kind="lookup", area="core", primary="pkg.core.describe")


def draft(**overrides: Any) -> CandidateDraft:
    fields: dict[str, Any] = {
        "usable": True,
        "skip_reason": "",
        "question": (
            "What does the logging helper call a value of 0, and what successor does it report?"
        ),
        "category": "lookup",
        "about_tests": False,
        "entities": [],
        "gold": [{"role": "essential", "any_of": ["pkg.core.describe"]}],
        "reference_answer": (
            "It calls it a zero number (pkg/core.py:36-37). "
            "The successor comes from work (pkg/core.py:40)."
        ),
        "notes": "A developer reading logs wants to know the wording.",
    }
    fields.update(overrides)
    return CandidateDraft.model_validate(fields)


# --- Areas -------------------------------------------------------------------------


def test_load_areas(tmp_path: Path) -> None:
    path = tmp_path / "areas.yaml"
    path.write_text(
        "- name: core\n  description: The library.\n  library:\n    - pkg/*.py\n"
        "    - path: pkg/core.py\n      names: [helper]\n",
        encoding="utf-8",
    )
    [area] = load_areas(path)
    assert [s.path for s in area.selectors] == ["pkg/*.py", "pkg/core.py"]
    assert area.selectors[1].names == ("helper",)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("name: core\n", "non-empty list"),
        ("- name: Core\n  description: x\n", "area #1"),
        ("- name: core\n  description: x\n  colour: red\n", "area #1"),
        ("- name: a\n  description: x\n- name: a\n  description: y\n", "unique"),
        ("- name: [unclosed\n", "areas.yaml"),
    ],
)
def test_load_areas_errors(tmp_path: Path, text: str, message: str) -> None:
    path = tmp_path / "areas.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(AreaError, match=message):
        load_areas(path)


def test_patterns_that_match_nothing_are_errors(chunks: list[Chunk]) -> None:
    bad = SeedArea(
        name="bad",
        description="Typos.",
        library=("pkg/nothing.py", {"path": "pkg/core.py", "names": ("nope",)}),  # type: ignore[arg-type]
        docs=("docs/en/docs/missing.md",),
        tests=("tests/test_missing.py",),
    )
    with pytest.raises(AreaError) as raised:
        SeedPicker(chunks, [bad])
    message = str(raised.value)
    for part in ("'pkg/nothing.py'", "'nope'", "missing.md", "test_missing.py"):
        assert part in message


def test_area_membership(picker: SeedPicker) -> None:
    core = [c.chunk_id for c in picker.library["core"]]
    assert "pkg.core.describe" in core and "pkg" not in core  # module chunks are not library
    assert [c.chunk_id for c in picker.library["helpers"]] == [
        "pkg.core.helper",
        "pkg.core.helper.<locals>.inner",
        "pkg.core.describe",
    ]
    assert {c.chunk_id for c in picker.docs["core"]} == {
        "docs/en/docs/guide.md#guide",
        DESCRIBE_DOC,
    }
    assert all(c.source_kind == "test" for c in picker.tests["core"])


def test_public_api_reads_reexports_of_defined_names(chunks: list[Chunk]) -> None:
    # 'missing' is imported in pkg/__init__.py but defined nowhere, so it is left out.
    assert public_api(chunks) == {"describe": "pkg.core.describe", "work": "pkg.core.work"}


def test_is_doc_heavy(chunks: list[Chunk]) -> None:
    describe = next(c for c in chunks if c.chunk_id == "pkg.core.describe")
    assert not is_doc_heavy(describe)
    heavy = describe.model_copy(update={"source": 'Doc("a") Doc("b") Doc("c")'})
    assert is_doc_heavy(heavy)


# --- Seeds -------------------------------------------------------------------------


def test_eligible_primaries(picker: SeedPicker) -> None:
    # The other definitions are under 50 tokens, too small to hold a real question.
    assert [c.chunk_id for c in picker.lookup_primaries("core")] == ["pkg.core.describe"]
    assert [c.chunk_id for c in picker.explanation_primaries("core")] == [DESCRIBE_DOC]
    assert [c.chunk_id for c in picker.test_primaries("core")] == [LONG_TEST]
    assert picker.explanation_primaries("helpers") == []


def test_seed_context_for_each_kind(picker: SeedPicker) -> None:
    describe = picker.by_id["pkg.core.describe"]
    assert picker.seed_for("lookup", "core", describe).context == (DESCRIBE_DOC,)
    section = picker.by_id[DESCRIBE_DOC]
    # `describe()` and `work()` in backticks link to their definitions.
    assert picker.seed_for("explanation", "core", section).context == (
        "pkg.core.describe",
        "pkg.core.work",
    )
    test = picker.by_id[LONG_TEST]
    # The module chunk (how the file is set up) and the module-level helper it calls.
    assert picker.seed_for("test", "core", test).context == (
        "tests.test_core",
        "tests.test_core.make_numbers",
    )


def test_seed_order_is_fixed_covers_areas_and_skips_used(picker: SeedPicker) -> None:
    first = list(picker.iter_seeds("lookup", seed=2))
    assert first == list(picker.iter_seeds("lookup", seed=2))
    assert [s.primary for s in first] == ["pkg.core.describe"]  # shared by both areas, used once
    assert list(picker.iter_seeds("lookup", seed=2, exclude={"pkg.core.describe"})) == []
    assert [s.area for s in picker.iter_seeds("lookup", seed=2, areas=["helpers"])] == ["helpers"]
    with pytest.raises(AreaError, match="unknown area"):
        list(picker.iter_seeds("lookup", seed=2, areas=["nowhere"]))


def test_round_robin_across_areas(chunks: list[Chunk]) -> None:
    areas = [
        SeedArea(name="a", description="A.", tests=("tests/*.py",), docs=("docs/en/docs/*.md",)),
        SeedArea(name="b", description="B.", library=("pkg/*.py",)),
    ]
    picker = SeedPicker(chunks, areas)
    seeds = plan_seeds(picker, "lookup", 5, seed=2)
    assert [s.area for s in seeds] == ["b"]
    seeds = plan_seeds(picker, "test", 5, seed=2)
    assert [s.primary for s in seeds] == [LONG_TEST]


# --- Line numbers and prompts ------------------------------------------------------


def test_stubs_skip_the_bodies_they_stand_for(chunks: list[Chunk]) -> None:
    index = ChunkIndex(chunks)
    module = index.by_id["pkg.core"]
    lines = file_lines()("pkg/core.py")
    numbers = line_numbers(module, lines, index.stub_ranges(module))
    assert index.stub_ranges(module) == [(8, 12), (15, 17), (20, 24), (27, 29), (32, 40)]
    # line: 1-7 header, then Base, Child, helper, work and describe as stubs with blanks
    expected = [1, 2, 3, 4, 5, 6, 7, None, 13, 14, None, 18, 19, None, 25, 26, None, 30, 31]
    assert numbers == [*expected, None]
    assert numbers[8:10] == [13, 14]  # the blank lines after Base, not line 10 inside it
    for number, text in zip(numbers, module.source.splitlines(keepends=True), strict=True):
        assert number is None or lines[number - 1] == text


def test_a_one_line_definition_keeps_its_number(chunks: list[Chunk]) -> None:
    skeleton = Chunk.model_validate(
        {
            **ChunkIndex(chunks).by_id["pkg.core.Child"].model_dump(),
            "chunk_id": "pkg.core.Child",
            "source": "class Child(Base):\n    def run(self): ...\n",
        }
    )
    lines = ["\n"] * 14 + ["class Child(Base):\n", "    def run(self): ...\n", "\n"]
    assert line_numbers(skeleton, lines, [(16, 16)]) == [15, 16]
    assert line_numbers(skeleton, lines, [(16, 17)]) == [15, None]


def test_render_chunk(picker: SeedPicker) -> None:
    text = render_chunk(picker.by_id["pkg.core.work"], file_lines(), "seed")
    assert text.startswith('<chunk id="pkg.core.work" role="seed" kind="function"')
    assert '   27 | def work(x):\n   28 |     """Add one."""' in text
    module = picker.by_id["pkg.core"]
    text = render_chunk(module, file_lines(), "context", picker.index.stub_ranges(module))
    assert "    ~ | class Base: ..." in text
    assert "   13 | " in text


def test_prompts(picker: SeedPicker) -> None:
    system = build_system_prompt("THE GUIDE", picker.public, repo="pkg", commit=COMMIT)
    assert "<labeling_guide>\nTHE GUIDE\n</labeling_guide>" in system
    assert "work -> pkg.core.work" in system and "commit 0124309" in system
    seed = picker.seed_for("lookup", "core", picker.by_id["pkg.core.describe"])
    user = build_user_prompt(seed, AREAS[0], picker, file_lines())
    assert user.startswith("Seed kind: lookup\nArea: core: The tiny library.")
    assert "Write a lookup question" in user
    assert 'id="pkg.core.describe" role="seed"' in user
    assert f'id="{DESCRIBE_DOC}" role="context"' in user


# --- Checking a draft --------------------------------------------------------------


def check(chunks: list[Chunk], d: CandidateDraft, seed: Seed | None = None):  # type: ignore[no-untyped-def]
    seed = seed or Seed(
        kind="lookup", area="core", primary="pkg.core.describe", context=(DESCRIBE_DOC,)
    )
    return check_draft(d, seed, chunks, file_lines(), generator_model=MODEL)


def test_a_good_draft_has_no_problems(chunks: list[Chunk]) -> None:
    assert check(chunks, draft()) == ([], [])


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        (
            {"gold": [{"role": "essential", "any_of": ["pkg.core.work"]}]},
            "'pkg.core.work' is not one of the chunk ids shown",
        ),
        (
            {"question": "What does _private return for 0?"},
            "the question names private code: _private",
        ),
        (
            {"reference_answer": "It says zero (pkg/core.py:36-37). See pkg/core.py:3."},
            "citation pkg/core.py:3 is not inside any gold chunk",
        ),
        ({"question": ""}, "question"),
        ({"entities": ["pkg.core.nothing"]}, "unknown entity 'pkg.core.nothing'"),
        (
            {
                "reference_answer": (
                    "It calls it a zero number (pkg/core.py:36-37). "
                    "What work returns is not shown in this chunk (pkg/core.py:40)."
                )
            },
            "says part of the answer is not shown",
        ),
    ],
)
def test_draft_problems(chunks: list[Chunk], overrides: dict[str, Any], expected: str) -> None:
    problems, _ = check(chunks, draft(**overrides))
    assert any(expected in problem for problem in problems), problems


@pytest.mark.parametrize(
    "answer",
    [
        "It is not shown in the docs at all (pkg/core.py:36-37). Nor here (pkg/core.py:40).",
        "Zero is not included in the response (pkg/core.py:36-37). See pkg/core.py:40.",
    ],
)
def test_not_shown_in_the_library_sense_is_fine(chunks: list[Chunk], answer: str) -> None:
    assert check(chunks, draft(reference_answer=answer))[0] == []


def test_essential_group_limits_and_seed_role(chunks: list[Chunk]) -> None:
    seed = Seed(kind="lookup", area="core", primary="pkg.core.describe", context=(DESCRIBE_DOC,))
    three = draft(
        gold=[
            {"role": "essential", "any_of": ["pkg.core.describe"]},
            {"role": "essential", "any_of": [DESCRIBE_DOC]},
        ],
        reference_answer=(
            "It says zero (pkg/core.py:36-37), as the docs say (docs/en/docs/guide.md:11)."
        ),
    )
    assert check(chunks, three, seed)[0] == []  # two essential groups are fine for lookup
    doc_only = draft(
        gold=[
            {"role": "essential", "any_of": [DESCRIBE_DOC]},
            {"role": "supporting", "any_of": ["pkg.core.describe"]},
        ],
        reference_answer="It says zero for 0 (docs/en/docs/guide.md:11).",
    )
    problems, _ = check(chunks, doc_only, seed)
    assert problems == ["the seed chunk 'pkg.core.describe' must be an essential gold group"]
    explanation_seed = Seed(
        kind="explanation", area="core", primary=DESCRIBE_DOC, context=("pkg.core.describe",)
    )
    supporting_doc = draft(
        category="explanation",
        gold=[
            {"role": "essential", "any_of": ["pkg.core.describe"]},
            {"role": "supporting", "any_of": [DESCRIBE_DOC]},
        ],
    )
    assert check(chunks, supporting_doc, explanation_seed)[0] == []


def test_test_seeds_need_the_test_as_essential_gold(chunks: list[Chunk]) -> None:
    seed = Seed(
        kind="test", area="core", primary=LONG_TEST, context=("tests.test_core.make_numbers",)
    )
    good = draft(
        question="Which test runs the adder over a whole list of numbers?",
        about_tests=True,
        gold=[{"role": "essential", "any_of": [LONG_TEST]}],
        reference_answer=(
            "A test maps work over 1, 2, 3 and expects 2, 3, 4 (tests/test_core.py:12-15)."
        ),
    )
    assert check(chunks, good, seed)[0] == []
    wrong = draft(
        gold=[{"role": "essential", "any_of": ["tests.test_core.make_numbers"]}],
        reference_answer="It returns 1, 2 and 3 (tests/test_core.py:8-9).",
    )
    assert (
        f"the seed chunk {LONG_TEST!r} must be an essential gold group"
        in check(chunks, wrong, seed)[0]
    )


def test_flags_for_the_reviewer(chunks: list[Chunk]) -> None:
    problems, flags = check(
        chunks,
        draft(
            question="What does describe return for 0?",
            reference_answer="A zero number (pkg/core.py:36-37)",
        ),
    )
    assert problems == []
    assert any(flag.startswith("name leak") for flag in flags)
    assert any("sentences" in flag for flag in flags)


# --- Generating with a fake client -------------------------------------------------


class FakeBlock:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data

    def to_dict(self) -> dict[str, Any]:
        return dict(self.data)


def response(d: CandidateDraft | None, *, stop_reason: str = "end_turn") -> SimpleNamespace:
    text = d.model_dump_json() if d is not None else ""
    return SimpleNamespace(
        id="msg_1",
        model=MODEL,
        stop_reason=stop_reason,
        stop_details=SimpleNamespace(category="cyber") if stop_reason == "refusal" else None,
        parsed_output=d,
        usage=SimpleNamespace(
            input_tokens=1000,
            output_tokens=500,
            cache_read_input_tokens=8000,
            cache_creation_input_tokens=0,
        ),
        content=[
            FakeBlock({"type": "thinking", "thinking": "", "signature": "sig-1"}),
            FakeBlock({"type": "text", "text": text, "parsed_output": d}),
        ],
    )


class FakeMessages:
    def __init__(self, responses: list[SimpleNamespace]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def parse(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        return self.responses.pop(0)


def fake_client(*responses: SimpleNamespace) -> SimpleNamespace:
    return SimpleNamespace(beta=SimpleNamespace(messages=FakeMessages(list(responses))))


def generate(client: Any, chunks: list[Chunk], **config: Any) -> EvalCandidate:
    seed = Seed(kind="lookup", area="core", primary="pkg.core.describe", context=(DESCRIBE_DOC,))
    return generate_candidate(
        client,
        GenerationConfig(model=MODEL, **config),
        "SYSTEM",
        seed,
        "USER PROMPT",
        candidate_id="lookup-g001",
        chunks=chunks,
        file_lines=file_lines(),
    )


def test_a_good_first_draft_is_pending(chunks: list[Chunk]) -> None:
    client = fake_client(response(draft()))
    candidate = generate(client, chunks)
    assert (candidate.status, candidate.attempts, candidate.problems) == ("pending", 1, ())
    assert candidate.seed_chunks == ("pkg.core.describe", DESCRIBE_DOC)
    [call] = client.beta.messages.calls
    assert call["model"] == MODEL
    assert call["thinking"] == {"type": "adaptive"}
    assert call["output_config"] == {"effort": "high"}
    assert call["output_format"] is CandidateDraft
    assert call["betas"] == [FALLBACK_BETA] and call["fallbacks"] == "default"
    assert call["system"] == [
        {"type": "text", "text": "SYSTEM", "cache_control": {"type": "ephemeral"}}
    ]
    assert call["messages"] == [{"role": "user", "content": "USER PROMPT"}]


def test_fallbacks_can_be_turned_off(chunks: list[Chunk]) -> None:
    client = fake_client(response(draft()))
    generate(client, chunks, fallbacks=False)
    [call] = client.beta.messages.calls
    assert "betas" not in call and "fallbacks" not in call


def test_a_repair_turn_fixes_the_draft(chunks: list[Chunk]) -> None:
    bad = draft(question="What does _private return for 0?")
    client = fake_client(response(bad), response(draft()))
    candidate = generate(client, chunks)
    assert (candidate.status, candidate.attempts) == ("pending", 2)
    first, second = client.beta.messages.calls
    assert len(first["messages"]) == 1
    assistant, repair = second["messages"][1:]
    assert assistant["role"] == "assistant"
    # The blocks go back unchanged (thinking signature included), minus the parsed copy.
    assert assistant["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig-1"}
    assert "parsed_output" not in assistant["content"][1]
    assert repair["role"] == "user"
    assert "- the question names private code: _private" in repair["content"]


def test_problems_that_remain_make_the_candidate_invalid(chunks: list[Chunk]) -> None:
    bad = draft(question="What does _private return for 0?")
    client = fake_client(response(bad), response(bad))
    candidate = generate(client, chunks)
    assert (candidate.status, candidate.attempts) == ("invalid", 2)
    assert candidate.problems == ("the question names private code: _private",)
    assert candidate.draft == bad


def test_an_unusable_seed(chunks: list[Chunk]) -> None:
    skip = draft(
        usable=False, skip_reason="Trivial code.", question="", gold=[], reference_answer=""
    )
    candidate = generate(fake_client(response(skip)), chunks)
    assert (candidate.status, candidate.problems, candidate.attempts) == ("unusable", (), 1)
    assert candidate.draft is not None and candidate.draft.skip_reason == "Trivial code."


@pytest.mark.parametrize(
    ("stop_reason", "message"),
    [("refusal", "declined (refusal, category cyber)"), ("max_tokens", "hit max_tokens")],
)
def test_refusals_and_truncation_are_not_repaired(
    chunks: list[Chunk], stop_reason: str, message: str
) -> None:
    client = fake_client(response(None, stop_reason=stop_reason))
    candidate = generate(client, chunks)
    assert candidate.status == "invalid" and candidate.attempts == 1
    assert message in candidate.problems[0]


def test_usage_and_cost() -> None:
    usage = SimpleNamespace(
        input_tokens=1000,
        output_tokens=500,
        cache_read_input_tokens=8000,
        cache_creation_input_tokens=0,
    )
    details = usage_details(usage)
    assert details == {"input": 1000, "output": 500, "cache_read_input_tokens": 8000}
    costs = cost_details(MODEL, details)
    assert costs == pytest.approx(
        {"input": 0.002, "output": 0.005, "cache_read_input_tokens": 0.0008, "total": 0.0078}
    )
    assert cost_details("some-other-model", details) is None
    total = Usage()
    total.add(MODEL, details)
    total.add(MODEL, details)
    assert total.calls == 2 and total.tokens["input"] == 2000
    assert total.cost == pytest.approx(0.0156)


# --- A whole run -------------------------------------------------------------------


@pytest.fixture
def paths(tmp_path: Path) -> DatasetPaths:
    return DatasetPaths.for_repo(tmp_path / "evals", "pkg", COMMIT)


def test_run_writes_each_candidate_and_continues_ids(
    paths: DatasetPaths, picker: SeedPicker, chunks: list[Chunk]
) -> None:
    earlier = EvalCandidate(
        id="lookup-g007",
        kind="lookup",
        area="core",
        status="unusable",
        seed_chunks=("pkg.core.helper",),
        generator_model=MODEL,
        effort="high",
        attempts=1,
    )
    write_candidates(candidates_path(paths.root, "lookup"), [earlier])
    seeds = plan_seeds(picker, "lookup", 5, seed=2, exclude=used_chunk_ids(paths, chunks))
    assert [s.primary for s in seeds] == ["pkg.core.describe"]
    seen: list[str] = []
    run = run_generation(
        fake_client(response(draft())),
        GenerationConfig(model=MODEL),
        picker=picker,
        seeds=seeds,
        paths=paths,
        guide="GUIDE",
        repo="pkg",
        commit=COMMIT,
        file_lines=file_lines(),
        on_candidate=lambda c: seen.append(c.id),
    )
    assert seen == ["lookup-g008"]
    stored = read_candidates(run.path)
    assert [c.id for c in stored] == ["lookup-g007", "lookup-g008"]
    assert stored[1].status == "pending"
    assert run.usage.calls == 1
    text = format_run(run)
    assert "1 candidates written" in text and "pending 1" in text and "estimated cost" in text
    # Both seeds are now used, so nothing is left.
    assert plan_seeds(picker, "lookup", 5, seed=2, exclude=used_chunk_ids(paths, chunks)) == []


def test_used_chunks_include_gold_of_written_questions(
    paths: DatasetPaths, chunks: list[Chunk]
) -> None:
    question = EvalQuestion(
        id="lookup-001",
        question="What does the adder return?",
        category="lookup",
        gold_route="lookup",
        gold=[{"role": "essential", "any_of": ["pkg.core.work"]}],  # type: ignore[list-item]
        reference_answer="Its argument plus one (pkg/core.py:29).",
        provenance="hand",
    )
    write_questions(paths.questions, [question])
    assert used_chunk_ids(paths, chunks) == {"pkg.core.work"}


def test_run_needs_seeds(paths: DatasetPaths, picker: SeedPicker) -> None:
    with pytest.raises(ValueError, match="no seeds"):
        run_generation(
            fake_client(),
            GenerationConfig(model=MODEL),
            picker=picker,
            seeds=[],
            paths=paths,
            guide="",
            repo="pkg",
            commit=COMMIT,
            file_lines=file_lines(),
        )


# --- Candidates --------------------------------------------------------------------


def candidate(**overrides: Any) -> EvalCandidate:
    fields: dict[str, Any] = {
        "id": "lookup-g001",
        "kind": "lookup",
        "area": "core",
        "status": "pending",
        "seed_chunks": ["pkg.core.describe"],
        "generator_model": MODEL,
        "effort": "high",
        "attempts": 1,
        "draft": draft().model_dump(),
    }
    fields.update(overrides)
    return EvalCandidate.model_validate(fields)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"id": "explanation-g001"}, "must look like 'lookup-g001'"),
        ({"id": "lookup-1"}, "must look like"),
        ({"status": "accepted"}, "accepted_as"),
        ({"accepted_as": "lookup-003"}, "accepted_as"),
        ({"status": "rejected"}, "review_note"),
        ({"problems": ["x"]}, "pending candidate"),
        ({"draft": None}, "pending candidate"),
        ({"seed_chunks": []}, "seed_chunks"),
    ],
)
def test_candidate_rules(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        candidate(**overrides)


def test_candidates_round_trip_and_ids(tmp_path: Path) -> None:
    path = tmp_path / "candidates" / "lookup.yaml"
    items = [
        candidate(),
        candidate(id="lookup-g002", status="rejected", review_note="Too easy."),
        candidate(id="lookup-g003", status="accepted", accepted_as="lookup-004"),
    ]
    write_candidates(path, items)
    assert read_candidates(path) == items
    assert read_candidates(tmp_path / "none.yaml") == []
    assert next_candidate_id("lookup", items) == "lookup-g004"
    assert next_candidate_id("test", items) == "test-g001"
    path.write_text("- id: lookup-g001\n", encoding="utf-8")
    with pytest.raises(DatasetError, match="candidate lookup-g001"):
        read_candidates(path)


def test_draft_to_question() -> None:
    question = draft_to_question(draft(), "lookup-012", MODEL, verified_by="claude")
    assert (question.id, question.gold_route, question.provenance) == (
        "lookup-012",
        "lookup",
        "llm",
    )
    assert question.generator_model == MODEL and question.verified_by == "claude"


def test_draft_schema_is_strict_json() -> None:
    schema = CandidateDraft.model_json_schema()
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(CandidateDraft.model_fields)
    assert json.dumps(schema)  # serialisable


def test_cli_parses_generate() -> None:
    args = build_parser().parse_args(
        [
            "eval",
            "generate",
            "--kind",
            "test",
            "--n",
            "3",
            "--area",
            "a",
            "--area",
            "b",
            "--dry-run",
        ]
    )
    assert (args.kind, args.n, args.area, args.dry_run, args.seed) == (
        "test",
        3,
        ["a", "b"],
        True,
        2,
    )
    with pytest.raises(SystemExit):
        build_parser().parse_args(["eval", "generate", "--kind", "structural"])


# --- On the real repo --------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.repo
def test_real_areas_cover_every_area_with_seeds() -> None:
    chunks_path = ROOT / "data" / "chunks" / "fastapi-0124309.jsonl"
    if not chunks_path.exists():
        pytest.skip("needs 'codegraph chunk'")
    from codegraph.ingestion.chunk import read_chunks

    picker = SeedPicker(
        read_chunks(chunks_path), load_areas(ROOT / "evals" / "fastapi-0124309" / "areas.yaml")
    )
    rows = {row["area"]: row for row in picker.area_summary()}
    assert len(rows) == 13
    for row in rows.values():
        assert row["lookup"] + row["explanation"] + row["test"] > 0, row
    assert sum(r["lookup"] for r in rows.values()) >= 100
    assert sum(r["explanation"] for r in rows.values()) >= 100


@pytest.mark.integration
@pytest.mark.repo
def test_one_real_candidate(tmp_path: Path) -> None:
    """Calls the Anthropic API once or twice (a few cents)."""
    from codegraph.config import get_settings
    from codegraph.ingestion.chunk import read_chunks

    settings = get_settings()
    chunks_path = ROOT / "data" / "chunks" / "fastapi-0124309.jsonl"
    repo_root = ROOT / "data" / "repos" / "fastapi"
    if not chunks_path.exists() or not repo_root.exists() or settings.anthropic_api_key is None:
        pytest.skip("needs the chunks, the repo and ANTHROPIC_API_KEY")
    import anthropic

    picker = SeedPicker(
        read_chunks(chunks_path), load_areas(ROOT / "evals" / "fastapi-0124309" / "areas.yaml")
    )
    paths = DatasetPaths.for_repo(tmp_path, "fastapi", COMMIT)
    seeds = plan_seeds(picker, "lookup", 1, seed=2)
    run = run_generation(
        anthropic.Anthropic(api_key=settings.require_secret("anthropic_api_key")),
        GenerationConfig(model=settings.dataset_llm_model, effort=settings.dataset_llm_effort),
        picker=picker,
        seeds=seeds,
        paths=paths,
        guide=(ROOT / "evals" / "README.md").read_text(encoding="utf-8"),
        repo="fastapi",
        commit=COMMIT,
        file_lines=repo_file_lines(repo_root),
    )
    [stored] = read_candidates(run.path)
    assert stored.status in ("pending", "invalid", "unusable")
    assert stored.draft is not None
