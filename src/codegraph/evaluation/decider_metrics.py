"""Scores for the decision layer (Stage 6.7): pure functions over a run's records.

Fixed in 6.1, before any decider ran (see the Stage 6 file's evaluation plan). A yes/no
decision is scored on its yes probability: Jev's ``Noul`` probability, or for Haiku (which
reports only a confidence that its answer is right) ``c`` for a yes and ``1 - c`` for a no.
A threshold other than 0.5 is chosen on dev only and then applied to test unchanged.
"""

import itertools
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

BUCKET_EDGES = (0.5, 0.8)  # confidence buckets: under 0.5, 0.5 to 0.8, 0.8 and over
COVERAGE_THRESHOLDS = (0.5, 0.6, 0.7, 0.8, 0.9)
THRESHOLD_GRID = tuple(round(0.05 * i, 2) for i in range(1, 20))  # 0.05 ... 0.95


def p_yes(decision: bool, probability: float | None, confidence: float) -> float:
    """The probability of yes: the backend's own, else from a confidence in the decision."""
    if probability is not None:
        return probability
    return confidence if decision else 1.0 - confidence


def mean(values: Iterable[float]) -> float | None:
    values = list(values)
    return sum(values) / len(values) if values else None


def percentile(values: Sequence[float], q: float) -> float | None:
    """Linear interpolation between closest ranks, q in [0, 100]."""
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * q / 100
    low, high = math.floor(position), math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


# --- Labels ----------------------------------------------------------------------------------


def confusion(gold: Sequence[str], predicted: Sequence[str], labels: Sequence[str]) -> dict:
    """Counts as {gold: {predicted: n}}."""
    table = {g: {p: 0 for p in labels} for g in labels}
    for g, p in zip(gold, predicted, strict=True):
        table[g][p] += 1
    return table


def per_label(gold: Sequence[str], predicted: Sequence[str], labels: Sequence[str]) -> dict:
    out = {}
    for label in labels:
        tp = sum(g == p == label for g, p in zip(gold, predicted, strict=True))
        gold_n = sum(g == label for g in gold)
        pred_n = sum(p == label for p in predicted)
        out[label] = {
            "recall": tp / gold_n if gold_n else None,
            "precision": tp / pred_n if pred_n else None,
            "gold": gold_n,
            "predicted": pred_n,
        }
    return out


def cohen_kappa(gold: Sequence[str], predicted: Sequence[str]) -> float | None:
    n = len(gold)
    if n == 0:
        return None
    labels = sorted(set(gold) | set(predicted))
    observed = sum(g == p for g, p in zip(gold, predicted, strict=True)) / n
    expected = sum((gold.count(x) / n) * (predicted.count(x) / n) for x in labels)
    if expected == 1.0:
        return 1.0 if observed == 1.0 else 0.0
    return (observed - expected) / (1 - expected)


def by_bucket(pairs: Sequence[tuple[float, bool]]) -> list[dict[str, Any]]:
    """Accuracy per confidence bucket, from (confidence, correct) pairs."""
    edges = (0.0, *BUCKET_EDGES, math.inf)
    out = []
    for low, high in itertools.pairwise(edges):
        inside = [ok for c, ok in pairs if low <= c < high]
        out.append(
            {
                "from": low,
                "to": None if high == math.inf else high,
                "n": len(inside),
                "accuracy": mean(map(float, inside)),
            }
        )
    return out


def coverage(pairs: Sequence[tuple[float, bool]]) -> list[dict[str, Any]]:
    """For each threshold: the share of decisions at or above it, and their accuracy."""
    out = []
    for t in COVERAGE_THRESHOLDS:
        kept = [ok for c, ok in pairs if c >= t]
        out.append(
            {
                "threshold": t,
                "coverage": len(kept) / len(pairs) if pairs else None,
                "accuracy": mean(map(float, kept)),
            }
        )
    return out


# --- Yes/no decisions with a threshold --------------------------------------------------------


def sufficiency_scores(sets: Sequence[Mapping[str, Any]], threshold: float) -> dict[str, Any]:
    """Accuracy and the false "sufficient" rate, on all sets and on the clean ones.

    Each set: ``gold`` (sufficient by construction), ``p`` (yes probability), ``clean``.
    """

    def scores(subset: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        insufficient = [s for s in subset if not s["gold"]]
        return {
            "n": len(subset),
            "accuracy": mean(float((s["p"] >= threshold) == s["gold"]) for s in subset),
            "false_sufficient": mean(float(s["p"] >= threshold) for s in insufficient),
            "missed_sufficient": mean(float(s["p"] < threshold) for s in subset if s["gold"]),
        }

    return {
        "threshold": threshold,
        "all": scores(sets),
        "clean": scores([s for s in sets if s["clean"]]),
    }


def grounding_scores(pairs: Sequence[Mapping[str, Any]], threshold: float) -> dict[str, Any]:
    """Each pair: ``reference`` and ``variant`` (lists of per-sentence yes probabilities),
    ``changed`` (the index of the changed sentence in the variant) and ``kind``.

    An answer is flagged when any sentence is below the threshold. Catch: the variant is
    flagged with its changed sentence among those flagged. False alarm: the reference is
    flagged. Accuracy: both answers judged right, over the 2n answers.
    """
    caught, alarms, flagged_variant = [], [], []
    per_kind: dict[str, list[float]] = {}
    for pair in pairs:
        ref_flag = any(p < threshold for p in pair["reference"])
        var_flag = any(p < threshold for p in pair["variant"])
        hit = pair["variant"][pair["changed"]] < threshold
        caught.append(float(hit))
        alarms.append(float(ref_flag))
        flagged_variant.append(float(var_flag))
        per_kind.setdefault(pair["kind"], []).append(float(hit))
    n = len(pairs)
    return {
        "threshold": threshold,
        "n": n,
        "accuracy": (sum(flagged_variant) + n - sum(alarms)) / (2 * n) if n else None,
        "catch_rate": mean(caught),
        "variant_flagged": mean(flagged_variant),
        "false_alarm": mean(alarms),
        "catch_by_kind": {k: mean(v) for k, v in sorted(per_kind.items())},
    }


def tune(score: Callable[[float], float | None]) -> float:
    """The grid threshold with the best score; ties go to the one nearest 0.5."""
    best = max(THRESHOLD_GRID, key=lambda t: ((score(t) or 0.0), -abs(t - 0.5)))
    return best


def balanced_grounding(pairs: Sequence[Mapping[str, Any]]) -> Callable[[float], float | None]:
    """What dev tunes the grounding threshold on: catch rate and 1 - false alarm, averaged."""

    def score(t: float) -> float | None:
        s = grounding_scores(pairs, t)
        if s["catch_rate"] is None:
            return None
        return (s["catch_rate"] + 1 - s["false_alarm"]) / 2

    return score
