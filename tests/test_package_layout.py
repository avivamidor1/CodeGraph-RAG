import importlib

import pytest

SUBPACKAGES = [
    "config",
    "ingestion",
    "graph",
    "retrieval",
    "decider",
    "agent",
    "evaluation",
    "api",
    "ui",
]


@pytest.mark.parametrize("name", SUBPACKAGES)
def test_subpackage_imports(name: str) -> None:
    module = importlib.import_module(f"codegraph.{name}")
    assert module.__doc__, f"codegraph.{name} should describe its purpose"
