"""The committed API contract: ``contracts/openapi-v1.json`` (D13).

The UI (``ui/``, its own project) is written against this file, not against the app's code.
``codegraph serve openapi`` writes it from the app; ``--check`` (and a unit test) fail when
the app and the file differ, so a contract change is always a reviewed commit.
"""

import json
from pathlib import Path
from typing import Any

CONTRACT_PATH = Path("contracts/openapi-v1.json")


def openapi_document() -> dict[str, Any]:
    from codegraph.api.app import create_app
    from codegraph.config import Settings

    # The document depends on the routes only: no settings file, no index, no services.
    return create_app(Settings(_env_file=None), loader=lambda: None).openapi()


def render(document: dict[str, Any]) -> str:
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def differs(path: Path = CONTRACT_PATH) -> bool:
    return not path.exists() or path.read_text(encoding="utf-8") != render(openapi_document())
