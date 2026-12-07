import subprocess
from pathlib import Path

import pytest

from codegraph.config import Settings
from codegraph.ingestion.repo import RepoPinError, ensure_repo, head_commit, repo_name


def git(*args: str, cwd: Path) -> str:
    out = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return out.stdout.strip()


@pytest.fixture
def origin(tmp_path: Path) -> tuple[str, str]:
    """A local 'upstream' repo with a tagged release. Returns (url, tagged commit)."""
    repo = tmp_path / "upstream" / "demo"
    repo.mkdir(parents=True)
    git("init", "--quiet", "-b", "main", cwd=repo)
    git("config", "user.email", "test@example.com", cwd=repo)
    git("config", "user.name", "Test", cwd=repo)
    (repo / "app.py").write_text("def hello():\n    return 'hi'\n")
    git("add", ".", cwd=repo)
    git("commit", "--quiet", "-m", "release", cwd=repo)
    git("tag", "1.0.0", cwd=repo)
    tagged = git("rev-parse", "HEAD", cwd=repo)
    # A later commit, so the tag is not simply the branch tip.
    (repo / "app.py").write_text("def hello():\n    return 'changed'\n")
    git("commit", "--quiet", "-am", "after release", cwd=repo)
    return f"file://{repo}", tagged


def settings_for(tmp_path: Path, url: str, commit: str) -> Settings:
    return Settings(
        _env_file=None,
        target_repo_url=url,
        target_repo_ref="1.0.0",
        target_repo_commit=commit,
        data_dir=tmp_path / "data",
    )


def test_repo_name() -> None:
    assert repo_name("https://github.com/fastapi/fastapi.git") == "fastapi"
    assert repo_name("https://github.com/encode/httpx/") == "httpx"


def test_clones_at_pinned_tag(tmp_path: Path, origin: tuple[str, str]) -> None:
    url, tagged = origin
    info = ensure_repo(settings_for(tmp_path, url, tagged))
    assert info.cloned
    assert info.commit == tagged
    assert info.path == tmp_path / "data" / "repos" / "demo"
    assert "return 'hi'" in (info.path / "app.py").read_text()


def test_second_run_is_a_no_op(tmp_path: Path, origin: tuple[str, str]) -> None:
    url, tagged = origin
    settings = settings_for(tmp_path, url, tagged)
    ensure_repo(settings)
    again = ensure_repo(settings)
    assert not again.cloned
    assert head_commit(again.path) == tagged


def test_wrong_pinned_commit_is_rejected(tmp_path: Path, origin: tuple[str, str]) -> None:
    url, _ = origin
    with pytest.raises(RepoPinError, match="may have moved"):
        ensure_repo(settings_for(tmp_path, url, "0" * 40))


def test_head_commit_of_non_repo_is_none(tmp_path: Path) -> None:
    assert head_commit(tmp_path) is None
