from pathlib import Path

import pytest

from codegraph.config import Settings
from codegraph.graph.definitions import build_definitions
from codegraph.graph.depends import DependsResult, build_depends
from codegraph.graph.imports import build_imports
from codegraph.graph.references import build_references
from codegraph.graph.schema import GraphFingerprint
from codegraph.graph.store import NetworkXGraphStore
from codegraph.ingestion.chunk import read_chunks
from codegraph.ingestion.files import discover_files
from codegraph.ingestion.pipeline import chunk_files, output_paths

FIXTURE = Path(__file__).parent / "fixtures" / "graph_pkg"
INCLUDE = ["pkg/**/*.py", "tests/**/*.py", "docs_src/**/*.py"]
FINGERPRINT = GraphFingerprint(
    builder_version=1, repo="pkg", commit="0" * 40, chunks_sha256="0" * 64
)


def build_all(root: Path, include, chunks=None) -> tuple[DependsResult, NetworkXGraphStore]:
    files = discover_files(root, include)
    if chunks is None:
        chunks = chunk_files(files, repo="pkg", commit="0" * 40, max_tokens=1500).chunks
    definitions = build_definitions(files, chunks, NetworkXGraphStore(FINGERPRINT))
    _, resolver = build_imports(definitions)
    builder = build_references(definitions, resolver)
    return build_depends(builder), definitions.store


@pytest.fixture(scope="module")
def built() -> tuple[DependsResult, NetworkXGraphStore]:
    return build_all(FIXTURE, INCLUDE)


def sites(store: NetworkXGraphStore) -> set[tuple]:
    return {
        (s.line, e.source, e.target, s.rule, s.via, s.form, s.scopes, s.use_cache)
        for e in store.edges("REFERENCES")
        for s in e.sites
    }


A = "pkg.deps.endpoint_a"
GET_DB = "pkg.deps.get_db"

# Every REFERENCES site in pkg/deps.py, checked by hand.
EXPECTED = {
    # FastAPI(dependencies=[...]) and include_router(..., dependencies=[...]): the module
    (10, "pkg.deps", "pkg.core.helper@2", "scope", "Depends", "dependencies", None, None),
    (58, "pkg.deps", GET_DB, "scope", "Depends", "dependencies", None, None),
    # a route decorator's dependencies belong to the decorated function
    (33, A, GET_DB, "scope", "Depends", "dependencies", None, None),
    (33, A, "pkg.core.helper@2", "scope", "Security", "dependencies", ("read",), None),
    (35, A, GET_DB, "scope", "Depends", "default", None, None),
    # a callable instance of an External class
    (
        36,
        A,
        "fastapi.security.OAuth2PasswordBearer.__call__",
        "constructor_type",
        "Depends",
        "annotated",
        None,
        None,
    ),
    # CurrentDb = Annotated[int, Depends(get_db)]: the site is the parameter's line
    (37, A, GET_DB, "scope", "Depends", "alias", None, None),
    # Depends() points at the annotated class
    (38, A, "pkg.core.Base", "scope", "Depends", "no_argument", None, None),
    (39, A, "pkg.core.Base", "scope", "Depends", "no_argument", None, None),
    (40, A, GET_DB, "scope", "Security", "default", ("me", "items"), None),
    (41, A, GET_DB, "scope", "Depends", "default", None, False),
    # a callable instance of an in-repo class, by name and built in place
    (42, A, "pkg.deps.Checker.__call__", "constructor_type", "Depends", "default", None, None),
    (43, A, "pkg.deps.Checker.__call__", "constructor_type", "Depends", "default", None, None),
    # a bound method of a typed instance
    (44, A, "pkg.core.Router.make", "constructor_type", "Depends", "default", None, None),
    (45, A, GET_DB, "scope", "Depends", "default", None, None),  # dependency=get_db
    (54, "pkg.deps.endpoint_b", GET_DB, "scope", "Depends", "alias", None, None),
}


def test_every_depends_site_in_the_fixture(built) -> None:
    assert sites(built[1]) == EXPECTED


def test_unresolved_and_other_depends_calls(built) -> None:
    result = built[0]
    assert {(u.line, u.dependency, u.reason) for u in result.unresolved} == {
        (46, "lambda: 1", "dynamic"),
        (47, "not_defined", "unbound"),
        # pkg/no_types.py: an attribute of a ModuleType parameter gives no type
        (16, "mod.dependency_c", "dynamic"),
    }
    # 19 calls resolve to Depends or Security (18 in pkg/deps.py, 1 in pkg/no_types.py);
    # Depends_local(get_db) is not one of them
    assert result.calls == 19
    assert result.referenced == 15  # the alias's one call serves two parameters
    assert result.other == 1  # probe = Depends(get_db) is in no recognized position
    assert result.sites_by_form == {
        "default": 7,
        "dependencies": 4,
        "alias": 2,
        "no_argument": 2,
        "annotated": 1,
    }


def test_a_local_function_named_like_depends_is_ignored(built) -> None:
    lines = {site[0] for site in sites(built[1])}
    assert 48 not in lines  # plain=Depends_local(get_db)


def test_depends_calls_are_still_calls(built) -> None:
    # defaults and annotations run in the enclosing scope, so the module makes the calls
    store = built[1]
    contexts = {
        (e.target, site.context)
        for e in store.out_edges("pkg.deps", types=["CALLS"])
        for site in e.sites
    }
    assert ("fastapi.Depends", "signature") in contexts
    assert ("fastapi.Security", "signature") in contexts
    assert ("fastapi.Depends", "decorator") in contexts


# --- the real repo -------------------------------------------------------------


@pytest.mark.repo
def test_real_docs_examples() -> None:
    settings = Settings()
    repo_root = settings.repos_dir / "fastapi"
    chunks_path, _ = output_paths(settings.chunks_dir, "fastapi", settings.target_repo_commit)
    if not repo_root.exists() or not chunks_path.exists():
        pytest.skip("needs the cloned repo and its chunks (codegraph repo clone, codegraph chunk)")
    result, store = build_all(repo_root, settings.index_include, read_chunks(chunks_path))

    def refs(source: str) -> dict[str, tuple]:
        return {
            e.target: tuple((s.via, s.form, s.rule) for s in e.sites)
            for e in store.out_edges(source, types=["REFERENCES"])
        }

    # examples outside the evaluation dataset's gold
    checker = refs("docs_src.dependencies.tutorial011.read_query_check")
    assert checker == {
        "docs_src.dependencies.tutorial011.FixedContentQueryChecker.__call__": (
            ("Depends", "annotated", "constructor_type"),
        )
    }
    app_wide = refs("docs_src.dependencies.tutorial012")
    assert set(app_wide) == {
        "docs_src.dependencies.tutorial012.verify_token",
        "docs_src.dependencies.tutorial012.verify_key",
    }
    # OAuth2PasswordBearer is FastAPI's own class here, so the edge reaches its __call__
    user = refs("docs_src.security.tutorial003.get_current_user")
    assert list(user) == ["fastapi.security.oauth2.OAuth2PasswordBearer.__call__"]
    # the rest are declarations built inside tests (declaration = Depends(...)),
    # FastAPI's own Depends implementation, and dynamic dependencies
    assert result.calls > 400 and result.referenced / result.calls > 0.85
    assert {u.reason for u in result.unresolved} <= {"dynamic", "unbound"}
