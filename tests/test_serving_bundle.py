"""Serving bundles and the served index target (Stage 10.2), with no services.

The fixture repo of ``test_incremental`` is indexed in local Qdrant with a fake embedder
and updated to a later commit (which also builds the code graphs and the worktree), as
Stage 9's tests do. The snapshot round trip needs the Qdrant server (local mode has no
snapshots), so it is marked ``integration``.
"""

import json
import os
from pathlib import Path

import pytest
from qdrant_client import QdrantClient

from codegraph.cli import build_parser
from codegraph.config import Settings
from codegraph.graph.store import graph_paths
from codegraph.graph.tools import GraphToolkit
from codegraph.incremental import run_index_update
from codegraph.ingestion.chunk import read_chunks
from codegraph.ingestion.files import discover_files
from codegraph.ingestion.pipeline import output_paths
from codegraph.ingestion.repo import worktree_path
from codegraph.retrieval.index import UpdateInProgressError, build_index, create_collection
from codegraph.serving.bundle import (
    BundleError,
    BundleManifest,
    BundleMismatchError,
    check_index,
    load_bundle,
    open_served,
    restore_snapshot,
    write_bundle,
)
from codegraph.target import IndexTarget, ServeConfigError, serve_collection
from tests.test_incremental import LIVE, base_index, fingerprint, make_embedder, make_settings
from tests.test_ingestion_update import INCLUDE

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")


@pytest.fixture(scope="module")
def upstream(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[str]]:
    from tests.test_ingestion_update import build_history, git

    root, commits = build_history(tmp_path_factory.mktemp("upstream") / "repo")
    for i, commit in enumerate(commits):
        git(root, "tag", f"v{i}", commit)
    return root, commits


def served_at_v3(upstream, tmp_path: Path) -> tuple[Settings, QdrantClient, list[str]]:
    """``live`` built at v0, then updated to v3 (chunks, graphs and worktree on disk)."""
    upstream_root, commits = upstream
    settings = make_settings(upstream_root, commits, tmp_path / "data")
    client = QdrantClient(":memory:")
    base_index(settings, client)
    run_index_update(
        settings, to_ref="v3", collection=LIVE, embedder=make_embedder()[0], client=client
    )
    return settings, client, commits


def test_the_evaluation_target_is_the_paths_the_loaders_used_before(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path, graph_dir=tmp_path / "graph")
    target = IndexTarget.evaluation(settings)
    commit = settings.target_repo_commit
    assert target.collection == settings.qdrant_collection
    assert target.commit == commit and target.repo == "fastapi"
    assert target.chunks_path == output_paths(settings.chunks_dir, "fastapi", commit)[0]
    assert target.graph_path == graph_paths(settings.graph_dir, "fastapi", commit)[0]
    assert target.source_root is None  # no clone in this data folder
    (settings.repos_dir / "fastapi").mkdir(parents=True)
    assert IndexTarget.evaluation(settings).source_root == settings.repos_dir / "fastapi"


def test_the_app_never_serves_the_evaluation_index() -> None:
    settings = Settings(_env_file=None)
    assert serve_collection(settings) == "codegraph_serve"
    assert serve_collection(settings, "other") == "other"
    with pytest.raises(ServeConfigError, match="QDRANT_COLLECTION"):
        serve_collection(settings, settings.qdrant_collection)
    with pytest.raises(ServeConfigError):
        write_bundle(settings, settings.qdrant_collection, client=QdrantClient(":memory:"))


def test_a_bundle_holds_the_commit_its_collection_is_at(upstream, tmp_path: Path) -> None:
    settings, client, commits = served_at_v3(upstream, tmp_path)
    report = write_bundle(settings, LIVE, client=client, release="v3")
    m = report.manifest
    assert report.path == settings.bundle_dir / f"repo-{commits[3][:7]}"
    assert m.commit == commits[3] and m.release == "v3" and m.snapshot is None
    assert m.index == open_served(settings, client, LIVE).info.fingerprint
    assert m.chunker.include == tuple(INCLUDE)
    tree = worktree_path(settings, commits[3])
    assert sorted(m.source) == [f.path for f in discover_files(tree, INCLUDE)]
    assert m.chunk_count == len(read_chunks(report.path / "chunks.jsonl"))
    assert not list(report.path.parent.glob(".*partial*"))

    served = open_served(settings, client, LIVE)
    bundle = load_bundle(report.path)
    path = next(iter(m.source))
    assert bundle.source_file(path).read_bytes() == (tree / path).read_bytes()
    for outside in ("../manifest.json", "/etc/hosts", "manifest.json", "pkg/../manifest.json"):
        assert bundle.source_file(outside) is None

    # The loaders read the bundle, not the data folder or the worktree.
    target = served.target
    assert target.collection == LIVE and target.commit == commits[3]
    toolkit = GraphToolkit.from_settings(settings, search=False, target=target)
    assert toolkit.chunks.repo_root == report.path / "source"
    assert len(toolkit.chunks) == m.chunk_count
    assert toolkit.store.fingerprint.commit == commits[3]


def test_a_bundle_at_the_pinned_commit_reads_the_pinned_clone(upstream, tmp_path: Path) -> None:
    settings, client, commits = served_at_v3(upstream, tmp_path)
    chunks_path = output_paths(settings.chunks_dir, "repo", commits[0])[0]
    assert graph_paths(settings.graph_dir, "repo", commits[0])[0].exists()  # the update built it
    build_index(
        client,
        "pinned",
        read_chunks(chunks_path),
        make_embedder()[0],
        fingerprint(settings, commits[0], chunks_path),
    )
    report = write_bundle(settings, "pinned", client=client)
    assert report.manifest.commit == commits[0]
    assert report.manifest.release == settings.target_repo_ref  # "v0"


def test_an_existing_bundle_is_replaced_only_with_force(upstream, tmp_path: Path) -> None:
    settings, client, _ = served_at_v3(upstream, tmp_path)
    first = write_bundle(settings, LIVE, client=client)
    with pytest.raises(BundleError, match="--force"):
        write_bundle(settings, LIVE, client=client)
    again = write_bundle(settings, LIVE, client=client, force=True)
    assert again.path == first.path and load_bundle(again.path).manifest.commit


def test_a_changed_file_or_a_path_out_of_the_bundle_is_refused(upstream, tmp_path: Path) -> None:
    settings, client, _ = served_at_v3(upstream, tmp_path)
    report = write_bundle(settings, LIVE, client=client)
    path = next(iter(report.manifest.source))
    file = report.path / "source" / path
    file.write_text(file.read_text() + "# changed\n")
    with pytest.raises(BundleError, match="does not match"):
        load_bundle(report.path)
    assert load_bundle(report.path, verify=False).manifest == report.manifest

    data = json.loads((report.path / "manifest.json").read_text())
    for bad in ("../outside.py", "/abs.py", "pkg/../x.py"):
        with pytest.raises(ValueError, match="plain relative path"):
            BundleManifest.model_validate({**data, "source": {bad: "0" * 64}})


def test_the_served_collection_must_match_its_bundle(upstream, tmp_path: Path) -> None:
    settings, client, commits = served_at_v3(upstream, tmp_path)
    report = write_bundle(settings, LIVE, client=client)
    old = load_bundle(report.path)

    # An update in progress: not served, and no bundle can be written.
    client.update_collection(LIVE, metadata={"update_in_progress": {"from": "x", "to": "y"}})
    with pytest.raises(UpdateInProgressError):
        open_served(settings, client, LIVE)
    with pytest.raises(UpdateInProgressError):
        write_bundle(settings, LIVE, client=client, force=True)
    client.update_collection(LIVE, metadata={"update_in_progress": None})

    # Moved to v5: the v3 bundle no longer matches, and v5 has none yet.
    run_index_update(
        settings, to_ref="v5", collection=LIVE, embedder=make_embedder()[0], client=client
    )
    with pytest.raises(BundleError, match="no serving bundle"):
        open_served(settings, client, LIVE)
    with pytest.raises(BundleMismatchError):
        from codegraph.retrieval.index import read_index_info

        check_index(old, read_index_info(client, LIVE), LIVE)
    write_bundle(settings, LIVE, client=client)
    assert open_served(settings, client, LIVE).bundle.manifest.commit == commits[5]


def test_a_bundle_needs_the_local_files_of_its_commit(upstream, tmp_path: Path) -> None:
    settings, client, commits = served_at_v3(upstream, tmp_path)
    graph = graph_paths(settings.graph_dir, "repo", commits[3])[1]
    stats = json.loads(graph.read_text())
    graph.write_text(json.dumps({**stats, "chunks_sha256": "0" * 64}))
    with pytest.raises(BundleError, match="no code graph"):
        write_bundle(settings, LIVE, client=client)


def test_the_cli_has_the_serve_commands() -> None:
    parser = build_parser()
    args = parser.parse_args(["serve", "bundle", "--collection", "x", "--snapshot", "--force"])
    assert args.handler.__name__ == "_serve_bundle" and args.snapshot and args.force
    args = parser.parse_args(["serve", "restore", "data/serve/fastapi-37949d8"])
    assert args.handler.__name__ == "_serve_restore" and args.collection is None
    assert parser.parse_args(["serve", "check"]).handler.__name__ == "_serve_check"


@pytest.mark.integration
def test_a_snapshot_restores_the_same_index_on_the_server(upstream, tmp_path: Path) -> None:
    """Build a scratch collection on the Qdrant server, bundle it with a snapshot, restore it
    under another name, and check the fingerprint and points survive."""
    upstream_root, commits = upstream
    settings = make_settings(upstream_root, commits, tmp_path / "data")
    client = QdrantClient(url=settings.qdrant_url, timeout=60)
    source = f"codegraph_test_bundle_{os.getpid()}"
    restored = f"{source}_restored"
    try:
        base = base_index(settings, QdrantClient(":memory:"))  # chunks and the pinned clone
        assert base.exists()
        chunks_path = output_paths(settings.chunks_dir, "repo", commits[0])[0]
        build_index(
            client,
            source,
            read_chunks(chunks_path),
            make_embedder()[0],
            fingerprint(settings, commits[0], chunks_path),
        )
        from codegraph.graph.build import run_graph_build

        run_graph_build(
            base,
            repo="repo",
            commit=commits[0],
            include=INCLUDE,
            exclude=[],
            chunks_path=chunks_path,
            graph_dir=settings.graph_dir,
        )
        report = write_bundle(settings, source, client=client, snapshot=True)
        assert report.manifest.snapshot is not None
        assert (report.path / report.manifest.snapshot.path).stat().st_size > 0
        assert not client.list_snapshots(source)  # removed from the server once downloaded

        result = restore_snapshot(settings, report.path, restored, client=client)
        assert result.points == report.manifest.snapshot.points
        with pytest.raises(BundleError, match="--force"):
            restore_snapshot(settings, report.path, restored, client=client)
        served = open_served(settings, client, restored)
        assert served.info.fingerprint == report.manifest.index

        # Over another index (12.13): its label goes with its points.
        client.delete_collection(restored)
        other = report.manifest.index.model_copy(update={"commit": "f" * 40})
        create_collection(client, restored, other, {})
        result = restore_snapshot(settings, report.path, restored, client=client, force=True)
        assert result.commit == commits[0]
        assert open_served(settings, client, restored).info.fingerprint == report.manifest.index
    finally:
        for name in (source, restored):
            if client.collection_exists(name):
                client.delete_collection(name)
        client.close()
