"""The ``codegraph`` command line.

Commands:
    codegraph repo clone    Check out the target repo at the pinned release.
    codegraph trace test    Send one test trace to Langfuse and print its URL.
    codegraph doctor        Check Qdrant, Langfuse, Anthropic, Voyage and Jev.
"""

import argparse
import sys

from codegraph.config import MissingSecretError, get_settings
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


def _trace_test(_: argparse.Namespace) -> int:
    from codegraph.tracing import check_connection, get_langfuse, send_test_trace

    settings = get_settings()
    try:
        client = get_langfuse(settings)
    except MissingSecretError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    if not check_connection(client):
        print(f"error: Langfuse at {settings.langfuse_base_url} rejected the keys", file=sys.stderr)
        return 1
    trace = send_test_trace(client)
    print(f"Test trace sent to {settings.langfuse_base_url}: {trace.url}")
    return 0


def _doctor(_: argparse.Namespace) -> int:
    from codegraph.doctor import exit_code, format_report, run_doctor

    results = run_doctor(get_settings())
    print(format_report(results))
    return exit_code(results)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="codegraph", description="CodeGraph RAG")
    commands = parser.add_subparsers(dest="command", required=True)

    repo = commands.add_parser("repo", help="manage the target repository")
    repo_commands = repo.add_subparsers(dest="repo_command", required=True)
    clone = repo_commands.add_parser("clone", help="check out the repo at the pinned release")
    clone.set_defaults(handler=_repo_clone)

    trace = commands.add_parser("trace", help="Langfuse tracing")
    trace_commands = trace.add_subparsers(dest="trace_command", required=True)
    trace_test = trace_commands.add_parser("test", help="send one test trace to Langfuse")
    trace_test.set_defaults(handler=_trace_test)

    doctor = commands.add_parser("doctor", help="check every external service")
    doctor.set_defaults(handler=_doctor)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
