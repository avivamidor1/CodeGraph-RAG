"""R2 (retrieval-v2): the exact lookup of the names a question writes, on a small repository
that extends a package it does not index."""

from pathlib import Path

import pytest

from codegraph.graph.build import run_graph_build
from codegraph.graph.context import ChunkStore
from codegraph.graph.names import NameLookup
from codegraph.graph.store import NetworkXGraphStore
from codegraph.ingestion.chunk import write_chunks
from codegraph.ingestion.files import discover_files
from codegraph.ingestion.pipeline import chunk_files, output_paths

FILES = {
    "lib/__init__.py": "from lib.app import App as App\nfrom lib.app import Router as Router\n",
    "lib/app.py": """\
from typing import Any

from outside.apps import Base


class Mixin:
    def shared(self) -> None: ...


class Router(Mixin):
    prefix: str = ""

    def __init__(self, prefix: str = "", *, tags: list[str] | None = None) -> None:
        self.tags = tags

    def get(self, path: str, *, name: str | None = None) -> Any:
        return path


class App(Base):
    def __init__(self, title: str = "", **extra: Any) -> None:
        self.title = title
        self.io = None
        self.router = Router()

    def get(self, path: str, *, name: str | None = None) -> Any:
        return self.router.get(path, name=name)


class Plain(Router): ...


class Reply(Base): ...


def depends(call: Any = None, *, scopes: list[str] | None = None) -> Any:
    return call
""",
    # Two classes share a name; the examples import the dependency's.
    "lib/spec.py": "class Message:\n    text: str = ''\n\n\nclass Twin:\n    a: int = 1\n",
    "lib/spec2.py": "class Twin:\n    b: int = 1\n",
    # Defined only when an import fails, defined twice, and a function that calls its first
    # parameter cls: each once looked like a missing name (15,446 real names of FastAPI, 21 wrong).
    "lib/maybe.py": """\
from typing import overload

try:
    from outside.color import Color
except ImportError:

    class Color: ...


@overload
def pick(a: int) -> int: ...
@overload
def pick(a: int, b: int) -> int: ...
def pick(a, b=0, c=0):
    return a


def is_model(cls: type, strict: bool = False) -> bool:
    return True
""",
    "lib/tools.py": "from outside.tools import helper as helper\n\nLIMIT = 3\n",
    "docs_src/main.py": """\
from lib import App, Router

app = App()
router = Router(prefix="/x")


def read(app: App, router: Router):
    app.mount("/static", app)
    app.cached(ttl_seconds=3)


from outside.messages import Message

message = Message()


def send(message: Message): ...
""",
}


def build_repo(root: Path):  # type: ignore[no-untyped-def]
    include = ["lib/**/*.py", "docs_src/**/*.py"]
    for name, text in FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    commit = "0" * 40
    chunks = chunk_files(discover_files(root, include), repo="r", commit=commit, max_tokens=1500)
    path, _ = output_paths(root / "chunks", "r", commit)
    path.parent.mkdir(parents=True)
    write_chunks(path, chunks.chunks)
    built = run_graph_build(
        root,
        repo="r",
        commit=commit,
        include=include,
        exclude=[],
        chunks_path=path,
        graph_dir=root / "graph",
        langfuse=None,
    )
    return chunks.chunks, NetworkXGraphStore.load(built.graph_path)


@pytest.fixture(scope="module")
def lookup(tmp_path_factory: pytest.TempPathFactory) -> NameLookup:
    root = tmp_path_factory.mktemp("repo")
    chunks, store = build_repo(root)
    return NameLookup(store, ChunkStore(chunks, root))


def verdicts(lookup: NameLookup, question: str) -> dict[str, str]:
    return {f.name: f.verdict for f in lookup.check(question)}


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        # parameters: a closed signature settles it, **kwargs does not
        ('What does @router.get("/a", ttl=60) do?', {"get": "found", "ttl": "absent"}),
        ('What does router.get("/a", name="x") do?', {"get": "found", "name": "found"}),
        ('What does App(debug_level=3) do?', {"debug_level": "open"}),
        ('What does App(title="x") do?', {"title": "found"}),
        ("Does Router(version=2) work?", {"version": "absent"}),
        ("Does Plain(version=2, tags=[]) work?", {"version": "absent", "tags": "found"}),
        ('How does depends(get_user, roles=["a"]) compare?', {"roles": "absent"}),
        ("What does Reply(speed=1) do?", {"speed": "outside"}),  # its __init__ is inherited
        ("Is there a cache for Router.get, like ttl=60?", {"get": "found", "ttl": "absent"}),
        ("What does app.mount('/x', other, name='y') do?", {"mount": "found", "name": "outside"}),
        # attributes and decorators: only a class with no outside base settles it
        ("How does @app.cron run?", {"cron": "outside"}),
        ("How does @router.cron('* * *') run?", {"cron": "absent"}),
        ("What is router.tags, router.prefix and router.shared()?",
         {"tags": "found", "prefix": "found", "shared": "found"}),
        ("What does app.mount do?", {"mount": "found"}),  # the repository's own examples use it
        # a name shared by two classes means the one the examples import, or nothing
        ("What does message.archive() do?", {"archive": "outside"}),
        ("What does Message(archive=True) do?", {"archive": "outside"}),
        ("What does Twin(b=1) do?", {}),
        # a definition that may not be the one in use proves nothing
        ("What is lib.maybe.Color.as_hex?", {"as_hex": "outside"}),
        ("What does lib.maybe.pick(c=1) do?", {"lib.maybe.pick": "found", "c": "outside"}),
        ("What does lib.maybe.is_model(cls=int, deep=1) do?",
         {"lib.maybe.is_model": "found", "cls": "found", "deep": "absent"}),
        # modules and what they hold
        ("How do I use lib.graphql.GraphApp?", {"lib.graphql.GraphApp": "absent"}),
        ("What is lib.tools.helper?", {"lib.tools.helper": "found"}),
        ("What is lib.tools.LIMIT and lib.App?", {"lib.tools.LIMIT": "found", "lib.App": "found"}),
        # what the question's author defines, and plain words, are never looked up
        ("Does read_items(limit=3) or my_app.run() or asyncio.sleep(1) block?", {}),
        ("How does the built-in rate limiting work?", {}),
        ("What if my file is main.py and I call depends(get_db)?", {}),
    ],
)  # fmt: skip
def test_verdicts(lookup: NameLookup, question: str, expected: dict[str, str]) -> None:
    assert verdicts(lookup, question) == expected


def test_an_absent_parameter_lists_the_real_ones_with_their_place(lookup: NameLookup) -> None:
    (finding,) = (f for f in lookup.check('@router.get("/a", ttl=60)') if f.name == "ttl")
    assert "`ttl` is not a parameter of `lib.app.Router.get`" in finding.text
    assert "path, name" in finding.text and "lib/app.py:16" in finding.text


def test_only_a_complete_signature_says_that_the_call_fails(lookup: NameLookup) -> None:
    """The answer said "`timeout=30` has no effect" where the call raises a TypeError
    (lookup-025, 2026-12-25). It is said only where Python guarantees it."""
    said = {
        question: any("raises a `TypeError`" in f.text for f in lookup.check(question))
        for question in (
            '@router.get("/a", ttl=60)',  # complete, no **kwargs
            "Router(version=2)",
            "App(debug_level=3)",  # **extra takes it
            "Reply(speed=1)",  # the signature is a dependency's
            "@router.cron",  # an attribute, not an argument
            "lib.graphql.GraphApp",
        )
    }
    assert [q for q, yes in said.items() if yes] == [
        '@router.get("/a", ttl=60)',
        "Router(version=2)",
    ]


def test_a_name_that_may_come_from_a_dependency_says_so(lookup: NameLookup) -> None:
    (finding,) = lookup.check("@app.cron")
    assert "outside.apps.Base" in finding.text and "was not searched" in finding.text
    assert "not a parameter" not in finding.text and "does not exist" not in finding.text


def test_a_dependencys_name_that_the_docs_mention_still_names_the_dependency(
    lookup: NameLookup,
) -> None:
    """websocket.iter_json and response.delete_cookie are named in FastAPI's docs but defined by
    Starlette; a refusal must not deny them."""
    mount, get = lookup.check("app.mount and app.get")
    assert (mount.verdict, mount.dependency) == ("found", "outside.apps.Base")
    assert mount.mention == "example code (docs_src/main.py:8)"  # where, so nothing is guessed
    assert (get.verdict, get.dependency, get.mention) == ("found", None, None)


def test_an_argument_is_never_said_to_be_mentioned(lookup: NameLookup) -> None:
    """item_id is all over the docs, which says nothing about app.url_path_for(item_id=3)."""
    ttl = next(f for f in lookup.check("app.mount(ttl_seconds=3)") if f.name == "ttl_seconds")
    assert (ttl.verdict, ttl.mention) == ("outside", None)


def test_a_dependencys_name_that_nobody_mentions_has_no_mention(lookup: NameLookup) -> None:
    (cron,) = lookup.check("@app.cron")
    assert (cron.verdict, cron.mention) == ("outside", None)


def test_a_method_that_looks_like_a_file_ending_is_still_found(tmp_path: Path) -> None:
    """request.json was read as a file name."""
    chunks, store = build_repo(tmp_path)
    names = NameLookup(store, ChunkStore(chunks, tmp_path))
    assert verdicts(names, "What is app.io, and where is app.py or app.json?") == {"io": "found"}


def test_without_source_files_nothing_is_said(tmp_path: Path) -> None:
    chunks, store = build_repo(tmp_path)
    assert NameLookup(store, ChunkStore(chunks, None)).check("router.get('/a', ttl=60)") == ()
