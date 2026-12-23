"""The served index fetched at the API's first start (12.9), with no services: a small bundle
made by hand, GitHub played by an httpx transport, and the snapshot's restore replaced (local
Qdrant has none; ``test_serving_bundle`` restores a real one on the server)."""

import hashlib
import io
import json
import socket
import tarfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from qdrant_client.http.exceptions import UnexpectedResponse

from codegraph.cli import _sockets, build_parser
from codegraph.config import Settings
from codegraph.qdrant import connect_qdrant, qdrant_headers
from codegraph.retrieval.index import IndexFingerprint
from codegraph.serving import bootstrap as boot
from codegraph.serving.bundle import (
    BundleError,
    BundleManifest,
    ChunkerInfo,
    FileEntry,
    SnapshotEntry,
)
from codegraph.target import ServeConfigError

URL = "https://api.github.com/repos/o/r/releases/assets/7"
STORAGE = "https://storage.example/signed?sig=abc"
TOKEN = "github_pat_test"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_bundle(folder: Path, commit: str = "a" * 40, *, snapshot: bool = True) -> Path:
    root = folder / f"repo-{commit[:7]}"
    files = {
        "chunks.jsonl": b"{}\n",
        "graph.json": b"{}",
        "source/pkg/a.py": b"x = 1\n",
        "snapshot/live.snapshot": b"points of " + commit.encode(),
    }
    for name, data in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)

    def entry(name: str) -> dict:
        return {"path": name, "sha256": sha(files[name]), "bytes": len(files[name])}

    index = IndexFingerprint(
        repo="repo",
        commit=commit,
        chunks_sha256=sha(files["chunks.jsonl"]),
        chunk_count=1,
        embedding_model="m",
        embedding_dimension=4,
        bm25_k1=1.2,
        bm25_b=0.75,
    )
    manifest = BundleManifest(
        repo="repo",
        repo_url="https://example.com/repo.git",
        release="v1",
        commit=commit,
        created_at="2026-12-22T00:00:00+00:00",
        index=index,
        chunker=ChunkerInfo(version="1", include=("**/*.py",), exclude=(), max_tokens=1500),
        builder_version="1",
        chunks=FileEntry(**entry("chunks.jsonl")),
        chunk_count=1,
        graph=FileEntry(**entry("graph.json")),
        source={"pkg/a.py": sha(files["source/pkg/a.py"])},
        snapshot=SnapshotEntry(**entry("snapshot/live.snapshot"), collection="live", points=1)
        if snapshot
        else None,
    )
    (root / "manifest.json").write_text(manifest.model_dump_json(), encoding="utf-8")
    return root


class GitHub:
    """A private release asset: a redirect to signed storage for the right token, else 404."""

    def __init__(self, archive: bytes) -> None:
        self.archive, self.seen = archive, []
        self.transport = httpx.MockTransport(self.answer)

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        if request.url.host == "api.github.com":
            if request.headers.get("authorization") != f"Bearer {TOKEN}":
                return httpx.Response(404)
            return httpx.Response(302, headers={"location": STORAGE})
        return httpx.Response(200, content=self.archive)


class FakeQdrant:
    def __init__(self, error: Exception | None = None) -> None:
        self.error, self.index, self.restored = error, None, []

    def get_collections(self) -> None:
        if self.error:
            raise self.error


@pytest.fixture
def qdrant(monkeypatch: pytest.MonkeyPatch) -> FakeQdrant:
    fake = FakeQdrant()

    def restore(settings, root, collection, *, client, force):
        manifest = BundleManifest.model_validate_json((root / "manifest.json").read_text())
        fake.index = SimpleNamespace(
            fingerprint=manifest.index, update_in_progress=None, points=manifest.snapshot.points
        )
        fake.restored.append((collection, manifest.commit, force))
        return SimpleNamespace(points=1, commit=manifest.commit)

    monkeypatch.setattr(boot, "read_index_info", lambda client, name: fake.index)
    monkeypatch.setattr(boot, "restore_snapshot", restore)
    return fake


def packed(tmp_path: Path, commit: str = "a" * 40) -> tuple[bytes, str]:
    out = tmp_path / f"{commit[:7]}.tar.gz"
    pin, size = boot.pack_bundle(make_bundle(tmp_path / "made", commit), out)
    assert size == out.stat().st_size
    return out.read_bytes(), pin


def make_settings(tmp_path: Path, pin: str, **extra) -> Settings:
    values = {"serve_bundle_url": URL, "serve_fetch_token": TOKEN, **extra}
    return Settings(
        _env_file=None,
        data_dir=tmp_path / "volume",
        serve_bootstrap="on",
        serve_bundle_sha256=pin,
        **values,
    )


def run(settings: Settings, github: GitHub, qdrant: FakeQdrant) -> str:
    return boot.bootstrap(
        settings,
        client=qdrant,
        transport=github.transport,
        qdrant_wait_s=0,
        sleep=lambda s: None,
    )


def test_the_first_start_fetches_and_restores_and_the_next_does_nothing(tmp_path, qdrant) -> None:
    archive, pin = packed(tmp_path)
    settings, github = make_settings(tmp_path, pin), GitHub(archive)
    assert run(settings, github, qdrant) == "installed"
    assert qdrant.restored == [("codegraph_serve", "a" * 40, True)]
    root = settings.bundle_dir / "repo-aaaaaaa"
    assert (root / "source/pkg/a.py").read_text() == "x = 1\n"
    assert sorted(p.name for p in settings.bundle_dir.iterdir()) == [boot.MARKER, root.name]
    # GitHub saw the token; the signed storage it redirects to did not.
    assert [r.headers.get("authorization") for r in github.seen] == [f"Bearer {TOKEN}", None]
    assert github.seen[0].headers["accept"] == "application/octet-stream"

    assert run(settings, github, qdrant) == "ready"
    assert len(github.seen) == 2 and len(qdrant.restored) == 1


def test_only_what_is_missing_is_done_again(tmp_path, qdrant) -> None:
    archive, pin = packed(tmp_path)
    settings, github = make_settings(tmp_path, pin), GitHub(archive)
    run(settings, github, qdrant)
    qdrant.index = None  # Qdrant's volume was lost: restored from the bundle on disk
    assert run(settings, github, qdrant) == "installed"
    assert len(github.seen) == 2 and len(qdrant.restored) == 2
    (settings.bundle_dir / "repo-aaaaaaa/graph.json").write_text("damaged")  # fetched again
    assert run(settings, github, qdrant) == "installed"
    assert len(github.seen) == 4 and len(qdrant.restored) == 2


def test_another_index_s_points_under_the_right_label_are_replaced(tmp_path, qdrant) -> None:
    archive, pin = packed(tmp_path)
    settings, github = make_settings(tmp_path, pin), GitHub(archive)
    run(settings, github, qdrant)
    qdrant.index.points = 2  # 12.13: a refused switch had left the new release's points
    assert run(settings, github, qdrant) == "installed"
    assert len(qdrant.restored) == 2 and qdrant.index.points == 1


def test_a_new_pin_brings_the_new_release(tmp_path, qdrant) -> None:
    archive, pin = packed(tmp_path)
    run(make_settings(tmp_path, pin), GitHub(archive), qdrant)
    archive, pin = packed(tmp_path, "b" * 40)
    settings = make_settings(tmp_path, pin)
    assert run(settings, GitHub(archive), qdrant) == "installed"
    assert [commit[0] for _, commit, _ in qdrant.restored] == ["a", "b"]
    assert json.loads((settings.bundle_dir / boot.MARKER).read_text())["bundle"] == "repo-bbbbbbb"
    assert not (settings.bundle_dir / "repo-aaaaaaa").exists()  # 12.13: the volume is small


def test_only_older_bundles_of_the_same_repo_are_removed(tmp_path, qdrant) -> None:
    archive, pin = packed(tmp_path)
    settings = make_settings(tmp_path, pin)
    for name in ("repo-1234567", "other-1234567"):
        (settings.bundle_dir / name).mkdir(parents=True)
    run(settings, GitHub(archive), qdrant)
    left = sorted(p.name for p in settings.bundle_dir.iterdir())
    assert left == [boot.MARKER, "other-1234567", "repo-aaaaaaa"]


def test_a_wrong_archive_changes_nothing(tmp_path, qdrant) -> None:
    archive, _ = packed(tmp_path)
    settings = make_settings(tmp_path, "0" * 64)
    with pytest.raises(BundleError, match="SHA-256"):
        run(settings, GitHub(archive), qdrant)
    assert not list(settings.bundle_dir.iterdir()) and not qdrant.restored


def test_an_archive_cannot_write_outside_its_folder(tmp_path, qdrant) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        info = tarfile.TarInfo("../../escaped")
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))
    settings = make_settings(tmp_path, sha(buffer.getvalue()))
    with pytest.raises(BundleError, match="cannot be unpacked"):
        run(settings, GitHub(buffer.getvalue()), qdrant)
    assert not list(tmp_path.rglob("escaped"))


def test_refusals_name_the_setting_and_no_secret(tmp_path, qdrant) -> None:
    archive, pin = packed(tmp_path)
    github = GitHub(archive)
    with pytest.raises(BundleError, match=r"404.*read access"):
        run(make_settings(tmp_path, pin, serve_fetch_token="wrong"), github, qdrant)
    with pytest.raises(BundleError, match="only sent over https"):
        run(make_settings(tmp_path, pin, serve_bundle_url="http://x/y"), github, qdrant)
    with pytest.raises(BundleError, match="SERVE_BUNDLE_URL"):
        run(make_settings(tmp_path, pin, serve_bundle_url=None), github, qdrant)
    with pytest.raises(ServeConfigError):
        run(make_settings(tmp_path, pin, serve_collection="codegraph_chunks"), github, qdrant)

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {STORAGE}")

    github.transport = httpx.MockTransport(broken)
    with pytest.raises(BundleError) as caught:
        run(make_settings(tmp_path, pin), github, qdrant)
    assert "sig=" not in str(caught.value)


def test_qdrant_out_of_reach(tmp_path, qdrant) -> None:
    archive, pin = packed(tmp_path)
    settings, github = make_settings(tmp_path, pin), GitHub(archive)
    qdrant.error = ConnectionError("no")
    with pytest.raises(BundleError, match="did not answer"):  # nothing to serve yet
        run(settings, github, qdrant)
    qdrant.error = None
    run(settings, github, qdrant)
    qdrant.error = ConnectionError("no")  # the bundle is there: start, and let the watcher wait
    assert run(settings, github, qdrant) == "qdrant-unreachable"
    qdrant.error = UnexpectedResponse(401, "Unauthorized", b"", httpx.Headers())
    with pytest.raises(BundleError, match="QDRANT_API_KEY"):
        run(settings, github, qdrant)


def test_packing_is_repeatable_and_needs_a_snapshot(tmp_path) -> None:
    root = make_bundle(tmp_path / "made")
    first = boot.pack_bundle(root, tmp_path / "1.tar.gz")
    (root / "graph.json").touch()
    assert boot.pack_bundle(root, tmp_path / "2.tar.gz") == first
    with pytest.raises(BundleError, match="exists"):
        boot.pack_bundle(root, tmp_path / "1.tar.gz")
    with pytest.raises(BundleError, match="--snapshot"):
        boot.pack_bundle(make_bundle(tmp_path / "x", snapshot=False), tmp_path / "3.tar.gz")
    args = build_parser().parse_args(["serve", "pack", "folder", "--out", "x.tar.gz"])
    assert args.handler.__name__ == "_serve_pack"


def test_the_qdrant_key_is_sent_only_when_set(recwarn: pytest.WarningsRecorder) -> None:
    keyed = Settings(_env_file=None, qdrant_url="http://127.0.0.1:9", qdrant_api_key="k")
    assert qdrant_headers(keyed) == {"api-key": "k"}
    client = connect_qdrant(keyed, timeout=1)
    assert client._client._rest_headers["api-key"] == "k"
    client.close()
    assert not [w for w in recwarn if "insecure" in str(w.message)]
    assert qdrant_headers(Settings(_env_file=None)) == {}


def test_every_address_means_both_families() -> None:
    assert _sockets("0.0.0.0", 0) is None and _sockets("127.0.0.1", 0) is None
    found = _sockets("::", 0)
    if found is None:
        pytest.skip("no dual-stack sockets on this machine")
    with found[0] as listening:
        port = listening.getsockname()[1]
        socket.create_connection(("127.0.0.1", port), 2).close()
