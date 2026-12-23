"""Serving bundles: everything the app reads besides Qdrant, for one indexed commit (10.2).

``codegraph serve bundle`` writes ``data/serve/<repo>-<commit7>/`` from a collection and
the local files of the commit its fingerprint names::

    manifest.json   what the bundle holds, with a SHA-256 for every file
    chunks.jsonl    the chunks file the collection was built from
    graph.json      the code graph built from those chunks
    source/...      the indexed files at that commit (citations and source views read these)
    snapshot/...    optional (--snapshot): a Qdrant snapshot of the collection

The app mounts the bundle read-only, so its image holds code only and its container needs
no git, no clone and no Voyage call to start (D2). ``load_bundle`` checks every hash, and
``check_index`` that the collection's fingerprint is the one the bundle was made from.
``restore_snapshot`` gives a fresh machine the index without embedding it again.

Only files listed in the manifest are ever served (``Bundle.source_file``), so a path from
a request cannot reach anything else on disk.
"""

import hashlib
import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, field_validator
from qdrant_client import QdrantClient, models

from codegraph.config import Settings
from codegraph.graph.store import graph_paths
from codegraph.ingestion.files import discover_files
from codegraph.ingestion.pipeline import output_paths
from codegraph.ingestion.repo import head_commit, worktree_path
from codegraph.qdrant import connect_qdrant, qdrant_headers
from codegraph.retrieval.index import (
    IndexFingerprint,
    IndexInfo,
    UpdateInProgressError,
    file_sha256,
    read_index_info,
)
from codegraph.target import IndexTarget, serve_collection

FORMAT_VERSION = 1
MANIFEST = "manifest.json"
CHUNKS = "chunks.jsonl"
GRAPH = "graph.json"
SOURCE = "source"
SNAPSHOT = "snapshot"

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class BundleError(RuntimeError):
    """A bundle cannot be written, read or used."""


class BundleMismatchError(BundleError):
    """The bundle and the collection describe different indexes."""


def _safe_relative(path: str) -> str:
    pure = PurePosixPath(path)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts or str(pure) != path:
        raise ValueError(f"not a plain relative path: {path!r}")
    return path


class FileEntry(BaseModel):
    model_config = _FROZEN

    path: str
    sha256: str
    bytes: int

    @field_validator("path")
    @classmethod
    def _plain_path(cls, value: str) -> str:
        return _safe_relative(value)


class SnapshotEntry(FileEntry):
    collection: str
    points: int


class ChunkerInfo(BaseModel):
    """How the chunks were made, from the chunks file's stats."""

    model_config = _FROZEN

    version: int
    include: tuple[str, ...]
    exclude: tuple[str, ...]
    max_tokens: int


class BundleManifest(BaseModel):
    model_config = _FROZEN

    format_version: int = FORMAT_VERSION
    repo: str
    repo_url: str
    release: str | None = None
    commit: str
    created_at: str
    index: IndexFingerprint  # the collection's fingerprint when the bundle was written
    chunker: ChunkerInfo
    builder_version: int
    chunks: FileEntry
    chunk_count: int
    graph: FileEntry
    source: dict[str, str]  # path at the commit -> SHA-256
    snapshot: SnapshotEntry | None = None

    @field_validator("source")
    @classmethod
    def _plain_paths(cls, value: dict[str, str]) -> dict[str, str]:
        for path in value:
            _safe_relative(path)
        return value


@dataclass(frozen=True)
class Bundle:
    root: Path
    manifest: BundleManifest

    def target(self, collection: str) -> IndexTarget:
        """The bundle's files as the index target the loaders read."""
        return IndexTarget(
            collection=collection,
            repo=self.manifest.repo,
            commit=self.manifest.commit,
            chunks_path=self.root / CHUNKS,
            graph_path=self.root / GRAPH,
            source_root=self.root / SOURCE,
        )

    def source_file(self, path: str) -> Path | None:
        """The bundled file at ``path`` (as the repo names it), or None if the bundle does not
        list it. Nothing outside the manifest's list is reachable."""
        if path not in self.manifest.source:
            return None
        return self.root / SOURCE / PurePosixPath(path)


@dataclass(frozen=True)
class LocalIndex:
    """A collection and the local files of the commit its fingerprint names."""

    collection: str
    info: IndexInfo
    fingerprint: IndexFingerprint
    chunks_path: Path
    chunks_stats_path: Path
    graph_path: Path
    graph_stats_path: Path
    source_root: Path


@dataclass
class BundleReport:
    path: Path
    manifest: BundleManifest
    total_bytes: int = 0
    seconds: dict[str, float] = field(default_factory=dict)


def bundle_path(bundle_dir: Path, repo: str, commit: str) -> Path:
    return bundle_dir / f"{repo}-{commit[:7]}"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _usable(info: IndexInfo | None, collection: str) -> IndexFingerprint:
    if info is None or info.fingerprint is None:
        raise BundleError(f"no usable index in {collection!r}: build one with 'codegraph index'")
    if info.update_in_progress:
        raise UpdateInProgressError(
            f"{collection!r} has an unfinished update ({info.update_in_progress}): "
            "run the same 'codegraph index --update' again to finish it"
        )
    return info.fingerprint


def _checkout(settings: Settings, repo: str, commit: str) -> Path:
    """The pinned clone or the release worktree checked out at ``commit``."""
    for path in (settings.repos_dir / repo, worktree_path(settings, commit)):
        if path.exists() and head_commit(path) == commit:
            return path
    raise BundleError(
        f"no checkout of {commit[:7]} in {settings.repos_dir}: "
        f"'codegraph index --update --to {commit[:7]}' or '--rebuild --at' makes one"
    )


def locate_index(settings: Settings, client: QdrantClient, collection: str) -> LocalIndex:
    """Find the chunks file, graph and checkout that ``collection`` was built from.

    Updates write the chunks and graph beside the evaluation's (``data/chunks``,
    ``data/graph``); ``index --rebuild`` writes them to ``rebuild/`` folders. A chunks
    file counts only if its hash is the fingerprint's, a graph only if its stats name that
    chunks hash.
    """
    info = read_index_info(client, collection)
    fingerprint = _usable(info, collection)
    repo, commit = fingerprint.repo, fingerprint.commit
    chunks = None
    for folder in (settings.chunks_dir, settings.chunks_dir / "rebuild"):
        path, stats = output_paths(folder, repo, commit)
        if path.exists() and file_sha256(path) == fingerprint.chunks_sha256:
            chunks = (path, stats)
            break
    if chunks is None:
        raise BundleError(
            f"no chunks file of {repo}-{commit[:7]} with the collection's hash "
            f"{fingerprint.chunks_sha256[:12]} in {settings.chunks_dir}"
        )
    graph = None
    for folder in (settings.graph_dir, settings.graph_dir / "rebuild"):
        path, stats, _ = graph_paths(folder, repo, commit)
        if path.exists() and stats.exists():
            built = json.loads(stats.read_text(encoding="utf-8"))
            if built.get("chunks_sha256") == fingerprint.chunks_sha256:
                graph = (path, stats)
                break
    if graph is None:
        raise BundleError(
            f"no code graph of {repo}-{commit[:7]} built from the collection's chunks: "
            "run 'codegraph graph build' at that commit"
        )
    assert info is not None
    return LocalIndex(
        collection=collection,
        info=info,
        fingerprint=fingerprint,
        chunks_path=chunks[0],
        chunks_stats_path=chunks[1],
        graph_path=graph[0],
        graph_stats_path=graph[1],
        source_root=_checkout(settings, repo, commit),
    )


def _release(settings: Settings, root: Path, commit: str) -> str | None:
    if commit == settings.target_repo_commit:
        return settings.target_repo_ref
    try:
        result = subprocess.run(
            ["git", "describe", "--tags", "--exact-match", "HEAD"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        )
    except (subprocess.CalledProcessError, OSError):
        return None
    return result.stdout.strip() or None


def _copy(source: Path, dest: Path) -> FileEntry:
    dest.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    with source.open("rb") as src, dest.open("wb") as out:
        for block in iter(lambda: src.read(1 << 20), b""):
            digest.update(block)
            size += len(block)
            out.write(block)
    return FileEntry(path=dest.name, sha256=digest.hexdigest(), bytes=size)


def _download_snapshot(
    settings: Settings, client: QdrantClient, collection: str, dest: Path
) -> tuple[str, int]:
    """Create a snapshot on the server, stream it to ``dest``, and delete it from the server."""
    description = client.create_snapshot(collection, wait=True)
    if description is None:
        raise BundleError(f"Qdrant made no snapshot of {collection!r}")
    url = f"{settings.qdrant_url.rstrip('/')}/collections/{collection}/snapshots/{description.name}"
    digest = hashlib.sha256()
    size = 0
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with (
            httpx.stream("GET", url, timeout=600, headers=qdrant_headers(settings)) as response,
            dest.open("wb") as out,
        ):
            response.raise_for_status()
            for block in response.iter_bytes(1 << 20):
                digest.update(block)
                size += len(block)
                out.write(block)
    finally:
        client.delete_snapshot(collection, description.name, wait=True)
    sha = digest.hexdigest()
    if description.checksum and description.checksum != sha:
        raise BundleError("the downloaded snapshot does not match Qdrant's checksum")
    return sha, size


def write_bundle(
    settings: Settings,
    collection: str | None = None,
    *,
    client: QdrantClient | None = None,
    out_dir: Path | None = None,
    release: str | None = None,
    snapshot: bool = False,
    force: bool = False,
) -> BundleReport:
    """Write the serving bundle of ``collection`` (``SERVE_COLLECTION`` unless named).

    Written to a temporary folder and renamed into place, so a bundle is either whole or
    absent. Refused if the collection changes while it is written (an update started).
    """
    collection = serve_collection(settings, collection)
    own_client = client is None
    client = client or connect_qdrant(settings, timeout=120)
    started = time.perf_counter()
    try:
        local = locate_index(settings, client, collection)
        fingerprint = local.fingerprint
        repo = fingerprint.repo
        out = bundle_path(out_dir or settings.bundle_dir, repo, fingerprint.commit)
        if out.exists() and not force:
            raise BundleError(f"{out} exists: pass --force to write it again")
        stats = json.loads(local.chunks_stats_path.read_text(encoding="utf-8"))
        if stats.get("commit") != fingerprint.commit:
            raise BundleError(f"{local.chunks_stats_path} names another commit")
        chunker = ChunkerInfo(
            version=stats["chunker_version"],
            include=tuple(stats["include"]),
            exclude=tuple(stats["exclude"]),
            max_tokens=stats["max_tokens"],
        )
        graph_stats = json.loads(local.graph_stats_path.read_text(encoding="utf-8"))

        partial = out.parent / f".{out.name}.partial-{os.getpid()}"
        if partial.exists():
            shutil.rmtree(partial)
        partial.mkdir(parents=True)
        try:
            chunks_entry = _copy(local.chunks_path, partial / CHUNKS)
            if chunks_entry.sha256 != fingerprint.chunks_sha256:
                raise BundleError(f"{local.chunks_path} changed while it was copied")
            graph_entry = _copy(local.graph_path, partial / GRAPH)
            source: dict[str, str] = {}
            for file in discover_files(local.source_root, chunker.include, chunker.exclude):
                data = file.abs_path.read_bytes()
                dest = partial / SOURCE / PurePosixPath(file.path)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                source[file.path] = _sha256_bytes(data)
            snapshot_entry = None
            if snapshot:
                name = f"{collection}.snapshot"
                sha, size = _download_snapshot(
                    settings, client, collection, partial / SNAPSHOT / name
                )
                snapshot_entry = SnapshotEntry(
                    path=f"{SNAPSHOT}/{name}",
                    sha256=sha,
                    bytes=size,
                    collection=collection,
                    points=local.info.points,
                )
            after = read_index_info(client, collection)
            if after is None or after.fingerprint != fingerprint or after.update_in_progress:
                raise BundleError(f"{collection!r} changed while the bundle was written")
            with local.chunks_path.open("rb") as handle:
                chunk_count = sum(1 for _ in handle)
            manifest = BundleManifest(
                repo=repo,
                repo_url=settings.target_repo_url,
                release=release or _release(settings, local.source_root, fingerprint.commit),
                commit=fingerprint.commit,
                created_at=datetime.now(UTC).isoformat(timespec="seconds"),
                index=fingerprint,
                chunker=chunker,
                builder_version=graph_stats["builder_version"],
                chunks=chunks_entry,
                chunk_count=chunk_count,
                graph=graph_entry,
                source=source,
                snapshot=snapshot_entry,
            )
            (partial / MANIFEST).write_text(
                manifest.model_dump_json(indent=1) + "\n", encoding="utf-8"
            )
            if out.exists():
                shutil.rmtree(out)
            partial.rename(out)
        except BaseException:
            shutil.rmtree(partial, ignore_errors=True)
            raise
    finally:
        if own_client:
            client.close()
    total = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
    return BundleReport(
        path=out,
        manifest=manifest,
        total_bytes=total,
        seconds={"total": round(time.perf_counter() - started, 2)},
    )


def load_bundle(root: Path, *, verify: bool = True) -> Bundle:
    """Read a bundle's manifest and, with ``verify``, check every file against its hash."""
    manifest_path = root / MANIFEST
    if not manifest_path.exists():
        raise BundleError(f"{root} is not a serving bundle (no {MANIFEST})")
    data: dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
    if data.get("format_version") != FORMAT_VERSION:
        raise BundleError(
            f"{root}: bundle format {data.get('format_version')}, expected {FORMAT_VERSION}"
        )
    manifest = BundleManifest.model_validate(data)
    bundle = Bundle(root=root, manifest=manifest)
    if verify:
        checks = [(root / CHUNKS, manifest.chunks.sha256), (root / GRAPH, manifest.graph.sha256)]
        checks += [(root / SOURCE / PurePosixPath(p), sha) for p, sha in manifest.source.items()]
        for path, sha in checks:
            if not path.is_file() or file_sha256(path) != sha:
                raise BundleError(f"{path} is missing or does not match the manifest")
        if manifest.chunks.sha256 != manifest.index.chunks_sha256:
            raise BundleError(f"{root}: the chunks file is not the one the index was built from")
    return bundle


def check_index(bundle: Bundle, info: IndexInfo | None, collection: str) -> None:
    """Refuse a collection that is not the index the bundle was made from."""
    fingerprint = _usable(info, collection)
    if fingerprint != bundle.manifest.index:
        raise BundleMismatchError(
            f"{collection!r} is at {fingerprint.commit[:7]} (chunks "
            f"{fingerprint.chunks_sha256[:12]}), the bundle {bundle.root.name} at "
            f"{bundle.manifest.commit[:7]} (chunks {bundle.manifest.index.chunks_sha256[:12]})"
        )


@dataclass(frozen=True)
class ServedIndex:
    """What the app serves: a collection and the bundle of the commit it is at."""

    collection: str
    bundle: Bundle
    info: IndexInfo

    @property
    def target(self) -> IndexTarget:
        return self.bundle.target(self.collection)


def open_served(
    settings: Settings,
    client: QdrantClient,
    collection: str | None = None,
    *,
    bundle_dir: Path | None = None,
    verify: bool = True,
) -> ServedIndex:
    """The served collection and its bundle, found by the commit its fingerprint names."""
    collection = serve_collection(settings, collection)
    info = read_index_info(client, collection)
    fingerprint = _usable(info, collection)
    root = bundle_path(bundle_dir or settings.bundle_dir, fingerprint.repo, fingerprint.commit)
    if not (root / MANIFEST).exists():
        raise BundleError(
            f"no serving bundle for {fingerprint.repo}-{fingerprint.commit[:7]} in "
            f"{root.parent}: run 'codegraph serve bundle --collection {collection}'"
        )
    bundle = load_bundle(root, verify=verify)
    check_index(bundle, info, collection)
    assert info is not None
    return ServedIndex(collection=collection, bundle=bundle, info=info)


@dataclass
class RestoreReport:
    collection: str
    points: int
    commit: str


def restore_snapshot(
    settings: Settings,
    root: Path,
    collection: str | None = None,
    *,
    client: QdrantClient | None = None,
    force: bool = False,
) -> RestoreReport:
    """Restore the bundle's Qdrant snapshot into ``collection`` and check its fingerprint.

    Needs the Qdrant server (local mode has no snapshots). An existing collection is
    replaced only with ``force``: it is deleted first, because Qdrant restores a snapshot's
    points over it but keeps the old collection's metadata, so its fingerprint would lie.
    """
    collection = serve_collection(settings, collection)
    bundle = load_bundle(root)
    entry = bundle.manifest.snapshot
    if entry is None:
        raise BundleError(f"{root} has no snapshot: write it with 'serve bundle --snapshot'")
    path = root / PurePosixPath(entry.path)
    if not path.is_file() or file_sha256(path) != entry.sha256:
        raise BundleError(f"{path} is missing or does not match the manifest")
    own_client = client is None
    client = client or connect_qdrant(settings, timeout=600)
    try:
        if client.collection_exists(collection):
            if not force:
                raise BundleError(f"{collection!r} exists: pass --force to overwrite it")
            client.delete_collection(collection)
        with path.open("rb") as handle:
            client.http.snapshots_api.recover_from_uploaded_snapshot(
                collection_name=collection,
                wait=True,
                priority=models.SnapshotPriority.SNAPSHOT,
                checksum=entry.sha256,
                snapshot=handle,
            )
        info = read_index_info(client, collection)
        check_index(bundle, info, collection)
        assert info is not None
        if info.points != entry.points:
            raise BundleMismatchError(
                f"{collection!r} has {info.points} points, the snapshot {entry.points}"
            )
        return RestoreReport(
            collection=collection, points=info.points, commit=bundle.manifest.commit
        )
    finally:
        if own_client:
            client.close()


def format_bundle(report: BundleReport) -> str:
    m = report.manifest
    release = f" ({m.release})" if m.release else ""
    lines = [
        f"bundle {report.path}",
        f"  {m.repo} at {m.commit[:7]}{release}: {m.chunk_count} chunks, "
        f"{len(m.source)} source files, {report.total_bytes / 1e6:.1f} MB",
        f"  index {m.index.embedding_model} ({m.index.embedding_dimension}), chunker "
        f"v{m.chunker.version}, graph builder v{m.builder_version}",
    ]
    if m.snapshot is not None:
        lines.append(
            f"  snapshot of {m.snapshot.collection}: {m.snapshot.points} points, "
            f"{m.snapshot.bytes / 1e6:.1f} MB"
        )
    lines.append(f"  in {report.seconds['total']:.1f} s")
    return "\n".join(lines)
