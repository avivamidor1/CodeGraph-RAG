"""``codegraph index --update`` end to end (Stage 9.5), with no services.

The fixture repo of ``test_ingestion_update`` plays the upstream (a ``file://``
remote with a tag per commit); the pinned clone, the worktrees, the chunks and the
graph go to a temporary data folder; Qdrant runs in local mode and the embedder is
a deterministic fake.
"""

import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from qdrant_client import QdrantClient

from codegraph.cli import build_parser
from codegraph.config import Settings
from codegraph.graph.store import graph_paths
from codegraph.incremental import format_rebuild, format_run, run_index_update, run_rebuild
from codegraph.ingestion.chunk import read_chunks
from codegraph.ingestion.pipeline import run_chunking
from codegraph.ingestion.repo import ensure_repo, head_commit, worktree_path
from codegraph.retrieval.embeddings import VoyageEmbeddings
from codegraph.retrieval.index import IndexFingerprint, build_index, file_sha256, read_index_info
from codegraph.retrieval.update import UpdateError
from tests.test_index_update import assert_equal_collections
from tests.test_ingestion_update import INCLUDE, MAX_TOKENS, build_history, git

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")

DIM = 256
LIVE = "live"


class HashVoyage:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def embed(self, texts: list[str], **kwargs: Any) -> SimpleNamespace:
        self.sent.extend(texts)
        vectors = []
        for text in texts:
            digest = hashlib.sha256(text.encode()).digest() * (DIM // 32)
            vectors.append([b / 255 - 0.5 for b in digest])
        return SimpleNamespace(embeddings=vectors, total_tokens=sum(len(t) for t in texts))


def make_embedder() -> tuple[VoyageEmbeddings, HashVoyage]:
    fake = HashVoyage()
    embedder = VoyageEmbeddings(
        fake,
        "voyage-code-4",
        DIM,
        cache=None,
        count_tokens=lambda texts: [len(t) for t in texts],
        price_per_mtok=0.12,
    )
    return embedder, fake


@pytest.fixture(scope="module")
def upstream(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[str]]:
    root, commits = build_history(tmp_path_factory.mktemp("upstream") / "repo")
    for i, commit in enumerate(commits):
        git(root, "tag", f"v{i}", commit)
    return root, commits


def make_settings(upstream_root: Path, commits: list[str], data: Path) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=data,
        graph_dir=data / "graph",  # GRAPH_DIR does not follow DATA_DIR: keep fixtures out of data/
        target_repo_url=f"file://{upstream_root}",
        target_repo_ref="v0",
        target_repo_commit=commits[0],
        index_include=INCLUDE,
        index_exclude=[],
        chunk_max_tokens=MAX_TOKENS,
        embedding_dimension=DIM,
        qdrant_collection="evaluation",
    )


def fingerprint(settings: Settings, commit: str, chunks_path: Path) -> IndexFingerprint:
    return IndexFingerprint(
        repo="repo",
        commit=commit,
        chunks_sha256=file_sha256(chunks_path),
        embedding_model=settings.embedding_model,
        embedding_dimension=DIM,
        bm25_k1=settings.bm25_k1,
        bm25_b=settings.bm25_b,
    )


def base_index(settings: Settings, client: QdrantClient) -> Path:
    """Clone the pinned commit, chunk it and build the index from it, as Stages 1-3 do."""
    pinned = ensure_repo(settings)
    out = run_chunking(
        pinned.path,
        repo="repo",
        commit=pinned.commit,
        include=INCLUDE,
        exclude=[],
        max_tokens=MAX_TOKENS,
        chunks_dir=settings.chunks_dir,
    )
    build_index(
        client,
        LIVE,
        read_chunks(out.chunks_path),
        make_embedder()[0],
        fingerprint(settings, pinned.commit, out.chunks_path),
    )
    return pinned.path


def full_reference(settings: Settings, client: QdrantClient, ref: str) -> None:
    """``index --rebuild --at REF --bm25-from live``: chunks, index and graph from nothing."""
    run = run_rebuild(
        settings,
        at_ref=ref,
        collection="reference",
        bm25_from=LIVE,
        embedder=make_embedder()[0],
        client=client,
    )
    assert run.chunks_identical is True and run.graph_identical is True
    assert "identical to the update's" in format_rebuild(run)


def test_an_update_by_tag_then_by_commit(upstream, tmp_path: Path) -> None:
    upstream_root, commits = upstream
    settings = make_settings(upstream_root, commits, tmp_path / "data")
    client = QdrantClient(":memory:")
    pinned = base_index(settings, client)

    embedder, fake = make_embedder()
    run = run_index_update(settings, to_ref="v3", collection=LIVE, embedder=embedder, client=client)
    assert run.base_commit == commits[0] and run.target_commit == commits[3]
    assert run.target_root == worktree_path(settings, commits[3])
    assert head_commit(pinned) == commits[0]  # the pinned clone never moves
    assert run.chunks.update.full_reason is None
    full_reference(settings, client, "v3")
    assert_equal_collections(client, LIVE, "reference")
    # No base graph existed: it was built at the pinned clone, then the diff written.
    assert graph_paths(settings.graph_dir, "repo", commits[0])[0].exists()
    assert run.graph is not None and run.graph.diff is not None
    assert {"pkg.c", "pkg.c.c"} <= set(run.graph.diff["added_nodes"])
    text = format_run(run)
    assert "-> " + commits[3][:7] in text and "graph: nodes +" in text

    # The next update starts from v3 and names its target by commit id.
    again = run_index_update(
        settings, to_ref=commits[7], collection=LIVE, embedder=embedder, client=client
    )
    assert again.base_commit == commits[3] and again.target_commit == commits[7]
    full_reference(settings, client, commits[7])
    assert_equal_collections(client, LIVE, "reference")

    # Up to date: nothing to embed, nothing to write.
    sent = len(fake.sent)
    same = run_index_update(
        settings, to_ref="v7", collection=LIVE, embedder=embedder, client=client
    )
    assert same.plan.nothing_to_do and len(fake.sent) == sent


def test_a_dry_run_writes_nothing_to_the_collection(upstream, tmp_path: Path) -> None:
    upstream_root, commits = upstream
    settings = make_settings(upstream_root, commits, tmp_path / "data")
    client = QdrantClient(":memory:")
    base_index(settings, client)
    before = read_index_info(client, LIVE)
    embedder, fake = make_embedder()
    run = run_index_update(
        settings, to_ref="v2", collection=LIVE, dry_run=True, embedder=embedder, client=client
    )
    assert run.report is None and run.graph is None and fake.sent == []
    assert run.plan.change and run.plan.to_embed
    assert read_index_info(client, LIVE) == before
    assert "dry run: nothing written" in format_run(run)


def test_the_cli_requires_a_target_and_a_named_collection(capsys) -> None:
    args = build_parser().parse_args(["index", "--update", "--to", "v1"])
    assert args.handler(args) == 2
    assert "--collection" in capsys.readouterr().err
    args = build_parser().parse_args(["index", "--update", "--collection", "x"])
    assert args.handler(args) == 2
    assert "--to" in capsys.readouterr().err
    args = build_parser().parse_args(
        ["index", "--update", "--to", "v1", "--collection", "x", "--recreate"]
    )
    assert args.handler(args) == 2
    args = build_parser().parse_args(["index", "--rebuild", "--at", "v1"])
    assert args.handler(args) == 2


def test_a_rebuild_refuses_the_evaluation_index(upstream, tmp_path: Path) -> None:
    upstream_root, commits = upstream
    settings = make_settings(upstream_root, commits, tmp_path / "data")
    with pytest.raises(UpdateError, match="evaluation index"):
        run_rebuild(settings, at_ref="v1", collection="evaluation", client=QdrantClient(":memory:"))


def test_a_relative_data_folder_puts_the_worktree_beside_the_clone(
    upstream, tmp_path: Path, monkeypatch
) -> None:
    """``DATA_DIR`` is relative by default; git runs from inside the clone."""
    upstream_root, commits = upstream
    monkeypatch.chdir(tmp_path)
    settings = make_settings(upstream_root, commits, Path("data"))
    client = QdrantClient(":memory:")
    pinned = base_index(settings, client)
    run = run_index_update(
        settings,
        to_ref="v1",
        collection=LIVE,
        dry_run=True,
        embedder=make_embedder()[0],
        client=client,
    )
    assert run.target_root == (tmp_path / "data" / "repos" / f"repo@{commits[1][:7]}")
    assert run.target_root.is_dir() and not (pinned / "data").exists()
