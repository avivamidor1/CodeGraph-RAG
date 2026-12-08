from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from codegraph.ingestion.chunk import (
    Chunk,
    NameDeduper,
    child_qualified_name,
    content_hash,
    doc_qualified_name,
    estimate_tokens,
    make_chunk_id,
    read_chunks,
    slugify,
    split_chunk_id,
    write_chunks,
)

COMMIT = "0124309edd2a59c8413716739e267c4f4e6e2d14"
METHOD_SOURCE = (
    "    def add_api_route(self, path: str) -> None:\n        self.routes.append(path)\n"
)


def method_fields(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "chunk_id": "fastapi.routing.APIRouter.add_api_route",
        "qualified_name": "fastapi.routing.APIRouter.add_api_route",
        "kind": "method",
        "repo": "fastapi",
        "commit": COMMIT,
        "file_path": "fastapi/routing.py",
        "start_line": 2600,
        "end_line": 2601,
        "language": "python",
        "source_kind": "library",
        "module": "fastapi.routing",
        "parent_name": "fastapi.routing.APIRouter",
        "parent_class": "fastapi.routing.APIRouter",
        "signature": "def add_api_route(self, path: str) -> None",
        "source": METHOD_SOURCE,
    }
    fields.update(overrides)
    return fields


def doc_fields(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "chunk_id": "docs/en/docs/tutorial/body.md#request-body",
        "qualified_name": "docs/en/docs/tutorial/body.md#request-body",
        "kind": "doc_section",
        "repo": "fastapi",
        "commit": COMMIT,
        "file_path": "docs/en/docs/tutorial/body.md",
        "start_line": 1,
        "end_line": 12,
        "language": "markdown",
        "source_kind": "doc",
        "heading_path": ["Request Body"],
        "references": ["docs_src/body/tutorial001_py310.py"],
        "source": "# Request Body { #request-body }\n\nWhen you need to send data...\n",
    }
    fields.update(overrides)
    return fields


# --- ID rules -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("parent", "parent_kind", "name", "expected"),
    [
        ("fastapi.routing", "module", "APIRouter", "fastapi.routing.APIRouter"),
        ("fastapi.routing.APIRouter", "class", "get", "fastapi.routing.APIRouter.get"),
        (
            "fastapi.routing.get_request_handler",
            "function",
            "app",
            "fastapi.routing.get_request_handler.<locals>.app",
        ),
        ("m.A.f", "method", "Inner", "m.A.f.<locals>.Inner"),
    ],
)
def test_child_qualified_name_follows_python_qualname(
    parent: str, parent_kind: Any, name: str, expected: str
) -> None:
    assert child_qualified_name(parent, parent_kind, name) == expected


def test_child_qualified_name_matches_python_itself() -> None:
    def outer() -> type:
        class Inner:
            def method(self) -> None: ...

        return Inner

    inner = outer()
    qualname = child_qualified_name(
        child_qualified_name(
            child_qualified_name(
                "test_chunk", "module", "test_child_qualified_name_matches_python_itself"
            ),
            "function",
            "outer",
        ),
        "function",
        "Inner",
    )
    assert qualname.removeprefix("test_chunk.") == inner.__qualname__
    assert child_qualified_name(qualname, "class", "method").endswith(inner.method.__qualname__)


def test_child_qualified_name_needs_a_name() -> None:
    with pytest.raises(ValueError):
        child_qualified_name("m", "module", "")


def test_name_deduper_suffixes_repeats_in_order() -> None:
    dedupe = NameDeduper()
    assert [dedupe.assign(n) for n in ["value", "other", "value", "value"]] == [
        "value",
        "other",
        "value@2",
        "value@3",
    ]


def test_name_deduper_is_per_scope() -> None:
    assert NameDeduper().assign("x") == NameDeduper().assign("x") == "x"


def test_chunk_ids_for_whole_chunks_and_parts() -> None:
    assert make_chunk_id("m.f") == "m.f"
    assert make_chunk_id("m.f", 2) == "m.f#part2"
    with pytest.raises(ValueError):
        make_chunk_id("m.f", 0)


@pytest.mark.parametrize(
    "chunk_id",
    ["m.f", "m.f#part3", "m.A.x@2#part10", "docs/a.md#intro", "docs/a.md#intro#part2"],
)
def test_split_chunk_id_inverts_make_chunk_id(chunk_id: str) -> None:
    assert make_chunk_id(*split_chunk_id(chunk_id)) == chunk_id


def test_split_chunk_id_reads_doc_anchors_correctly() -> None:
    assert split_chunk_id("docs/a.md#intro#part2") == ("docs/a.md#intro", 2)
    assert split_chunk_id("docs/a.md#part-one") == ("docs/a.md#part-one", None)


@pytest.mark.parametrize(
    ("heading", "slug"),
    [
        ("Create your data model", "create-your-data-model"),
        ("Import Pydantic's `BaseModel`", "import-pydantics-basemodel"),
        ("Request body + path parameters", "request-body-path-parameters"),
        ("  Déjà vu  ", "deja-vu"),
        ("snake_case stays", "snake_case-stays"),
    ],
)
def test_slugify_matches_mkdocs_anchors(heading: str, slug: str) -> None:
    assert slugify(heading) == slug


def test_doc_qualified_name() -> None:
    assert doc_qualified_name("docs/a.md", "intro") == "docs/a.md#intro"
    assert doc_qualified_name("docs/a.md", "") == "docs/a.md"


def test_estimate_tokens_rounds_up() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2


# --- The schema -----------------------------------------------------------------


def test_hash_and_token_estimate_are_derived_from_source() -> None:
    chunk = Chunk(**method_fields())
    assert chunk.content_hash == content_hash(METHOD_SOURCE)
    assert len(chunk.content_hash) == 64
    assert chunk.token_estimate == estimate_tokens(METHOD_SOURCE)


def test_location_is_the_citation_form() -> None:
    assert Chunk(**method_fields()).location == "fastapi/routing.py:2600-2601"
    assert Chunk(**method_fields(end_line=2600)).location == "fastapi/routing.py:2600"


def test_chunks_are_frozen_and_reject_unknown_fields() -> None:
    chunk = Chunk(**method_fields())
    with pytest.raises(ValidationError):
        chunk.start_line = 1  # type: ignore[misc]
    with pytest.raises(ValidationError, match="extra"):
        Chunk(**method_fields(owner="someone"))


def test_with_header_keeps_the_hash() -> None:
    chunk = Chunk(**method_fields())
    with_header = chunk.with_header("# fastapi/routing.py:2600-2601")
    assert with_header.header == "# fastapi/routing.py:2600-2601"
    assert with_header.content_hash == chunk.content_hash
    assert chunk.header == ""


def test_split_part_chunk_is_valid() -> None:
    chunk = Chunk(
        **method_fields(
            chunk_id="fastapi.routing.APIRouter.add_api_route#part2", part=2, part_count=3
        )
    )
    assert chunk.is_part
    assert chunk.qualified_name == "fastapi.routing.APIRouter.add_api_route"


def test_doc_section_is_valid() -> None:
    chunk = Chunk(**doc_fields())
    assert chunk.module is None
    assert chunk.references == ["docs_src/body/tutorial001_py310.py"]


def test_module_chunk_is_valid() -> None:
    chunk = Chunk(
        **method_fields(
            chunk_id="fastapi.routing",
            qualified_name="fastapi.routing",
            kind="module",
            parent_name=None,
            parent_class=None,
            signature=None,
        )
    )
    assert chunk.kind == "module"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"end_line": 2599}, "before start_line"),
        ({"start_line": 0}, "greater than or equal to 1"),
        ({"part": 2}, "set together"),
        (
            {
                "chunk_id": "fastapi.routing.APIRouter.add_api_route#part4",
                "part": 4,
                "part_count": 3,
            },
            "past part_count",
        ),
        ({"chunk_id": "add_api_route"}, "ID rules"),
        ({"chunk_id": "fastapi.routing.APIRouter.add_api_route"[:-1] + "x"}, "ID rules"),
        ({"part": 1, "part_count": 2}, "ID rules"),  # a part needs the #part1 suffix
        ({"content_hash": "0" * 64}, "does not match source"),
        ({"token_estimate": 1}, "token_estimate"),
        ({"language": "markdown"}, "markdown is only doc_section"),
        ({"heading_path": ["Intro"]}, "only for doc sections"),
        ({"module": None}, "need a module"),
        ({"parent_name": None}, "needs a parent_name"),
        ({"parent_class": None}, "needs a parent_class"),
        ({"module": "fastapi.applications"}, "not inside module"),
        ({"kind": "chunk"}, "kind"),
        ({"source_kind": "vendor"}, "source_kind"),
    ],
)
def test_invalid_code_chunks_are_rejected(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Chunk(**method_fields(**overrides))


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"language": "python"}, "markdown is only doc_section"),
        ({"module": "docs"}, "no module"),
        ({"decorators": ["@x"]}, "no module, signature or decorators"),
    ],
)
def test_invalid_doc_chunks_are_rejected(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Chunk(**doc_fields(**overrides))


def test_module_chunk_must_be_named_after_its_module() -> None:
    with pytest.raises(ValidationError, match="named after its module"):
        Chunk(
            **method_fields(
                chunk_id="fastapi.other",
                qualified_name="fastapi.other",
                kind="module",
                parent_name=None,
                parent_class=None,
            )
        )


# --- JSON Lines -----------------------------------------------------------------


def test_json_lines_round_trip(tmp_path: Path) -> None:
    chunks = [
        Chunk(**method_fields(decorators=["@deprecated"], docstring="Add a route.")).with_header(
            "# header"
        ),
        Chunk(**doc_fields(source="# Café ☕\n")),  # non-ASCII survives
    ]
    path = tmp_path / "chunks" / "fastapi-0124309.jsonl"
    assert write_chunks(path, chunks) == 2
    assert read_chunks(path) == chunks
    assert path.read_text(encoding="utf-8").count("\n") == 2
    assert not path.with_name(path.name + ".tmp").exists()


def test_writing_twice_gives_identical_bytes(tmp_path: Path) -> None:
    chunks = [Chunk(**method_fields()), Chunk(**doc_fields())]
    first, second = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    write_chunks(first, chunks)
    write_chunks(second, chunks)
    assert first.read_bytes() == second.read_bytes()


def test_reading_a_corrupted_line_names_the_line(tmp_path: Path) -> None:
    path = tmp_path / "chunks.jsonl"
    write_chunks(path, [Chunk(**method_fields())])
    good = path.read_text()
    path.write_text(good + good.replace(METHOD_SOURCE.replace("\n", "\\n")[:20], "tampered!!"))
    with pytest.raises(ValueError, match=r"chunks.jsonl:2: invalid chunk"):
        read_chunks(path)
