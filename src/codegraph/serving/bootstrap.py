"""The served index on a machine nobody can copy files to (12.9).

A Railway volume starts empty and cannot be uploaded to, so with ``SERVE_BOOTSTRAP=on`` the
API fetches what it serves before it starts: one ``.tar.gz`` of a serving bundle with its
Qdrant snapshot (``codegraph serve pack`` writes it), attached to a GitHub release.

``SERVE_BUNDLE_SHA256`` pins the archive and is the statement of what is served:

1. the bundle: downloaded, checked against the pin, unpacked and verified, unless the
   marker of an earlier start names the same pin and the bundle still verifies;
2. the collection: restored from the bundle's snapshot unless it already is that index.

A later start finds both and does nothing. A new release of the index is a new archive and
a new pin. A failure stops the start (the host tries again), except when only Qdrant is out
of reach and the bundle is in place: the API's index watcher waits for that itself.
"""

import gzip
import hashlib
import json
import logging
import os
import shutil
import tarfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from codegraph.config import Settings
from codegraph.qdrant import connect_qdrant
from codegraph.retrieval.index import read_index_info
from codegraph.serving.bundle import (
    Bundle,
    BundleError,
    bundle_path,
    load_bundle,
    restore_snapshot,
)
from codegraph.target import serve_collection

if TYPE_CHECKING:
    from qdrant_client import QdrantClient

logger = logging.getLogger("codegraph.serving")

MARKER = ".bootstrap.json"
QDRANT_WAIT_S = 120.0
_BLOCK = 1 << 20


class BootstrapError(BundleError):
    """The served index could not be fetched or restored."""


def pack_bundle(root: Path, out: Path) -> tuple[str, int]:
    """Write ``root`` (a bundle with a snapshot) as a ``.tar.gz``; its SHA-256 and size.

    The same bundle always gives the same bytes: names sorted, times and owners zeroed.
    """
    bundle = load_bundle(root)
    if bundle.manifest.snapshot is None:
        raise BundleError(f"{root} has no snapshot: write it with 'serve bundle --snapshot'")
    if out.exists():
        raise BundleError(f"{out} exists")
    out.parent.mkdir(parents=True, exist_ok=True)

    def plain(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        info.mtime = 0
        info.mode = 0o644
        return info

    with (
        out.open("wb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as zipped,
        tarfile.open(fileobj=zipped, mode="w") as tar,
    ):
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            name = f"{root.name}/{path.relative_to(root).as_posix()}"
            tar.add(path, arcname=name, recursive=False, filter=plain)
    return _sha256(out), out.stat().st_size


def _sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _pin(settings: Settings) -> str:
    if not settings.serve_bundle_url or not settings.serve_bundle_sha256:
        raise BootstrapError("SERVE_BOOTSTRAP=on needs SERVE_BUNDLE_URL and SERVE_BUNDLE_SHA256")
    return settings.serve_bundle_sha256.lower()


def _download(settings: Settings, dest: Path, transport: httpx.BaseTransport | None) -> None:
    """Fetch the archive. GitHub answers a private release asset with a redirect to signed
    storage; httpx drops the token when the host changes, so only GitHub sees it."""
    url = settings.serve_bundle_url or ""
    headers = {"Accept": "application/octet-stream"}
    token = settings.serve_fetch_token
    if token is not None and token.get_secret_value().strip():
        if not url.startswith("https://"):
            raise BootstrapError("SERVE_FETCH_TOKEN is only sent over https")
        headers["Authorization"] = f"Bearer {token.get_secret_value().strip()}"
    try:
        with (
            httpx.Client(follow_redirects=True, timeout=60, transport=transport) as client,
            client.stream("GET", url, headers=headers) as response,
        ):
            if response.status_code != 200:
                hint = (
                    " (a missing asset, or a token without read access to the repository)"
                    if response.status_code in (401, 403, 404)
                    else ""
                )
                raise BootstrapError(
                    f"the bundle's download gave HTTP {response.status_code}{hint}"
                )
            with dest.open("wb") as out:
                for block in response.iter_bytes(_BLOCK):
                    out.write(block)
    except httpx.HTTPError as err:  # its text may hold the signed address
        raise BootstrapError(f"the bundle's download failed ({type(err).__name__})") from None


def _installed(settings: Settings, pin: str) -> Bundle | None:
    """The bundle an earlier start installed from the same archive, if it still verifies."""
    marker = settings.bundle_dir / MARKER
    try:
        found = json.loads(marker.read_text(encoding="utf-8"))
        if found["sha256"] != pin:
            return None
        return load_bundle(settings.bundle_dir / Path(found["bundle"]).name)
    except FileNotFoundError:
        return None
    except (BundleError, KeyError, TypeError, ValueError, OSError) as err:
        logger.warning("the installed bundle is fetched again: %s", err)
        return None


def _install(settings: Settings, pin: str, transport: httpx.BaseTransport | None) -> Bundle:
    folder = settings.bundle_dir
    folder.mkdir(parents=True, exist_ok=True)
    work = folder / ".bootstrap"  # ours alone; a crashed start may have left one
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    try:
        archive = work / "bundle.tar.gz"
        logger.info("fetching the served index")
        _download(settings, archive, transport)
        found = _sha256(archive)
        if found != pin:
            raise BootstrapError(
                f"the downloaded bundle's SHA-256 is {found[:12]}..., the pin is {pin[:12]}..."
            )
        unpacked = work / "unpacked"
        try:
            with tarfile.open(archive, "r:gz") as tar:
                tar.extractall(unpacked, filter="data")
        except (tarfile.TarError, EOFError, OSError) as err:
            raise BootstrapError(f"the archive cannot be unpacked: {err}") from err
        roots = [p for p in unpacked.iterdir() if p.is_dir()]
        if len(roots) != 1:
            raise BootstrapError("the archive must hold exactly one bundle folder")
        manifest = load_bundle(roots[0]).manifest
        if manifest.snapshot is None:
            raise BootstrapError("the archive's bundle has no Qdrant snapshot")
        dest = bundle_path(folder, manifest.repo, manifest.commit)
        if dest.exists():
            shutil.rmtree(dest)
        roots[0].rename(dest)
        marker = work / MARKER
        marker.write_text(json.dumps({"sha256": pin, "bundle": dest.name}), encoding="utf-8")
        os.replace(marker, folder / MARKER)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    logger.info("installed the bundle %s", dest.name)
    return Bundle(root=dest, manifest=manifest)


def _forget_others(folder: Path, served: Bundle) -> None:
    """Remove the bundles of releases served before (12.13): the volume is small and updates are
    frequent, and an older release comes back from its own archive."""
    for path in folder.iterdir():
        name = path.name
        if path.is_dir() and path != served.root and name.startswith(f"{served.manifest.repo}-"):
            shutil.rmtree(path, ignore_errors=True)
            logger.info("removed the older bundle %s", name)


def _wait_for_qdrant(client: "QdrantClient", wait_s: float, sleep: Callable[[float], None]) -> bool:
    """True once Qdrant answers. Both services may be starting, so allow it some time; an
    answer that refuses us (a wrong key) is raised at once."""
    from qdrant_client.http.exceptions import UnexpectedResponse

    deadline = time.monotonic() + wait_s
    while True:
        try:
            client.get_collections()
            return True
        except UnexpectedResponse as err:
            if err.status_code in (401, 403):
                raise BootstrapError(
                    f"Qdrant refused the key (HTTP {err.status_code}): QDRANT_API_KEY must "
                    "equal the server's QDRANT__SERVICE__API_KEY"
                ) from err
        except Exception as err:
            logger.debug("Qdrant does not answer yet: %s", type(err).__name__)
        if time.monotonic() >= deadline:
            return False
        sleep(2.0)


def bootstrap(
    settings: Settings,
    *,
    client: "QdrantClient | None" = None,
    transport: httpx.BaseTransport | None = None,
    qdrant_wait_s: float = QDRANT_WAIT_S,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Bring this machine to the pinned index. Returns what was done: ``ready`` (nothing to
    do), ``installed`` (the bundle or the collection was written) or ``qdrant-unreachable``."""
    pin = _pin(settings)
    collection = serve_collection(settings)
    bundle = _installed(settings, pin)
    done = "ready"
    if bundle is None:
        bundle = _install(settings, pin, transport)
        done = "installed"
    own_client = client is None
    client = client or connect_qdrant(settings, timeout=600)
    try:
        if not _wait_for_qdrant(client, qdrant_wait_s, sleep):
            if done == "installed":
                raise BootstrapError(f"Qdrant did not answer in {qdrant_wait_s:.0f} s")
            logger.warning("Qdrant does not answer; the API starts and waits for the index")
            return "qdrant-unreachable"
        info, snapshot = read_index_info(client, collection), bundle.manifest.snapshot
        current = info is not None and (
            info.fingerprint == bundle.manifest.index
            and not info.update_in_progress
            # Points of another index under this one's fingerprint: what a restore over an
            # existing collection left behind (12.13), repaired here.
            and (snapshot is None or info.points == snapshot.points)
        )
        if not current:
            logger.info("restoring %s from the bundle's snapshot", collection)
            report = restore_snapshot(settings, bundle.root, collection, client=client, force=True)
            logger.info("restored %d points at %s", report.points, report.commit[:7])
            done = "installed"
        _forget_others(settings.bundle_dir, bundle)
    finally:
        if own_client:
            client.close()
    return done
