"""R2: the names of a repository's locked dependencies, read without importing them."""

import json
from pathlib import Path

import pytest

from codegraph.graph.dependencies import (
    FORMAT,
    DependencyNames,
    LockError,
    dependencies_path,
    locked,
    read_package,
)
from codegraph.graph.names import NameLookup
from tests.test_names import build_repo

OUTSIDE = {
    "outside/__init__.py": "from outside.apps import Base as Base\nfrom ._model import *\n",
    "outside/_model.py": """\
__all__ = ["Model"]
class Meta(type): ...
class Model(metaclass=Meta):
    def dump(self, *, mode: str = "x"): ...
class Hidden: ...
""",
    "outside/apps.py": """\
from collections.abc import Mapping
from typing import Any, TypedDict, overload

from other.lib import Client


class Root(Mapping[str, Any]):
    version: int = 1


class Base(Root):
    def __init__(self, debug: bool = False, *, routes: list[str] | None = None) -> None:
        self.routes = routes

    def mount(self, path: str, app: Any, name: str | None = None) -> None: ...
    def url_for(self, name: str, /, **path_params: Any) -> str: ...


class Loose:
    def __getattr__(self, name: str) -> Any: ...


class Tester(Client): ...


class Settings(TypedDict, total=False):
    strip: bool


@overload
def pick(a: int) -> int: ...
@overload
def pick(a: int, b: int) -> int: ...
def pick(a, b=0, c=0): ...


class Session:
    def __init__(self, app: Any, secret_key: str) -> None: ...
""",
    # Each once made a real name look missing (2026-12-25).
    "outside/traps.py": """\
from dataclasses import dataclass
from typing import NamedTuple

from other.lib import Client
from outside.apps import Session


class Address(NamedTuple):
    host: str
    port: int


class Mixed(Client, Session): ...


@dataclass
class Choices:
    choices: list[str]

    def __init__(self, first: str, *choices: str) -> None: ...


class Holder:
    def dump_schema(self, mode: str = "x"): ...


def dump_schema(cls, mode="x"): ...
""",
    "outside/v1/__init__.py": "",
    "outside/v1/apps.py": "class Base:\n    def old(self): ...\nclass Session: ...\n",
    "outside/messages.py": "class Message:\n    def archive(self): ...\n",
    "outside/tools.py": "def helper(): ...\n",
}


@pytest.fixture(scope="module")
def names(tmp_path_factory: pytest.TempPathFactory) -> DependencyNames:
    root = tmp_path_factory.mktemp("packages")
    for name, text in OUTSIDE.items():
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    data = {
        "format": FORMAT,
        "packages": {"outside": "2.1.0"},
        "modules": read_package(root / "outside"),
    }
    assert "secret_key" in json.dumps(data) and "def " not in json.dumps(data)  # names only
    return DependencyNames(data)


@pytest.mark.parametrize(
    ("cls", "name", "answer"),
    [
        ("outside.apps.Base", "mount", "found"),
        ("outside.Base", "routes", "found"),  # through the re-export; set on self
        ("outside.apps.Base", "version", "found"),  # inherited
        ("outside.apps.Base", "keys", "found"),  # from the standard library's Mapping
        ("outside.apps.Base", "cron", "absent"),
        ("outside.Model", "dump", "found"),  # through a star import and __all__
        ("outside.Model", "cron", "unknown"),  # a metaclass may add it
        ("outside.apps.Loose", "cron", "unknown"),  # __getattr__ may
        ("outside.apps.Tester", "cron", "unknown"),  # its base is in no package read here
        ("outside.apps.Missing", "cron", "unknown"),
        ("outside.traps.Address", "port", "found"),
        ("outside.traps.Address", "count", "found"),  # a named tuple is a tuple
        ("outside.traps.Address", "_asdict", "found"),
        ("outside.traps.Address", "cron", "absent"),
    ],
)
def test_an_attribute_is_ruled_out_only_when_every_base_is_known(names, cls, name, answer) -> None:
    assert names.attribute(cls, name)[0] == answer


def test_signatures(names: DependencyNames) -> None:
    said = {
        n: names.signature(f"outside.apps.{n}")
        for n in ("Base.mount", "Base.url_for", "Base", "Settings", "pick", "Tester")
    }
    assert said["Base.mount"][1:] == (["path", "app", "name"], None, True)
    assert said["Base.url_for"][2] == "path_params"
    assert said["Base"][:2] == ("outside.apps.Base.__init__", ["debug", "routes"])
    assert said["Settings"][1:] == (["strip"], None, False)  # a dict: no unknown key raises
    assert said["pick"][1] == ["a", "b", "c"]  # the implementation, not an overload
    assert said["Tester"] is None
    assert names.signature("outside.traps.Mixed") is None  # Client's __init__ comes first
    assert names.signature("outside.traps.Address")[1] == ["host", "port"]
    assert names.signature("outside.traps.Choices")[1] == ["first"]  # its own __init__ wins


def test_a_package_s_own_exports_come_before_an_old_copy(names: DependencyNames) -> None:
    assert names.public("Base") == "outside.apps.Base"  # exported by the package itself
    assert names.public("Session") == "outside.apps.Session"  # outside.v1 holds an older one
    assert names.public("Hidden") is None


def test_the_lock_gives_the_version_and_its_hashes(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    lock.write_text(
        '[[package]]\nname = "outside"\nversion = "2.1.0"\n'
        'wheels = [{ url = "x", hash = "sha256:ab" }]\n',
        encoding="utf-8",
    )
    assert locked(lock, ["outside"]) == {"outside": ("2.1.0", ("sha256:ab",))}
    with pytest.raises(LockError, match="other"):
        locked(lock, ["other"])
    assert dependencies_path(Path("g/r-0.graph.json")).name == "r-0.dependencies.json"
    assert dependencies_path(Path("b/graph.json")).name == "dependencies.json"  # a bundle's
    assert DependencyNames.load(tmp_path / "none.json") is None


# --- in the lookup ----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def lookup(names: DependencyNames, tmp_path_factory: pytest.TempPathFactory) -> NameLookup:
    root = tmp_path_factory.mktemp("repo")
    chunks, store = build_repo(root)
    from codegraph.graph.context import ChunkStore

    return NameLookup(store, ChunkStore(chunks, root), names)


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("How does @app.cron run?", {"cron": "absent"}),  # the reason for all this
        ("What does app.mount('/x', other, name='y') do?", {"mount": "found", "name": "found"}),
        ("What does app.mount('/x', other, speed=1) do?", {"mount": "found", "speed": "absent"}),
        ("What does app.url_for('x', item_id=3) do?", {"url_for": "found", "item_id": "open"}),
        ("What does Reply(debug=1, speed=1) do?", {"debug": "found", "speed": "absent"}),
        ("What does message.archive() do?", {"archive": "found"}),
        ("What does message.shred() do?", {"shred": "absent"}),
        ("What does lib.tools.helper() do?", {"lib.tools.helper": "found"}),  # re-exported
        # classes the repository never writes
        ("What does Session(secret_key='x') do?", {"Session": "found", "secret_key": "found"}),
        ("What does outside.apps.Session(secret_key='x') do?",
         {"outside.apps.Session": "found", "secret_key": "found"}),
        ("What is outside.apps.Gone?", {"outside.apps.Gone": "absent"}),
        # one of the reader's own may have that name: nothing is ruled out
        ("What does Session(speed=1) do?", {"Session": "found"}),
        ("What does Hidden(x=1) do?", {}),  # not public
        ("What does dump_schema(cls=1) do?", {"dump_schema": "found", "cls": "found"}),
    ],
)  # fmt: skip
def test_the_lookup_settles_what_a_dependency_defines(lookup, question, expected) -> None:
    assert {f.name: f.verdict for f in lookup.check(question)} == expected


def test_what_a_dependency_defines_is_named_with_its_version(lookup: NameLookup) -> None:
    by_name = {f.name: f for f in lookup.check("app.url_for('x') or Reply(debug=1) or @app.cron")}
    assert by_name["url_for"].defined_by == "Outside 2.1.0"
    assert "`outside.apps.Base` (Outside 2.1.0)" in by_name["url_for"].text
    assert "code is not indexed" in by_name["url_for"].text
    assert "Outside 2.1.0" in by_name["cron"].text and "raises" not in by_name["cron"].text


def test_what_the_repository_re_exports_names_its_dependency(lookup: NameLookup) -> None:
    (helper,) = lookup.check("lib.tools.helper()")
    assert (helper.dependency, helper.defined_by) == ("outside.tools.helper", "Outside 2.1.0")


def test_only_a_function_call_is_said_to_raise(lookup: NameLookup) -> None:
    def text(question: str) -> str:
        return " ".join(f.text for f in lookup.check(question))

    assert "raises a `TypeError`" in text("app.mount('/x', other, speed=1)")
    assert "raises" not in text("outside.apps.Settings(speed=1)")
    assert "is not a key of `outside.apps.Settings`" in text("outside.apps.Settings(speed=1)")
