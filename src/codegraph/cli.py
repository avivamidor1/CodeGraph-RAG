"""The ``codegraph`` command line.

Commands:
    codegraph repo clone    Check out the target repo at the pinned release.
"""

import argparse
import sys

from codegraph.config import get_settings
from codegraph.ingestion.repo import RepoPinError, ensure_repo


def _repo_clone(_: argparse.Namespace) -> int:
    settings = get_settings()
    try:
        info = ensure_repo(settings)
    except RepoPinError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    status = "cloned" if info.cloned else "already at the pinned commit"
    print(f"{info.path} {status}: {info.ref} ({info.commit[:12]})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="codegraph", description="CodeGraph RAG")
    commands = parser.add_subparsers(dest="command", required=True)

    repo = commands.add_parser("repo", help="manage the target repository")
    repo_commands = repo.add_subparsers(dest="repo_command", required=True)
    clone = repo_commands.add_parser("clone", help="check out the repo at the pinned release")
    clone.set_defaults(handler=_repo_clone)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
