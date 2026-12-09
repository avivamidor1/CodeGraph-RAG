from pathlib import Path

import pytest

from codegraph.evaluation.dataset import DatasetError, EvalItem, read_items
from codegraph.evaluation.decider_gold import (
    POLICY_SOURCE_KINDS,
    TEST_POLICIES,
    derive_all,
    derive_test_policy,
    dump_test_policy,
    kind_lookup,
    read_test_policy,
    summarize,
)

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "evals" / "fastapi-0124309"
COMMITTED = DATASET / "decider" / "test-policy-v1.yaml"


def _item(
    gold: list[tuple[str, list[str]]],
    about_tests: bool = False,
    equivalents: dict[int, list[str]] | None = None,
    answerable: bool = True,
) -> EvalItem:
    """An item whose groups are (role, [source kinds of its chunks])."""
    equivalents = equivalents or {}
    groups = [{"role": role, "any_of": [f"g{i}"]} for i, (role, _) in enumerate(gold)]
    resolved = [
        {
            "role": role,
            "any_of": [f"g{i}"],
            "chunks": [
                {
                    "chunk_id": f"g{i}.{kind}",
                    "file_path": "x.py",
                    "start_line": 1,
                    "end_line": 2,
                    "source_kind": kind,
                }
                for kind in kinds
            ],
            "equivalents": equivalents.get(i, []),
        }
        for i, (role, kinds) in enumerate(gold)
    ]
    data = {
        "id": "lookup-900",
        "question": "q",
        "category": "lookup",
        "gold_route": "lookup",
        "about_tests": about_tests,
        "entities": [],
        "gold": groups,
        "reference_answer": "a",
        "provenance": "hand",
        "split": "dev",
        "resolved_gold": resolved,
        "answer_source": "library",
    }
    if not answerable:
        data.update(answerable=False, gold=[], resolved_gold=[], answer_source=None)
    return EvalItem.model_validate(data)


def no_lookup(chunk_id: str) -> None:
    return None


def test_library_answers_accept_leaving_tests_out() -> None:
    label = derive_test_policy(_item([("essential", ["library"])]), no_lookup)
    assert label.safe == ("include", "exclude")
    assert label.accepted == ("include", "exclude")
    assert label.narrowing == ("exclude",)


def test_an_answer_in_the_tests_accepts_only_include_unless_asked_about_tests() -> None:
    label = derive_test_policy(_item([("essential", ["test"])]), no_lookup)
    assert label.safe == ("include", "only")
    assert label.accepted == ("include",)  # 'only' is safe but the wording does not justify it
    asked = derive_test_policy(_item([("essential", ["test"])], about_tests=True), no_lookup)
    assert asked.accepted == ("include", "only")


def test_about_tests_with_library_evidence_accepts_only_include() -> None:
    gold = [("essential", ["test"]), ("essential", ["library"])]
    label = derive_test_policy(_item(gold, about_tests=True), no_lookup)
    assert label.safe == ("include",)
    assert label.accepted == ("include",)


def test_a_group_is_reachable_through_any_chunk_or_equivalent() -> None:
    either = derive_test_policy(_item([("essential", ["test", "library"])]), no_lookup)
    assert either.safe == TEST_POLICIES
    kinds = {"eq.lib": "library"}
    through_equivalent = derive_test_policy(
        _item([("essential", ["test"])], equivalents={0: ["eq.lib"]}), kinds.get
    )
    assert through_equivalent.safe == TEST_POLICIES
    assert through_equivalent.essential_kinds == (("library", "test"),)


def test_supporting_groups_do_not_count() -> None:
    gold = [("essential", ["library"]), ("supporting", ["test"])]
    assert derive_test_policy(_item(gold), no_lookup).accepted == ("include", "exclude")


def test_unanswerable_questions_follow_the_wording_alone() -> None:
    label = derive_test_policy(_item([], answerable=False), no_lookup)
    assert label.safe == TEST_POLICIES
    assert label.accepted == ("include", "exclude")


def test_an_unknown_equivalent_is_an_error() -> None:
    with pytest.raises(DatasetError, match="not in the chunks file"):
        derive_test_policy(_item([("essential", ["test"])], equivalents={0: ["gone"]}), no_lookup)


def test_include_keeps_every_source_kind() -> None:
    assert POLICY_SOURCE_KINDS["include"] == POLICY_SOURCE_KINDS["exclude"] | {"test"}
    assert not POLICY_SOURCE_KINDS["exclude"] & POLICY_SOURCE_KINDS["only"]


def test_kind_lookup_reads_chunk_ids() -> None:
    class C:
        def __init__(self, chunk_id: str, source_kind: str) -> None:
            self.chunk_id, self.source_kind = chunk_id, source_kind

    lookup = kind_lookup([C("a", "test"), C("b", "doc")])
    assert lookup("a") == "test" and lookup("missing") is None


def _kind_from_id(chunk_id: str) -> str:
    """This repo's chunk ids show their source kind (for equivalents, without the chunks file)."""
    if chunk_id.startswith("tests."):
        return "test"
    if chunk_id.startswith("docs_src."):
        return "example"
    if chunk_id.startswith("docs/"):
        return "doc"
    assert chunk_id.startswith("fastapi."), chunk_id
    return "library"


def test_the_committed_file_is_what_the_rule_derives() -> None:
    items = read_items(DATASET / "v1.jsonl")
    derived = derive_all(items, _kind_from_id)
    committed = read_test_policy(COMMITTED)
    assert committed == derived
    assert COMMITTED.read_text(encoding="utf-8") == dump_test_policy(derived, "fastapi-0124309-v1")
    for label in committed:
        assert "include" in label.accepted
        assert set(label.accepted) <= set(label.safe)
    assert summarize(committed)["test"]["questions"] == 50
