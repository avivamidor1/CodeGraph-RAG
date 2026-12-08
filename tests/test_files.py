from pathlib import Path

import pytest

from codegraph.ingestion.files import discover_files, glob_to_regex, module_name, source_kind

DEFAULT_INCLUDE = ["fastapi/**/*.py", "tests/**/*.py", "docs_src/**/*.py", "docs/en/**/*.md"]


@pytest.mark.parametrize(
    ("pattern", "path", "matches"),
    [
        ("fastapi/**/*.py", "fastapi/routing.py", True),
        ("fastapi/**/*.py", "fastapi/security/oauth2.py", True),
        ("fastapi/**/*.py", "fastapi/routing.pyc", False),
        ("fastapi/**/*.py", "other/fastapi/routing.py", False),
        ("*.py", "fastapi/routing.py", False),  # * never crosses a /
        ("**/*.py", "setup.py", True),
        ("docs/en/**/*.md", "docs/en/docs/index.md", True),
        ("docs/en/**/*.md", "docs/de/docs/index.md", False),
        ("tests/**", "tests/a/b/test_x.py", True),
        ("test_?.py", "test_a.py", True),
        ("a.b/*.py", "aXb/x.py", False),  # . is literal
    ],
)
def test_glob_matching(pattern: str, path: str, matches: bool) -> None:
    assert bool(glob_to_regex(pattern).match(path)) is matches


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("fastapi/routing.py", "fastapi.routing"),
        ("fastapi/__init__.py", "fastapi"),
        ("fastapi/security/__init__.py", "fastapi.security"),
        ("tests/test_application.py", "tests.test_application"),
        ("docs_src/body/tutorial001_py310.py", "docs_src.body.tutorial001_py310"),
        ("__init__.py", "__init__"),
        ("my-scripts/run.py", None),  # not importable
        ("docs/en/docs/index.md", None),
    ],
)
def test_module_name(path: str, expected: str | None) -> None:
    assert module_name(path) == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("fastapi/routing.py", "library"),
        ("tests/test_application.py", "test"),
        ("tests/utils.py", "test"),
        ("fastapi/test_helpers.py", "test"),
        ("docs_src/body/tutorial001_py310.py", "example"),
        ("docs_src/app_testing/app_a/test_main.py", "example"),  # the folder decides first
        ("docs/en/docs/tutorial/body.md", "doc"),
    ],
)
def test_source_kind(path: str, expected: str) -> None:
    assert source_kind(path) == expected


def _make_tree(root: Path, paths: list[str]) -> None:
    for path in paths:
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# x\n")


def test_discover_files_applies_globs_and_sorts(tmp_path: Path) -> None:
    _make_tree(
        tmp_path,
        [
            "fastapi/routing.py",
            "fastapi/__init__.py",
            "fastapi/security/oauth2.py",
            "fastapi/__pycache__/routing.py",  # skipped folder
            "fastapi/py.typed",  # not a supported language
            "tests/test_app.py",
            "docs_src/body/tutorial001.py",
            "docs/en/docs/index.md",
            "docs/de/docs/index.md",  # translation, not included
            "scripts/release.py",  # not included
            ".git/hooks/x.py",  # skipped folder
        ],
    )
    files = discover_files(tmp_path, DEFAULT_INCLUDE, exclude=["docs_src/**"])
    assert [f.path for f in files] == [
        "docs/en/docs/index.md",
        "fastapi/__init__.py",
        "fastapi/routing.py",
        "fastapi/security/oauth2.py",
        "tests/test_app.py",
    ]
    by_path = {f.path: f for f in files}
    assert by_path["fastapi/__init__.py"].module == "fastapi"
    assert by_path["fastapi/routing.py"].language == "python"
    assert by_path["docs/en/docs/index.md"].language == "markdown"
    assert by_path["docs/en/docs/index.md"].module is None
    assert by_path["tests/test_app.py"].source_kind == "test"
    assert by_path["fastapi/routing.py"].read_bytes() == b"# x\n"


def test_discover_files_does_not_follow_symlinks(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    _make_tree(outside, ["secret.py"])
    repo = tmp_path / "repo"
    _make_tree(repo, ["fastapi/a.py"])
    (repo / "fastapi" / "linked").symlink_to(outside, target_is_directory=True)
    assert [f.path for f in discover_files(repo, ["fastapi/**/*.py"])] == ["fastapi/a.py"]
