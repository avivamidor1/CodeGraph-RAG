"""``codegraph doctor``: check that every service the project depends on works.

Each check makes one small, cheap, real call and returns a CheckResult:
    qdrant          server reachable, version
    qdrant-index    the collection exists and matches the chunks file (warns before the first build)
    langfuse        keys accepted by the configured Langfuse
    anthropic       key valid, both configured Claude model IDs exist (free Models API)
    voyage-embed    voyage-code-4 returns an embedding
    voyage-rerank   rerank-3 ranks a relevant snippet first (warns if only the fallback works)
    jev             Jev answers one Choice question
    serve-index     the app's collection (SERVE_COLLECTION) and its serving bundle (Stage 10.14)
    serve-api       the API at APP_HOST:APP_PORT answers /readyz (warns when it is not running)
    app-store       the API's store (Postgres or SQLite) answers, its migrations applied (12.2)
    email           Resend accepts the key (nothing is sent; 12.10)
    public-url      the UI at APP_PUBLIC_URL answers over HTTPS (12.10)

A check never raises: errors, including a missing key, become a "fail" result.
Messages come from the SDKs' exceptions and never include key values.
"""

from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from typing import Literal

from codegraph.config import MissingSecretError, Settings

Status = Literal["pass", "warn", "fail"]


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: Status
    detail: str


Check = Callable[[Settings], CheckResult]

_MAX_DETAIL = 240
_TIMEOUT_S = 30.0


def _short(err: BaseException) -> str:
    text = f"{type(err).__name__}: {' '.join(str(err).split()) or '(no message)'}"
    if len(text) > _MAX_DETAIL:
        text = text[: _MAX_DETAIL - 3] + "..."
    return text


def guarded(name: str) -> Callable[[Callable[[Settings], CheckResult]], Check]:
    """Turn any exception from a check into a "fail" result."""

    def decorator(fn: Callable[[Settings], CheckResult]) -> Check:
        @wraps(fn)
        def wrapper(settings: Settings) -> CheckResult:
            try:
                return fn(settings)
            except MissingSecretError as err:
                return CheckResult(name, "fail", str(err))
            except Exception as err:
                return CheckResult(name, "fail", _short(err))

        wrapper.check_name = name  # type: ignore[attr-defined]
        return wrapper

    return decorator


# --- Sample inputs: a tiny code-retrieval case, so results are meaningful. ---

_RELEVANT = "def add(a: int, b: int) -> int:\n    return a + b"
_IRRELEVANT = "def fetch(url: str) -> bytes:\n    return urllib.request.urlopen(url).read()"
_QUERY = "Which function adds two numbers?"


@guarded("qdrant")
def check_qdrant(settings: Settings) -> CheckResult:
    from codegraph.qdrant import connect_qdrant

    client = connect_qdrant(settings, timeout=int(_TIMEOUT_S))
    try:
        version = client.info().version
        collections = len(client.get_collections().collections)
    finally:
        client.close()
    return CheckResult(
        "qdrant", "pass", f"v{version} at {settings.qdrant_url}, {collections} collection(s)"
    )


@guarded("qdrant-index")
def check_qdrant_index(settings: Settings) -> CheckResult:
    from codegraph.ingestion.pipeline import output_paths
    from codegraph.ingestion.repo import repo_name
    from codegraph.qdrant import connect_qdrant
    from codegraph.retrieval.index import file_sha256, read_index_info

    name = settings.qdrant_collection
    chunks_path, _ = output_paths(
        settings.chunks_dir, repo_name(settings.target_repo_url), settings.target_repo_commit
    )
    client = connect_qdrant(settings, timeout=int(_TIMEOUT_S))
    try:
        info = read_index_info(client, name)
    finally:
        client.close()
    if info is None:
        return CheckResult("qdrant-index", "warn", f"no collection {name!r}: run 'codegraph index'")
    if info.fingerprint is None:
        return CheckResult(
            "qdrant-index",
            "fail",
            f"{name!r} has no readable fingerprint: run 'codegraph index --recreate'",
        )
    fp = info.fingerprint
    problems = []
    if fp.embedding_model != settings.embedding_model:
        problems.append(f"built with {fp.embedding_model}, settings say {settings.embedding_model}")
    if fp.embedding_dimension != settings.embedding_dimension:
        problems.append(
            f"{fp.embedding_dimension} dims, settings say {settings.embedding_dimension}"
        )
    if not chunks_path.exists():
        problems.append(f"{chunks_path} is missing")
    else:
        if fp.chunks_sha256 != file_sha256(chunks_path):
            problems.append("the chunks file changed since the build")
        with chunks_path.open(encoding="utf-8") as lines:
            chunks = sum(1 for line in lines if line.strip())
        if info.points != chunks:
            problems.append(f"{info.points} points for {chunks} chunks")
    if problems:
        detail = "; ".join(problems) + ": run 'codegraph index --recreate'"
        return CheckResult("qdrant-index", "fail", f"{name!r}: {detail}")
    return CheckResult(
        "qdrant-index",
        "pass",
        f"{name!r}: {info.points} points, {fp.embedding_model} ({fp.embedding_dimension} dims), "
        f"commit {fp.commit[:7]}",
    )


@guarded("graph")
def check_graph(settings: Settings) -> CheckResult:
    """The code graph file exists and was built from the current chunks file."""
    import json

    from codegraph.graph.build import BUILDER_VERSION
    from codegraph.graph.schema import SCHEMA_VERSION
    from codegraph.graph.store import graph_paths
    from codegraph.ingestion.pipeline import output_paths
    from codegraph.ingestion.repo import repo_name
    from codegraph.retrieval.index import file_sha256

    repo = repo_name(settings.target_repo_url)
    graph_path, stats_path, _ = graph_paths(settings.graph_dir, repo, settings.target_repo_commit)
    if not graph_path.exists() or not stats_path.exists():
        return CheckResult(
            "graph", "warn", f"no graph in {settings.graph_dir}: run 'codegraph graph build'"
        )
    stats = json.loads(stats_path.read_text(encoding="utf-8"))
    chunks_path, _ = output_paths(settings.chunks_dir, repo, settings.target_repo_commit)
    problems = []
    if (
        stats.get("schema_version") != SCHEMA_VERSION
        or stats.get("builder_version") != BUILDER_VERSION
    ):
        problems.append("built by another version of the builder")
    if not chunks_path.exists():
        problems.append(f"{chunks_path} is missing")
    elif stats.get("chunks_sha256") != file_sha256(chunks_path):
        problems.append("the chunks file changed since the build")
    if problems:
        return CheckResult("graph", "fail", "; ".join(problems) + ": run 'codegraph graph build'")
    return CheckResult(
        "graph",
        "pass",
        f"{stats['nodes']['total']:,} nodes, "
        f"{sum(e['edges'] for e in stats['edges'].values()):,} edges, from the current chunks",
    )


@guarded("langfuse")
def check_langfuse(settings: Settings) -> CheckResult:
    from codegraph.tracing import check_connection, get_langfuse

    if check_connection(get_langfuse(settings)):
        return CheckResult("langfuse", "pass", f"keys accepted at {settings.langfuse_base_url}")
    return CheckResult("langfuse", "fail", f"keys rejected at {settings.langfuse_base_url}")


@guarded("anthropic")
def check_anthropic(settings: Settings) -> CheckResult:
    import anthropic

    client = anthropic.Anthropic(
        api_key=settings.require_secret("anthropic_api_key"), timeout=_TIMEOUT_S, max_retries=1
    )
    found = []
    for model_id in dict.fromkeys([settings.fast_llm_model, settings.answer_llm_model]):
        try:
            info = client.models.retrieve(model_id)
        except anthropic.NotFoundError:
            return CheckResult("anthropic", "fail", f"model {model_id!r} not found")
        found.append(f"{model_id} ({info.display_name})")
    return CheckResult("anthropic", "pass", "key valid; models: " + ", ".join(found))


def _voyage_client(settings: Settings):
    import voyageai

    return voyageai.Client(
        api_key=settings.require_secret("voyage_api_key"), max_retries=1, timeout=_TIMEOUT_S
    )


@guarded("voyage-embed")
def check_voyage_embed(settings: Settings) -> CheckResult:
    result = _voyage_client(settings).embed(
        [_RELEVANT], model=settings.embedding_model, input_type="document"
    )
    dims = len(result.embeddings[0])
    return CheckResult(
        "voyage-embed",
        "pass",
        f"{settings.embedding_model}: {dims}-dim vector ({result.total_tokens} tokens)",
    )


@guarded("voyage-rerank")
def check_voyage_rerank(settings: Settings) -> CheckResult:
    import voyageai

    client = _voyage_client(settings)
    docs = [_IRRELEVANT, _RELEVANT]
    status: Status = "pass"
    note = ""
    model = settings.reranker_model
    try:
        ranking = client.rerank(_QUERY, docs, model=model)
    except voyageai.error.InvalidRequestError as err:
        model = settings.reranker_fallback_model
        ranking = client.rerank(_QUERY, docs, model=model)
        status = "warn"
        note = f"; {settings.reranker_model} unavailable ({_short(err)}), using fallback"
    top = ranking.results[0]
    if top.index != 1:
        status = "warn"
        note += "; ranked the irrelevant snippet first"
    return CheckResult(
        "voyage-rerank", status, f"{model}: top score {top.relevance_score:.2f}{note}"
    )


@guarded("jev")
def check_jev(settings: Settings) -> CheckResult:
    from typesafe_sdk import Choice, TypeSafeClient

    with TypeSafeClient(
        api_key=settings.require_secret("typesafe_api_key"),
        model=settings.jev_model,
        timeout=_TIMEOUT_S,
    ) as client:
        response = client.system_one(
            state="Who calls solve_dependencies() in this codebase?",
            questions={
                "route": Choice(
                    instructions="Which retrieval route does this question about a codebase need?",
                    criteria={
                        "lookup": "Find code or docs that match what the question describes",
                        "structural": "Follow relationships between code: callers, callees, "
                        "imports, inheritance",
                    },
                )
            },
        )
    answer = response.answers["route"]
    return CheckResult(
        "jev",
        "pass",
        f"model {response.model}: route={answer.choice} (confidence {answer.confidence:.2f})",
    )


@guarded("serve-index")
def check_serve_index(settings: Settings) -> CheckResult:
    """The served collection matches a bundle whose files all match their hashes."""
    from codegraph.qdrant import connect_qdrant
    from codegraph.retrieval.index import read_index_info
    from codegraph.serving.bundle import open_served
    from codegraph.target import serve_collection

    name = serve_collection(settings)  # refuses QDRANT_COLLECTION before any call
    client = connect_qdrant(settings, timeout=int(_TIMEOUT_S))
    try:
        info = read_index_info(client, name)
        if info is None:
            return CheckResult(
                "serve-index", "warn", f"no collection {name!r}: run 'codegraph serve init'"
            )
        if info.update_in_progress:
            return CheckResult(
                "serve-index", "warn", f"{name!r} is being updated ({info.update_in_progress})"
            )
        served = open_served(settings, client, name)
    finally:
        client.close()
    m = served.bundle.manifest
    release = f" ({m.release})" if m.release else ""
    return CheckResult(
        "serve-index",
        "pass",
        f"{name!r}: {served.info.points} points at {m.commit[:7]}{release}, "
        f"bundle {served.bundle.root.name} verified ({len(m.source)} source files)",
    )


@guarded("serve-api")
def check_serve_api(settings: Settings) -> CheckResult:
    """The API's readiness, at APP_HOST:APP_PORT (loopback when it binds every address)."""
    import httpx

    host = settings.app_host
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    if ":" in host:
        host = f"[{host}]"
    url = f"http://{host}:{settings.app_port}/readyz"
    try:
        response = httpx.get(url, timeout=5.0)
    except httpx.TransportError:
        return CheckResult("serve-api", "warn", f"not running at {url}")
    body = (
        response.json()
        if response.headers.get("content-type", "").startswith("application/json")
        else {}
    )
    if response.status_code == 200:
        commit = str(body.get("commit") or "")[:7]
        return CheckResult("serve-api", "pass", f"ready at {url}, serving {commit}")
    checks = body.get("checks") or {}
    failing = ", ".join(f"{k}: {v}" for k, v in checks.items() if v != "ok") or "no details"
    return CheckResult(
        "serve-api",
        "fail",
        f"{url} answered {response.status_code} ({body.get('status')}; {failing})",
    )


@guarded("app-store")
def check_app_store(settings: Settings) -> CheckResult:
    """The API's own store answers, and its migrations are applied (the API applies missing
    ones when it starts; the doctor never writes)."""
    from codegraph.api.store import open_store

    url = settings.app_database_url
    if (url is None or not url.get_secret_value().strip()) and not (
        settings.cache_dir / "app.sqlite"
    ).exists():
        return CheckResult(
            "app-store", "warn", "SQLite, not created yet (the API creates it when it starts)"
        )
    store = open_store(settings, migrate=False)
    try:
        status = store.status()
        if status.applied:
            store.ping()
    finally:
        store.close()
    where = f"{status.backend} {status.where}"
    if status.applied < status.latest:
        return CheckResult(
            "app-store",
            "warn",
            f"{where}: migration {status.applied} of {status.latest} applied "
            "(the API applies the rest when it starts)",
        )
    return CheckResult("app-store", "pass", f"{where}, migration {status.applied}")


@guarded("email")
def check_email(settings: Settings) -> CheckResult:
    """The email backend is set up, and Resend knows the key. Nothing is sent: a key that may
    only send (as it should be) is refused the list of domains by that name."""
    import httpx

    from codegraph.api.mail import make_mailer

    make_mailer(settings)  # refuses a backend that could not do its job
    if settings.email_backend == "log":
        return CheckResult("email", "pass", "EMAIL_BACKEND=log: written to the log, not sent")
    key = settings.resend_api_key.get_secret_value().strip()  # make_mailer needs it too
    response = httpx.get(
        "https://api.resend.com/domains",
        headers={"Authorization": f"Bearer {key}", "User-Agent": "codegraph-api/1.0"},
        timeout=_TIMEOUT_S,
    )
    if response.is_success:
        return CheckResult(
            "email", "warn", "Resend accepts the key, but it has full access: use a sending one"
        )
    is_json = response.headers.get("content-type", "").startswith("application/json")
    name = str(response.json().get("name") or "") if is_json else ""
    if name == "restricted_api_key":
        return CheckResult("email", "pass", "Resend accepts the key (sending access only)")
    return CheckResult("email", "fail", f"Resend answered {response.status_code} {name}".rstrip())


@guarded("public-url")
def check_public_url(settings: Settings) -> CheckResult:
    """The address in the emails opens the UI, with a valid certificate when it is public."""
    from urllib.parse import urlsplit

    import httpx

    from codegraph.api.auth import is_loopback

    url = settings.app_public_url.rstrip("/")
    parts = urlsplit(url)
    local = is_loopback(parts.hostname or "")
    if not local and parts.scheme != "https":
        return CheckResult("public-url", "fail", f"{url} is not https: links carry a secret")
    try:
        response = httpx.get(f"{url}/", timeout=_TIMEOUT_S)
    except httpx.TransportError as exc:
        if local:
            return CheckResult("public-url", "warn", f"no UI running at {url}")
        return CheckResult("public-url", "fail", f"{url}: {_short(exc)}")
    status: Status = "pass" if response.status_code == 200 else "fail"
    return CheckResult("public-url", status, f"{url} answered {response.status_code}")


DEFAULT_CHECKS: tuple[Check, ...] = (
    check_qdrant,
    check_qdrant_index,
    check_graph,
    check_langfuse,
    check_anthropic,
    check_voyage_embed,
    check_voyage_rerank,
    check_jev,
    check_serve_index,
    check_serve_api,
    check_app_store,
    check_email,
    check_public_url,
)


# What the API calls (Stage 10.11, 'serve init'): not the evaluation's own index and graph.
SERVING_CHECKS: tuple[Check, ...] = (
    check_qdrant,
    check_serve_index,
    check_app_store,
    check_langfuse,
    check_anthropic,
    check_voyage_embed,
    check_voyage_rerank,
    check_jev,
)


def run_doctor(settings: Settings, checks: tuple[Check, ...] = DEFAULT_CHECKS) -> list[CheckResult]:
    return [check(settings) for check in checks]


def format_report(results: list[CheckResult]) -> str:
    width = max(len(r.name) for r in results)
    lines = [f"{r.status.upper():<4}  {r.name:<{width}}  {r.detail}" for r in results]
    failed = sum(r.status == "fail" for r in results)
    warned = sum(r.status == "warn" for r in results)
    summary = (
        f"{len(results) - failed - warned} passed, {warned} warning(s), {failed} failed"
        if failed or warned
        else f"all {len(results)} checks passed"
    )
    return "\n".join([*lines, "", summary])


def exit_code(results: list[CheckResult]) -> int:
    return 1 if any(r.status == "fail" for r in results) else 0
