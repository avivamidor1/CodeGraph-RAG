"""What the app serves: one immutable snapshot of the agent, its graph, chunks and bundle.

``load_serving_state`` opens the served collection and the bundle of its commit
(``codegraph.serving.bundle.open_served``) and builds the agent over that index target. The
app holds one reference to a ``ServingState``; a request takes it when it starts, so a swap
(10.5's index watcher) never changes a request mid-flight.
"""

from dataclasses import dataclass
from typing import Any

from qdrant_client import QdrantClient

from codegraph.api.convert import Served
from codegraph.api.schemas import Readiness
from codegraph.config import Settings
from codegraph.retrieval.index import read_index_info
from codegraph.serving.bundle import Bundle, BundleMismatchError, ServedIndex, check_index


@dataclass(frozen=True)
class ServingState:
    agent: Any  # anything with Agent.stream's signature
    served: Served
    bundle: Bundle
    collection: str


def serving_state(agent: Any, served_index: ServedIndex) -> ServingState:
    toolkit = agent.components.toolkit
    m = served_index.bundle.manifest
    return ServingState(
        agent=agent,
        served=Served(
            store=toolkit.store,
            chunks=toolkit.chunks,
            repo=m.repo,
            repo_url=m.repo_url,
            commit=m.commit,
            release=m.release,
        ),
        bundle=served_index.bundle,
        collection=served_index.collection,
    )


def load_serving_state(settings: Settings, client: QdrantClient, langfuse: Any) -> ServingState:
    from codegraph.agent.graph import build_agent
    from codegraph.serving.bundle import open_served

    served_index = open_served(settings, client)
    agent = build_agent(settings, langfuse=langfuse, target=served_index.target)
    return serving_state(agent, served_index)


def probe(client: QdrantClient | None, state: ServingState | None) -> Readiness:
    """Readiness: Qdrant reachable, the collection ready and matching the bundle, the graph
    loaded. Reasons are short and name no secret or path."""
    checks = {"qdrant": "unchecked", "collection": "unchecked", "bundle": "ok", "graph": "ok"}
    if state is None:
        checks["bundle"] = checks["graph"] = "not loaded"
        return Readiness(status="unavailable", checks=checks)
    if client is None:
        return Readiness(status="unavailable", checks={**checks, "qdrant": "no client"})
    try:
        info = read_index_info(client, state.collection)
    except Exception as exc:
        checks["qdrant"] = f"unreachable ({type(exc).__name__})"
        return Readiness(status="unavailable", checks=checks, commit=state.served.commit)
    checks["qdrant"] = "ok"
    if info is not None and info.update_in_progress:
        checks["collection"] = "updating"
        return Readiness(status="updating", checks=checks, commit=state.served.commit)
    try:
        check_index(state.bundle, info, state.collection)
    except BundleMismatchError:
        checks["collection"] = "does not match the bundle"
        return Readiness(status="unavailable", checks=checks, commit=state.served.commit)
    except Exception:
        checks["collection"] = "missing"
        return Readiness(status="unavailable", checks=checks, commit=state.served.commit)
    checks["collection"] = "ok"
    return Readiness(status="ready", checks=checks, commit=state.served.commit)
