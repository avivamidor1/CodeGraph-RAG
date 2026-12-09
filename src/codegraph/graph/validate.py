"""Edge precision: a stratified sample of 50 edges, labeled by hand.

The plan was fixed before any edge was drawn (see the Stage 4 file):

- **Strata** by edge type and, for CALLS, confidence: CALLS high 10, medium 10,
  low 10; INHERITS 5; IMPORTS 5; REFERENCES 10. CONTAINS is left out (a test
  checks all of it against the chunker).
- **Within a stratum**, half the edges (rounded up) come from library code and the
  rest from tests and examples; a group with too few edges gives all it has and
  the other group makes up the rest. A stratum with too few edges in all gives
  all it has, and the shortfall goes to CALLS medium.
- Drawn with ``SAMPLE_SEED`` from edges sorted by (source, target, type).
- **An edge is correct** when every one of its sites really reaches that target
  for an instance of the enclosing class (an override in a subclass does not make
  it wrong); partly right counts as wrong. An edge with more than
  ``MAX_SITES_CHECKED`` sites is judged on that many sites, drawn with the seed.

Each sub-stratum (type, confidence, library or not) is estimated on its own;
a stratum's and the whole graph's precision are weighted by edge counts, so
oversampling library code does not bias them. Sub-strata get Wilson 95%
intervals; a weighted figure gets the weighted sums of its sub-strata's Wilson
bounds, a conservative range (a bootstrap collapses to a point when every edge
in a sub-stratum of five is correct).
"""

import json
import math
import random
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from codegraph.graph.schema import Edge
from codegraph.graph.store import NetworkXGraphStore

SAMPLE_SEED = 4
MAX_SITES_CHECKED = 10
LABELS = ("correct", "wrong")
# (type, confidence or "*"), in drawing order; the shortfall of any goes to CALLS medium
ALLOCATION: dict[tuple[str, str], int] = {
    ("CALLS", "high"): 10,
    ("CALLS", "medium"): 10,
    ("CALLS", "low"): 10,
    ("INHERITS", "*"): 5,
    ("IMPORTS", "*"): 5,
    ("REFERENCES", "*"): 10,
}
OVERFLOW = ("CALLS", "medium")
GROUPS = ("library", "other")


def stratum_of(edge: Edge) -> tuple[str, str]:
    return (edge.type, edge.confidence if edge.type == "CALLS" else "*")


def stratum_name(stratum: tuple[str, str]) -> str:
    edge_type, confidence = stratum
    return edge_type if confidence == "*" else f"{edge_type}/{confidence}"


def populations(store: NetworkXGraphStore) -> dict[tuple[str, str, str], list[Edge]]:
    """Edges by (type, confidence, group), each list sorted."""
    found: dict[tuple[str, str, str], list[Edge]] = defaultdict(list)
    for edge in store.edges():
        if edge.type == "CONTAINS":
            continue
        source = store.node(edge.source)
        group = "library" if source is not None and source.source_kind == "library" else "other"
        found[(*stratum_of(edge), group)].append(edge)
    return found


def allocate(sizes: dict[tuple[str, str, str], int]) -> dict[tuple[str, str, str], int]:
    """How many edges to draw from each sub-stratum, by the rules above."""
    plan: dict[tuple[str, str, str], int] = {}
    shortfall = 0

    def split(stratum: tuple[str, str], wanted: int) -> int:
        library, other = sizes.get((*stratum, "library"), 0), sizes.get((*stratum, "other"), 0)
        take_library = min(library, math.ceil(wanted / 2))
        take_other = min(other, wanted - take_library)
        take_library = min(library, wanted - take_other)  # the other group makes up the rest
        plan[(*stratum, "library")] = plan.get((*stratum, "library"), 0) + take_library
        plan[(*stratum, "other")] = plan.get((*stratum, "other"), 0) + take_other
        return wanted - take_library - take_other

    for stratum, wanted in ALLOCATION.items():
        if stratum != OVERFLOW:
            shortfall += split(stratum, wanted)
    left = split(OVERFLOW, ALLOCATION[OVERFLOW] + shortfall)
    if left:
        raise ValueError(f"the graph is too small for the sample: {left} edges short")
    return plan


def draw_sample(
    store: NetworkXGraphStore, repo_root: Path, seed: int = SAMPLE_SEED
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The sample's records (unlabeled) and its metadata."""
    found = populations(store)
    sizes = {key: len(edges) for key, edges in found.items()}
    plan = allocate(sizes)
    rng = random.Random(seed)
    reader = _Lines(repo_root)
    records: list[dict[str, Any]] = []
    for stratum in ALLOCATION:
        for group in GROUPS:
            key = (*stratum, group)
            chosen = rng.sample(found.get(key, []), plan.get(key, 0))
            for edge in sorted(chosen, key=lambda e: (e.source, e.target)):
                records.append(_record(store, edge, group, reader, rng, len(records) + 1))
    meta = {
        "seed": seed,
        "max_sites_checked": MAX_SITES_CHECKED,
        "allocation": {f"{stratum_name(k[:2])}/{k[2]}": n for k, n in sorted(plan.items()) if n},
        "populations": {f"{stratum_name(k[:2])}/{k[2]}": n for k, n in sorted(sizes.items())},
        "fingerprint": store.fingerprint.model_dump(),
    }
    return records, meta


def _record(
    store: NetworkXGraphStore,
    edge: Edge,
    group: str,
    reader: "_Lines",
    rng: random.Random,
    number: int,
) -> dict[str, Any]:
    source, target = store.node(edge.source), store.node(edge.target)
    assert source is not None and target is not None
    sites = list(edge.sites)
    if len(sites) > MAX_SITES_CHECKED:
        sites = sorted(rng.sample(sites, MAX_SITES_CHECKED), key=lambda s: s.line)
    return {
        "id": f"E{number:02d}",
        "stratum": stratum_name(stratum_of(edge)),
        "group": group,
        "type": edge.type,
        "source": edge.source,
        "target": edge.target,
        "confidence": edge.confidence,
        "source_location": source.location,
        "target_location": target.location or f"external ({target.package})",
        "target_first_line": reader.line(target.file_path, target.start_line),
        "sites_total": len(edge.sites),
        "sites": [
            {
                **site.model_dump(mode="json", exclude_none=True),
                "text": reader.line(source.file_path, site.line),
            }
            for site in sites
        ],
        "label": None,
        "note": "",
    }


def write_sample(path: Path, records: Sequence[dict[str, Any]], meta: dict[str, Any]) -> None:
    """Write the sample; refuses to overwrite one, so labels are never lost."""
    meta_path = meta_path_for(path)
    if path.exists() or meta_path.exists():
        raise FileExistsError(f"{path} exists; a new sample needs a new version")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8"
    )
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")


def meta_path_for(path: Path) -> Path:
    return path.with_name(path.name.removesuffix(".jsonl") + ".meta.json")


def read_sample(path: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    meta = json.loads(meta_path_for(path).read_text(encoding="utf-8"))
    return records, meta


# --- re-scoring against a newer graph ----------------------------------------------


def rescore(
    records: Sequence[dict[str, Any]], meta: dict[str, Any], store: NetworkXGraphStore
) -> tuple[list[dict[str, Any]], dict[str, Any], list[str]]:
    """The sample as it stands against ``store``: (records, meta, dropped IDs).

    A sampled edge the graph no longer has is dropped: when a builder change only
    removes edges, the rest is still a random sample of what remains. Edge counts
    come from ``store``. An edge whose sites or stratum changed needs a new label,
    so it raises.
    """
    kept, dropped, changed = [], [], []
    for record in records:
        edge = next(
            (
                e
                for e in store.out_edges(record["source"], [record["type"]])
                if e.target == record["target"]
            ),
            None,
        )
        if edge is None:
            dropped.append(record["id"])
            continue
        sampled = [{k: v for k, v in s.items() if k != "text"} for s in record["sites"]]
        current = [s.model_dump(mode="json", exclude_none=True) for s in edge.sites]
        if stratum_name(stratum_of(edge)) != record["stratum"] or any(
            s not in current for s in sampled
        ):
            changed.append(record["id"])
        kept.append(record)
    if changed:
        raise ValueError(f"these sampled edges changed and need new labels: {', '.join(changed)}")
    sizes = {key: len(edges) for key, edges in populations(store).items()}
    new_meta = {
        **meta,
        "populations": {f"{stratum_name(k[:2])}/{k[2]}": n for k, n in sorted(sizes.items())},
        "rescored_against": store.fingerprint.model_dump(),
        "dropped": dropped,
    }
    return kept, new_meta, dropped


# --- precision -------------------------------------------------------------------


@dataclass(frozen=True)
class Estimate:
    correct: int
    n: int
    precision: float
    low: float
    high: float


def wilson(correct: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a proportion."""
    if n == 0:
        return 0.0, 1.0
    p = correct / n
    denominator = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denominator
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denominator
    return max(0.0, centre - margin), min(1.0, centre + margin)


def precision_report(records: Sequence[dict[str, Any]], meta: dict[str, Any]) -> dict[str, Any]:
    """Per sub-stratum (Wilson), per stratum and overall (weighted by edge counts)."""
    unlabeled = [r["id"] for r in records if r.get("label") not in LABELS]
    if unlabeled:
        raise ValueError(f"{len(unlabeled)} edges have no label: {', '.join(unlabeled[:10])}")
    labels: dict[str, list[int]] = defaultdict(list)
    for record in records:
        labels[f"{record['stratum']}/{record['group']}"].append(int(record["label"] == "correct"))
    sizes: dict[str, int] = meta["populations"]
    sub = {}
    for key, values in sorted(labels.items()):
        low, high = wilson(sum(values), len(values))
        sub[key] = Estimate(sum(values), len(values), sum(values) / len(values), low, high)

    def weighted(keys: list[str]) -> Estimate:
        # A conservative range: the weighted sums of the sub-strata's Wilson bounds. A
        # bootstrap would claim 100-100 for sub-strata whose five edges are all correct.
        sampled = [k for k in keys if k in labels]
        total = sum(sizes[k] for k in sampled)
        weights = {k: sizes[k] / total for k in sampled}
        return Estimate(
            correct=sum(sum(labels[k]) for k in sampled),
            n=sum(len(labels[k]) for k in sampled),
            precision=sum(w * sub[k].precision for k, w in weights.items()),
            low=sum(w * sub[k].low for k, w in weights.items()),
            high=sum(w * sub[k].high for k, w in weights.items()),
        )

    strata = sorted({k.rsplit("/", 1)[0] for k in labels})
    types = sorted({k.split("/", 1)[0] for k in labels})
    report = {
        "sub_strata": {k: vars(v) | {"population": sizes[k]} for k, v in sub.items()},
        "strata": {
            s: vars(weighted([k for k in labels if k.rsplit("/", 1)[0] == s])) for s in strata
        },
        "types": {t: vars(weighted([k for k in labels if k.split("/", 1)[0] == t])) for t in types},
        "overall": vars(weighted(list(labels))),
        "wrong": [
            {
                "id": r["id"],
                "stratum": r["stratum"],
                "edge": f"{r['source']} -> {r['target']}",
                "rules": sorted({s["rule"] for s in r["sites"]}),
                "note": r["note"],
            }
            for r in records
            if r["label"] == "wrong"
        ],
    }
    return report


def format_precision(report: dict[str, Any]) -> str:
    """Markdown tables of the report."""

    def percent(value: float, all_correct: bool) -> str:
        # never print 100.0 for a figure that is not: 99.97 shows as 99.9
        text = f"{100 * value:.1f}"
        return "99.9" if text == "100.0" and not all_correct else text

    def row(name: str, e: dict[str, Any], population: str = "") -> str:
        point = percent(e["precision"], e["correct"] == e["n"])
        return (
            f"| {name} | {e['correct']}/{e['n']} | {point} | "
            f"{100 * e['low']:.1f} to {100 * e['high']:.1f} |{population}"
        )

    lines = [
        "| Sub-stratum | Correct | Precision % | Wilson 95% | Edges in the graph |",
        "|---|---|---|---|---|",
    ]
    for key, e in report["sub_strata"].items():
        lines.append(row(key, e, f" {e['population']:,} |"))
    lines += [
        "",
        "| Weighted by edge counts | Correct | Precision % | Weighted Wilson bounds |",
        "|---|---|---|---|",
    ]
    for key, e in report["strata"].items():
        lines.append(row(key, e))
    for key, e in report["types"].items():
        if key == "CALLS":
            lines.append(row("CALLS (all levels)", e))
    lines.append(row("**All sampled edge types**", report["overall"]))
    if report["wrong"]:
        lines += ["", "Wrong edges:"]
        for w in report["wrong"]:
            lines.append(
                f"- {w['id']} ({w['stratum']}, {', '.join(w['rules'])}): {w['edge']}. {w['note']}"
            )
    return "\n".join(lines)


class _Lines:
    def __init__(self, repo_root: Path) -> None:
        self.repo_root = repo_root
        self._files: dict[str, list[str]] = {}

    def line(self, file_path: str | None, line: int | None) -> str | None:
        if file_path is None or line is None:
            return None
        if file_path not in self._files:
            path = self.repo_root / file_path
            self._files[file_path] = (
                path.read_text(encoding="utf-8").splitlines() if path.exists() else []
            )
        lines = self._files[file_path]
        return lines[line - 1].strip() if 0 < line <= len(lines) else None
