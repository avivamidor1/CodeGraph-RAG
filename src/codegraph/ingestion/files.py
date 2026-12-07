"""Find the files to index in a checked-out repo.

The include and exclude globs come from the settings (``INDEX_INCLUDE`` and
``INDEX_EXCLUDE``), relative to the repo root, with ``/`` as the separator.
Glob rules: ``*`` and ``?`` never cross a ``/``, and ``**/`` matches zero or more
folders, so ``fastapi/**/*.py`` matches both ``fastapi/routing.py`` and
``fastapi/security/oauth2.py``.

Files come back in sorted path order so that chunking is deterministic.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Literal

SourceKind = Literal["library", "test", "example", "doc"]
Language = Literal["python", "markdown"]

LANGUAGE_BY_SUFFIX: dict[str, Language] = {".py": "python", ".md": "markdown"}
TEST_DIRS = frozenset({"tests", "test"})
EXAMPLE_DIRS = frozenset({"docs_src", "examples", "example"})
SKIPPED_DIRS = frozenset({".git", "__pycache__", ".venv", "node_modules"})


@dataclass(frozen=True)
class SourceFile:
    """A file selected for indexing."""

    path: str  # relative to the repo root, with "/" separators
    abs_path: Path
    language: Language
    module: str | None  # dotted module name for Python files, None for docs
    source_kind: SourceKind

    def read_bytes(self) -> bytes:
        return self.abs_path.read_bytes()


@lru_cache(maxsize=256)
def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Compile a repo-relative glob to a regex that must match the whole path."""
    out: list[str] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:[^/]+/)*")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def matches_any(path: str, patterns: Iterable[str]) -> bool:
    return any(glob_to_regex(pattern).match(path) for pattern in patterns)


def module_name(path: str) -> str | None:
    """``fastapi/routing.py`` -> ``fastapi.routing``; a package's ``__init__.py`` -> the package.

    Returns None for non-Python files and for paths that are not valid module names
    (for example a folder with a ``-`` in it).
    """
    pure = PurePosixPath(path)
    if pure.suffix != ".py":
        return None
    parts = list(pure.with_suffix("").parts)
    if parts[-1] == "__init__" and len(parts) > 1:
        parts.pop()
    if not all(part.isidentifier() for part in parts):
        return None
    return ".".join(parts)


def source_kind(path: str) -> SourceKind:
    """What a file is, from its path: docs, tests, examples or library code.

    The folder decides first, so ``docs_src/app_testing/test_main.py`` is an
    example (a docs example of how to write tests), not part of the test suite.
    The chunk's own ``is_test`` flag still marks it as test code.
    """
    pure = PurePosixPath(path)
    if pure.suffix == ".md":
        return "doc"
    folders = set(pure.parts[:-1])
    if folders & TEST_DIRS:
        return "test"
    if folders & EXAMPLE_DIRS:
        return "example"
    if _is_test_file_name(pure):
        return "test"
    return "library"


def is_test_path(path: str) -> bool:
    """Whether a file holds test code: under a tests folder, or named ``test_*.py``.

    Unlike ``source_kind``, the file name counts even inside an examples folder.
    """
    pure = PurePosixPath(path)
    return bool(set(pure.parts[:-1]) & TEST_DIRS) or _is_test_file_name(pure)


def _is_test_file_name(pure: PurePosixPath) -> bool:
    return pure.suffix == ".py" and (pure.name.startswith("test_") or pure.stem.endswith("_test"))


def discover_files(
    repo_root: Path, include: Iterable[str], exclude: Iterable[str] = ()
) -> list[SourceFile]:
    """Every file under ``repo_root`` matching an include glob and no exclude glob."""
    include, exclude = tuple(include), tuple(exclude)
    found: list[SourceFile] = []
    for abs_path in _walk(repo_root):
        path = abs_path.relative_to(repo_root).as_posix()
        language = LANGUAGE_BY_SUFFIX.get(abs_path.suffix)
        if language is None or not matches_any(path, include) or matches_any(path, exclude):
            continue
        found.append(
            SourceFile(
                path=path,
                abs_path=abs_path,
                language=language,
                module=module_name(path),
                source_kind=source_kind(path),
            )
        )
    found.sort(key=lambda f: f.path)
    return found


def _walk(root: Path) -> Iterable[Path]:
    for entry in root.iterdir():
        if entry.is_symlink():
            continue  # never follow links out of the repo
        if entry.is_dir():
            if entry.name not in SKIPPED_DIRS:
                yield from _walk(entry)
        elif entry.is_file():
            yield entry
