"""Retrieval metrics over gold groups, their breakdowns, and bootstrap intervals.

A gold group is **found at rank r** when the first retrieved chunk whose id is in the
group's ``match_ids`` (its chunks plus their derived equivalents) is at position
``r`` (from 1). Only essential groups count toward the metrics; supporting groups'
ranks are recorded for a graded metric later.

Per question:
    recall@k      the share of its essential groups found within the top k
    complete@10   1 if every essential group is found within the top 10, else 0
    mrr@20        1 / the rank of the first essential group found, 0 if none in the top 20

Each metric is averaged over questions, overall and per slice (category, split,
whether the answer can only be found in test chunks, whether the question is about
tests). Differences between two runs on the same questions come with a paired
bootstrap 95% interval; one whose interval contains zero is "no clear difference".
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from codegraph.evaluation.check import answer_in_tests
from codegraph.evaluation.dataset import EvalItem

RECALL_KS = (5, 10, 20)
COMPLETE_K = 10
MRR_K = 20
MAX_K = max(*RECALL_KS, COMPLETE_K, MRR_K)  # a run must return at least this many chunks
METRICS = (*(f"recall@{k}" for k in RECALL_KS), f"complete@{COMPLETE_K}", f"mrr@{MRR_K}")
HEADLINE = "recall@10"

BOOTSTRAP_RESAMPLES = 10_000
BOOTSTRAP_SEED = 2
CONFIDENCE = 0.95


@dataclass(frozen=True)
class GroupRank:
    role: str
    rank: int | None  # from 1; None when not retrieved


def group_ranks(item: EvalItem, retrieved: Sequence[str]) -> list[GroupRank]:
    """Where each gold group was first found in the retrieved chunk ids, in gold order."""
    position = {}
    for rank, chunk_id in enumerate(retrieved, start=1):
        position.setdefault(chunk_id, rank)
    out = []
    for group in item.resolved_gold:
        ranks = [position[c] for c in group.match_ids if c in position]
        out.append(GroupRank(role=group.role, rank=min(ranks) if ranks else None))
    return out


def score_question(ranks: Sequence[GroupRank]) -> dict[str, float]:
    essential = [g.rank for g in ranks if g.role == "essential"]
    if not essential:
        raise ValueError("a question without essential groups has no retrieval metrics")
    found = [r for r in essential if r is not None]
    scores = {f"recall@{k}": sum(r <= k for r in found) / len(essential) for k in RECALL_KS}
    scores[f"complete@{COMPLETE_K}"] = float(
        len(found) == len(essential) and all(r <= COMPLETE_K for r in found)
    )
    first = min(found, default=None)
    scores[f"mrr@{MRR_K}"] = 1.0 / first if first is not None and first <= MRR_K else 0.0
    return scores


def question_slices(item: EvalItem) -> dict[str, str]:
    """The groups a question is reported in, besides "all"."""
    return {
        "category": item.category,
        "split": item.split or "none",
        "answer_in_tests": "yes" if answer_in_tests(item) else "no",
        "about_tests": "yes" if item.about_tests else "no",
    }


def aggregate(records: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Mean of each metric, overall (``all``) and per slice (``category:lookup``, ...).

    Each record has ``metrics`` (from ``score_question``) and ``slices``.
    """
    groups: dict[str, list[Mapping[str, float]]] = {}
    for record in records:
        groups.setdefault("all", []).append(record["metrics"])
        for dimension, value in record["slices"].items():
            groups.setdefault(f"{dimension}:{value}", []).append(record["metrics"])
    return {
        name: {"n": len(rows), **{m: float(np.mean([r[m] for r in rows])) for m in METRICS}}
        for name, rows in sorted(groups.items(), key=lambda kv: (kv[0] != "all", kv[0]))
    }


def bootstrap_ci(
    values: Sequence[float],
    *,
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
    confidence: float = CONFIDENCE,
) -> tuple[float, float]:
    """Percentile bootstrap interval of the mean, resampling questions with replacement."""
    data = np.asarray(values, dtype=float)
    if data.size == 0:
        raise ValueError("no values to bootstrap")
    rng = np.random.default_rng(seed)
    means = data[rng.integers(0, data.size, size=(resamples, data.size))].mean(axis=1)
    tail = (1 - confidence) / 2 * 100
    low, high = np.percentile(means, [tail, 100 - tail])
    return float(low), float(high)


@dataclass(frozen=True)
class PairedDifference:
    metric: str
    n: int
    mean_a: float
    mean_b: float
    low: float  # interval of mean(b - a)
    high: float

    @property
    def diff(self) -> float:
        return self.mean_b - self.mean_a

    @property
    def clear(self) -> bool:
        """The interval excludes zero."""
        return self.low > 0 or self.high < 0


def paired_difference(
    a: Mapping[str, float], b: Mapping[str, float], metric: str, **bootstrap: Any
) -> PairedDifference:
    """``b - a`` over the questions both runs have, with a paired bootstrap interval."""
    ids = sorted(set(a) & set(b))
    if not ids:
        raise ValueError("the two runs share no questions")
    if set(a) != set(b):
        raise ValueError("the two runs cover different questions; compare the same split")
    diffs = [b[i] - a[i] for i in ids]
    low, high = bootstrap_ci(diffs, **bootstrap)
    return PairedDifference(
        metric=metric,
        n=len(ids),
        mean_a=float(np.mean([a[i] for i in ids])),
        mean_b=float(np.mean([b[i] for i in ids])),
        low=low,
        high=high,
    )
