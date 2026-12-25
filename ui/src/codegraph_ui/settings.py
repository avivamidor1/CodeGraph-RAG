"""The UI's settings, from the environment or, for secrets, from files in ``SECRETS_DIR``.

- ``UI_API_URL``: the API's base URL (default ``http://127.0.0.1:8000``).
- ``UI_API_KEY``: the UI's own API key, a ``ui`` kind key (secret file ``ui_api_key``).
- ``UI_STORAGE_SECRET``: signs the browser session cookie the visitor's id lives in (secret
  file ``ui_storage_secret``). Without it every visitor shares one rate limit.
- ``UI_HOST`` and ``UI_PORT``: where the UI listens (default ``127.0.0.1:8080``).
- ``UI_TITLE``.
- ``UI_CLIENT_IP_HEADER``: the header the proxy in front puts the visitor's address in
  (``X-Real-IP`` on Railway), sent on to the API for its limits. Empty with no proxy: a
  visitor could write the header themself.
- ``UI_SECURE_COOKIE``: ``on`` behind HTTPS, so the browser never sends the session cookie
  over plain HTTP.
"""

import os
from dataclasses import dataclass
from pathlib import Path

RESULTS_URL = "https://github.com/avivamidor1/CodeGraph-RAG/blob/main/docs/results.md"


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
    client_ip_header: str = ""
    secure_cookie: bool = False
    results_url: str = RESULTS_URL  # the landing page's link to all results; empty: no link

    @classmethod
    def from_env(cls) -> "UiSettings":
        return cls(
            api_url=os.environ.get("UI_API_URL", "http://127.0.0.1:8000"),
            api_key=_secret("UI_API_KEY"),
            storage_secret=_secret("UI_STORAGE_SECRET"),
            host=os.environ.get("UI_HOST", "127.0.0.1"),
            port=int(os.environ.get("UI_PORT", "8080")),
            title=os.environ.get("UI_TITLE", "CodeGraph RAG"),
            client_ip_header=os.environ.get("UI_CLIENT_IP_HEADER", ""),
            secure_cookie=os.environ.get("UI_SECURE_COOKIE", "off").lower() == "on",
            results_url=os.environ.get("UI_RESULTS_URL", RESULTS_URL),
        )
