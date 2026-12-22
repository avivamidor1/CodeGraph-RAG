"""The one place that connects to Qdrant from settings (12.9: with ``QDRANT_API_KEY``).

In production Qdrant is a private service that still wants a key, over plain HTTP on the
host's private (encrypted) network, so the client's warning about a key without TLS is
silenced here. Without a key (development, Compose) nothing changes.
"""

import warnings
from typing import TYPE_CHECKING

from codegraph.config import Settings

if TYPE_CHECKING:
    from qdrant_client import QdrantClient


def qdrant_api_key(settings: Settings) -> str | None:
    key = settings.qdrant_api_key
    return (key.get_secret_value().strip() or None) if key is not None else None


def qdrant_headers(settings: Settings) -> dict[str, str]:
    """For the few calls made without the client (a snapshot's download)."""
    key = qdrant_api_key(settings)
    return {"api-key": key} if key else {}


def connect_qdrant(settings: Settings, *, timeout: int) -> "QdrantClient":
    from qdrant_client import QdrantClient

    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Api key is used with an insecure connection")
        return QdrantClient(
            url=settings.qdrant_url, api_key=qdrant_api_key(settings), timeout=timeout
        )
