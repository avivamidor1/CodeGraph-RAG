"""The fake API's payloads are what the committed contract says the API sends, and the UI's
models read them; the UI never imports the API's code (D13)."""

import ast
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from codegraph_ui import models
from tests import fakes

UI = Path(__file__).resolve().parents[1]
CONTRACT = UI.parent / "contracts" / "openapi-v1.json"


@pytest.fixture(scope="module")
def schemas():
    document = json.loads(CONTRACT.read_text(encoding="utf-8"))
    resource = Resource.from_contents(document, default_specification=DRAFT202012)
    registry = Registry().with_resource("urn:contract", resource)

    def validator(name: str) -> Draft202012Validator:
        return Draft202012Validator(
            {"$ref": f"urn:contract#/components/schemas/{name}"}, registry=registry
        )

    return validator


CASES = [
    ("IndexInfoOut", fakes.INDEX, models.IndexInfo),
    ("ConversationOut", fakes.CONVERSATION, models.Conversation),
    ("Answer", fakes.answer("Who calls get_dependant?"), models.Answer),
    ("Answer", fakes.answer("Who calls it?", "Who calls get_dependant?"), models.Answer),
    ("SourceSlice", fakes.SOURCE, models.SourceSlice),
    ("CondensedEvent", {"interpreted_as": "q", "standalone": True}, models.Condensed),
    ("Problem", fakes.problem("rate-limited", 429, retry_after=7), models.Problem),
    *[("ProgressEvent", p, models.Progress) for p in fakes.PROGRESS],
]


@pytest.mark.parametrize(("schema", "payload", "model"), CASES)
def test_every_fake_payload_is_in_the_contract(schemas, schema, payload, model) -> None:
    errors = sorted(schemas(schema).iter_errors(payload), key=str)
    assert not errors, [e.message for e in errors]
    model.model_validate(payload)


def test_the_contract_has_every_route_the_ui_calls() -> None:
    paths = json.loads(CONTRACT.read_text(encoding="utf-8"))["paths"]
    for path, method in [
        ("/v1/index", "get"),
        ("/v1/conversations", "post"),
        ("/v1/conversations/{conversation_id}/turns/stream", "post"),
        ("/v1/source", "get"),
        ("/v1/feedback", "post"),
    ]:
        assert method in paths[path], path
    events = paths["/v1/conversations/{conversation_id}/turns/stream"]["post"]["x-sse-events"]
    assert set(events) == {"condensed", "progress", "answer", "error"}


def test_the_ui_never_imports_the_api() -> None:
    for file in (UI / "src").rglob("*.py"):
        tree = ast.parse(file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                assert name.split(".")[0] != "codegraph", f"{file}: imports {name}"
    with pytest.raises(ImportError):
        __import__("codegraph")  # not installed in the UI's environment
