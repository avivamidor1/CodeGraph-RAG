"""Clone the target repository at a pinned release, and verify the pin.

The repo is fetched at one tag (``TARGET_REPO_REF``) and checked against the
exact commit (``TARGET_REPO_COMMIT``), so every index and every evaluation run
uses the same code. A tag can be moved upstream; the commit check catches that.

The clone is shallow (depth 1): Stages 1-8 only need the files. Stage 9
(incremental indexing) fetches history when it needs it.
"""

import subprocess
from dataclasses import dataclass
from pathlib import Path

from codegraph.config import Settings


class RepoPinError(RuntimeError):
    """The checked-out commit is not the pinned commit."""


@dataclass(frozen=True)
class RepoInfo:
    path: Path
    ref: str
    commit: str
    cloned: bool  # False when an existing checkout was already at the pin


def _git(*args: str, cwd: Path) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return result.stdout.strip()


def repo_name(url: str) -> str:
    """``https://github.com/fastapi/fastapi.git`` -> ``fastapi``."""
    name = url.rstrip("/").rsplit("/", 1)[-1]
    return name.removesuffix(".git")


def head_commit(path: Path) -> str | None:
    """The commit checked out at ``path``, or None if it is not a git checkout."""
    if not (path / ".git").exists():
        return None
    try:
        return _git("rev-parse", "HEAD", cwd=path)
    except subprocess.CalledProcessError:
        return None


def _fetch_ref(path: Path, url: str, ref: str) -> str:
    path.mkdir(parents=True, exist_ok=True)
    if not (path / ".git").exists():
        _git("init", "--quiet", cwd=path)
        _git("remote", "add", "origin", url, cwd=path)
    _git("fetch", "--quiet", "--depth", "1", "origin", ref, cwd=path)
    _git("checkout", "--quiet", "--force", "--detach", "FETCH_HEAD", cwd=path)
    return _git("rev-parse", "HEAD", cwd=path)


def ensure_repo(settings: Settings) -> RepoInfo:
    """Make sure the target repo is checked out at the pinned commit.

    Does nothing if it already is. Otherwise fetches the pinned ref and checks
    that it resolves to the pinned commit.
    """
    ref = settings.target_repo_ref
    expected = settings.target_repo_commit
    path = settings.repos_dir / repo_name(settings.target_repo_url)

    if head_commit(path) == expected:
        return RepoInfo(path=path, ref=ref, commit=expected, cloned=False)

    commit = _fetch_ref(path, settings.target_repo_url, ref)
    if commit != expected:
        raise RepoPinError(
            f"{settings.target_repo_url} at {ref!r} resolved to {commit}, "
            f"but TARGET_REPO_COMMIT is {expected}. The tag may have moved upstream; "
            "check it and update the pin on purpose."
        )
    return RepoInfo(path=path, ref=ref, commit=commit, cloned=True)
