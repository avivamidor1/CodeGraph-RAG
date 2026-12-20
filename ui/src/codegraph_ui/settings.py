"""The UI's settings, from the environment or, for secrets, from files in ``SECRETS_DIR``.

- ``UI_API_URL``: the API's base URL (default ``http://127.0.0.1:8000``).
- ``UI_API_KEY``: the UI's own API key, a ``ui`` kind key (secret file ``ui_api_key``).
- ``UI_STORAGE_SECRET``: signs the browser session cookie the visitor's id lives in (secret
  file ``ui_storage_secret``). Without it every visitor shares one rate limit.
- ``UI_HOST`` and ``UI_PORT``: where the UI listens (default ``127.0.0.1:8080``).
- ``UI_TITLE``.
"""

import os
from dataclasses import dataclass
from pathlib import Path


def _secret(name: str) -> str:
    """The environment variable, else the file ``SECRETS_DIR/<name in lower case>``."""
    value = os.environ.get(name)
    if value:
        return value
    folder = os.environ.get("SECRETS_DIR")
    if folder:
        path = Path(folder) / name.lower()
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    return ""


@dataclass(frozen=True)
class UiSettings:
    api_url: str
    api_key: str
    storage_secret: str
    host: str
    port: int
    title: str

    @classmethod
    def from_env(cls) -> "UiSettings":
        return cls(
            api_url=os.environ.get("UI_API_URL", "http://127.0.0.1:8000"),
            api_key=_secret("UI_API_KEY"),
            storage_secret=_secret("UI_STORAGE_SECRET"),
            host=os.environ.get("UI_HOST", "127.0.0.1"),
            port=int(os.environ.get("UI_PORT", "8080")),
            title=os.environ.get("UI_TITLE", "CodeGraph RAG"),
        )
