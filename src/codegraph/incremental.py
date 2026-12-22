"""``codegraph index --update``: move an index, its chunks and its code graph to a new commit.

The steps (Stage 9; the parts are ``codegraph.ingestion.update``,
``codegraph.retrieval.update`` and ``codegraph.graph.diff``):

1. **Base.** The commit the collection was built from: its fingerprint's, or the
   ``from`` of an unfinished update's marker (which is then resumed).
2. **Target tree.** ``REF`` fetched at depth 1 into the pinned clone and checked out
   in its own worktree (``data/repos/<repo>@<commit7>``); the pinned clone never
   moves. The base commit is fetched too if the clone lacks it.
3. **Chunks.** Changed files re-chunked, the rest carried from the base's chunks
   file; written as ``<repo>-<target7>.jsonl``.
4. **Plan.** What to add, change and delete, which texts are reused or embedded, at
   what cost, and the BM25 decision. ``--dry-run`` stops here.
5. **Index.** The plan applied in the crash-safe order.
6. **Graph.** Rebuilt in full at the target and diffed with the base's graph (the
   base's graph is built first when it is missing and its chunks file is there).

The evaluation index cannot be moved by accident: the collection must be named
with ``--collection``, even when it is ``QDRANT_COLLECTION``.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from qdrant_client import QdrantClient

from codegraph.config import Settings
from codegraph.graph.build import run_graph_build
from codegraph.graph.diff import GraphUpdateOutput, run_graph_update
from codegraph.graph.store import graph_paths
from codegraph.ingestion.chunk import read_chunks
from codegraph.ingestion.pipeline import output_paths, run_chunking
from codegraph.ingestion.repo import checkout_at, ensure_repo, fetch_commit, repo_name
from codegraph.ingestion.update import ChunkUpdateOutput, run_chunk_update
from codegraph.qdrant import connect_qdrant
from codegraph.retrieval.embeddings import VoyageEmbeddings
from codegraph.retrieval.index import (
    IndexFingerprint,
    IndexReport,
    build_index,
    file_sha256,
    read_index_info,
)
from codegraph.retrieval.update import (
    UpdateError,
    UpdatePlan,
    UpdateReport,
    apply_update,
    plan_update,
)
from codegraph.tracing import traced_span


@dataclass
class IndexUpdateRun:
    collection: str
    base_commit: str
    target_commit: str
    target_root: Path
    chunks: ChunkUpdateOutput
    plan: UpdatePlan
    report: UpdateReport | None = None  # None on a dry run
    graph: GraphUpdateOutput | None = None
    trace_url: str | None = None


def run_index_update(
    settings: Settings,
    *,
    to_ref: str,
    collection: str,
    dry_run: bool = False,
    refresh_bm25: bool = False,
    embedder: VoyageEmbeddings | None = None,
    client: QdrantClient | None = None,
    langfuse: Any = None,
) -> IndexUpdateRun:
    repo = repo_name(settings.target_repo_url)
    own_client = client is None
    client = client or connect_qdrant(settings, timeout=120)
    embedder = embedder or VoyageEmbeddings.from_settings(settings, langfuse=langfuse)
    try:
        with traced_span(
            langfuse,
            "index-update-run",
            input={"collection": collection, "to": to_ref, "dry_run": dry_run},
        ) as root:
            trace_url = None
            if langfuse is not None:
                trace_url = langfuse.get_trace_url(trace_id=langfuse.get_current_trace_id())
            info = read_index_info(client, collection)
            if info is None or info.fingerprint is None:
                raise UpdateError(
                    f"no usable index in {collection!r}: build one with 'codegraph index'"
                )
            marker = info.update_in_progress
            base = marker["from"] if marker else info.fingerprint.commit

            target = checkout_at(settings, to_ref)
            fetch_commit(ensure_repo(settings).path, base)  # git diff needs the base's tree
            chunks = run_chunk_update(
                target.path,
                base_commit=base,
                repo=repo,
                include=settings.index_include,
                exclude=settings.index_exclude,
                max_tokens=settings.chunk_max_tokens,
                chunks_dir=settings.chunks_dir,
                langfuse=langfuse,
            )
            fingerprint = IndexFingerprint(
                repo=repo,
                commit=target.commit,
                chunks_sha256=file_sha256(chunks.chunks_path),
                embedding_model=settings.embedding_model,
                embedding_dimension=settings.embedding_dimension,
                bm25_k1=settings.bm25_k1,
                bm25_b=settings.bm25_b,
            )
            plan = plan_update(
                client,
                collection,
                read_chunks(chunks.chunks_path),
                fingerprint,
                embedder,
                drift_threshold=settings.bm25_refresh_drift,
                refresh_bm25=refresh_bm25,
            )
            run = IndexUpdateRun(
                collection, base, target.commit, target.path, chunks, plan, trace_url=trace_url
            )
            if dry_run:
                root.update(output={"dry_run": True, "plan": plan.summary()})
                return run
            run.report = apply_update(client, plan, embedder, langfuse=langfuse)
            run.graph = _graph(settings, repo, base, target.path, target.commit, chunks, langfuse)
            root.update(
                output={
                    "plan": plan.summary(),
                    "embedding": run.report.embedding,
                    "seconds": run.report.seconds,
                    "graph_diff": run.graph.diff_path and str(run.graph.diff_path),
                }
            )
            return run
    finally:
        if own_client:
            client.close()
        if langfuse is not None:
            langfuse.flush()


def _graph(
    settings: Settings,
    repo: str,
    base: str,
    target_root: Path,
    target: str,
    chunks: ChunkUpdateOutput,
    langfuse: Any,
) -> GraphUpdateOutput:
    common = {
        "repo": repo,
        "include": settings.index_include,
        "exclude": settings.index_exclude,
        "graph_dir": settings.graph_dir,
        "langfuse": langfuse,
    }
    base_graph = graph_paths(settings.graph_dir, repo, base)[0]
    base_chunks = output_paths(settings.chunks_dir, repo, base)[0]
    if not base_graph.exists() and base_chunks.exists() and base != target:
        base_tree = checkout_at(settings, base)
        run_graph_build(base_tree.path, commit=base, chunks_path=base_chunks, **common)
    return run_graph_update(
        target_root,
        base_commit=base,
        commit=target,
        chunks_path=chunks.chunks_path,
        changed_files=chunks.changes.touched,
        **common,
    )


def format_run(run: IndexUpdateRun) -> str:
    """The console report of an update or a dry run."""
    p = run.plan.summary()
    u = run.chunks.update
    vectors = p["change_vectors"]
    cost = "unknown" if p["cost_usd"] is None else f"${p['cost_usd']:.4f}"
    drift = ", ".join(f"{name} {d:+.3%}" for name, d in p["drift"].items())
    lines = [
        f"{run.collection}: {run.base_commit[:7]} -> {run.target_commit[:7]} ({run.target_root})",
        f"  files: {len(run.chunks.changes.changed)} changed, "
        f"{len(run.chunks.changes.removed)} removed, {len(run.chunks.changes.renames)} renamed; "
        f"{len(u.rechunked)} re-chunked, {u.carried_files} carried"
        + (f" (chunked in full: {u.full_reason})" if u.full_reason else ""),
        f"  points: {p['add']} to add, {p['change']} to change "
        f"(header {vectors['dense_header']}, source {vectors['dense_source']}, "
        f"payload {p['change_payload']}), {p['delete']} to delete, {p['unchanged']} unchanged"
        + (f", {p['sparse_refresh']} sparse-only" if p["sparse_refresh"] else ""),
        f"  dense texts: {p['dense_texts']} needed, {p['reused']} reused from the collection, "
        f"{p['to_embed']} to embed ({p['to_embed_cached']} in the cache), "
        f"{p['tokens_to_embed']:,} tokens, {cost} at list price for the uncached",
        f"  BM25: drift {drift}; "
        + (f"refresh ({p['refresh_reason']})" if p["refresh"] else "pivot kept"),
    ]
    if p["resumed"]:
        lines.append("  resuming an unfinished update")
    if run.report is None:
        lines.append("  dry run: nothing written to the collection")
    else:
        e = run.report.embedding
        steps = ", ".join(f"{k} {v:.2f}s" for k, v in run.report.seconds.items())
        lines += [
            f"  embedded: sent {e['sent']} texts in {e['requests']} requests, "
            f"{e['tokens']:,} tokens, ${e['cost_usd']:.4f}; {e['cache_hits']} from the cache",
            f"  steps: {steps}",
            f"  {run.report.points} points; checked {len(run.report.checked_ids)} read back",
        ]
    if run.graph is not None:
        if run.graph.diff is None:
            lines.append(f"  graph: built, no diff ({run.graph.reason})")
        else:
            n, ed = run.graph.diff["nodes"], run.graph.diff["edges"]
            lines.append(
                f"  graph: nodes +{n['added']} -{n['removed']} ~{n['changed']}; "
                f"edges +{ed['added']} -{ed['removed']} ~{ed['changed']}; "
                f"{len(run.graph.diff.get('edges_outside_changed_files', []))} outside the "
                f"changed files; {run.graph.diff_path}"
            )
    lines.append(f"  chunks: {run.chunks.chunks_path}")
    if run.trace_url:
        lines.append(f"  trace: {run.trace_url}")
    return "\n".join(lines)


# --- The reference an update is compared with (9.6) ----------------------------------


@dataclass
class RebuildRun:
    collection: str
    commit: str
    root: Path
    chunks_path: Path
    graph_path: Path
    report: IndexReport
    bm25_from: str | None
    chunks_identical: bool | None  # to the chunks file the update wrote, if there is one
    graph_identical: bool | None  # to the graph file the update wrote, if there is one


def run_rebuild(
    settings: Settings,
    *,
    at_ref: str,
    collection: str,
    bm25_from: str | None = None,
    embedder: VoyageEmbeddings | None = None,
    client: QdrantClient | None = None,
    langfuse: Any = None,
) -> RebuildRun:
    """A full build at ``at_ref``: chunks, index and graph from nothing, as Stages 1-4 do.

    The chunks and graph go to ``rebuild/`` folders beside the usual ones, so they can
    be compared byte for byte with what an update wrote. ``bm25_from`` encodes with
    another collection's BM25 pivot (``build_index(bm25_pivot=...)``). Refuses
    ``QDRANT_COLLECTION``: the collection is dropped and built anew.
    """
    if collection == settings.qdrant_collection:
        raise UpdateError(
            f"--rebuild drops and rebuilds {collection!r}, the evaluation index "
            "(QDRANT_COLLECTION): name another collection"
        )
    repo = repo_name(settings.target_repo_url)
    own_client = client is None
    client = client or connect_qdrant(settings, timeout=120)
    embedder = embedder or VoyageEmbeddings.from_settings(settings, langfuse=langfuse)
    try:
        pivot = None
        if bm25_from is not None:
            source = read_index_info(client, bm25_from)
            if source is None or not source.bm25:
                raise UpdateError(f"no BM25 statistics in {bm25_from!r}")
            pivot = source.bm25
        tree = checkout_at(settings, at_ref)
        chunks = run_chunking(
            tree.path,
            repo=repo,
            commit=tree.commit,
            include=settings.index_include,
            exclude=settings.index_exclude,
            max_tokens=settings.chunk_max_tokens,
            chunks_dir=settings.chunks_dir / "rebuild",
            langfuse=langfuse,
        )
        fingerprint = IndexFingerprint(
            repo=repo,
            commit=tree.commit,
            chunks_sha256=file_sha256(chunks.chunks_path),
            embedding_model=settings.embedding_model,
            embedding_dimension=settings.embedding_dimension,
            bm25_k1=settings.bm25_k1,
            bm25_b=settings.bm25_b,
        )
        report = build_index(
            client,
            collection,
            read_chunks(chunks.chunks_path),
            embedder,
            fingerprint,
            recreate=True,
            bm25_pivot=pivot,
            langfuse=langfuse,
        )
        graph = run_graph_build(
            tree.path,
            repo=repo,
            commit=tree.commit,
            include=settings.index_include,
            exclude=settings.index_exclude,
            chunks_path=chunks.chunks_path,
            graph_dir=settings.graph_dir / "rebuild",
            langfuse=langfuse,
        )
        return RebuildRun(
            collection=collection,
            commit=tree.commit,
            root=tree.path,
            chunks_path=chunks.chunks_path,
            graph_path=graph.graph_path,
            report=report,
            bm25_from=bm25_from,
            chunks_identical=_same_bytes(
                chunks.chunks_path, output_paths(settings.chunks_dir, repo, tree.commit)[0]
            ),
            graph_identical=_same_bytes(
                graph.graph_path, graph_paths(settings.graph_dir, repo, tree.commit)[0]
            ),
        )
    finally:
        if own_client:
            client.close()
        if langfuse is not None:
            langfuse.flush()


def _same_bytes(a: Path, b: Path) -> bool | None:
    if not b.exists():
        return None
    return a.read_bytes() == b.read_bytes()


def format_rebuild(run: RebuildRun) -> str:
    usage = run.report.embedding

    def same(value: bool | None) -> str:
        return {True: "identical", False: "DIFFERENT", None: "nothing to compare"}[value]

    return "\n".join(
        [
            f"{run.collection}: rebuilt in full at {run.commit[:7]} ({run.root})"
            + (f", BM25 pivot from {run.bm25_from}" if run.bm25_from else ""),
            f"  {run.report.points} points; sent {usage['sent']} texts, {usage['tokens']:,} "
            f"tokens, ${usage['cost_usd']:.4f}",
            f"  chunks: {run.chunks_path}: {same(run.chunks_identical)} to the update's",
            f"  graph: {run.graph_path}: {same(run.graph_identical)} to the update's",
        ]
    )
