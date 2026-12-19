"""Update a Qdrant index to the chunks of a newer commit, embedding only what is new.

``plan_update`` compares the collection's points (their payloads are the chunks
they were built from) with the target chunks:

- a ``chunk_id`` only in the target is **added**: a new point with all four vectors;
- a ``chunk_id`` only in the collection is **deleted**;
- a ``chunk_id`` in both is **changed** when the text behind a vector differs (the
  header text behind ``dense_header`` and ``bm25_header``, the source behind
  ``dense_source`` and ``bm25_source``; a chunk that only moved down its file has a
  new header text and the same source) or when its payload differs in more than
  ``commit``. Only those vectors are written, and the payload is overwritten.

Every point's ``commit`` is then set in one call.

**Dense vectors are reused before anything is embedded.** Each needed text is looked
up among the texts of the points already stored (by the text itself, so a function
moved to another file finds its old vector), and only texts no point covers go to
the embedder (which may still find them in its own cache; the plan reports both).
Voyage does not return the same vector twice for one text (9.1), so reusing the
stored vector is as right as embedding it again.

**BM25 keeps a stored pivot** (``BM25Stats`` in the metadata) and the corpus' own
integer totals (``bm25_current``). The plan updates the totals by the removed,
changed and added texts' token counts, then compares the new average with the
pivot's. Past ``drift_threshold`` (``BM25_REFRESH_DRIFT``, 1%), or when asked, the
pivot becomes the new totals and every point's sparse vectors are encoded with it;
otherwise only the new texts are, with the pivot. This is settled before anything
is encoded, so no point is encoded twice.

**Order and crash safety** (``apply_update``): an ``update_in_progress`` marker
holding the plan's base, target and BM25 decision is written first. Then new points
are upserted, changed vectors and payloads written, ``commit`` set everywhere,
sparse vectors refreshed if decided, and only then are removed points deleted, so
their vectors stay available to a re-run. Then the server is made to vacuum stale
vectors (``vacuum``: until then its BM25 IDF still counts them). The fingerprint,
the BM25 statistics and the marker's removal go last, in one metadata write. A
re-run after a crash finds the marker, takes the base and the BM25 decision from
it, and plans again against the points as they now are: finished work plans as
nothing to do, and texts already written are reused rather than embedded again.
"""

import hashlib
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from qdrant_client import QdrantClient, models

from codegraph.ingestion.chunk import Chunk
from codegraph.ingestion.header import embedding_text
from codegraph.retrieval.bm25 import BM25Encoder, BM25Stats, BM25Totals, tokenize
from codegraph.retrieval.embeddings import VoyageEmbeddings
from codegraph.retrieval.index import (
    DENSE_VECTORS,
    SPARSE_VECTORS,
    UPSERT_BATCH,
    IndexFingerprint,
    IndexMismatchError,
    bm25_metadata,
    bm25_totals_for,
    chunk_from_payload,
    chunk_payload,
    point_id,
    read_index_info,
    verify_index,
)
from codegraph.tracing import traced_span

DEFAULT_DRIFT_THRESHOLD = 0.01
SCROLL_BATCH = 1000
RETRIEVE_BATCH = 256
# The fingerprint fields an update may change; anything else needs a full build.
UPDATABLE_FIELDS = {"commit", "chunks_sha256"}

# header on/off -> the two vectors made from that text
VECTORS_OF_TEXT = {
    header: (DENSE_VECTORS[header], SPARSE_VECTORS[header]) for header in (True, False)
}


class UpdateError(RuntimeError):
    """The collection cannot be updated to these chunks (see the message)."""


def text_key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class StoredPoint:
    id: str
    chunk: Chunk


def read_points(client: QdrantClient, collection: str) -> dict[str, StoredPoint]:
    """Every point's chunk, by ``chunk_id`` (payloads only, no vectors)."""
    points: dict[str, StoredPoint] = {}
    offset = None
    while True:
        records, offset = client.scroll(
            collection, limit=SCROLL_BATCH, offset=offset, with_payload=True, with_vectors=False
        )
        for record in records:
            chunk = chunk_from_payload(record.payload or {})
            points[chunk.chunk_id] = StoredPoint(str(record.id), chunk)
        if offset is None:
            return points


@dataclass(frozen=True)
class PointChange:
    chunk: Chunk
    vectors: tuple[str, ...]  # named vectors to write (their text changed, or a refresh)
    payload: bool  # the payload differs in more than ``commit``


@dataclass
class UpdatePlan:
    """What an update will do, before it writes or pays for anything."""

    collection: str
    base_commit: str
    fingerprint: IndexFingerprint  # the target's
    chunks: list[Chunk]  # the target chunks
    add: list[Chunk]
    change: list[PointChange]
    delete: list[str]  # point ids
    sparse_refresh: list[Chunk]  # points written only for their sparse vectors (a refresh)
    unchanged: int  # points needing nothing but the new commit
    dense_texts: dict[str, str]  # key -> each distinct dense text the writes need
    reuse: dict[str, tuple[str, str]]  # key -> (point id, vector name) already holding it
    to_embed: list[str]  # needed texts no stored point covers
    tokens_to_embed: int
    cached: int  # of ``to_embed``, how many the embedder's cache holds
    cost_usd: float | None  # of the texts the cache does not hold, at list price
    bm25_pivot: dict[str, BM25Stats]
    bm25_current: dict[str, BM25Totals]
    drift: dict[str, float]
    refresh: bool
    refresh_reason: str | None
    resumed: bool  # a marker from an unfinished update was found

    @property
    def target_commit(self) -> str:
        return self.fingerprint.commit

    @property
    def nothing_to_do(self) -> bool:
        return (
            not (self.add or self.change or self.delete or self.sparse_refresh)
            and not self.resumed
            and self.base_commit == self.target_commit
        )

    def summary(self) -> dict[str, Any]:
        return {
            "base": self.base_commit,
            "target": self.target_commit,
            "points": len(self.chunks),
            "add": len(self.add),
            "change": len(self.change),
            "change_payload": sum(c.payload for c in self.change),
            "change_vectors": _count_vectors(self.change),
            "delete": len(self.delete),
            "sparse_refresh": len(self.sparse_refresh),
            "unchanged": self.unchanged,
            "dense_texts": len(self.dense_texts),
            "reused": len(self.reuse),
            "to_embed": len(self.to_embed),
            "to_embed_cached": self.cached,
            "tokens_to_embed": self.tokens_to_embed,
            "cost_usd": self.cost_usd,
            "drift": self.drift,
            "refresh": self.refresh,
            "refresh_reason": self.refresh_reason,
            "resumed": self.resumed,
        }


def _count_vectors(changes: Iterable[PointChange]) -> dict[str, int]:
    counts = {name: 0 for name in (*DENSE_VECTORS.values(), *SPARSE_VECTORS.values())}
    for change in changes:
        for name in change.vectors:
            counts[name] += 1
    return counts


def plan_update(
    client: QdrantClient,
    collection: str,
    chunks: Sequence[Chunk],
    fingerprint: IndexFingerprint,
    embedder: VoyageEmbeddings,
    *,
    drift_threshold: float = DEFAULT_DRIFT_THRESHOLD,
    refresh_bm25: bool = False,
) -> UpdatePlan:
    """Plan updating ``collection`` to ``chunks`` (the target commit's, in file order)."""
    info = read_index_info(client, collection)
    if info is None or info.fingerprint is None:
        raise UpdateError(f"no usable index in {collection!r}: build one with 'codegraph index'")
    if embedder.model != fingerprint.embedding_model:
        raise ValueError("the embedder's model differs from the fingerprint's")
    old = info.fingerprint.model_dump(exclude=UPDATABLE_FIELDS)
    new = fingerprint.model_dump(exclude=UPDATABLE_FIELDS)
    if old != new:
        changed = sorted(k for k in old if old[k] != new.get(k))
        raise IndexMismatchError(
            f"{collection!r} differs from the target in {changed}: rebuild it with --recreate"
        )
    marker = info.update_in_progress
    if marker and marker.get("to") != fingerprint.commit:
        raise UpdateError(
            f"{collection!r} has an unfinished update to {marker.get('to')}, "
            f"not {fingerprint.commit}: finish that one first, or rebuild with --recreate"
        )

    stored = read_points(client, collection)
    target = {c.chunk_id: c for c in chunks}
    if len(target) != len(chunks):
        raise UpdateError("the target chunks repeat a chunk_id")

    # --- the BM25 decision (taken once, and kept in the marker for a re-run) ---
    if marker:
        base_commit = marker["from"]
        pivot = {n: BM25Stats.model_validate(s) for n, s in marker["bm25_pivot"].items()}
        current = {n: BM25Totals.model_validate(t) for n, t in marker["bm25_current"].items()}
        refresh = bool(marker["refresh"])
        reason = marker.get("refresh_reason")
        drift = dict(marker.get("drift", {}))
    else:
        base_commit = info.fingerprint.commit
        base_current = info.bm25_current or bm25_totals_for([p.chunk for p in stored.values()])
        current = _new_totals(base_current, stored, target)
        pivot = {
            name: _exact_pivot(stats, base_current[name], info.bm25_current is None)
            for name, stats in info.bm25.items()
        }
        drift = {name: abs(current[name].average / pivot[name].average - 1) for name in pivot}
        over = sorted(name for name, d in drift.items() if d > drift_threshold)
        refresh = refresh_bm25 or bool(over)
        reason = (
            "--refresh-bm25"
            if refresh_bm25
            else (f"drift over {drift_threshold:.2%} in {over}" if over else None)
        )
        if refresh:
            pivot = {
                name: BM25Stats.from_totals(totals, fingerprint.bm25_k1, fingerprint.bm25_b)
                for name, totals in current.items()
            }

    # --- points ---
    add: list[Chunk] = []
    change: list[PointChange] = []
    sparse_refresh: list[Chunk] = []
    unchanged = 0
    all_sparse = tuple(SPARSE_VECTORS.values())
    for chunk_id, chunk in target.items():
        point = stored.get(chunk_id)
        if point is None:
            add.append(chunk)
            continue
        vectors: list[str] = []
        for header, names in VECTORS_OF_TEXT.items():
            if embedding_text(point.chunk, header) != embedding_text(chunk, header):
                vectors.extend(names)
        if refresh:  # on a re-run too: rewriting a point already refreshed is harmless
            vectors.extend(n for n in all_sparse if n not in vectors)
        payload = point.chunk.model_dump(exclude={"commit"}) != chunk.model_dump(exclude={"commit"})
        if payload or any(n in DENSE_VECTORS.values() for n in vectors):
            change.append(PointChange(chunk, _ordered(vectors), payload))
        elif vectors:
            sparse_refresh.append(chunk)
        else:
            unchanged += 1
    delete = sorted(p.id for cid, p in stored.items() if cid not in target)

    # --- dense texts: reuse what is stored, embed the rest ---
    needed: dict[str, str] = {}
    for chunk in add:
        for header in (True, False):
            text = embedding_text(chunk, header)
            needed.setdefault(text_key(text), text)
    for item in change:
        for header in (True, False):
            if DENSE_VECTORS[header] in item.vectors:
                text = embedding_text(item.chunk, header)
                needed.setdefault(text_key(text), text)
    holders: dict[str, tuple[str, str]] = {}
    for point in stored.values():
        for header in (True, False):
            key = text_key(embedding_text(point.chunk, header))
            if key in needed:
                holders.setdefault(key, (point.id, DENSE_VECTORS[header]))
    to_embed = [text for key, text in needed.items() if key not in holders]
    cache_keys = [embedder.key(text, "document") for text in to_embed]
    in_cache = set(embedder.cache.get_many(cache_keys)) if embedder.cache is not None else set()
    to_send = [t for k, t in zip(cache_keys, to_embed, strict=True) if k not in in_cache]
    tokens = sum(embedder.count_tokens(to_embed)) if to_embed else 0
    send_tokens = sum(embedder.count_tokens(to_send)) if to_send else 0
    return UpdatePlan(
        collection=collection,
        base_commit=base_commit,
        fingerprint=fingerprint,
        chunks=list(chunks),
        add=add,
        change=change,
        delete=delete,
        sparse_refresh=sparse_refresh,
        unchanged=unchanged,
        dense_texts=needed,
        reuse=holders,
        to_embed=to_embed,
        tokens_to_embed=tokens,
        cached=len(to_embed) - len(to_send),
        cost_usd=embedder.cost(send_tokens),
        bm25_pivot=pivot,
        bm25_current=current,
        drift=drift,
        refresh=refresh,
        refresh_reason=reason,
        resumed=marker is not None,
    )


def _ordered(names: Iterable[str]) -> tuple[str, ...]:
    order = [*DENSE_VECTORS.values(), *SPARSE_VECTORS.values()]
    return tuple(sorted(set(names), key=order.index))


def _exact_pivot(stats: BM25Stats, base: BM25Totals, legacy: bool) -> BM25Stats:
    """The stored pivot with its integer total; a pre-Stage 9 index gets it from its points.

    A pre-Stage 9 index was encoded with the average of exactly these points' texts, and
    ``average_length`` computes it the same way, so the derived pivot is bit-for-bit the
    one it was built with (the stored float may have lost its last digit).
    """
    if stats.total_length is not None:
        return stats
    if not legacy:
        raise UpdateError("the BM25 pivot has no total, but the index has current totals")
    return BM25Stats.from_totals(base, stats.k1, stats.b)


def _new_totals(
    base: dict[str, BM25Totals], stored: dict[str, StoredPoint], target: dict[str, Chunk]
) -> dict[str, BM25Totals]:
    """The base totals, minus the texts that go and plus the texts that come."""
    out = {}
    for header, name in SPARSE_VECTORS.items():
        count, total = base[name].doc_count, base[name].total_length
        for chunk_id, point in stored.items():
            new = target.get(chunk_id)
            old_text = embedding_text(point.chunk, header)
            if new is None:
                count -= 1
                total -= len(tokenize(old_text))
            elif embedding_text(new, header) != old_text:
                total += len(tokenize(embedding_text(new, header))) - len(tokenize(old_text))
        for chunk_id, chunk in target.items():
            if chunk_id not in stored:
                count += 1
                total += len(tokenize(embedding_text(chunk, header)))
        out[name] = BM25Totals(doc_count=count, total_length=total)
    return out


@dataclass
class UpdateReport:
    collection: str
    plan: dict[str, Any]
    points: int
    embedding: dict[str, Any]
    reused: int
    seconds: dict[str, float] = field(default_factory=dict)
    checked_ids: list[str] = field(default_factory=list)


def apply_update(
    client: QdrantClient,
    plan: UpdatePlan,
    embedder: VoyageEmbeddings,
    *,
    langfuse: Any = None,
    progress: Callable[[str, int, int], None] | None = None,
) -> UpdateReport:
    """Carry out a plan in the crash-safe order (see the module docstring)."""
    collection = plan.collection
    seconds: dict[str, float] = {}
    usage_before = embedder.usage.as_dict()
    with traced_span(
        langfuse, "index-update", input={"collection": collection, **plan.summary()}
    ) as root:
        with _step(langfuse, seconds, "marker"):
            client.update_collection(collection, metadata={"update_in_progress": _marker(plan)})

        with _step(langfuse, seconds, "embed") as span:
            vectors = _dense_vectors(client, plan, embedder)
            span.update(output={"reused": len(plan.reuse), "embedded": len(plan.to_embed)})

        encoders = {name: BM25Encoder(stats) for name, stats in plan.bm25_pivot.items()}

        with _step(langfuse, seconds, "upsert") as span:
            for start in range(0, len(plan.add), UPSERT_BATCH):
                batch = plan.add[start : start + UPSERT_BATCH]
                client.upsert(collection, [_point(c, vectors, encoders) for c in batch], wait=True)
                _report(progress, "upsert", start + len(batch), len(plan.add))
            span.update(output={"points": len(plan.add)})

        with _step(langfuse, seconds, "change") as span:
            operations: list[Any] = []
            for item in plan.change:
                point = point_id(item.chunk.chunk_id)
                if item.vectors:
                    named = _vectors(item.chunk, item.vectors, vectors, encoders)
                    operations.append(
                        models.UpdateVectorsOperation(
                            update_vectors=models.UpdateVectors(
                                points=[models.PointVectors(id=point, vector=named)]
                            )
                        )
                    )
                if item.payload:
                    operations.append(
                        models.OverwritePayloadOperation(
                            overwrite_payload=models.SetPayload(
                                payload=chunk_payload(item.chunk), points=[point]
                            )
                        )
                    )
            for start in range(0, len(operations), UPSERT_BATCH):
                client.batch_update_points(
                    collection, operations[start : start + UPSERT_BATCH], wait=True
                )
                _report(progress, "change", start + UPSERT_BATCH, len(operations))
            span.update(output={"points": len(plan.change), "operations": len(operations)})

        with _step(langfuse, seconds, "commit"):
            client.set_payload(
                collection,
                {"commit": plan.target_commit},
                points=models.Filter(must=[]),
                wait=True,
            )

        with _step(langfuse, seconds, "bm25-refresh") as span:
            sparse = tuple(SPARSE_VECTORS.values())
            for start in range(0, len(plan.sparse_refresh), UPSERT_BATCH):
                batch = plan.sparse_refresh[start : start + UPSERT_BATCH]
                client.update_vectors(
                    collection,
                    [
                        models.PointVectors(
                            id=point_id(c.chunk_id), vector=_vectors(c, sparse, {}, encoders)
                        )
                        for c in batch
                    ],
                    wait=True,
                )
                _report(progress, "bm25-refresh", start + len(batch), len(plan.sparse_refresh))
            span.update(output={"points": len(plan.sparse_refresh), "refresh": plan.refresh})

        with _step(langfuse, seconds, "delete") as span:
            if plan.delete:
                client.delete(collection, models.PointIdsList(points=list(plan.delete)), wait=True)
            span.update(output={"points": len(plan.delete)})

        with _step(langfuse, seconds, "vacuum") as span:
            span.update(output=vacuum(client, collection))

        with _step(langfuse, seconds, "metadata"):
            client.update_collection(
                collection,
                metadata={
                    "fingerprint": plan.fingerprint.model_dump(),
                    **bm25_metadata(plan.bm25_pivot, plan.bm25_current),
                    "update_in_progress": None,
                },
            )

        with _step(langfuse, seconds, "verify"):
            points = client.count(collection, exact=True).count
            checked = verify_index(client, collection, plan.chunks, points)

        usage = embedder.usage.as_dict()
        embedding = {k: usage[k] - usage_before.get(k, 0) for k in usage}
        report = UpdateReport(
            collection=collection,
            plan=plan.summary(),
            points=points,
            embedding=embedding,
            reused=len(plan.reuse),
            seconds={k: round(v, 3) for k, v in seconds.items()},
            checked_ids=checked,
        )
        root.update(output={"points": points, "embedding": embedding, "seconds": report.seconds})
    return report


VACUUM_DELETED_THRESHOLD = 1e-4  # the smallest share of stale vectors that triggers a rebuild
VACUUM_MIN_VECTORS = 100  # Qdrant's minimum for vacuum_min_vector_number
VACUUM_TIMEOUT_S = 600.0


def vacuum(client: QdrantClient, collection: str, *, poll_s: float = 0.5) -> dict[str, Any]:
    """Make Qdrant rebuild the segments that hold stale vectors, then restore its settings.

    Qdrant computes BM25's IDF over every vector a segment holds, including vectors
    deleted or overwritten but not yet vacuumed, which by default waits until 20% of
    a segment is stale. On 0.165.2 -> 0.166.0 that shifted BM25 scores by about 0.06%
    and changed the top 50 of 40 of 40 dev searches against a full build (9.6); after
    this step they agree. Local mode has no optimizer, so there it does nothing.
    """
    from qdrant_client.local.qdrant_local import QdrantLocal

    if isinstance(getattr(client, "_client", None), QdrantLocal):
        return {"vacuumed": False, "reason": "local mode"}
    config = client.get_collection(collection).config.optimizer_config
    before = (config.deleted_threshold, config.vacuum_min_vector_number)
    start = time.perf_counter()
    client.update_collection(
        collection,
        optimizers_config=models.OptimizersConfigDiff(
            deleted_threshold=VACUUM_DELETED_THRESHOLD,
            vacuum_min_vector_number=VACUUM_MIN_VECTORS,
        ),
    )
    try:
        green = 0
        while green < 2:  # twice in a row: the optimizer may not have started at the first look
            if time.perf_counter() - start > VACUUM_TIMEOUT_S:
                raise UpdateError(
                    f"{collection!r} was not optimized within {VACUUM_TIMEOUT_S:.0f}s"
                )
            time.sleep(poll_s)
            status = client.get_collection(collection).status
            green = green + 1 if status == models.CollectionStatus.GREEN else 0
    finally:
        client.update_collection(
            collection,
            optimizers_config=models.OptimizersConfigDiff(
                deleted_threshold=before[0], vacuum_min_vector_number=before[1]
            ),
        )
    info = client.get_collection(collection)
    return {
        "vacuumed": True,
        "seconds": round(time.perf_counter() - start, 2),
        "indexed_vectors": info.indexed_vectors_count,
        "segments": info.segments_count,
    }


def _marker(plan: UpdatePlan) -> dict[str, Any]:
    return {
        "from": plan.base_commit,
        "to": plan.target_commit,
        "started": datetime.now(UTC).isoformat(timespec="seconds"),
        "bm25_pivot": {n: s.model_dump() for n, s in plan.bm25_pivot.items()},
        "bm25_current": {n: t.model_dump() for n, t in plan.bm25_current.items()},
        "refresh": plan.refresh,
        "refresh_reason": plan.refresh_reason,
        "drift": plan.drift,
    }


def _dense_vectors(
    client: QdrantClient, plan: UpdatePlan, embedder: VoyageEmbeddings
) -> dict[str, list[float]]:
    """key -> vector for every dense text the plan writes."""
    out: dict[str, list[float]] = {}
    wanted: dict[str, dict[str, str]] = {}  # point id -> vector name -> key
    for key, (pid, name) in plan.reuse.items():
        wanted.setdefault(pid, {})[name] = key
    ids = sorted(wanted)
    for start in range(0, len(ids), RETRIEVE_BATCH):
        batch = ids[start : start + RETRIEVE_BATCH]
        names = sorted({n for pid in batch for n in wanted[pid]})
        for record in client.retrieve(
            plan.collection, batch, with_payload=False, with_vectors=names
        ):
            stored = record.vector if isinstance(record.vector, dict) else {}
            for name, key in wanted[str(record.id)].items():
                vector = stored.get(name)
                if not isinstance(vector, list):
                    raise UpdateError(f"point {record.id} has no {name!r} vector to reuse")
                out[key] = [float(x) for x in vector]
    missing = [key for key in plan.reuse if key not in out]
    if missing:
        raise UpdateError(f"{len(missing)} stored vectors to reuse were not found")
    if plan.to_embed:
        embedded = embedder.embed_documents(plan.to_embed)
        for text, vector in zip(plan.to_embed, embedded, strict=True):
            out[text_key(text)] = vector
    return out


def _vectors(
    chunk: Chunk,
    names: Iterable[str],
    dense: dict[str, list[float]],
    encoders: dict[str, BM25Encoder],
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for header, (dense_name, sparse_name) in VECTORS_OF_TEXT.items():
        text = embedding_text(chunk, header)
        if dense_name in names:
            out[dense_name] = dense[text_key(text)]
        if sparse_name in names:
            out[sparse_name] = encoders[sparse_name].encode_document(text)
    return out


def _point(
    chunk: Chunk, dense: dict[str, list[float]], encoders: dict[str, BM25Encoder]
) -> models.PointStruct:
    names = (*DENSE_VECTORS.values(), *SPARSE_VECTORS.values())
    return models.PointStruct(
        id=point_id(chunk.chunk_id),
        vector=_vectors(chunk, names, dense, encoders),
        payload=chunk_payload(chunk),
    )


def _report(
    progress: Callable[[str, int, int], None] | None, step: str, done: int, total: int
) -> None:
    if progress is not None and total:
        progress(step, min(done, total), total)


class _step:
    """A timed Langfuse span for one step of the update."""

    def __init__(self, langfuse: Any, seconds: dict[str, float], name: str) -> None:
        self.langfuse, self.seconds, self.name = langfuse, seconds, name

    def __enter__(self) -> Any:
        self.start = time.perf_counter()
        self.context = traced_span(self.langfuse, f"index-update.{self.name}")
        return self.context.__enter__()

    def __exit__(self, *exc: object) -> None:
        self.seconds[self.name] = time.perf_counter() - self.start
        self.context.__exit__(*exc)  # type: ignore[arg-type]
