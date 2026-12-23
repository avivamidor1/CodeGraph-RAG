"""The nightly update (12.13): the live demo follows FastAPI's releases without a hand.

``codegraph serve nightly`` runs in a scheduled GitHub Action, on a machine that starts empty.
What is live is what Railway's ``SERVE_BUNDLE_URL`` and ``SERVE_BUNDLE_SHA256`` pin, so nothing
else has to remember it:

1. **Check** ($0): the live release, from its archive's name, against the newest official one.
2. **Build**: the live archive is restored into a working collection and moved to the new
   release with Stage 9's update, unless its price is over ``NIGHTLY_MAX_COST_USD``.
3. **Test**: the new archive is unpacked and restored into another collection, as the API
   will do, and has to load, keep its size and find a few well-known definitions.
4. **Publish** it as a GitHub release of this repository.
5. **Switch**: the two variables, which makes Railway restart the API on the new index.
6. **Confirm** from outside, at the site's ``/status``; if the new release does not show up,
   the old pin goes back.

Everything before 5 leaves the site alone. An archive that was published but is not live
failed at the switch: the schedule leaves it (a retry every night would take the site down
every night) until someone runs it with ``--retry``. The evaluation's collection is never
opened, and the working collections are this module's own.
"""

import json
import logging
import re
import shutil
import subprocess
import tarfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import httpx
from pydantic import SecretStr

from codegraph.config import Settings
from codegraph.ingestion.pipeline import output_paths
from codegraph.ingestion.repo import repo_name
from codegraph.qdrant import connect_qdrant
from codegraph.serving.bootstrap import bootstrap, pack_bundle
from codegraph.serving.bundle import (
    CHUNKS,
    GRAPH,
    Bundle,
    BundleError,
    open_served,
    restore_snapshot,
    write_bundle,
)

if TYPE_CHECKING:
    from qdrant_client import QdrantClient

    from codegraph.api.mail import Email

logger = logging.getLogger("codegraph.serving")

RAILWAY_API = "https://backboard.railway.com/graphql/v2"
GITHUB_API = "https://api.github.com"
WORKING = "codegraph_nightly"  # the live index, moved to the new release
REHEARSAL = "codegraph_nightly_check"  # the new archive, restored as the API will
SIZE_RANGE = (0.7, 1.5)  # the new index's points over the old one's; outside, a person looks
DEPLOY_WAIT_S = 600.0
STATUS_WAIT_S = 300.0
POLL_S = 10.0
HELD_WAIT_S = 60.0  # a deployment Railway holds back this long is waiting for this very job
_RELEASE = re.compile(r"\d+(\.\d+)*")
_ENDED_BADLY = ("FAILED", "CRASHED", "REMOVED", "SKIPPED", "NEEDS_APPROVAL")

# A question and the file its answer is in: all but one must be found in the first ten.
PROBES = (
    ("resolve the dependencies of a request and its sub-dependencies", "fastapi/dependencies/"),
    ("include a router with a prefix in an APIRouter", "fastapi/routing.py"),
    ("exception raised to return an HTTP error to the client", "fastapi/exceptions.py"),
    ("generate the OpenAPI schema of an application", "fastapi/openapi/utils.py"),
)


class NightlyError(RuntimeError):
    """The update stopped. The message goes to the admin and the job's log: it never holds a
    secret."""


@dataclass(frozen=True)
class Pin:
    """What Railway serves: the archive's address and hash."""

    url: str
    sha256: str


@dataclass(frozen=True)
class Decision:
    action: Literal["none", "held", "update"]
    live: str
    newest: str
    pin: Pin
    published: Pin | None = None  # the newest release's archive, when there is one already


@dataclass
class Result:
    old: str
    new: str
    commit: str
    cost_usd: float = 0.0
    points: tuple[int, int] | None = None  # before, after
    files_changed: int | None = None


def version(release: str) -> tuple[int, ...]:
    if not _RELEASE.fullmatch(release):
        raise NightlyError(f"{release!r} is not a release number this job understands")
    return tuple(int(part) for part in release.split("."))


def _owner_repo(url: str) -> str:
    """``https://github.com/fastapi/fastapi.git`` -> ``fastapi/fastapi``."""
    return url.removesuffix(".git").rstrip("/").split("github.com/", 1)[-1]


def archive_name(repo: str, release: str) -> str:
    return f"codegraph-index-{repo}-{release}.tar.gz"


# --- The two services -------------------------------------------------------------------------


class GitHub:
    """The target's releases (public), and this repository's (where the archives are)."""

    def __init__(
        self, token: str, repository: str, *, transport: httpx.BaseTransport | None = None
    ) -> None:
        self.repository = repository
        self._client = httpx.Client(
            transport=transport,
            timeout=httpx.Timeout(30, write=300, read=300),
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "codegraph-nightly/1.0",
            },
        )

    def _call(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            response = self._client.request(method, url, **kwargs)
        except httpx.HTTPError as err:
            raise NightlyError(f"GitHub is not reachable ({type(err).__name__})") from None
        if response.status_code == 404 and method == "GET":
            return response
        if not response.is_success:
            raise NightlyError(f"GitHub answered {response.status_code} to {method} a release")
        return response

    def newest(self, target_url: str) -> str:
        """The target's newest full release (GitHub leaves out drafts and pre-releases)."""
        found = self._call("GET", f"{GITHUB_API}/repos/{_owner_repo(target_url)}/releases/latest")
        if found.status_code == 404:
            raise NightlyError("the target repository has no release")
        return str(found.json()["tag_name"])

    def asset_name(self, url: str) -> str:
        if not url.startswith(f"{GITHUB_API}/repos/{self.repository}/releases/assets/"):
            raise NightlyError("the live SERVE_BUNDLE_URL is not an asset of this repository")
        found = self._call("GET", url)
        if found.status_code == 404:
            raise NightlyError("the live archive is not among this repository's releases")
        return str(found.json()["name"])

    def published(self, repo: str, release: str) -> Pin | None:
        """The archive of ``release``, if one was published."""
        found = self._call(
            "GET", f"{GITHUB_API}/repos/{self.repository}/releases/tags/index-{repo}-{release}"
        )
        if found.status_code == 404:
            return None
        for asset in found.json()["assets"]:
            digest = str(asset.get("digest") or "")
            if asset["name"] == archive_name(repo, release) and digest.startswith("sha256:"):
                return Pin(asset["url"], digest.removeprefix("sha256:"))
        raise NightlyError(f"the release index-{repo}-{release} has no usable archive")

    def publish(self, repo: str, release: str, archive: Path, sha256: str) -> Pin:
        """Upload to a draft, then publish it: a release is either whole or not there."""
        draft = self._call(
            "POST",
            f"{GITHUB_API}/repos/{self.repository}/releases",
            json={
                "tag_name": f"index-{repo}-{release}",
                "name": f"Served index: {repo} {release}",
                "body": f"Built by the nightly update (12.13).\n\nSHA-256: `{sha256}`",
                "draft": True,
            },
        ).json()
        with archive.open("rb") as handle:
            asset = self._call(
                "POST",
                str(draft["upload_url"]).split("{", 1)[0],
                params={"name": archive_name(repo, release)},
                content=handle,
                headers={
                    "Content-Type": "application/gzip",
                    "Content-Length": str(archive.stat().st_size),
                },
            ).json()
        if asset.get("digest") not in (None, f"sha256:{sha256}"):
            raise NightlyError("GitHub stored another file than the one uploaded")
        self._call("PATCH", str(draft["url"]), json={"draft": False})
        return Pin(str(asset["url"]), sha256)


class Railway:
    """One service of the one environment the project token is for."""

    def __init__(
        self, token: str, service_id: str, *, transport: httpx.BaseTransport | None = None
    ) -> None:
        self.service_id = service_id
        self._client = httpx.Client(
            transport=transport,
            timeout=30,
            headers={"Project-Access-Token": token, "User-Agent": "codegraph-nightly/1.0"},
        )
        scope = self._ask("query { projectToken { projectId environmentId } }")["projectToken"]
        self._scope = {
            "projectId": scope["projectId"],
            "environmentId": scope["environmentId"],
            "serviceId": service_id,
        }

    def _ask(self, query: str, **variables: Any) -> dict[str, Any]:
        """The answer's data. An error never quotes the answer: it could hold a variable."""
        try:
            response = self._client.post(RAILWAY_API, json={"query": query, "variables": variables})
            body = response.json()
        except (httpx.HTTPError, ValueError) as err:
            raise NightlyError(f"Railway did not answer ({type(err).__name__})") from None
        if not isinstance(body, dict) or body.get("errors") or not body.get("data"):
            what = query.split("{", 2)[1].split("(")[0].strip()
            raise NightlyError(f"Railway refused {what!r} (HTTP {response.status_code})")
        return body["data"]

    def pin(self) -> Pin:
        found = self._ask(
            "query($projectId: String!, $environmentId: String!, $serviceId: String) {"
            " variables(projectId: $projectId, environmentId: $environmentId,"
            " serviceId: $serviceId) }",
            **self._scope,
        )["variables"]
        try:  # only these two leave this method
            return Pin(found["SERVE_BUNDLE_URL"], found["SERVE_BUNDLE_SHA256"].lower())
        except KeyError as err:
            raise NightlyError(f"Railway's API service has no readable {err.args[0]}") from None

    def set_pin(self, pin: Pin) -> None:
        """Both variables in one change, which starts one deployment. The others stay."""
        self._ask(
            "mutation($input: VariableCollectionUpsertInput!)"
            " { variableCollectionUpsert(input: $input) }",
            input={
                **self._scope,
                "variables": {"SERVE_BUNDLE_URL": pin.url, "SERVE_BUNDLE_SHA256": pin.sha256},
                "replace": False,
            },
        )

    def newest_deployment(self) -> tuple[str, str]:
        """The service's newest deployment: its id and status."""
        edges = self._ask(
            "query($input: DeploymentListInput!)"
            " { deployments(input: $input, first: 1) { edges { node { id status } } } }",
            input=self._scope,
        )["deployments"]["edges"]
        if not edges:
            return "", ""
        return edges[0]["node"]["id"], edges[0]["node"]["status"]


# --- 1. Is there anything to do? --------------------------------------------------------------


def decide(settings: Settings, github: GitHub, railway: Railway, *, retry: bool) -> Decision:
    repo = repo_name(settings.target_repo_url)
    pin = railway.pin()
    name = github.asset_name(pin.url)
    prefix, suffix = f"codegraph-index-{repo}-", ".tar.gz"
    if not (name.startswith(prefix) and name.endswith(suffix)):
        raise NightlyError(f"the live archive's name, {name!r}, does not say its release")
    live = name[len(prefix) : -len(suffix)]
    newest = github.newest(settings.target_repo_url)
    if version(newest) <= version(live):
        return Decision("none", live, newest, pin)
    published = github.published(repo, newest)
    action: Literal["held", "update"] = "held" if published and not retry else "update"
    return Decision(action, live, newest, pin, published)


# --- 2 and 3. Build and test ------------------------------------------------------------------


def job_settings(settings: Settings, folder: Path, pin: Pin, token: str) -> Settings:
    """The job's own folders and the archive to fetch; the rest is the application's."""
    return settings.model_copy(
        update={
            "data_dir": folder,
            "graph_dir": folder / "graph",
            "serve_bundle_dir": folder / "serve",
            "serve_bundle_url": pin.url,
            "serve_bundle_sha256": pin.sha256,
            "serve_fetch_token": SecretStr(token),
        }
    )


def seed_base(settings: Settings, bundle: Bundle) -> None:
    """Put the live bundle's chunks and graph where the update looks for its base, so it
    chunks only the files that changed."""
    from codegraph.graph.store import graph_paths

    m = bundle.manifest
    chunks, stats = output_paths(settings.chunks_dir, m.repo, m.commit)
    chunks.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(bundle.root / CHUNKS, chunks)
    stats.write_text(
        json.dumps(
            {
                "repo": m.repo,
                "commit": m.commit,
                "chunker_version": m.chunker.version,
                "include": list(m.chunker.include),
                "exclude": list(m.chunker.exclude),
                "max_tokens": m.chunker.max_tokens,
            }
        ),
        encoding="utf-8",
    )
    graph = graph_paths(settings.graph_dir, m.repo, m.commit)[0]
    graph.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(bundle.root / GRAPH, graph)


@contextmanager
def working_collections(settings: Settings, client: "QdrantClient") -> Iterator[None]:
    """The job's two collections, gone before and after."""
    if settings.qdrant_collection in (WORKING, REHEARSAL):
        raise NightlyError("QDRANT_COLLECTION has the name of a working collection")

    def drop() -> None:
        for name in (WORKING, REHEARSAL):
            if client.collection_exists(name):
                client.delete_collection(name)

    drop()
    try:
        yield
    finally:
        drop()


def check_size(old: int, new: int) -> None:
    low, high = SIZE_RANGE
    if not low * old <= new <= high * old:
        raise NightlyError(
            f"the new index has {new:,} parts and the live one {old:,}: too different to "
            "switch without a look"
        )


def check_answers(search: Callable[[str], list[str]]) -> None:
    """The probes: ``search`` gives the files of the first results."""
    missed = [q for q, path in PROBES if not any(f.startswith(path) for f in search(q))]
    if len(missed) > 1:
        raise NightlyError(f"test searches did not find what they should: {'; '.join(missed)}")


def rehearse(settings: Settings, archive: Path, folder: Path, client: "QdrantClient") -> int:
    """Unpack the new archive and restore it as the API will, open it, load its graph and
    search it. Returns its points."""
    from codegraph.graph.show import load_graph
    from codegraph.retrieval.retriever import HybridRetriever, RetrievalConfig

    shutil.rmtree(folder, ignore_errors=True)
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(folder, filter="data")
    (root,) = folder.iterdir()
    restore_snapshot(settings, root, REHEARSAL, client=client, force=True)
    served = open_served(settings, client, REHEARSAL, bundle_dir=folder)
    load_graph(settings, served.target)
    retriever = HybridRetriever.from_settings(settings, collection=REHEARSAL)
    config = RetrievalConfig(top_k=10)
    check_answers(lambda q: [c.chunk.file_path for c in retriever.search(q, config).chunks])
    return served.info.points


def build(
    settings: Settings,
    decision: Decision,
    *,
    token: str,
    folder: Path,
    dry_run: bool,
    say: Callable[[str], None],
) -> tuple[Result, Path | None, str]:
    """The new release's archive, tested, and its SHA-256 (no archive on a dry run)."""
    from codegraph.incremental import format_run, run_index_update

    mine = job_settings(settings, folder, decision.pin, token)
    working = mine.model_copy(update={"serve_collection": WORKING})
    client = connect_qdrant(mine, timeout=600)
    try:
        with working_collections(mine, client):
            if bootstrap(working, client=client) == "qdrant-unreachable":
                raise NightlyError("the job's Qdrant does not answer")
            live = open_served(mine, client, WORKING)
            if live.bundle.manifest.release not in (None, decision.live):
                raise NightlyError("the live archive's name and content disagree on the release")
            seed_base(mine, live.bundle)
            move = {"to_ref": decision.newest, "collection": WORKING, "client": client}
            priced = run_index_update(mine, dry_run=True, **move)
            say(format_run(priced))
            plan = priced.plan.summary()
            limit = settings.nightly_max_cost_usd
            if plan["cost_usd"] is None or plan["cost_usd"] > limit:
                cost = "unknown" if plan["cost_usd"] is None else f"${plan['cost_usd']:.2f}"
                raise NightlyError(f"the update's price is {cost}, over the ${limit:.2f} limit")
            result = Result(
                old=decision.live,
                new=decision.newest,
                commit=priced.target_commit,
                cost_usd=plan["cost_usd"],
                points=(live.info.points, plan["points"]),
                files_changed=len(priced.chunks.changes.touched),
            )
            check_size(*result.points)
            if dry_run:
                return result, None, ""
            done = run_index_update(mine, **move)
            say(format_run(done))
            assert done.report is not None
            result.cost_usd = done.report.embedding["cost_usd"]
            written = write_bundle(
                mine,
                WORKING,
                client=client,
                out_dir=folder / "next",
                release=decision.newest,
                snapshot=True,
                force=True,
            )
            archive = folder / archive_name(written.manifest.repo, decision.newest)
            archive.unlink(missing_ok=True)
            sha256, _ = pack_bundle(written.path, archive)
            points = rehearse(mine, archive, folder / "rehearsal", client)
            if points != done.report.points:
                raise NightlyError(f"the restored index has {points} parts, not {result.points[1]}")
            return result, archive, sha256
    finally:
        client.close()


# --- 5 and 6. Switch and confirm --------------------------------------------------------------


def served_now(public_url: str, *, transport: httpx.BaseTransport | None = None) -> str | None:
    """The release the site says it serves, or None while it says nothing useful."""
    try:
        with httpx.Client(transport=transport, timeout=15) as client:
            found = client.get(f"{public_url.rstrip('/')}/status").json()
        return found.get("release") if found.get("state") == "ready" else None
    except (httpx.HTTPError, ValueError, AttributeError):
        return None


def _go_live(
    railway: Railway,
    pin: Pin,
    release: str,
    status: Callable[[], str | None],
    *,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> str | None:
    """Pin, wait for the deployment it starts, then for the site. The problem, or None."""
    before, _ = railway.newest_deployment()
    railway.set_pin(pin)
    start = clock()
    deadline = start + DEPLOY_WAIT_S
    while True:
        try:
            newest, state = railway.newest_deployment()
        except NightlyError:  # one missed answer is not a failed deployment
            newest, state = before, ""
        if newest != before:
            if state == "SUCCESS":
                break
            if state in _ENDED_BADLY:
                return f"Railway's deployment ended as {state}"
            if state == "WAITING" and clock() - start >= HELD_WAIT_S:
                return (
                    "Railway holds the deployment until GitHub's runs end, this one included "
                    "(turn off Wait for CI: api, Settings, Source)"
                )
        if clock() >= deadline:
            return "Railway's deployment did not finish in time"
        sleep(POLL_S)
    deadline = clock() + STATUS_WAIT_S
    while status() != release:
        if clock() >= deadline:
            return f"the site did not start serving {release}"
        sleep(POLL_S)
    return None


def switch(
    railway: Railway,
    new: Pin,
    old: Pin,
    releases: tuple[str, str],
    status: Callable[[], str | None],
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Serve ``new``; if that fails, serve ``old`` again and raise."""
    old_release, new_release = releases
    if status() != old_release:
        raise NightlyError(
            f"the site does not say it serves {old_release}, so a switch could not be checked"
        )
    if railway.pin() != old:
        raise NightlyError("the live index changed while the new one was built")
    how = {"sleep": sleep, "clock": clock}
    try:
        problem = _go_live(railway, new, new_release, status, **how)
    except NightlyError as err:
        problem = str(err)
        if railway.pin() == old:  # the change itself was refused: nothing to undo
            raise NightlyError(f"{problem}. Nothing was switched") from None
    if problem is None:
        return
    try:
        undone = _go_live(railway, old, old_release, status, **how)
    except NightlyError as err:
        undone = str(err)
    if undone is None:
        raise NightlyError(f"{problem}. The site is back on {old_release}")
    if status() == old_release:
        raise NightlyError(
            f"{problem}. The site is up and says it serves {old_release}, but going back was not "
            f"confirmed: {undone}"
        )
    raise NightlyError(
        f"{problem}, and going back to {old_release} failed too: {undone}. THE SITE MAY BE DOWN. "
        "In Railway, open api, Variables, and check SERVE_BUNDLE_URL and SERVE_BUNDLE_SHA256"
    )


# --- The job ----------------------------------------------------------------------------------


@dataclass
class Services:
    github: GitHub
    railway: Railway
    status: Callable[[], str | None]
    send: Callable[["Email"], None]


def services(settings: Settings) -> Services:
    """The real ones, or ``NightlyError`` naming what is not set."""
    from codegraph.api.mail import make_mailer

    needed = {
        "RAILWAY_TOKEN": settings.railway_token,
        "RAILWAY_SERVICE_ID": settings.railway_service_id,
        "GITHUB_TOKEN": settings.github_token,
        "GITHUB_REPOSITORY": settings.github_repository,
        "APP_ADMIN_EMAIL": settings.app_admin_email,
    }
    missing = [name for name, value in needed.items() if not _plain(value)]
    if missing:
        raise NightlyError(f"not set: {', '.join(missing)}")
    return Services(
        github=GitHub(_plain(settings.github_token), _plain(settings.github_repository)),
        railway=Railway(_plain(settings.railway_token), _plain(settings.railway_service_id)),
        status=lambda: served_now(settings.app_public_url),
        send=make_mailer(settings).send,
    )


def _plain(value: SecretStr | str | None) -> str:
    return (value.get_secret_value() if isinstance(value, SecretStr) else value or "").strip()


def explain(err: Exception) -> str:
    """What to tell the admin: our own words, or only the kind of anyone else's error."""
    from codegraph.retrieval.update import UpdateError

    if isinstance(err, NightlyError | BundleError | UpdateError):
        return str(err)
    if isinstance(err, subprocess.CalledProcessError):
        return f"a git command failed ({' '.join(map(str, err.cmd[:2]))})"
    return f"an unexpected {type(err).__name__}: the job's log has the details"


def run_update(
    settings: Settings,
    on: Services,
    decision: Decision,
    *,
    folder: Path,
    dry_run: bool = False,
    say: Callable[[str], None] = print,
    builder: Callable[..., tuple[Result, Path | None, str]] = build,
    switcher: Callable[..., None] = switch,
) -> Result:
    """Steps 2 to 6. Raises when the site did not move to the new release."""
    repo = repo_name(settings.target_repo_url)
    if not dry_run and on.status() != decision.live:  # before anything is paid for
        raise NightlyError(
            f"{settings.app_public_url}/status does not say the site serves {decision.live}"
        )
    pin = decision.published
    if pin is None or dry_run:
        result, archive, sha256 = builder(
            settings,
            decision,
            token=_plain(settings.github_token),
            folder=folder,
            dry_run=dry_run,
            say=say,
        )
        if archive is None:
            return result
        pin = on.github.publish(repo, decision.newest, archive, sha256)
        say(f"published index-{repo}-{decision.newest}")
    else:
        say(f"using the archive already published for {decision.newest}")
        result = Result(decision.live, decision.newest, commit="")
    switcher(on.railway, pin, decision.pin, (decision.live, decision.newest), on.status)
    say(f"the site serves {decision.newest}")
    return result


def nightly(
    settings: Settings,
    *,
    check_only: bool = False,
    dry_run: bool = False,
    retry: bool = False,
    folder: Path,
    run_url: str | None = None,
    say: Callable[[str], None] = print,
    on: Services | None = None,
    **steps: Any,
) -> tuple[int, Decision | None]:
    """The whole job: its exit code, and what was decided. A change or a failure is emailed; a
    night with nothing to do, a check and a dry run are not."""
    from codegraph.api.mail import MailError, nightly_failure_email, nightly_success_email

    admin, site = settings.app_admin_email or "", settings.app_public_url.rstrip("/")
    decision = None
    try:
        on = on or services(settings)
        decision = decide(settings, on.github, on.railway, retry=retry)
        say(f"live {decision.live}, newest {decision.newest}: {decision.action}")
        if decision.action == "held":
            say("its archive is published but did not go live: run again with --retry")
        if check_only or decision.action != "update":
            return 0, decision
        result = run_update(
            settings, on, decision, folder=folder, dry_run=dry_run, say=say, **steps
        )
        if dry_run:
            say(f"dry run: {result.new} would cost ${result.cost_usd:.4f}; nothing was changed")
            return 0, decision
        email = nightly_success_email(admin, result, site)
        code = 0
    except Exception as err:
        logger.exception("the nightly update failed")
        reason = explain(err)
        say(f"error: {reason}")
        if on is None or dry_run:
            return 1, decision
        email = nightly_failure_email(admin, reason, decision, site, run_url)
        code = 1
    try:
        on.send(email)
    except MailError as err:
        say(f"warning: the email was not sent: {err}")
    return code, decision
