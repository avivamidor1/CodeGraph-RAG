"""Incremental chunking (Stage 9.2): an update equals a full chunking run at the target.

A small git repo is built in the test, one commit per kind of change. Every update
(each commit from the one before, and one jump over all of them) must write the
same chunks file and stats, byte for byte, as ``run_chunking`` at the target.
"""

import itertools
import json
import subprocess
from pathlib import Path

import pytest

from codegraph.ingestion.pipeline import CHUNKER_VERSION, output_paths, run_chunking
from codegraph.ingestion.update import (
    FileChanges,
    GitDiffError,
    base_mismatch,
    git_changes,
    parse_name_status,
    run_chunk_update,
)

INCLUDE = ["pkg/**/*.py", "tests/**/*.py", "docs_src/**/*.py", "docs/en/**/*.md"]
MAX_TOKENS = 120  # small, so the big function is split into parts
REPO = "pkg"

A_PY = '''"""Module a."""

import os


def f(x):
    """Double x."""
    return x * 2


def g(y):
    return y + 1


class K:
    """A class."""

    def m(self, a):
        """Method m."""
        return a

    def n(self):
        return os.sep
'''

BIG_LINES = "\n".join(
    f"    value_{i} = compute_something(argument_{i}, other_{i})" for i in range(30)
)
BIG_PY = f"""def big(argument):
{BIG_LINES}
    return value_0
"""

TEST_A = "from pkg.a import f\n\n\ndef test_f():\n    assert f(1) == 2\n"

PAGE_MD = """# Page

Some text that explains the example below in enough words to make a section.

{* ../../docs_src/ex/tut001.py *}

## Second

More text in a second section that is long enough to stand on its own here.
"""


def commit_steps() -> list[tuple[str, dict[str, str | None]]]:
    """(message, {path: new text, or None to delete}) for each commit, in order."""
    return [
        (
            "initial",
            {
                "pkg/__init__.py": "",
                "pkg/a.py": A_PY,
                "pkg/b.py": "def b():\n    return 'b'\n",
                "pkg/big.py": BIG_PY,
                "pkg/broken.py": "def good():\n    return 1\n\nx = = 2\n",
                "tests/test_a.py": TEST_A,
                "docs/en/docs/page.md": PAGE_MD,
                "docs_src/ex/other.py": "print('other')\n",
                "README.md": "not indexed\n",
            },
        ),
        ("edit a function body", {"pkg/a.py": A_PY.replace("return x * 2", "return x * 3")}),
        (
            "shift every chunk below a new line",
            {"pkg/a.py": "# a comment on top\n" + A_PY.replace("return x * 2", "return x * 3")},
        ),
        (
            "add, delete and rename files",
            {
                "pkg/c.py": "def c():\n    return 'c'\n",
                "pkg/b.py": None,
                "tests/test_a.py": None,
                "tests/test_a2.py": TEST_A,
                "README.md": "still not indexed, changed\n",
            },
        ),
        (
            "move g to c.py, edit the class docstring and a method signature",
            {
                "pkg/a.py": "# a comment on top\n"
                + A_PY.replace("return x * 2", "return x * 3")
                .replace("def g(y):\n    return y + 1\n\n\n", "")
                .replace('"""A class."""', '"""A class, documented better."""')
                .replace("def m(self, a):", "def m(self, a, b=None):"),
                "pkg/c.py": "def c():\n    return 'c'\n\n\ndef g(y):\n    return y + 1\n",
            },
        ),
        (
            "grow a split function and add an include target",
            {
                "pkg/big.py": BIG_PY.replace(
                    "    return value_0",
                    "\n".join(f"    extra_{i} = compute_more(value_{i})" for i in range(25))
                    + "\n    return value_0",
                ),
                "docs_src/ex/tut001.py": "print('tutorial')\n",
            },
        ),
        (
            "a non-indexed file takes over an include, and a parse error is fixed",
            {
                "docs/docs_src/ex/tut001.py": "print('a closer candidate')\n",
                "pkg/broken.py": "def good():\n    return 1\n\nx = 2\n",
            },
        ),
        (
            "remove the include target",
            {"docs/docs_src/ex/tut001.py": None, "docs_src/ex/tut001.py": None},
        ),
    ]


def git(root: Path, *args: str) -> str:
    result = subprocess.run(
        [
            "git",
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


@pytest.fixture(scope="module")
def history(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[str]]:
    """A repo with one commit per step; returns its root and the commit ids."""
    return build_history(tmp_path_factory.mktemp("history") / "repo")


def build_history(root: Path) -> tuple[Path, list[str]]:
    """Build the repo of ``commit_steps`` at ``root`` (also used by the index update tests)."""
    root.mkdir()
    git(root, "init", "--quiet")
    commits = []
    for message, files in commit_steps():
        for path, text in files.items():
            target = root / path
            if text is None:
                git(root, "rm", "--quiet", path)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            git(root, "add", path)
        git(root, "commit", "--quiet", "-m", message)
        commits.append(git(root, "rev-parse", "HEAD"))
    return root, commits


def checkout(root: Path, commit: str) -> None:
    git(root, "checkout", "--quiet", "--detach", commit)


def full(root: Path, commit: str, out: Path):
    checkout(root, commit)
    return run_chunking(
        root,
        repo=REPO,
        commit=commit,
        include=INCLUDE,
        exclude=[],
        max_tokens=MAX_TOKENS,
        chunks_dir=out,
    )


def update(root: Path, base: str, target: str, chunks_dir: Path):
    checkout(root, target)
    return run_chunk_update(
        root,
        base_commit=base,
        repo=REPO,
        include=INCLUDE,
        exclude=[],
        max_tokens=MAX_TOKENS,
        chunks_dir=chunks_dir,
    )


def assert_same_files(a_chunks: Path, b_chunks: Path, a_stats: Path, b_stats: Path) -> None:
    assert a_chunks.read_bytes() == b_chunks.read_bytes()
    assert a_stats.read_bytes() == b_stats.read_bytes()


def test_each_update_equals_full_chunking(history, tmp_path: Path) -> None:
    root, commits = history
    work = tmp_path / "work"
    full(root, commits[0], work)  # the base, chunked in full once
    for base, target in itertools.pairwise(commits):
        out = update(root, base, target, work)
        reference = full(root, target, tmp_path / f"full-{target[:7]}")
        assert out.update.full_reason is None, out.update.full_reason
        assert_same_files(
            out.chunks_path, reference.chunks_path, out.stats_path, reference.stats_path
        )


def test_one_jump_over_every_commit_equals_full_chunking(history, tmp_path: Path) -> None:
    root, commits = history
    work = tmp_path / "work"
    full(root, commits[0], work)
    out = update(root, commits[0], commits[-1], work)
    reference = full(root, commits[-1], tmp_path / "full")
    assert out.update.full_reason is None
    assert_same_files(out.chunks_path, reference.chunks_path, out.stats_path, reference.stats_path)


def test_only_changed_files_and_include_dependents_are_rechunked(history, tmp_path: Path) -> None:
    root, commits = history
    work = tmp_path / "work"
    full(root, commits[0], work)
    seen = {}
    for step, (base, target) in enumerate(itertools.pairwise(commits), start=1):
        seen[step] = update(root, base, target, work).update
    assert seen[1].rechunked == ["pkg/a.py"]
    assert seen[2].rechunked == ["pkg/a.py"]
    # The rename is an added path; README.md is not indexed; deleted files need no chunking.
    assert seen[3].rechunked == ["pkg/c.py", "tests/test_a2.py"]
    assert seen[4].rechunked == ["pkg/a.py", "pkg/c.py"]
    # The include target appears: the unchanged page is chunked again.
    assert seen[5].rechunked == ["docs/en/docs/page.md", "docs_src/ex/tut001.py", "pkg/big.py"]
    assert seen[5].include_dependents == ["docs/en/docs/page.md"]
    # A file outside the index appears at a closer candidate path: the page follows it.
    assert seen[6].include_dependents == ["docs/en/docs/page.md"]
    assert seen[7].include_dependents == ["docs/en/docs/page.md"]
    assert seen[7].rechunked == ["docs/en/docs/page.md"]  # deleted targets need no chunking


def test_the_page_references_follow_the_include_target(history, tmp_path: Path) -> None:
    root, commits = history
    work = tmp_path / "work"
    full(root, commits[0], work)
    references = []
    for base, target in itertools.pairwise(commits):
        chunks = update(root, base, target, work).update.result.chunks
        page = next(
            c for c in chunks if c.file_path == "docs/en/docs/page.md" and c.part in (None, 1)
        )
        references.append(page.references)
    assert references[4] == ["docs_src/ex/tut001.py"]  # after step 5
    assert references[5] == ["docs/docs_src/ex/tut001.py"]  # step 6: the closer candidate wins
    assert references[6] == []  # step 7: both are gone


def test_parse_issues_are_carried_and_cleared(history, tmp_path: Path) -> None:
    root, commits = history
    work = tmp_path / "work"
    full(root, commits[0], work)
    stats = [update(root, b, t, work).stats for b, t in itertools.pairwise(commits)]
    assert list(stats[0]["parse_issues"]) == ["pkg/broken.py"]  # carried, not re-parsed
    assert stats[5]["parse_issues"] == {}  # fixed at step 6


def test_moved_and_edited_definitions(history, tmp_path: Path) -> None:
    root, commits = history
    work = tmp_path / "work"
    full(root, commits[3], work)
    before = {c.chunk_id: c for c in json_chunks(output_paths(work, REPO, commits[3])[0])}
    after = {c.chunk_id: c for c in update(root, commits[3], commits[4], work).update.result.chunks}
    assert "pkg.a.g" in before and "pkg.a.g" not in after and "pkg.c.g" in after
    assert before["pkg.a.g"].source == after["pkg.c.g"].source  # the vector can be reused
    # The class docstring changes the class chunk; the method keeps its own docstring.
    assert before["pkg.a.K"].source != after["pkg.a.K"].source
    assert "documented better" not in after["pkg.a.K.n"].header
    # The new signature of m is in m's chunk and in the class skeleton's stub.
    assert "b=None" in after["pkg.a.K.m"].source and "b=None" in after["pkg.a.K"].source


def test_a_split_function_gains_parts(history, tmp_path: Path) -> None:
    root, commits = history
    work = tmp_path / "work"
    full(root, commits[4], work)
    before = [
        c
        for c in json_chunks(output_paths(work, REPO, commits[4])[0])
        if c.qualified_name == "pkg.big.big"
    ]
    after = [
        c
        for c in update(root, commits[4], commits[5], work).update.result.chunks
        if c.qualified_name == "pkg.big.big"
    ]
    assert len(after) > len(before) > 1


def json_chunks(path: Path):
    from codegraph.ingestion.chunk import read_chunks

    return read_chunks(path)


def test_carried_chunks_take_the_new_commit(history, tmp_path: Path) -> None:
    root, commits = history
    work = tmp_path / "work"
    full(root, commits[0], work)
    out = update(root, commits[0], commits[1], work)
    assert {c.commit for c in out.update.result.chunks} == {commits[1]}
    assert out.stats["commit"] == commits[1]


def test_a_mismatched_base_is_chunked_in_full(history, tmp_path: Path) -> None:
    root, commits = history
    work = tmp_path / "work"
    base = full(root, commits[0], work)
    stats = json.loads(base.stats_path.read_text())
    del stats["chunker_version"]  # as written before Stage 9
    base.stats_path.write_text(json.dumps(stats))
    out = update(root, commits[0], commits[1], work)
    assert out.update.full_reason is not None and "chunker_version" in out.update.full_reason
    reference = full(root, commits[1], tmp_path / "full")
    assert_same_files(out.chunks_path, reference.chunks_path, out.stats_path, reference.stats_path)


def test_a_missing_base_is_chunked_in_full(history, tmp_path: Path) -> None:
    root, commits = history
    out = update(root, commits[0], commits[2], tmp_path / "empty")
    assert out.update.full_reason is not None and "no chunks file" in out.update.full_reason
    reference = full(root, commits[2], tmp_path / "full")
    assert_same_files(out.chunks_path, reference.chunks_path, out.stats_path, reference.stats_path)


def test_base_mismatch_names_the_setting() -> None:
    stats = {
        "repo": REPO,
        "commit": "abc",
        "chunker_version": CHUNKER_VERSION,
        "include": INCLUDE,
        "exclude": [],
        "max_tokens": 1500,
    }
    common = {"repo": REPO, "base_commit": "abc", "include": INCLUDE, "exclude": []}
    assert base_mismatch(stats, max_tokens=1500, **common) is None
    assert "max_tokens" in (base_mismatch(stats, max_tokens=1000, **common) or "")
    assert "commit" in (
        base_mismatch(stats, max_tokens=1500, **{**common, "base_commit": "x"}) or ""
    )


def test_git_changes_lists_a_rename_on_both_sides(history) -> None:
    root, commits = history
    changes = git_changes(root, commits[2], commits[3])
    assert changes.renames == (("tests/test_a.py", "tests/test_a2.py"),)
    assert {"tests/test_a.py", "pkg/b.py"} <= changes.removed
    assert {"tests/test_a2.py", "pkg/c.py", "README.md"} <= changes.changed
    assert "README.md" not in changes.appeared_or_vanished  # modified, still there
    assert {
        "tests/test_a.py",
        "tests/test_a2.py",
        "pkg/b.py",
        "pkg/c.py",
    } <= changes.appeared_or_vanished
    assert changes.base == commits[2] and changes.target == commits[3]


def test_git_changes_fails_clearly_for_an_unknown_commit(history) -> None:
    root, _ = history
    with pytest.raises(GitDiffError):
        git_changes(root, "0" * 40, "HEAD")


def test_parse_name_status() -> None:
    raw = "M\0a.py\0A\0b.py\0D\0c.py\0R087\0d.py\0e.py\0T\0f.py\0"
    changes = parse_name_status(raw, "base", "target")
    assert changes == FileChanges(
        base="base",
        target="target",
        changed=frozenset({"a.py", "b.py", "e.py", "f.py"}),
        removed=frozenset({"c.py", "d.py"}),
        appeared_or_vanished=frozenset({"b.py", "c.py", "d.py", "e.py", "f.py"}),
        renames=(("d.py", "e.py"),),
    )
    assert parse_name_status("") == FileChanges("", "", frozenset(), frozenset(), frozenset())
