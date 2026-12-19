"""The update on the real FastAPI repo, against the Qdrant server (Stage 9.6).

Needs the pinned clone (``codegraph repo clone``), its chunks file, Qdrant and a
Voyage key; texts already in the embedding cache cost nothing (0.165.2 -> 0.166.0
was cached in 9.3). Builds scratch collections and deletes them afterwards. On the
server, dense vectors must be bit-equal: no tolerance.
"""

from pathlib import Path

import pytest
from qdrant_client import QdrantClient

from codegraph.config import get_settings
from codegraph.evaluation.dataset import read_items
from codegraph.incremental import run_index_update, run_rebuild
from codegraph.ingestion.chunk import read_chunks
from codegraph.ingestion.pipeline import output_paths
from codegraph.ingestion.repo import repo_name
from codegraph.retrieval.compare import compare_collections, format_diff
from codegraph.retrieval.embeddings import VoyageEmbeddings
from codegraph.retrieval.index import IndexFingerprint, build_index, file_sha256

pytestmark = [pytest.mark.repo, pytest.mark.integration]

LIVE = "codegraph_test_update"
REFERENCE = "codegraph_test_rebuild"


def test_fastapi_0_166_0_update_equals_a_full_rebuild() -> None:
    settings = get_settings()
    repo = repo_name(settings.target_repo_url)
    base_path = output_paths(settings.chunks_dir, repo, settings.target_repo_commit)[0]
    if not base_path.exists():
        pytest.skip(f"{base_path} is missing: run 'codegraph chunk'")
    client = QdrantClient(url=settings.qdrant_url, timeout=300)
    embedder = VoyageEmbeddings.from_settings(settings)
    try:
        build_index(
            client,
            LIVE,
            read_chunks(base_path),
            embedder,
            IndexFingerprint(
                repo=repo,
                commit=settings.target_repo_commit,
                chunks_sha256=file_sha256(base_path),
                embedding_model=settings.embedding_model,
                embedding_dimension=settings.embedding_dimension,
                bm25_k1=settings.bm25_k1,
                bm25_b=settings.bm25_b,
            ),
            recreate=True,
        )
        run = run_index_update(
            settings, to_ref="0.166.0", collection=LIVE, embedder=embedder, client=client
        )
        assert run.target_commit.startswith("23f37ae")
        rebuild = run_rebuild(
            settings,
            at_ref="0.166.0",
            collection=REFERENCE,
            bm25_from=LIVE,
            embedder=embedder,
            client=client,
        )
        assert rebuild.chunks_identical and rebuild.graph_identical
        folder = f"evals/{repo}-{settings.target_repo_commit[:7]}/v1.jsonl"
        queries = [i.question for i in read_items(Path(folder)) if i.split == "dev"]
        diff = compare_collections(
            client,
            LIVE,
            REFERENCE,
            queries=queries,
            query_vectors=[embedder.embed_query(q) for q in queries],
        )
        assert diff.equal, format_diff(diff)
        assert diff.dense_bit_equal == diff.dense_vectors
    finally:
        for name in (LIVE, REFERENCE):
            if client.collection_exists(name):
                client.delete_collection(name)
        client.close()
