"""Which index the agent reads, and where its chunks, code graph and source files are.

Until Stage 10 every loader read the evaluation's state from settings: the collection
``QDRANT_COLLECTION``, and the chunks, graph and pinned clone of ``TARGET_REPO_COMMIT``.
The app serves a collection of its own at another commit (Stage 10, D1), so the loaders
(``HybridRetriever``, ``GraphToolkit``, ``SourceLines`` through the toolkit's chunk store)
take an ``IndexTarget`` instead. ``IndexTarget.evaluation(settings)`` is exactly the
paths they used before, so the evaluation's behavior does not change.
"""

from dataclasses import dataclass
from pathlib import Path

from codegraph.config import Settings


class ServeConfigError(RuntimeError):
    """The serving configuration names something it must not (the evaluation index)."""


@dataclass(frozen=True)
class IndexTarget:
    collection: str
    repo: str
    commit: str
    chunks_path: Path
    graph_path: Path
    source_root: Path | None  # the files at ``commit``; None when there is no checkout

    @classmethod
    def evaluation(cls, settings: Settings) -> "IndexTarget":
        """``QDRANT_COLLECTION`` at the pinned commit, with the pinned clone's files."""
        from codegraph.graph.store import graph_paths
        from codegraph.ingestion.pipeline import output_paths
        from codegraph.ingestion.repo import repo_name

        repo = repo_name(settings.target_repo_url)
        commit = settings.target_repo_commit
        root = settings.repos_dir / repo
        return cls(
            collection=settings.qdrant_collection,
            repo=repo,
            commit=commit,
            chunks_path=output_paths(settings.chunks_dir, repo, commit)[0],
            graph_path=graph_paths(settings.graph_dir, repo, commit)[0],
            source_root=root if root.exists() else None,
        )


def serve_collection(settings: Settings, collection: str | None = None) -> str:
    """The collection the app serves (``SERVE_COLLECTION`` unless named), never the
    evaluation index: it stays pinned to the evaluation's commit (Stage 9's rule)."""
    name = collection or settings.serve_collection
    if name == settings.qdrant_collection:
        raise ServeConfigError(
            f"{name!r} is QDRANT_COLLECTION, the evaluation index: "
            "the app serves its own collection (SERVE_COLLECTION)"
        )
    return name
