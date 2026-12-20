"""The demo stack's bootstrap on a fresh machine: ``codegraph serve init`` (Stage 10.11).

Three steps, each safe to run again:

1. **Secrets** (``write_secrets``): the files Compose mounts at ``/run/secrets`` (D5), one per
   setting, in ``./secrets/``. Provider keys are copied from the settings this command loaded
   (the environment or ``.env``); the UI's API key, its ``app_api_keys`` entry and the UI's
   storage secret are generated. A file that exists is never overwritten; the only change
   to one is adding the UI key's entry to ``app_api_keys`` when it is missing.
2. **The served index** (``plan_index_step`` then ``run_index_step``): nothing to do when the
   served collection already matches a bundle; else the bundle's Qdrant snapshot is restored
   (free), or the collection is built from the bundle's own chunks file with the bundle's
   fingerprint, priced first (``plan_index``: cached vectors cost nothing).
3. **Checks**: the services the API calls (the doctor's checks, without the evaluation's own
   index and graph) and the served collection against its bundle.
"""

import json
import os
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from qdrant_client import QdrantClient

from codegraph.api.auth import hash_key, new_key
from codegraph.config import Settings
from codegraph.ingestion.chunk import read_chunks
from codegraph.retrieval.embeddings import VoyageEmbeddings
from codegraph.retrieval.index import IndexPlan, build_index, plan_index, read_index_info
from codegraph.serving.bundle import (
    CHUNKS,
    MANIFEST,
    Bundle,
    BundleError,
    check_index,
    load_bundle,
    open_served,
    restore_snapshot,
)
from codegraph.target import serve_collection

# The settings Compose gives the API as secret files, copied from this machine's settings.
PROVIDER_SECRETS = (
    "anthropic_api_key",
    "voyage_api_key",
    "typesafe_api_key",
    "langfuse_public_key",
    "langfuse_secret_key",
)
APP_API_KEYS = "app_api_keys"
UI_API_KEY = "ui_api_key"
UI_STORAGE_SECRET = "ui_storage_secret"
SECRET_FILES = (*PROVIDER_SECRETS, APP_API_KEYS, UI_API_KEY, UI_STORAGE_SECRET)
UI_KEY_ID = "ui"


@dataclass
class SecretsReport:
    folder: Path
    written: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)  # no value on this machine to copy
    notes: list[str] = field(default_factory=list)


def _write(path: Path, value: str) -> None:
    # Readable by the container's uid (Compose bind-mounts the file as it is); the folder
    # itself is the owner's only, so no other local user reaches the files.
    path.write_text(value + "\n", encoding="utf-8")
    os.chmod(path, 0o644)


def _read(path: Path) -> str | None:
    return path.read_text(encoding="utf-8").strip() if path.is_file() else None


def write_secrets(settings: Settings, folder: Path, *, dry_run: bool = False) -> SecretsReport:
    """Create the missing secret files; never overwrite one (module docstring, step 1)."""
    report = SecretsReport(folder=folder)
    if not dry_run:
        folder.mkdir(parents=True, exist_ok=True)
        os.chmod(folder, 0o700)

    for name in PROVIDER_SECRETS:
        path = folder / name
        if path.is_file():
            report.kept.append(name)
            continue
        value = getattr(settings, name)
        if value is None or not value.get_secret_value():
            report.missing.append(name)
            continue
        if not dry_run:
            _write(path, value.get_secret_value())
        report.written.append(name)

    ui_key = _read(folder / UI_API_KEY)
    if ui_key:
        report.kept.append(UI_API_KEY)
    else:
        ui_key = new_key()
        if not dry_run:
            _write(folder / UI_API_KEY, ui_key)
        report.written.append(UI_API_KEY)

    keys_text = _read(folder / APP_API_KEYS)
    entries: list[dict[str, str]] = []
    if keys_text:
        try:
            entries = json.loads(keys_text)
        except json.JSONDecodeError as err:
            raise BundleError(f"{folder / APP_API_KEYS} is not a JSON list: {err}") from err
        if not isinstance(entries, list):
            raise BundleError(f"{folder / APP_API_KEYS} is not a JSON list")
    digest = hash_key(ui_key)
    if any(isinstance(e, dict) and e.get("sha256") == digest for e in entries):
        report.kept.append(APP_API_KEYS)
    else:
        ids = {e.get("id") for e in entries if isinstance(e, dict)}
        key_id = UI_KEY_ID if UI_KEY_ID not in ids else f"{UI_KEY_ID}-{digest[:8]}"
        entries.append({"id": key_id, "sha256": digest, "kind": "ui"})
        if not dry_run:
            _write(folder / APP_API_KEYS, json.dumps(entries))
        report.written.append(APP_API_KEYS)
        if keys_text:
            report.notes.append(f"added the UI key's entry {key_id!r} to {APP_API_KEYS}")

    if _read(folder / UI_STORAGE_SECRET):
        report.kept.append(UI_STORAGE_SECRET)
    else:
        if not dry_run:
            _write(folder / UI_STORAGE_SECRET, secrets.token_hex(32))
        report.written.append(UI_STORAGE_SECRET)
    return report


def find_bundle(settings: Settings, root: Path | None = None) -> Bundle:
    """``root``, else the only bundle in the bundle folder; every file checked against its hash."""
    if root is None:
        folder = settings.bundle_dir
        found = sorted(p for p in folder.glob("*") if (p / MANIFEST).is_file())
        if not found:
            raise BundleError(
                f"no serving bundle in {folder}: write one with "
                "'codegraph serve bundle --collection NAME' (or copy one there)"
            )
        if len(found) > 1:
            names = ", ".join(p.name for p in found)
            raise BundleError(f"several bundles in {folder} ({names}): name one with --bundle")
        root = found[0]
    return load_bundle(root)


Action = Literal["ready", "restore", "build"]


@dataclass
class IndexStep:
    collection: str
    action: Action
    bundle: Bundle
    detail: str
    plan: IndexPlan | None = None  # for "build": what embedding would send

    @property
    def cost_usd(self) -> float:
        if self.plan is None:
            return 0.0
        return self.plan.cost_usd if self.plan.cost_usd is not None else float("nan")


def plan_index_step(
    settings: Settings,
    client: QdrantClient,
    embedder: VoyageEmbeddings | Callable[[], VoyageEmbeddings],
    *,
    bundle_root: Path | None = None,
    collection: str | None = None,
    force: bool = False,
) -> IndexStep:
    """What step 2 would do, with its price; nothing is written or paid."""
    collection = serve_collection(settings, collection)
    info = read_index_info(client, collection)
    if info is not None and not force:
        # Served already: find its bundle by the commit its fingerprint names.
        served = open_served(settings, client, collection)
        m = served.bundle.manifest
        return IndexStep(
            collection,
            "ready",
            served.bundle,
            f"{collection} already serves {m.commit[:7]} ({served.info.points} points)",
        )
    bundle = find_bundle(settings, bundle_root)
    m = bundle.manifest
    replacing = " (replacing it)" if info is not None else ""
    if m.snapshot is not None:
        return IndexStep(
            collection,
            "restore",
            bundle,
            f"restore {bundle.root.name}'s snapshot into {collection}{replacing}: "
            f"{m.snapshot.points} points, no embedding",
        )
    if settings.embedding_model != m.index.embedding_model:
        raise BundleError(
            f"the bundle was embedded with {m.index.embedding_model}, "
            f"EMBEDDING_MODEL is {settings.embedding_model}"
        )
    embedder = embedder if isinstance(embedder, VoyageEmbeddings) else embedder()
    plan = plan_index(read_chunks(bundle.root / CHUNKS), embedder)
    cost = "unknown" if plan.cost_usd is None else f"${plan.cost_usd:.2f}"
    return IndexStep(
        collection,
        "build",
        bundle,
        f"build {collection}{replacing} from {bundle.root.name}'s chunks: {plan.chunks} chunks, "
        f"{plan.texts} texts, {plan.cached} cached, {plan.tokens_to_send:,} tokens to send, "
        f"{cost} at list price",
        plan=plan,
    )


def run_index_step(
    settings: Settings,
    client: QdrantClient,
    step: IndexStep,
    embedder: VoyageEmbeddings | Callable[[], VoyageEmbeddings],
    *,
    progress: Callable[[int, int], None] | None = None,
) -> str:
    """Do what ``plan_index_step`` planned; the result is checked against the bundle."""
    if step.action == "ready":
        return step.detail
    if step.action == "restore":
        report = restore_snapshot(
            settings, step.bundle.root, step.collection, client=client, force=True
        )
        return f"restored {report.collection}: {report.points} points at {report.commit[:7]}"
    embedder = embedder if isinstance(embedder, VoyageEmbeddings) else embedder()
    report = build_index(
        client,
        step.collection,
        read_chunks(step.bundle.root / CHUNKS),
        embedder,
        step.bundle.manifest.index,
        recreate=True,
        progress=progress,
    )
    check_index(step.bundle, read_index_info(client, step.collection), step.collection)
    return (
        f"built {report.collection}: {report.points} points at "
        f"{step.bundle.manifest.commit[:7]}, ${report.embedding['cost_usd']:.4f} spent"
    )
