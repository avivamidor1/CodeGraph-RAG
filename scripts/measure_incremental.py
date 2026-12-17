"""Stage 9.7: what an incremental update saves, measured on real FastAPI releases.

    uv run python scripts/measure_incremental.py [--dry-run] [--no-trace]

Two scenarios, each in its own scratch collection (never ``QDRANT_COLLECTION``):

- **chain**: the pinned 0.165.2 index updated to 0.166.0, then 0.167.0, 0.168.0, 0.168.1;
- **jump**: the pinned 0.165.2 index updated straight to 0.168.1.

Each update runs **cold**, as on a fresh machine: its embedder has an empty cache
of its own (one per scenario), so every text it needs that the collection does not
already hold is sent to Voyage, and the time and dollars are real. Each update is
then compared with a full rebuild at the same release (``run_rebuild`` with the
update's BM25 pivot), whose embedder reads the scenario's cache first and the
project's cache second: one vector per text on both sides, so they can be equal bit
for bit (Voyage gives a slightly different vector every time, 9.1). The rebuild
sends nothing, and its time is a warm full build.

``--dry-run`` prices the first update of each scenario and stops. The results go to
``evals/<dataset>/results/incremental/measurements-9.7.json``.
"""

import argparse
import json
import sys
import time
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from qdrant_client import QdrantClient

from codegraph.config import get_settings
from codegraph.evaluation.dataset import read_items
from codegraph.incremental import run_index_update, run_rebuild
from codegraph.ingestion.chunk import read_chunks
from codegraph.ingestion.pipeline import output_paths
from codegraph.ingestion.repo import repo_name
from codegraph.retrieval.cache import BytesCache
from codegraph.retrieval.compare import compare_collections
from codegraph.retrieval.embeddings import VoyageEmbeddings
from codegraph.retrieval.index import IndexFingerprint, build_index, file_sha256, read_index_info
from codegraph.tracing import get_langfuse

SCENARIOS = {
    "chain": ["0.166.0", "0.167.0", "0.168.0", "0.168.1"],
    "jump": ["0.168.1"],
}
# Stage 3's full build, cold: 19,431 texts, 3,437,919 tokens, $0.41, about 1 min 45 s.
FULL_COLD = {"texts": 19431, "tokens": 3437919, "cost_usd": 0.41, "seconds": 105}


class LayeredCache:
    """Reads ``first``, then ``second``; writes go to ``first`` (the project cache is kept)."""

    def __init__(self, first: BytesCache, second: BytesCache) -> None:
        self.first, self.second = first, second

    def get_many(self, keys: Iterable[str]) -> dict[str, bytes]:
        keys = list(keys)
        found = self.second.get_many(keys)
        found.update(self.first.get_many(keys))
        return found

    def put_many(self, items: Mapping[str, bytes]) -> None:
        self.first.put_many(items)


def embedder(settings: Any, cache: Any, langfuse: Any) -> VoyageEmbeddings:
    out = VoyageEmbeddings.from_settings(settings, use_cache=False, langfuse=langfuse)
    out.cache = cache
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-trace", action="store_true")
    args = parser.parse_args()

    settings = get_settings()
    repo = repo_name(settings.target_repo_url)
    dataset = Path("evals") / f"{repo}-{settings.target_repo_commit[:7]}"
    out_path = dataset / "results" / "incremental" / "measurements-9.7.json"
    langfuse = None if args.no_trace or args.dry_run else get_langfuse(settings)
    client = QdrantClient(url=settings.qdrant_url, timeout=300)
    project_cache = BytesCache(settings.cache_dir / "embeddings.sqlite")
    questions = [i.question for i in read_items(dataset / "v1.jsonl") if i.split == "dev"]
    base_chunks = output_paths(settings.chunks_dir, repo, settings.target_repo_commit)[0]
    evaluation_before = read_index_info(client, settings.qdrant_collection)

    results: dict[str, Any] = {
        "stage": "9.7",
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "embedding_model": settings.embedding_model,
        "embedding_dimension": settings.embedding_dimension,
        "bm25_refresh_drift": settings.bm25_refresh_drift,
        "full_build_cold_stage3": FULL_COLD,
        "scenarios": {},
    }
    total_cost = 0.0
    for scenario, targets in SCENARIOS.items():
        live, reference = f"codegraph_m97_{scenario}", f"codegraph_m97_{scenario}_ref"
        cache_path = settings.cache_dir / "stage9" / f"cold-{scenario}.sqlite"
        cache_path.unlink(missing_ok=True)
        cold_cache = BytesCache(cache_path)
        start = time.perf_counter()
        build_index(
            client,
            live,
            read_chunks(base_chunks),
            embedder(settings, project_cache, None),
            IndexFingerprint(
                repo=repo,
                commit=settings.target_repo_commit,
                chunks_sha256=file_sha256(base_chunks),
                embedding_model=settings.embedding_model,
                embedding_dimension=settings.embedding_dimension,
                bm25_k1=settings.bm25_k1,
                bm25_b=settings.bm25_b,
            ),
            recreate=True,
        )
        steps: list[dict[str, Any]] = []
        results["scenarios"][scenario] = {
            "base_build_seconds": round(time.perf_counter() - start, 1)
        }
        for target in targets:
            cold = embedder(settings, cold_cache, langfuse)
            if args.dry_run:
                run = run_index_update(
                    settings,
                    to_ref=target,
                    collection=live,
                    dry_run=True,
                    embedder=cold,
                    client=client,
                )
                p = run.plan.summary()
                print(
                    f"{scenario} -> {target}: {p['to_embed']} texts, "
                    f"{p['tokens_to_embed']:,} tokens, ${p['cost_usd']:.4f}"
                )
                steps.append({"target": target, "plan": p})
                break
            start = time.perf_counter()
            run = run_index_update(
                settings,
                to_ref=target,
                collection=live,
                embedder=cold,
                client=client,
                langfuse=langfuse,
            )
            wall = time.perf_counter() - start
            assert run.report is not None and run.graph is not None
            shifted = sum(c.vectors == ("dense_header", "bm25_header") for c in run.plan.change)
            usage = run.report.embedding
            total_cost += usage["cost_usd"]

            warm = embedder(settings, LayeredCache(cold_cache, project_cache), None)
            start = time.perf_counter()
            rebuild = run_rebuild(
                settings,
                at_ref=target,
                collection=reference,
                bm25_from=live,
                embedder=warm,
                client=client,
            )
            rebuild_seconds = time.perf_counter() - start
            diff = compare_collections(
                client,
                live,
                reference,
                queries=questions,
                query_vectors=[warm.embed_query(q) for q in questions],
            )
            graph = run.graph.diff or {}
            step = {
                "base": run.base_commit,
                "target": target,
                "target_commit": run.target_commit,
                "files_changed": len(run.chunks.changes.changed),
                "files_removed": len(run.chunks.changes.removed),
                "renames": len(run.chunks.changes.renames),
                "rechunked": len(run.chunks.update.rechunked),
                "plan": run.plan.summary(),
                "shifted_only": shifted,
                "embedding": usage,
                "seconds": {
                    "wall": round(wall, 2),
                    "chunk": run.chunks.update.timings,
                    "index": run.report.seconds,
                    "graph": run.graph.build.stats.get("seconds", {}),
                },
                "graph_diff": {k: graph.get(k) for k in ("nodes", "edges")}
                | {"outside_changed_files": len(graph.get("edges_outside_changed_files", []))},
                "rebuild": {
                    "seconds_warm": round(rebuild_seconds, 2),
                    "sent": rebuild.report.embedding["sent"],
                    "chunks_identical": rebuild.chunks_identical,
                    "graph_identical": rebuild.graph_identical,
                },
                "compare": diff.as_dict(),
                "trace_url": run.trace_url,
            }
            steps.append(step)
            print(
                f"{scenario} -> {target}: sent {usage['sent']} texts, {usage['tokens']:,} tokens, "
                f"${usage['cost_usd']:.4f}; {wall:.1f}s "
                f"(embed {run.report.seconds['embed']:.1f}s); "
                f"rebuild warm {rebuild_seconds:.1f}s; equal {diff.equal} "
                f"(dense bit-equal {diff.dense_bit_equal}/{diff.dense_vectors}, "
                f"queries {diff.queries_checked - len(diff.queries)}/{diff.queries_checked})",
                flush=True,
            )
        results["scenarios"][scenario]["updates"] = steps
        for name in (live, reference):
            if client.collection_exists(name):
                client.delete_collection(name)

    evaluation_after = read_index_info(client, settings.qdrant_collection)
    results["evaluation_index_unchanged"] = evaluation_before == evaluation_after
    results["total_cost_usd"] = round(total_cost, 4)
    client.close()
    if langfuse is not None:
        langfuse.flush()
    if args.dry_run:
        return 0
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(
        f"total ${total_cost:.4f}; evaluation index unchanged: "
        f"{results['evaluation_index_unchanged']}; wrote {out_path}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
