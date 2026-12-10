from pathlib import Path

import pytest
from pydantic import ValidationError

from codegraph.evaluation import decider_sets as ds
from codegraph.evaluation.build import DatasetPaths
from codegraph.evaluation.dataset import EvalItem, read_items

ROOT = Path(__file__).resolve().parents[1]
PATHS = DatasetPaths(ROOT / "evals" / "fastapi-0124309")


def _item(qid: str, gold: list[tuple[str, list[str]]], answerable: bool = True) -> EvalItem:
    """An item whose groups are (role, [chunk ids that match it])."""
    groups = [{"role": role, "any_of": [ids[0]]} for role, ids in gold]
    resolved = [
        {
            "role": role,
            "any_of": [ids[0]],
            "chunks": [
                {
                    "chunk_id": c,
                    "file_path": "x.py",
                    "start_line": 1,
                    "end_line": 2,
                    "source_kind": "library",
                }
                for c in ids
            ],
        }
        for role, ids in gold
    ]
    data = {
        "id": qid,
        "question": "q",
        "category": "lookup",
        "gold_route": "lookup",
        "entities": [],
        "gold": groups,
        "reference_answer": "The answer is 422. It comes from the handler.",
        "provenance": "hand",
        "split": "dev",
        "resolved_gold": resolved,
        "answer_source": "library",
    }
    if not answerable:
        data.update(answerable=False, gold=[], resolved_gold=[], answer_source=None)
    return EvalItem.model_validate(data)


RANKING = [f"c{i}" for i in range(1, 21)]


# --- Grader labels -------------------------------------------------------------------------


def test_the_skeleton_labels_gold_by_rule_and_leaves_the_rest() -> None:
    item = _item("lookup-900", [("essential", ["c2"]), ("supporting", ["c4"])])
    [question] = ds.grader_skeleton([item], {item.id: RANKING})
    assert [(c.rank, c.chunk_id, c.by, c.label) for c in question.chunks] == [
        (1, "c1", "hand", None),
        (2, "c2", "gold", "relevant"),
        (3, "c3", "hand", None),
        (4, "c4", "gold", "relevant"),
        (5, "c5", "hand", None),
    ]


def test_a_label_follows_its_rules() -> None:
    with pytest.raises(ValidationError, match="relevant by rule"):
        ds.GraderLabel(rank=1, chunk_id="c1", label="partial", by="gold")
    with pytest.raises(ValidationError, match="needs a reason"):
        ds.GraderLabel(rank=1, chunk_id="c1", label="partial", by="hand")
    ds.GraderLabel(rank=1, chunk_id="c1", label=None, by="hand")  # a skeleton entry


def test_checking_labels_finds_changed_pairs_gaps_and_strangers() -> None:
    item = _item("lookup-900", [("essential", ["c2"])])
    skeleton = ds.grader_skeleton([item], {item.id: RANKING})
    assert ds.check_grader_labels(skeleton, skeleton, complete=False) == []
    assert len(ds.check_grader_labels(skeleton, skeleton)) == 4  # four unlabeled pairs
    moved = ds.grader_skeleton([item], {item.id: ["c9", *RANKING]})
    assert ds.check_grader_labels(moved, skeleton, complete=False) == [
        "lookup-900: pairs differ from C's top 5"
    ]
    stranger = ds.GraderQuestion(id="lookup-999", split="dev", chunks=())
    assert ds.check_grader_labels([*skeleton, stranger], skeleton, complete=False) == [
        "lookup-999: not a dataset question"
    ]
    assert ds.check_grader_labels([], skeleton) == ["lookup-900: missing"]


def test_hand_relevant_ids_skip_gold_and_other_labels() -> None:
    question = ds.GraderQuestion(
        id="q",
        split="dev",
        chunks=(
            ds.GraderLabel(rank=1, chunk_id="g", label="relevant", by="gold"),
            ds.GraderLabel(rank=2, chunk_id="h", label="relevant", by="hand", reason="same"),
            ds.GraderLabel(rank=3, chunk_id="p", label="partial", by="hand", reason="near"),
        ),
    )
    assert ds.hand_relevant_ids([question]) == {"q": frozenset({"h"})}


# --- Sufficiency sets ----------------------------------------------------------------------


def test_a_top_ten_with_every_essential_group_is_sufficient() -> None:
    item = _item("lookup-900", [("essential", ["c2"]), ("essential", ["c7"])])
    retrieved, removed = ds.sufficiency_sets([item], {item.id: RANKING})
    assert retrieved.sufficient and retrieved.chunk_ids == tuple(RANKING[:10])
    assert retrieved.clean
    # The best-ranked essential group (c2) is dropped and rank 11 fills the gap.
    assert not removed.sufficient and removed.removed_group == 0
    assert removed.chunk_ids == ("c1", *RANKING[2:10], "c11")


def test_a_missing_group_makes_the_top_ten_insufficient() -> None:
    item = _item("lookup-900", [("essential", ["c2"]), ("essential", ["c15"])])
    retrieved, removed = ds.sufficiency_sets([item], {item.id: RANKING})
    assert not retrieved.sufficient
    assert removed.removed_group == 0


def test_no_removed_set_when_no_essential_group_is_found() -> None:
    item = _item("lookup-900", [("essential", ["c15"]), ("supporting", ["c1"])])
    sets = ds.sufficiency_sets([item], {item.id: RANKING})
    assert [s.kind for s in sets] == ["retrieved"]
    assert not sets[0].sufficient


def test_an_unanswerable_question_is_insufficient() -> None:
    item = _item("lookup-901", [], answerable=False)
    [retrieved] = ds.sufficiency_sets([item], {item.id: RANKING})
    assert not retrieved.sufficient and retrieved.kind == "retrieved"


def test_hand_relevant_chunks_are_dropped_from_removed_sets_and_flagged() -> None:
    item = _item("lookup-900", [("essential", ["c2"]), ("essential", ["c15"])])
    retrieved, removed = ds.sufficiency_sets(
        [item], {item.id: RANKING}, {item.id: frozenset({"c3"})}
    )
    assert retrieved.hand_relevant == ("c3",) and not retrieved.clean
    assert "c3" not in removed.chunk_ids and removed.clean
    assert removed.chunk_ids == ("c1", *RANKING[3:10], "c11", "c12")


# --- Grounding -----------------------------------------------------------------------------


def test_a_variant_replaces_its_text_once() -> None:
    variant = ds.GroundingVariant(
        id="lookup-900",
        kind="wrong_value",
        original_text="is 422",
        changed_text="is 400",
        why_false="the handler returns 422",
    )
    assert variant.variant("The answer is 422. It is 422 again.") == (
        "The answer is 400. It is 422 again."
    )


def test_checking_variants() -> None:
    items = [_item("lookup-900", [("essential", ["c1"])]), _item("lookup-901", [], False)]

    def v(qid: str, original: str = "is 422", changed: str = "is 400") -> ds.GroundingVariant:
        return ds.GroundingVariant(
            id=qid, kind="wrong_value", original_text=original, changed_text=changed, why_false="w"
        )

    assert ds.check_grounding([v("lookup-900")], items) == []
    assert ds.check_grounding([], items) == ["lookup-900: no variant"]
    assert ds.check_grounding([v("lookup-900"), v("lookup-900")], items) == [
        "lookup-900: more than one variant"
    ]
    assert ds.check_grounding([v("lookup-900", original="absent")], items) == [
        "lookup-900: the original text is not in the reference answer once"
    ]
    assert ds.check_grounding([v("lookup-900", changed="is 422")], items) == [
        "lookup-900: the text is unchanged"
    ]
    assert "lookup-901: not an answerable dataset question" in ds.check_grounding(
        [v("lookup-900"), v("lookup-901")], items
    )


# --- The committed files -------------------------------------------------------------------


@pytest.fixture(scope="module")
def committed() -> tuple[list[EvalItem], dict[str, list[str]]]:
    items = read_items(PATHS.items)
    return items, ds.read_contexts(PATHS, items)


def test_the_committed_grader_labels_are_complete(committed) -> None:  # type: ignore[no-untyped-def]
    items, contexts = committed
    labels = ds.read_grader_labels(ds.grader_labels_path(PATHS))
    assert ds.check_grader_labels(labels, ds.grader_skeleton(items, contexts)) == []
    assert sum(len(q.chunks) for q in labels) == 5 * len(items)


def test_the_committed_sufficiency_sets_are_what_the_rule_derives(committed) -> None:  # type: ignore[no-untyped-def]
    items, contexts = committed
    labels = ds.read_grader_labels(ds.grader_labels_path(PATHS))
    derived = ds.sufficiency_sets(items, contexts, ds.hand_relevant_ids(labels))
    path = ds.sufficiency_path(PATHS)
    assert path.read_text(encoding="utf-8") == ds.dump_sufficiency(derived, "fastapi-0124309-v1")
    assert ds.read_sufficiency(path) == derived


def test_the_committed_grounding_variants_check(committed) -> None:  # type: ignore[no-untyped-def]
    items, _ = committed
    variants = ds.read_grounding(ds.grounding_path(PATHS))
    assert ds.check_grounding(variants, items) == []
    assert len(variants) == sum(i.answerable for i in items)
