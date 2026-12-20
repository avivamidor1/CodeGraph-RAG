"""The demo stack's bootstrap, ``codegraph serve init`` (Stage 10.11), with no services.

A bundle is written from the fixture repo's collection (as in ``test_serving_bundle``); a
"fresh machine" is a new in-memory Qdrant with only that bundle.
"""

import json
import stat
from pathlib import Path

import pytest
import yaml
from pydantic import SecretStr
from qdrant_client import QdrantClient

from codegraph.api.auth import hash_key
from codegraph.cli import build_parser
from codegraph.serving.bundle import BundleError, open_served, write_bundle
from codegraph.serving.init import (
    PROVIDER_SECRETS,
    SECRET_FILES,
    find_bundle,
    plan_index_step,
    run_index_step,
    write_secrets,
)
from tests.test_incremental import LIVE, make_embedder
from tests.test_serving_bundle import served_at_v3, upstream  # noqa: F401 (a fixture)

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")
ROOT = Path(__file__).resolve().parents[1]


def keyed(settings):  # type: ignore[no-untyped-def]
    return settings.model_copy(
        update={
            "anthropic_api_key": SecretStr("sk-ant-test"),
            "voyage_api_key": SecretStr("pa-test"),
            "typesafe_api_key": SecretStr("ts-test"),
            "langfuse_public_key": SecretStr("pk-lf-test"),
            "langfuse_secret_key": SecretStr("sk-lf-test"),
        }
    )


def test_secrets_are_written_once_and_the_ui_key_is_known_to_the_api(
    upstream,  # noqa: F811
    tmp_path: Path,
) -> None:
    from tests.test_incremental import make_settings

    settings = keyed(make_settings(upstream[0], upstream[1], tmp_path / "data"))
    folder = tmp_path / "secrets"
    dry = write_secrets(settings, folder, dry_run=True)
    assert sorted(dry.written) == sorted(SECRET_FILES) and not folder.exists()

    report = write_secrets(settings, folder)
    assert sorted(report.written) == sorted(SECRET_FILES) and not report.missing
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert (folder / "anthropic_api_key").read_text() == "sk-ant-test\n"
    ui_key = (folder / "ui_api_key").read_text().strip()
    entries = json.loads((folder / "app_api_keys").read_text())
    assert entries == [{"id": "ui", "sha256": hash_key(ui_key), "kind": "ui"}]
    assert len((folder / "ui_storage_secret").read_text().strip()) == 64

    # Run again: nothing is rewritten.
    before = {name: (folder / name).read_text() for name in SECRET_FILES}
    again = write_secrets(settings, folder)
    assert not again.written and sorted(again.kept) == sorted(SECRET_FILES)
    assert {name: (folder / name).read_text() for name in SECRET_FILES} == before


def test_an_existing_key_list_keeps_its_keys_and_gains_the_ui_entry(
    upstream,  # noqa: F811
    tmp_path: Path,
) -> None:
    from tests.test_incremental import make_settings

    settings = make_settings(upstream[0], upstream[1], tmp_path / "data")  # no provider keys
    folder = tmp_path / "secrets"
    folder.mkdir()
    client_entry = {"id": "ui", "sha256": "0" * 64, "kind": "client"}
    (folder / "app_api_keys").write_text(json.dumps([client_entry]))
    report = write_secrets(settings, folder)
    assert sorted(report.missing) == sorted(PROVIDER_SECRETS)
    entries = json.loads((folder / "app_api_keys").read_text())
    ui_key = (folder / "ui_api_key").read_text().strip()
    assert entries[0] == client_entry
    assert entries[1]["sha256"] == hash_key(ui_key) and entries[1]["kind"] == "ui"
    assert entries[1]["id"] != "ui"  # ids stay unique
    assert report.notes

    (folder / "app_api_keys").write_text("{not json")
    with pytest.raises(BundleError, match="JSON"):
        write_secrets(settings, folder)


def test_a_fresh_machine_builds_the_served_index_from_the_bundle(
    upstream,  # noqa: F811
    tmp_path: Path,
) -> None:
    settings, client, commits = served_at_v3(upstream, tmp_path)
    settings = settings.model_copy(update={"serve_collection": LIVE})
    written = write_bundle(settings, LIVE, client=client, release="v3")

    fresh = QdrantClient(":memory:")
    embedder = make_embedder()[0]
    step = plan_index_step(settings, fresh, embedder)
    assert step.action == "build" and step.bundle.root == written.path
    assert step.plan is not None and step.plan.chunks == written.manifest.chunk_count
    assert step.cost_usd > 0  # this embedder has no cache: everything would be sent
    assert not fresh.collection_exists(LIVE)  # planning wrote nothing

    message = run_index_step(settings, fresh, step, embedder)
    assert "built live" in message
    served = open_served(settings, fresh, LIVE)
    assert served.bundle.manifest.commit == commits[3]

    # Run again: the collection is served already, nothing to do.
    again = plan_index_step(settings, fresh, lambda: pytest.fail("no embedder is needed"))
    assert again.action == "ready" and again.cost_usd == 0
    assert run_index_step(settings, fresh, again, embedder) == again.detail

    # --force rebuilds it from the bundle.
    assert plan_index_step(settings, fresh, embedder, force=True).action == "build"


def test_the_bundle_must_be_named_when_there_are_several(
    upstream,  # noqa: F811
    tmp_path: Path,
) -> None:
    settings, client, _ = served_at_v3(upstream, tmp_path)
    with pytest.raises(BundleError, match="no serving bundle"):
        find_bundle(settings)
    first = write_bundle(settings, LIVE, client=client).path
    assert find_bundle(settings).root == first
    other = settings.bundle_dir / "repo-0000000"
    other.mkdir()
    (other / "manifest.json").write_text((first / "manifest.json").read_text())
    with pytest.raises(BundleError, match="--bundle"):
        find_bundle(settings)
    assert find_bundle(settings, first).root == first


def test_the_cli_has_serve_init() -> None:
    args = build_parser().parse_args(["serve", "init", "--dry-run"])
    assert args.handler.__name__ == "_serve_init" and args.dry_run and not args.yes
    assert args.secrets == Path("secrets") and args.bundle is None


def test_compose_gives_secrets_as_files_only() -> None:
    """D5: each secret Compose mounts is one 'serve init' writes, and none is also given as an
    environment variable (which would win over the file and show in docker inspect)."""
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    assert set(compose["secrets"]) == set(SECRET_FILES)
    for name, service in compose["services"].items():
        environment = {k.lower() for k in service.get("environment", {})}
        assert not environment & set(SECRET_FILES), name
        for secret in service.get("secrets", []):
            assert secret in SECRET_FILES
        if name != "qdrant":
            assert service["read_only"] and service["cap_drop"] == ["ALL"]
            assert all(p.startswith("127.0.0.1:") for p in service["ports"])
    assert "./data/serve:/data/serve:ro" in compose["services"]["api"]["volumes"]
