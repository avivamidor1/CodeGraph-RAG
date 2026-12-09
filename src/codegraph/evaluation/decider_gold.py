"""Gold for the decision layer's test policy (Stage 6.1), derived from the dataset.

The filter decision chooses how retrieval treats test chunks:

- ``include``: no filter (the Stage 3 default);
- ``exclude``: library, docs and examples only, for questions clearly about library code;
- ``only``: tests only, for questions about FastAPI's own test suite.

A policy is **safe** for a question when every essential gold group still has a chunk of a
source kind the policy keeps (a group matches through any of its chunks or equivalents, as in
Stage 3). ``include`` is always safe. A policy is **accepted** when it is safe and is one the
question's wording can justify: ``only`` or ``include`` when the question asks about the tests
(``about_tests``), ``include`` or ``exclude`` otherwise. So a question answered from the tests
that does not ask about them accepts ``include`` alone, and leaving tests out is never counted
correct when it would hide the answer. Unanswerable questions have no gold, so every policy is
safe for them and the wording rule alone decides.

The labels are written to ``decider/test-policy-v1.yaml`` (``codegraph eval decider-gold``) so
they can be reviewed and are fixed before any decider runs; ``--check`` re-derives them and
fails if the file differs.
"""

from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Literal, get_args

import yaml
from pydantic import BaseModel, ConfigDict

from codegraph.evaluation.build import DatasetPaths
from codegraph.evaluation.dataset import (
    AnswerSource,
    Category,
    DatasetError,
    EvalItem,
    ResolvedGroup,
    Split,
    atomic_write,
)
from codegraph.ingestion.files import SourceKind

TEST_POLICY_VERSION = "v1"

TestPolicy = Literal["include", "exclude", "only"]
TEST_POLICIES: tuple[TestPolicy, ...] = get_args(TestPolicy)

POLICY_SOURCE_KINDS: dict[TestPolicy, frozenset[SourceKind]] = {
    "include": frozenset(get_args(SourceKind)),
    "exclude": frozenset({"library", "doc", "example"}),
    "only": frozenset({"test"}),
}

# The policies a question's wording can justify, before safety is checked.
WORDING: dict[bool, tuple[TestPolicy, ...]] = {
    True: ("only", "include"),  # the question asks about FastAPI's tests
    False: ("include", "exclude"),
}

KindLookup = Callable[[str], SourceKind | None]


def test_policy_path(paths: DatasetPaths) -> Path:
    return paths.root / "decider" / f"test-policy-{TEST_POLICY_VERSION}.yaml"


class TestPolicyGold(BaseModel):
    """One question's test-policy labels and what they were derived from."""

    __test__ = False  # not a pytest class
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    split: Split
    category: Category
    about_tests: bool
    answer_source: AnswerSource | None
    essential_kinds: tuple[tuple[SourceKind, ...], ...]  # per essential group, sorted
    safe: tuple[TestPolicy, ...]
    accepted: tuple[TestPolicy, ...]

    @property
    def narrowing(self) -> tuple[TestPolicy, ...]:
        """Accepted policies that filter something out."""
        return tuple(p for p in self.accepted if p != "include")


def group_kinds(group: ResolvedGroup, kind_of: KindLookup) -> frozenset[SourceKind]:
    """Every source kind through which the group can be found."""
    kinds = {chunk.source_kind for chunk in group.chunks}
    for chunk_id in group.equivalents:
        kind = kind_of(chunk_id)
        if kind is None:
            raise DatasetError(f"equivalent chunk {chunk_id!r} is not in the chunks file")
        kinds.add(kind)
    return frozenset(kinds)


def derive_test_policy(item: EvalItem, kind_of: KindLookup) -> TestPolicyGold:
    if item.split is None:
        raise DatasetError(f"{item.id}: has no split")
    essential = [group_kinds(g, kind_of) for g in item.resolved_gold if g.role == "essential"]
    safe = tuple(
        policy
        for policy in TEST_POLICIES
        if all(kinds & POLICY_SOURCE_KINDS[policy] for kinds in essential)
    )
    accepted = tuple(p for p in TEST_POLICIES if p in safe and p in WORDING[item.about_tests])
    return TestPolicyGold(
        id=item.id,
        split=item.split,
        category=item.category,
        about_tests=item.about_tests,
        answer_source=item.answer_source,
        essential_kinds=tuple(tuple(sorted(kinds)) for kinds in essential),
        safe=safe,
        accepted=accepted,
    )


def derive_all(items: Iterable[EvalItem], kind_of: KindLookup) -> list[TestPolicyGold]:
    return [derive_test_policy(item, kind_of) for item in items]


def kind_lookup(chunks: Iterable[object]) -> KindLookup:
    """A lookup from chunk id to source kind over chunks with those two attributes."""
    kinds: Mapping[str, SourceKind] = {c.chunk_id: c.source_kind for c in chunks}  # type: ignore[attr-defined]
    return kinds.get


def dump_test_policy(labels: Iterable[TestPolicyGold], dataset: str) -> str:
    header = (
        "# Test-policy gold for the decision layer's filter (Stage 6.1), derived by\n"
        "# 'uv run codegraph eval decider-gold' from the frozen dataset; never edited by hand.\n"
        "# safe: the policy keeps every essential group reachable.\n"
        "# accepted: safe, and justified by the wording (about_tests: only or include;\n"
        "# otherwise include or exclude). See codegraph.evaluation.decider_gold.\n"
    )
    body = {
        "version": TEST_POLICY_VERSION,
        "dataset": dataset,
        "questions": [label.model_dump(mode="json") for label in labels],
    }
    # Short lists inline, one line each, so the file reads as a table.
    return header + yaml.safe_dump(body, sort_keys=False, default_flow_style=None, width=120)


def read_test_policy(path: Path) -> list[TestPolicyGold]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != TEST_POLICY_VERSION:
        raise DatasetError(f"{path}: not a test-policy file of version {TEST_POLICY_VERSION}")
    return [TestPolicyGold.model_validate(q) for q in data["questions"]]


def write_test_policy(path: Path, labels: list[TestPolicyGold], dataset: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, dump_test_policy(labels, dataset))


def summarize(labels: Iterable[TestPolicyGold]) -> dict[str, dict[str, int]]:
    """Counts per split: questions, accepted sets, and how many allow narrowing."""
    out: dict[str, dict[str, int]] = {}
    for label in labels:
        row = out.setdefault(label.split, {})
        row["questions"] = row.get("questions", 0) + 1
        key = "accepted " + "|".join(label.accepted)
        row[key] = row.get(key, 0) + 1
        if label.narrowing:
            row["can narrow"] = row.get("can narrow", 0) + 1
    return out
