"""The ``codegraph`` command line.

Commands:
    codegraph repo clone    Check out the target repo at the pinned release.
    codegraph chunk         Chunk the pinned repo into data/chunks/ (traced in Langfuse).
    codegraph chunk --check Chunk, then validate the chunks against the repo.
    codegraph eval build    Build evals/<repo>-<commit>/v1.jsonl from the questions and chunks.
    codegraph eval check    Check the evaluation dataset and report its mix (--strict: targets too).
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


def _chunk(args: argparse.Namespace) -> int:
    from codegraph.ingestion.pipeline import format_summary, run_chunking
    from codegraph.ingestion.repo import repo_name

    settings = get_settings()
    try:
        info = ensure_repo(settings)
    except RepoPinError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1

    langfuse = None
    if not args.no_trace:
        from codegraph.tracing import get_langfuse

        try:
            langfuse = get_langfuse(settings)
        except MissingSecretError as err:
            print(f"warning: not tracing this run: {err}", file=sys.stderr)

    common = {
        "repo": repo_name(settings.target_repo_url),
        "commit": info.commit,
        "include": settings.index_include,
        "exclude": settings.index_exclude,
        "max_tokens": settings.chunk_max_tokens,
        "langfuse": langfuse,
    }
    output = run_chunking(info.path, chunks_dir=settings.chunks_dir, **common)
    print(format_summary(output))
    if not args.check:
        return 0

    from codegraph.ingestion.check import check_chunks_file, format_report

    print("\nChecking the chunks against the repo:")
    results = check_chunks_file(info.path, output.chunks_path, **common)
    print(format_report(results))
    return 0 if all(r.passed for r in results) else 1


def _eval(args: argparse.Namespace) -> int:
    from codegraph.evaluation.build import DatasetPaths, repo_file_lines
    from codegraph.ingestion.chunk import read_chunks
    from codegraph.ingestion.pipeline import output_paths
    from codegraph.ingestion.repo import repo_name

    settings = get_settings()
    try:
        info = ensure_repo(settings)
    except RepoPinError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    repo = repo_name(settings.target_repo_url)
    chunks_path, _ = output_paths(settings.chunks_dir, repo, info.commit)
    if not chunks_path.exists():
        print(f"error: {chunks_path} is missing: run 'codegraph chunk'", file=sys.stderr)
        return 1
    chunks = read_chunks(chunks_path)
    paths = DatasetPaths.for_repo(settings.eval_dir, repo, info.commit)
    file_lines = repo_file_lines(info.path)
    langfuse = _optional_langfuse(settings, args.no_trace)
    try:
        return _run_eval(args, paths, chunks, file_lines, langfuse, str(chunks_path))
    finally:
        if langfuse is not None:
            langfuse.flush()


def _run_eval(args, paths, chunks, file_lines, langfuse, chunks_path: str) -> int:  # type: ignore[no-untyped-def]
    from codegraph.evaluation.build import BuildError, build_dataset
    from codegraph.evaluation.check import check_dataset, format_report
    from codegraph.evaluation.dataset import DatasetError
    from codegraph.tracing import traced_span

    trace_input = {"dataset": paths.name, "chunks": chunks_path}
    if args.eval_command == "build":
        with traced_span(langfuse, "eval-build", input=trace_input) as span:
            try:
                count = build_dataset(paths, chunks, file_lines)
            except (BuildError, DatasetError, FileNotFoundError) as err:
                span.update(level="ERROR", output={"error": str(err)})
                print(f"error: {err}", file=sys.stderr)
                return 1
            span.update(output={"items": count, "path": str(paths.items)})
        print(f"Wrote {count} items to {paths.items}")
        return 0

    with traced_span(langfuse, "eval-check", input={**trace_input, "strict": args.strict}) as span:
        report = check_dataset(paths, chunks, file_lines, strict=args.strict)
        span.update(
            output={
                "passed": report.passed,
                "problems": report.problems,
                "warnings": report.warnings,
                "mix": report.mix,
            },
            level="DEFAULT" if report.passed else "ERROR",
        )
    print(format_report(report))
    return 0 if report.passed else 1


def _optional_langfuse(settings, no_trace: bool):  # type: ignore[no-untyped-def]
    if no_trace:
        return None
    from codegraph.tracing import get_langfuse

    try:
        return get_langfuse(settings)
    except MissingSecretError as err:
        print(f"warning: not tracing this run: {err}", file=sys.stderr)
        return None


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

    chunk = commands.add_parser("chunk", help="chunk the pinned repo into data/chunks/")
    chunk.add_argument("--no-trace", action="store_true", help="do not send a trace to Langfuse")
    chunk.add_argument(
        "--check", action="store_true", help="validate the chunks against the repo afterwards"
    )
    chunk.set_defaults(handler=_chunk)

    evals = commands.add_parser("eval", help="the evaluation dataset")
    eval_commands = evals.add_subparsers(dest="eval_command", required=True)
    eval_build = eval_commands.add_parser("build", help="build the items file from the questions")
    eval_check = eval_commands.add_parser("check", help="check the dataset and report its mix")
    eval_check.add_argument(
        "--strict", action="store_true", help="fail when a mix target is not met"
    )
    for sub in (eval_build, eval_check):
        sub.add_argument("--no-trace", action="store_true", help="do not send a trace to Langfuse")
        sub.set_defaults(handler=_eval)

    doctor = commands.add_parser("doctor", help="check every external service")
    doctor.set_defaults(handler=_doctor)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
