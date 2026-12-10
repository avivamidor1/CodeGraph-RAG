"""Building the decider from settings (Stage 6.3).

``DECIDER_BACKEND`` picks the primary backend (``jev`` or ``llm``) and ``DECIDER_FALLBACK``
the one tried when it fails (``llm`` by default, ``none`` to fail instead); a fallback equal
to the primary is ignored. Backends are imported only when built, so making a decider needs
only the services it uses.

``make_query_writer`` builds the query writer: always the ``llm`` backend (Jev writes no
text), with no fallback, and the code graph's resolver when one is given.
"""

import importlib
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from codegraph.config import Settings, get_settings
from codegraph.decider.frame import CACHE_FILE, Decider, Prices
from codegraph.decider.protocols import DeciderBackend
from codegraph.retrieval.cache import BytesCache

if TYPE_CHECKING:
    from codegraph.decider.writer import QueryWriter

BackendFactory = Callable[[Settings], DeciderBackend]

# name -> "module:Class" whose ``from_settings(settings)`` builds the backend
BACKENDS: dict[str, str] = {
    "jev": "codegraph.decider.jev:JevBackend",
    "llm": "codegraph.decider.llm:LLMBackend",
}


class DeciderConfigError(RuntimeError):
    """The configured backend cannot be built."""


def _load(name: str, registry: Mapping[str, str | BackendFactory]) -> BackendFactory:
    target = registry.get(name)
    if target is None:
        raise DeciderConfigError(f"unknown decider backend {name!r}; known: {sorted(registry)}")
    if callable(target):
        return target
    module_name, _, class_name = target.partition(":")
    try:
        module = importlib.import_module(module_name)
    except ImportError as err:
        raise DeciderConfigError(f"decider backend {name!r} is not available: {err}") from err
    return getattr(module, class_name).from_settings


def backend_names(settings: Settings) -> list[str]:
    names = [settings.decider_backend]
    if settings.decider_fallback != "none" and settings.decider_fallback not in names:
        names.append(settings.decider_fallback)
    return names


def make_decider(
    settings: Settings | None = None,
    *,
    langfuse: Any = None,
    use_cache: bool = True,
    registry: Mapping[str, str | BackendFactory] | None = None,
) -> Decider:
    """The configured decider: its backends in order, the disk cache, prices and tracing."""
    settings = settings or get_settings()
    registry = BACKENDS if registry is None else registry
    backends = [_load(name, registry)(settings) for name in backend_names(settings)]
    cache = BytesCache(settings.cache_dir / CACHE_FILE) if use_cache else None
    return Decider(
        backends,
        cache=cache,
        langfuse=langfuse,
        prices=Prices(settings.decider_prices_per_mtok),
        state_budget_tokens=settings.decider_state_budget_tokens,
    )


def make_query_writer(
    settings: Settings | None = None,
    *,
    langfuse: Any = None,
    use_cache: bool = True,
    resolver: Any = None,
    registry: Mapping[str, str | BackendFactory] | None = None,
) -> "QueryWriter":
    """The query writer on the Haiku backend, sharing the decider's cache file and prices."""
    from codegraph.decider.writer import QueryWriter

    settings = settings or get_settings()
    registry = BACKENDS if registry is None else registry
    cache = BytesCache(settings.cache_dir / CACHE_FILE) if use_cache else None
    return QueryWriter(
        [_load("llm", registry)(settings)],
        resolver=resolver,
        cache=cache,
        langfuse=langfuse,
        prices=Prices(settings.decider_prices_per_mtok),
    )
