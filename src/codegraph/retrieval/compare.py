"""Compare two Qdrant collections point by point (Stage 9.6).

This is the check behind "an incremental update matches a full rebuild". Two
collections are equal when:

- they hold the same point ids;
- every point's payload is equal;
- every sparse vector is equal (as an index-to-value map: Qdrant returns indices sorted);
- every dense vector is equal: bit for bit by default. ``dense_tolerance`` allows a
  difference per component, for Qdrant's local mode, which normalizes a re-written
  cosine vector again and can move it by one float32 step (9.1);
- the metadata agrees: the fingerprint, the BM25 pivot, the current BM25 totals,
  and neither carries an unfinished update's marker;
- optionally, each query gets the same top ``top_k`` from each named vector, ties
  aside (points with equal scores may come back in any order), with scores equal to
  a relative 1e-6: the same point scores in its last float32 bit differently when
  the collections split their points into segments differently (9.6).

Equality needs one vector per text on both sides: Voyage returns a slightly
different vector each time it embeds a text (9.1), so a reference build must take
its vectors from the same embedding cache the update filled.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from qdrant_client import QdrantClient, models

from codegraph.retrieval.bm25 import BM25Encoder, BM25Stats
from codegraph.retrieval.index import DENSE_VECTORS, SPARSE_VECTORS, IndexInfo, read_index_info

SCROLL_BATCH = 500
MAX_LISTED = 20


@dataclass
class CollectionDiff:
    a: str
    b: str
    points: tuple[int, int]
    only_a: list[str] = field(default_factory=list)  # chunk ids
    only_b: list[str] = field(default_factory=list)
    payloads: list[str] = field(default_factory=list)
    sparse: list[str] = field(default_factory=list)  # "chunk_id vector"
    dense: list[str] = field(default_factory=list)
    dense_vectors: int = 0
    dense_bit_equal: int = 0
    dense_max_diff: float = 0.0
    metadata: list[str] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    queries_checked: int = 0

    @property
    def equal(self) -> bool:
        return not (
            self.only_a
            or self.only_b
            or self.payloads
            or self.sparse
            or self.dense
            or self.metadata
            or self.queries
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "a": self.a,
            "b": self.b,
            "equal": self.equal,
            "points": list(self.points),
            "only_a": len(self.only_a),
            "only_b": len(self.only_b),
            "payload_diffs": len(self.payloads),
            "sparse_diffs": len(self.sparse),
            "dense_diffs": len(self.dense),
            "dense_vectors": self.dense_vectors,
            "dense_bit_equal": self.dense_bit_equal,
            "dense_max_diff": self.dense_max_diff,
            "metadata_diffs": self.metadata,
            "query_diffs": len(self.queries),
            "queries_checked": self.queries_checked,
        }


def _scroll(client: QdrantClient, collection: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    offset = None
    while True:
        records, offset = client.scroll(
            collection, limit=SCROLL_BATCH, offset=offset, with_payload=True, with_vectors=True
        )
        for record in records:
            out[str(record.id)] = record
        if offset is None:
            return out


def _sparse_map(vector: Any) -> dict[int, float]:
    return dict(zip(vector.indices, vector.values, strict=True))


def _bm25_equal(a: BM25Stats, b: BM25Stats) -> bool:
    if a.total_length is not None or b.total_length is not None:
        return a == b
    # Pre-Stage 9 statistics: the stored float may have lost its last digit (9.1).
    same = a.model_dump(exclude={"avg_length"}) == b.model_dump(exclude={"avg_length"})
    return same and abs(a.avg_length - b.avg_length) <= 1e-12 * a.avg_length


def _metadata(a: IndexInfo, b: IndexInfo) -> list[str]:
    out = []
    if a.fingerprint != b.fingerprint:
        fa = a.fingerprint.model_dump() if a.fingerprint else {}
        fb = b.fingerprint.model_dump() if b.fingerprint else {}
        out.append(
            "fingerprint: "
            + ", ".join(k for k in sorted(fa.keys() | fb.keys()) if fa.get(k) != fb.get(k))
        )
    if a.bm25.keys() != b.bm25.keys() or any(not _bm25_equal(a.bm25[n], b.bm25[n]) for n in a.bm25):
        out.append("bm25 pivot")
    if a.bm25_current != b.bm25_current:
        out.append("bm25_current")
    for name, info in (("a", a), ("b", b)):
        if info.update_in_progress:
            out.append(f"{name} carries an update_in_progress marker")
    return out


def compare_collections(
    client: QdrantClient,
    a: str,
    b: str,
    *,
    dense_tolerance: float = 0.0,
    queries: Sequence[str] = (),
    query_vectors: Sequence[list[float]] | None = None,
    top_k: int = 50,
) -> CollectionDiff:
    """Compare collections ``a`` and ``b`` (see the module docstring).

    ``queries`` are searched on each named vector of both collections; their dense
    query vectors are ``query_vectors`` (one per query, from the same embedder for
    both), and dense searches are skipped without them.
    """
    info_a, info_b = read_index_info(client, a), read_index_info(client, b)
    if info_a is None or info_b is None:
        missing = a if info_a is None else b
        raise ValueError(f"no collection named {missing!r}")
    points_a, points_b = _scroll(client, a), _scroll(client, b)
    diff = CollectionDiff(a, b, (len(points_a), len(points_b)))

    def cid(record: Any) -> str:
        return str((record.payload or {}).get("chunk_id", record.id))

    diff.only_a = sorted(cid(points_a[k]) for k in points_a.keys() - points_b.keys())
    diff.only_b = sorted(cid(points_b[k]) for k in points_b.keys() - points_a.keys())
    for key in sorted(points_a.keys() & points_b.keys()):
        ra, rb = points_a[key], points_b[key]
        name = cid(ra)
        if ra.payload != rb.payload:
            diff.payloads.append(name)
        va, vb = ra.vector or {}, rb.vector or {}
        for vector in sorted(va.keys() | vb.keys()):
            if vector not in va or vector not in vb:
                (diff.sparse if vector in SPARSE_VECTORS.values() else diff.dense).append(
                    f"{name} {vector} (missing)"
                )
            elif vector in SPARSE_VECTORS.values():
                if _sparse_map(va[vector]) != _sparse_map(vb[vector]):
                    diff.sparse.append(f"{name} {vector}")
            else:
                x = np.asarray(va[vector], dtype=np.float32)
                y = np.asarray(vb[vector], dtype=np.float32)
                diff.dense_vectors += 1
                if x.shape != y.shape:
                    diff.dense.append(f"{name} {vector} (dimension)")
                    continue
                if np.array_equal(x, y):
                    diff.dense_bit_equal += 1
                    continue
                gap = float(np.max(np.abs(x - y)))
                diff.dense_max_diff = max(diff.dense_max_diff, gap)
                if gap > dense_tolerance:
                    diff.dense.append(f"{name} {vector} ({gap:.2e})")
    diff.metadata = _metadata(info_a, info_b)
    diff.queries = _queries(client, a, b, info_a, queries, query_vectors, top_k, diff)
    return diff


def _queries(
    client: QdrantClient,
    a: str,
    b: str,
    info: IndexInfo,
    queries: Sequence[str],
    query_vectors: Sequence[list[float]] | None,
    top_k: int,
    diff: CollectionDiff,
) -> list[str]:
    out = []
    for i, query in enumerate(queries):
        searches: list[tuple[str, Any]] = []
        for name in SPARSE_VECTORS.values():
            stats = info.bm25.get(name)
            if stats is not None:
                searches.append((name, BM25Encoder(stats).encode_query(query)))
        if query_vectors is not None:
            searches += [(name, query_vectors[i]) for name in DENSE_VECTORS.values()]
        for name, vector in searches:
            ra = client.query_points(a, query=vector, using=name, limit=top_k).points
            rb = client.query_points(b, query=vector, using=name, limit=top_k).points
            diff.queries_checked += 1
            if not _same_ranking(ra, rb):
                out.append(f"{name}: {query[:60]!r}")
    return out


SCORE_TOLERANCE = 1e-6  # relative: points in other segments may sum in another order


def _close(x: float, y: float) -> bool:
    return abs(x - y) <= SCORE_TOLERANCE * max(abs(x), abs(y), 1e-12)


def _ties(points: Sequence[models.ScoredPoint]) -> list[tuple[float, set[str]]]:
    """Runs of points whose scores are equal within ``SCORE_TOLERANCE``, in rank order."""
    groups: list[tuple[float, set[str]]] = []
    for p in points:
        if groups and _close(groups[-1][0], p.score):
            groups[-1][1].add(str(p.id))
        else:
            groups.append((p.score, {str(p.id)}))
    return groups


def _same_ranking(a: Sequence[models.ScoredPoint], b: Sequence[models.ScoredPoint]) -> bool:
    """The same scores in order (within ``SCORE_TOLERANCE``) and the same points, except
    in the last tie at the cut, whose members beyond the cut may differ."""
    if len(a) != len(b) or not all(_close(x.score, y.score) for x, y in zip(a, b, strict=True)):
        return False
    ga, gb = _ties(a), _ties(b)
    if len(ga) != len(gb):
        return False
    return all(x[1] == y[1] for x, y in zip(ga[:-1], gb[:-1], strict=True))


def format_diff(diff: CollectionDiff) -> str:
    lines = [
        f"{diff.a} vs {diff.b}: {'EQUAL' if diff.equal else 'DIFFERENT'}",
        f"  points: {diff.points[0]} and {diff.points[1]}; only in {diff.a}: {len(diff.only_a)}, "
        f"only in {diff.b}: {len(diff.only_b)}",
        f"  payloads differ: {len(diff.payloads)}; sparse vectors differ: {len(diff.sparse)}",
        f"  dense vectors: {diff.dense_bit_equal} of {diff.dense_vectors} bit-equal, "
        f"max difference {diff.dense_max_diff:.2e}, {len(diff.dense)} over the tolerance",
        "  metadata: " + ("; ".join(diff.metadata) if diff.metadata else "equal"),
        f"  queries: {diff.queries_checked} searches, {len(diff.queries)} with another top list",
    ]
    for label, items in (
        (f"only in {diff.a}", diff.only_a),
        (f"only in {diff.b}", diff.only_b),
        ("payload", diff.payloads),
        ("sparse", diff.sparse),
        ("dense", diff.dense),
        ("query", diff.queries),
    ):
        for item in items[:MAX_LISTED]:
            lines.append(f"    {label}: {item}")
        if len(items) > MAX_LISTED:
            lines.append(f"    {label}: ... {len(items) - MAX_LISTED} more")
    return "\n".join(lines)
