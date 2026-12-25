"""The ``codegraph`` command line.

Commands:
    codegraph repo clone    Check out the target repo at the pinned release.
    codegraph chunk         Chunk the pinned repo into data/chunks/ (traced in Langfuse).
    codegraph chunk --check Chunk, then validate the chunks against the repo.
    codegraph eval build    Build evals/<repo>-<commit>/v1.jsonl from the questions and chunks.
    codegraph eval check    Check the evaluation dataset and report its mix (--strict: targets too).
    codegraph eval split    Assign dev and test to questions that have no split yet.
    codegraph eval freeze   Freeze the dataset version: record the items file's hash.
    codegraph eval upload   Upload the frozen version to Langfuse and read it back.
    codegraph eval generate Draft candidate questions with an LLM (--dry-run: show the seeds).
    codegraph eval retrieval --config NAME [--split dev]
                            Run a named retrieval configuration and score it (a Langfuse
                            experiment unless --no-trace).
    codegraph eval retrieval-compare A B [--split dev]
                            Paired differences between two saved runs, with intervals.
    codegraph eval retrieval-misses --config NAME [--split dev]
                            Where a saved run's missed essential groups ranked, and why.
    codegraph eval retrieval-table [--split dev]
                            A Markdown table of every saved run of a split.
    codegraph eval graph-tools [--split dev]
                            Run the graph tools' plans on the structural questions, score
                            them, compare with configuration C, and check entity resolution.
    codegraph eval decider-gold [--check]
                            Derive the decision layer's test-policy gold from the dataset
                            into decider/test-policy-v1.yaml (--check: fail if it differs).
    codegraph eval decider --backend jev|llm [--split dev] [--filter-recall] [--tag T]
                            Run one decider backend on every decision of a split, score
                            it and write a run file (a Langfuse experiment unless --no-trace).
    codegraph eval agent [--split dev] [--question ID] [--tag T] [--no-cache] [--no-trace]
                            Run the agent end to end on a split as a Langfuse experiment,
                            read every trace back and check it, and report the path metrics.
    codegraph eval decider-report [--split dev]
                            Compare the backends' saved runs, with label flips between
                            repeated dev runs.
    codegraph eval decider-sets [--fetch] [--check]
                            Derive the context grader's and grounding check's sets: C's
                            rankings for unanswerable questions (--fetch), the sufficiency
                            sets, and the grader-label skeleton; --check validates all of
                            them, the hand labels and the grounding variants included.
    codegraph index         Embed the chunks and build the Qdrant collection (--dry-run: cost only).
    codegraph graph build   Build the code graph into data/graph/ (--check: validate it with ast).
    codegraph graph dependencies
                            The names that the target's locked Starlette and Pydantic define.
    codegraph graph show NAME
                            A node's edges in and out, with sites, rules and confidence.
    codegraph graph query TOOL NAME [--to NAME] [--depth N] [--within P] ...
                            Run one graph tool (get_callers, get_path, ...) and print its
                            outline and chunk ids (traced unless --no-trace).
    codegraph graph sample  Draw the stratified edge sample for hand labeling (Stage 4.7).
    codegraph graph precision
                            Edge precision from the labeled sample, with intervals.
    codegraph graph runtime-check
                            Compare library INHERITS and imports with the running code.
    codegraph graph unresolved
                            Unresolved calls by reason, a review sample, and the Jedi rule.
    codegraph ask "QUESTION" [--show-context] [--json] [--max-rewrites N] [--no-trace]
                            Answer a question with the agent: the answer with its citations,
                            status, grounding, route, path, cost and trace URL (Stage 7).
    codegraph trace test    Send one test trace to Langfuse and print its URL.
    codegraph doctor        Check Qdrant, Langfuse, Anthropic, Voyage and Jev.
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
from contextlib import suppress
from pathlib import Path

from codegraph.config import MissingSecretError, get_settings
from codegraph.evaluation.freeze import DEV_SIZE, SPLIT_SEED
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
    if args.eval_command == "decider-gold":
        return _eval_decider_gold(args, settings)
    if args.eval_command == "decider-sets":
        return _eval_decider_sets(args, settings)
    if args.eval_command == "decider":
        return _eval_decider(args, settings)
    if args.eval_command in ("agent", "pipeline"):
        return _eval_agent(args, settings)
    if args.eval_command == "agent-report":
        return _eval_agent_report(args, settings)
    if args.eval_command == "agent-compare":
        return _eval_agent_compare(args, settings)
    if args.eval_command == "replay":
        return _eval_replay(args, settings)
    if args.eval_command == "rewrites":
        return _eval_rewrites(args, settings)
    if args.eval_command == "loop-sim":
        return _eval_loop_sim(args, settings)
    if args.eval_command == "gate":
        return _eval_gate(args, settings)
    if args.eval_command == "agent-table":
        return _eval_agent_table(args, settings)
    if args.eval_command == "judge-points":
        return _eval_judge_points(args, settings)
    if args.eval_command == "judge-sheet":
        return _eval_judge_sheet(args, settings)
    if args.eval_command == "judge":
        return (_eval_judge_v2 if args.judge == "v2" else _eval_judge)(args, settings)
    if args.eval_command == "conversation":
        return _eval_conversation(args, settings)
    if args.eval_command == "release-compare":
        return _eval_release_compare(args, settings)
    if args.eval_command == "release-baseline":
        return _eval_release_baseline(args, settings)
    if args.eval_command in ("release", "release-build", "release-drift"):
        return _eval_release(args, settings)
    if args.eval_command == "judge-check":
        return _eval_judge_check(args, settings)
    if args.eval_command == "decider-report":
        return _eval_decider_report(args, settings)
    if args.eval_command == "graph-tools" or args.eval_command.startswith("retrieval"):
        # These read the items file and the index, not the repo or the chunks file.
        paths = DatasetPaths.for_repo(
            settings.eval_dir, repo_name(settings.target_repo_url), settings.target_repo_commit
        )
        if args.eval_command == "graph-tools":
            return _eval_graph_tools(args, settings, paths)
        return _eval_retrieval(args, settings, paths)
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
    dataset = getattr(args, "dataset", "v1")
    if dataset != "v1":
        return _eval_verified(args, settings, paths, chunks, repo, info.commit)
    file_lines = repo_file_lines(info.path)
    if args.eval_command == "generate":
        return _eval_generate(args, settings, paths, chunks, file_lines, repo, info.commit)
    args.repo, args.commit = repo, info.commit
    langfuse = _optional_langfuse(settings, args.no_trace)
    try:
        return _run_eval(args, paths, chunks, file_lines, langfuse, str(chunks_path))
    finally:
        if langfuse is not None:
            langfuse.flush()


def _dataset_paths(settings, dataset: str = "v1"):  # type: ignore[no-untyped-def]
    """The dataset folder ``--dataset`` names: v1 (default) or the verified set (Fix 1)."""
    from codegraph.evaluation.build import DatasetPaths
    from codegraph.evaluation.verified import dataset_paths
    from codegraph.ingestion.repo import repo_name

    v1 = DatasetPaths.for_repo(
        settings.eval_dir, repo_name(settings.target_repo_url), settings.target_repo_commit
    )
    return dataset_paths(v1, dataset)


def _eval_verified(args, settings, v1_paths, chunks, repo: str, commit: str) -> int:  # type: ignore[no-untyped-def]
    """Fix 1 (F1.2): ``eval build`` and ``eval upload`` on the verified set."""
    from codegraph.evaluation import verified as vf
    from codegraph.evaluation.dataset import DatasetError

    paths = vf.set_paths(v1_paths)
    langfuse = _optional_langfuse(settings, getattr(args, "no_trace", False))
    try:
        if args.eval_command == "upload":
            return _eval_upload(paths, langfuse)
        if args.eval_command != "build":
            print(f"error: eval {args.eval_command} is for v1 only", file=sys.stderr)
            return 1
        from codegraph.tracing import traced_span

        with traced_span(langfuse, "eval-build", input={"dataset": "verified"}) as span:
            try:
                manifest = vf.build(paths, chunks, repo=repo, commit=commit)
            except (DatasetError, FileNotFoundError) as err:
                span.update(level="ERROR", output={"error": str(err)})
                print(f"error: {err}", file=sys.stderr)
                return 1
            span.update(output=manifest)
        print(
            f"Wrote {manifest['items']} items to {paths.items}, their key points, and "
            f"{paths.manifest.name} (sha256 {manifest['sha256'][:12]}, source "
            f"{manifest['source_sha256'][:12]})"
        )
        return 0
    finally:
        if langfuse is not None:
            langfuse.flush()


def _run_eval(args, paths, chunks, file_lines, langfuse, chunks_path: str) -> int:  # type: ignore[no-untyped-def]
    from codegraph.evaluation.build import BuildError, build_dataset
    from codegraph.evaluation.check import check_dataset, format_report
    from codegraph.evaluation.dataset import DatasetError
    from codegraph.tracing import traced_span

    trace_input = {"dataset": paths.name, "chunks": chunks_path}
    if args.eval_command == "split":
        return _eval_split(args, paths, langfuse)
    if args.eval_command == "freeze":
        return _eval_freeze(args, paths, chunks, file_lines, langfuse, trace_input)
    if args.eval_command == "upload":
        return _eval_upload(paths, langfuse)  # None with --no-trace: upload, untraced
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


def _eval_split(args, paths, langfuse) -> int:  # type: ignore[no-untyped-def]
    from codegraph.evaluation.dataset import DatasetError, read_questions, write_questions
    from codegraph.evaluation.freeze import assign_splits, split_counts
    from codegraph.tracing import traced_span

    with traced_span(
        langfuse, "eval-split", input={"dataset": paths.name, "seed": args.seed}
    ) as span:
        try:
            questions = read_questions(paths.questions)
        except (DatasetError, FileNotFoundError) as err:
            print(f"error: {err}", file=sys.stderr)
            return 1
        updated = assign_splits(questions, dev_size=args.dev, seed=args.seed)
        changed = sum(a.split != b.split for a, b in zip(questions, updated, strict=True))
        if changed:
            write_questions(paths.questions, updated)
        counts = split_counts(updated)
        span.update(output={"assigned": changed, "counts": counts})
    print(f"Assigned a split to {changed} question(s) in {paths.questions}")
    for category, row in counts.items():
        print(f"  {category:12} dev {row['dev']:3}  test {row['test']:3}")
    print(
        f"  {'total':12} dev {sum(r['dev'] for r in counts.values()):3}"
        f"  test {sum(r['test'] for r in counts.values()):3}"
    )
    if changed:
        print("Run 'codegraph eval build' to update the items file.")
    return 0


def _eval_freeze(args, paths, chunks, file_lines, langfuse, trace_input) -> int:  # type: ignore[no-untyped-def]
    from codegraph.evaluation.build import DATASET_VERSION
    from codegraph.evaluation.check import check_dataset, format_report
    from codegraph.evaluation.freeze import content_hash, read_manifest, write_manifest
    from codegraph.tracing import traced_span

    with traced_span(langfuse, "eval-freeze", input=trace_input) as span:
        report = check_dataset(paths, chunks, file_lines, strict=True)
        if not report.passed:
            span.update(level="ERROR", output={"problems": report.problems})
            print(format_report(report))
            print(
                "error: the dataset must pass 'eval check --strict' to be frozen", file=sys.stderr
            )
            return 1
        text = paths.items.read_text(encoding="utf-8")
        existing = read_manifest(paths.manifest)
        if existing is not None:
            print(f"{DATASET_VERSION} is already frozen ({paths.manifest})")
            span.update(output={"already_frozen": True, "sha256": existing["sha256"]})
            return 0
        manifest = {
            "dataset": paths.name,
            "version": DATASET_VERSION,
            "repo": args.repo,
            "commit": args.commit,
            "items_file": paths.items.name,
            "items": report.mix["questions"],
            "split": {k: v for k, v in report.mix["split"].items() if k != "unassigned"},
            "sha256": content_hash(text),
        }
        write_manifest(paths.manifest, manifest)
        span.update(output=manifest)
    print(f"Froze {DATASET_VERSION}: {manifest['items']} items, sha256 {manifest['sha256']}")
    print(f"Wrote {paths.manifest}")
    return 0


def _eval_upload(paths, langfuse) -> int:  # type: ignore[no-untyped-def]
    from codegraph.evaluation.dataset import DatasetError, read_items
    from codegraph.evaluation.freeze import frozen_change, read_manifest
    from codegraph.evaluation.upload import (
        LangfuseDatasetStore,
        dataset_name,
        format_upload,
        upload_dataset,
    )
    from codegraph.tracing import get_langfuse, traced_span

    try:
        client = langfuse or get_langfuse()
    except MissingSecretError as err:
        print(f"error: uploading needs Langfuse: {err}", file=sys.stderr)
        return 1
    try:
        manifest = read_manifest(paths.manifest)
        if manifest is None:
            raise DatasetError(f"{paths.manifest} is missing: run 'codegraph eval freeze' first")
        reason = frozen_change(paths.manifest, paths.items.read_text(encoding="utf-8"))
        if reason is not None:
            raise DatasetError(f"{paths.items} no longer matches its manifest's hash")
        items = read_items(paths.items)
    except (DatasetError, FileNotFoundError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    description = (
        f"Evaluation questions over {manifest['repo']} at commit {manifest['commit'][:7]}, "
        f"version {manifest['version']} (frozen; built from {paths.items.name})"
    )
    name = dataset_name(manifest)
    with traced_span(
        langfuse, "eval-upload", input={"dataset": name, "sha256": manifest["sha256"]}
    ) as span:
        try:
            report = upload_dataset(
                LangfuseDatasetStore(client), manifest, items, description=description
            )
        except DatasetError as err:
            span.update(level="ERROR", output={"error": str(err)})
            print(f"error: {err}", file=sys.stderr)
            return 1
        span.update(
            output={
                "created_dataset": report.created_dataset,
                "created": len(report.created),
                "updated": len(report.updated),
                "unchanged": report.unchanged,
                "problems": report.problems,
            },
            level="DEFAULT" if report.passed else "ERROR",
        )
    print(format_upload(report))
    return 0 if report.passed else 1


def _eval_generate(args, settings, paths, chunks, file_lines, repo: str, commit: str) -> int:  # type: ignore[no-untyped-def]
    from codegraph.evaluation.dataset import DatasetError
    from codegraph.evaluation.generate import (
        GenerationConfig,
        build_system_prompt,
        build_user_prompt,
        format_candidate_line,
        format_run,
        format_seed,
        plan_seeds,
        run_generation,
        used_chunk_ids,
    )
    from codegraph.evaluation.seeds import AreaError, SeedPicker, load_areas

    try:
        picker = SeedPicker(chunks, load_areas(paths.root / "areas.yaml"))
        exclude = used_chunk_ids(paths, chunks)
        seeds = plan_seeds(
            picker, args.kind, args.n, seed=args.seed, exclude=exclude, areas=args.area
        )
    except (AreaError, DatasetError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    if not seeds:
        print("error: no unused seeds left for these options", file=sys.stderr)
        return 1
    guide = (settings.eval_dir / "README.md").read_text(encoding="utf-8")

    if args.dry_run:
        print(f"{len(seeds)} {args.kind} seeds (seed {args.seed}, {len(exclude)} chunks used):")
        for seed in seeds:
            print(format_seed(seed, picker))
        if args.show_prompt:
            areas = {area.name: area for area in picker.areas}
            system = build_system_prompt(guide, picker.public, repo=repo, commit=commit)
            print(f"\n--- system prompt: {len(system)} characters ---")
            print(f"--- user prompt for {seeds[0].primary} ---")
            print(build_user_prompt(seeds[0], areas[seeds[0].area], picker, file_lines))
        return 0

    import anthropic

    client = anthropic.Anthropic(api_key=settings.require_secret("anthropic_api_key"))
    config = GenerationConfig(
        model=settings.dataset_llm_model,
        effort=settings.dataset_llm_effort,
        max_attempts=args.max_attempts,
    )
    langfuse = _optional_langfuse(settings, args.no_trace)
    try:
        run = run_generation(
            client,
            config,
            picker=picker,
            seeds=seeds,
            paths=paths,
            guide=guide,
            repo=repo,
            commit=commit,
            file_lines=file_lines,
            langfuse=langfuse,
            on_candidate=lambda c: print(format_candidate_line(c), flush=True),
        )
    finally:
        if langfuse is not None:
            langfuse.flush()
    print(format_run(run))
    return 0


def _eval_retrieval(args, settings, paths) -> int:  # type: ignore[no-untyped-def]
    from codegraph.evaluation import retrieval_eval as rev
    from codegraph.evaluation.dataset import DatasetError

    try:
        if args.eval_command == "retrieval-compare":
            a = rev.read_run(rev.run_path(paths, args.a, args.split))
            b = rev.read_run(rev.run_path(paths, args.b, args.split))
            print(rev.compare_runs(a, b))
            return 0
        if args.eval_command == "retrieval-misses":
            return _eval_retrieval_misses(args, settings, paths)
        if args.eval_command == "retrieval-table":
            runs = rev.read_runs(rev.results_dir(paths), args.split)
            print(rev.results_table(runs, metric=args.metric))
            return 0
        return _eval_retrieval_run(args, settings, paths)
    except (DatasetError, FileNotFoundError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1


def _eval_decider_gold(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Derive the test-policy gold (Stage 6.1) from the frozen items and the chunks file."""
    from codegraph.evaluation import decider_gold as dg
    from codegraph.evaluation.build import DatasetPaths
    from codegraph.evaluation.dataset import DatasetError, read_items
    from codegraph.evaluation.freeze import frozen_change, read_manifest
    from codegraph.evaluation.upload import dataset_name
    from codegraph.ingestion.chunk import iter_chunks
    from codegraph.ingestion.pipeline import output_paths
    from codegraph.ingestion.repo import repo_name

    repo = repo_name(settings.target_repo_url)
    paths = DatasetPaths.for_repo(settings.eval_dir, repo, settings.target_repo_commit)
    chunks_path, _ = output_paths(settings.chunks_dir, repo, settings.target_repo_commit)
    target = dg.test_policy_path(paths)
    try:
        manifest = read_manifest(paths.manifest)
        if manifest is None:
            raise DatasetError(f"{paths.manifest} is missing: the dataset must be frozen")
        if frozen_change(paths.manifest, paths.items.read_text(encoding="utf-8")) is not None:
            raise DatasetError(f"{paths.items} no longer matches its manifest's hash")
        if not chunks_path.exists():
            raise DatasetError(f"{chunks_path} is missing: run 'codegraph chunk'")
        labels = dg.derive_all(read_items(paths.items), dg.kind_lookup(iter_chunks(chunks_path)))
        text = dg.dump_test_policy(labels, dataset_name(manifest))
    except (DatasetError, FileNotFoundError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    if args.check:
        if not target.exists() or target.read_text(encoding="utf-8") != text:
            print(f"error: {target} differs from the labels derived now", file=sys.stderr)
            return 1
        print(f"{target} matches the dataset ({len(labels)} questions)")
    else:
        dg.write_test_policy(target, labels, dataset_name(manifest))
        print(f"Wrote {len(labels)} test-policy labels to {target}")
    for split, row in sorted(dg.summarize(labels).items()):
        print(f"  {split}: " + ", ".join(f"{k} {v}" for k, v in row.items()))
    return 0


def _frozen_items(paths):  # type: ignore[no-untyped-def]
    """The frozen items and the dataset's name; raises DatasetError if not frozen as is."""
    from codegraph.evaluation.dataset import DatasetError, read_items
    from codegraph.evaluation.freeze import frozen_change, read_manifest
    from codegraph.evaluation.upload import dataset_name

    manifest = read_manifest(paths.manifest)
    if manifest is None:
        raise DatasetError(f"{paths.manifest} is missing: the dataset must be frozen")
    if frozen_change(paths.manifest, paths.items.read_text(encoding="utf-8")) is not None:
        raise DatasetError(f"{paths.items} no longer matches its manifest's hash")
    return read_items(paths.items), dataset_name(manifest)


def _eval_decider_sets(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Stage 6.2's sets: rankings, sufficiency sets, grader labels and grounding variants."""
    from codegraph.evaluation import decider_sets as ds
    from codegraph.evaluation.build import DatasetPaths
    from codegraph.evaluation.dataset import DatasetError
    from codegraph.ingestion.repo import repo_name

    paths = DatasetPaths.for_repo(
        settings.eval_dir, repo_name(settings.target_repo_url), settings.target_repo_commit
    )
    try:
        items, name = _frozen_items(paths)
        if args.fetch:
            _fetch_unanswerable_contexts(settings, paths, [i for i in items if not i.answerable])
        contexts = ds.read_contexts(paths, items)
        skeleton = ds.grader_skeleton(items, contexts)
        labels_path = ds.grader_labels_path(paths)
        graded = ds.read_grader_labels(labels_path) if labels_path.exists() else skeleton
        sets = ds.sufficiency_sets(items, contexts, ds.hand_relevant_ids(graded))
        sufficiency_text = ds.dump_sufficiency(sets, name)
        problems: list[str] = []
        if args.check:
            path = ds.sufficiency_path(paths)
            if not path.exists() or path.read_text(encoding="utf-8") != sufficiency_text:
                problems.append(f"{path} differs from the sets derived now")
            problems += ds.check_grader_labels(ds.read_grader_labels(labels_path), skeleton)
            problems += ds.check_grounding(ds.read_grounding(ds.grounding_path(paths)), items)
        else:
            ds.write_text(ds.sufficiency_path(paths), sufficiency_text)
            print(f"Wrote {len(sets)} sufficiency sets to {ds.sufficiency_path(paths)}")
            if labels_path.exists():
                labels = ds.read_grader_labels(labels_path)
                problems += ds.check_grader_labels(labels, skeleton, complete=False)
            else:
                ds.write_text(labels_path, ds.dump_grader_labels(skeleton, name))
                print(f"Wrote the grader-label skeleton to {labels_path}")
    except (DatasetError, FileNotFoundError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    for split in ("dev", "test"):
        part = [s for s in sets if s.split == split]
        sufficient = sum(s.sufficient for s in part)
        flagged = sum(not s.clean for s in part)
        print(
            f"  {split}: {len(part)} sufficiency sets, {sufficient} sufficient, "
            f"{flagged} insufficient but holding a hand-relevant chunk"
        )
    for problem in problems:
        print(f"problem: {problem}", file=sys.stderr)
    if args.check and not problems:
        print("The decider sets match the dataset and every label is in place.")
    return 1 if problems else 0


DECIDER_METRICS = (
    "route_correct",
    "tests_accepted",
    "tests_safe",
    "sufficiency_accuracy",
    "chunk_accuracy",
    "reference_grounded",
    "variant_caught",
    "entity_recall",
)


def _eval_agent(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Stage 7.8: the agent end to end on a split, traces read back and checked. Stage 8.4:
    ``eval pipeline --config NAME`` runs a baseline (one search, the same answer step) the same
    way, and ``--option KEY=VALUE`` sets the agent's per-run options (the ablations)."""
    from codegraph.agent.graph import build_agent, build_pipeline
    from codegraph.evaluation import agent_eval as ae
    from codegraph.evaluation import retrieval_eval as rev
    from codegraph.evaluation.dataset import DatasetError
    from codegraph.evaluation.freeze import read_manifest
    from codegraph.evaluation.graph_tools_eval import graph_run_path
    from codegraph.ingestion.chunk import iter_chunks
    from codegraph.ingestion.pipeline import output_paths
    from codegraph.ingestion.repo import repo_name

    repo = repo_name(settings.target_repo_url)
    paths = _dataset_paths(settings, args.dataset)
    chunks_path, _ = output_paths(settings.chunks_dir, repo, settings.target_repo_commit)
    try:
        items, name = _frozen_items(paths)
        manifest = read_manifest(paths.manifest)
        if not chunks_path.exists():
            raise DatasetError(f"{chunks_path} is missing: run 'codegraph chunk'")
        langfuse = _optional_langfuse(settings, args.no_trace)
        if args.eval_command == "pipeline":
            spec = rev.read_specs(rev.configs_path(paths)).get(args.config)
            if spec is None:
                raise DatasetError(f"no retrieval configuration {args.config!r}")
            if spec.searcher != "hybrid" or spec.tests_filter != "none" or spec.filter.describe():
                raise DatasetError(f"{args.config}: a pipeline takes a plain hybrid configuration")
            agent = build_pipeline(
                settings, spec.name, spec.config, langfuse=langfuse, use_cache=not args.no_cache
            )
            prefix = f"pipeline-{spec.name}"
        else:
            options = _agent_options(settings, args.option or [])
            agent = build_agent(
                settings, langfuse=langfuse, use_cache=not args.no_cache, options=options
            )
            prefix = "agent"
    except (DatasetError, FileNotFoundError, MissingSecretError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    wanted = {e for i in items for g in i.resolved_gold for e in g.equivalents}
    chunk_lines = {c.chunk_id: c for c in iter_chunks(chunks_path) if c.chunk_id in wanted}
    plan_recalls = {}
    plans_path = graph_run_path(paths, args.split)
    if plans_path.exists():  # Stage 5's hand-written plans on the same split
        plans = json.loads(plans_path.read_text(encoding="utf-8"))
        plan_recalls = {q["id"]: q["metrics"]["essential_recall"] for q in plans["questions"]}
    if args.question:
        items = [i for i in items if i.id in set(args.question)]
    scored = [m for m in ae.METRICS if m != "trace_ok"]
    runner = (
        rev.LocalBackend(args.concurrency)
        if langfuse is None
        else rev.LangfuseBackend(
            langfuse, name, manifest["sha256"], metrics=scored, concurrency=args.concurrency
        )
    )
    done = [0]

    def progress(record: dict) -> None:  # type: ignore[type-arg]
        done[0] += 1
        a, m = record["answer"], record["metrics"]
        cost = "?" if a["cost_usd"] is None else f"${a['cost_usd']:.3f}"
        print(
            f"  {done[0]:>3} {record['id']:<16} {a['route']:<10} {a['status']:<8} "
            f"grounded={a['grounded']} rewrites={a['rewrites']} pool={m['pool_recall']} "
            f"cited={m['essential_cited']} {cost} {a['elapsed_ms'] / 1000:.0f}s",
            flush=True,
        )

    try:
        run = ae.run_agent_eval(
            agent,
            items,
            runner,
            split=args.split,
            dataset={"name": name, "version": manifest["version"], "sha256": manifest["sha256"]},
            chunk_lines=chunk_lines,
            plan_recalls=plan_recalls,
            on_question=progress,
        )
        run["cache"] = not args.no_cache
        if langfuse is not None:
            print("\nReading the traces back from Langfuse ...", flush=True)
            problems = ae.check_traces(langfuse, run["questions"])
            for qid, found in problems.items():
                for problem in found:
                    print(f"  trace {qid}: {problem}")
    finally:
        if langfuse is not None:
            langfuse.flush()
    run["summary"] = ae.summarize(run["questions"])
    path = ae.run_path(paths, args.split, args.tag, prefix)
    ae.write_run(path, run)
    print(f"\nWrote {path}\n")
    print(ae.format_run(run))
    return 0


def _agent_options(settings, pairs):  # type: ignore[no-untyped-def]
    """``AgentOptions`` from the settings, with ``KEY=VALUE`` overrides (8.4's ablations)."""
    import dataclasses

    from codegraph.agent.models import AgentOptions

    options = AgentOptions.from_settings(settings)
    fields = {f.name: f for f in dataclasses.fields(AgentOptions)}
    changes = {}
    for pair in pairs:
        key, sep, raw = pair.partition("=")
        if not sep or key not in fields:
            raise ValueError(f"--option {pair!r}: expected KEY=VALUE with KEY in {sorted(fields)}")
        current = getattr(options, key)
        text = raw.strip()
        if text.lower() in ("none", "null", ""):
            value = None
        elif isinstance(current, bool):
            if text.lower() not in ("true", "false"):
                raise ValueError(f"--option {key}: true or false")
            value = text.lower() == "true"
        elif isinstance(current, int):
            value = int(text)
        elif key in ("route_fallback_confidence", "test_weight"):
            value = float(text)
        elif key == "rerank_depth":
            value = int(text)
        else:
            value = text
        changes[key] = value
    if changes.get("force_route") not in (None, "lookup", "structural", "both"):
        raise ValueError("--option force_route: lookup, structural or both")
    return dataclasses.replace(options, **changes)


def _agent_run_file(settings, name: str, dataset: str = "v1") -> Path:  # type: ignore[no-untyped-def]
    """A run file named by its path, or by its name in the dataset's results folder
    (agent-v2-dev)."""
    from codegraph.evaluation import agent_eval as ae

    path = Path(name)
    if path.exists():
        return path
    paths = _dataset_paths(settings, dataset)
    path = ae.results_dir(paths) / (name if name.endswith(".json") else f"{name}.json")
    if not path.exists():
        raise FileNotFoundError(f"no agent run file {name!r} (looked for {path})")
    return path


def _eval_agent_report(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Stage 8.1: where a run's cost, time and context went (old runs filled from traces)."""
    from codegraph.evaluation import agent_eval as ae
    from codegraph.evaluation import agent_report as ar
    from codegraph.evaluation.dataset import DatasetError
    from codegraph.ingestion.chunk import iter_chunks
    from codegraph.ingestion.pipeline import output_paths
    from codegraph.ingestion.repo import repo_name

    repo = repo_name(settings.target_repo_url)
    paths = _dataset_paths(settings, args.dataset)
    chunks_path, _ = output_paths(settings.chunks_dir, repo, settings.target_repo_commit)
    try:
        run = ae.read_run(_agent_run_file(settings, args.run, args.dataset))
        items, _ = _frozen_items(paths)
        if not chunks_path.exists():
            raise DatasetError(f"{chunks_path} is missing: run 'codegraph chunk'")
    except (DatasetError, FileNotFoundError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    if ar.needs_backfill(run) and not args.no_traces:
        from codegraph.tracing import get_langfuse

        try:
            langfuse = get_langfuse(settings)
        except MissingSecretError as err:
            print(f"warning: per-round data not filled from traces: {err}", file=sys.stderr)
        else:
            filled = ar.backfill_from_traces(
                run, lambda trace_id: ae.fetch_observations(langfuse, trace_id)
            )
            print(f"Filled {filled} questions' rounds from their Langfuse traces.\n")
    wanted = {cid for q in run["questions"] for cid in q["answer"]["chunk_ids"]}
    chunks = {
        c.chunk_id: (c.token_estimate, c.source_kind)
        for c in iter_chunks(chunks_path)
        if c.chunk_id in wanted
    }
    report = ar.agent_report(run, {i.id: i for i in items}, chunks)
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
        print(f"Wrote {args.json}\n")
    print(ar.format_report(report))
    return 0


def _eval_agent_compare(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Stage 8.1: two agent runs on the same split, paired by question (b minus a)."""
    from codegraph.evaluation import agent_eval as ae
    from codegraph.evaluation import agent_report as ar

    try:
        a = ae.read_run(_agent_run_file(settings, args.a, args.dataset))
        b = ae.read_run(_agent_run_file(settings, args.b, args.dataset))
        comparison = ar.compare_agent_runs(a, b)
    except (FileNotFoundError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(ar.format_comparison(comparison, args.a, args.b))
    return 0


def _eval_judge_points(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Stage 8.2: propose key points for questions that have none (or stale ones)."""
    from codegraph.evaluation import judge as jd
    from codegraph.evaluation.build import DatasetPaths
    from codegraph.evaluation.dataset import DatasetError
    from codegraph.ingestion.repo import repo_name

    paths = DatasetPaths.for_repo(
        settings.eval_dir, repo_name(settings.target_repo_url), settings.target_repo_commit
    )
    path = jd.points_path(paths.root)
    try:
        items, _ = _frozen_items(paths)
        existing = jd.read_points(path)
    except (DatasetError, FileNotFoundError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    if args.check:
        problems = jd.points_problems(items, existing)
        for problem in problems:
            print(f"  {problem}")
        print(f"{len(items) - len(problems)} of {len(items)} questions ready to judge")
        return 1 if problems else 0
    langfuse = _optional_langfuse(settings, args.no_trace)
    try:
        judge = jd.Judge.from_settings(settings, langfuse=langfuse, use_cache=not args.no_cache)
        points = jd.propose_points(items, existing, judge, redo=set(args.redo or ()))
    except (MissingSecretError, jd.JudgeError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    finally:
        if langfuse is not None:
            langfuse.flush()
    jd.write_points(path, points, [i.id for i in items])
    new = [qid for qid, kp in points.items() if kp.reviewed_by is None]
    print(f"Wrote {path}: {len(points)} questions, {len(new)} to review by hand")
    print(f"judge requests: {judge.spend.as_dict()}")
    return 0


def _eval_conversation(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Stage 10.8: follow-up questions on the frozen conversation set (dev), judged and
    compared with the D* Haiku dev run. ``--dry-run`` prices the run without starting it."""
    from codegraph.evaluation import agent_eval as ae
    from codegraph.evaluation import conversation_eval as ce
    from codegraph.evaluation import judge as jd
    from codegraph.evaluation.build import DatasetPaths
    from codegraph.evaluation.dataset import DatasetError
    from codegraph.ingestion.chunk import iter_chunks
    from codegraph.ingestion.pipeline import output_paths
    from codegraph.ingestion.repo import repo_name

    repo = repo_name(settings.target_repo_url)
    paths = DatasetPaths.for_repo(settings.eval_dir, repo, settings.target_repo_commit)
    try:
        items, name = _frozen_items(paths)
        dialogues, conversation_set = ce.read_set(paths.root)
        by_id = {i.id: i for i in items}
        problems = ce.check_targets(dialogues, by_id)
        if problems:
            raise DatasetError("; ".join(problems))
        if args.dialogue:
            dialogues = [d for d in dialogues if d.id in set(args.dialogue)]
        baseline = ae.read_run(ae.results_dir(paths) / f"{ce.BASELINE_RUN}.json")
    except (DatasetError, ce.SetError, FileNotFoundError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    if args.rescore is not None:
        from datetime import UTC, datetime

        path = ce.run_path(paths.root, args.rescore)
        run = ae.read_run(path)
        ce.rescore(run, dialogues)
        run["summary"] = ce.summarize(run, baseline)
        run["rescored_at"] = datetime.now(UTC).isoformat(timespec="seconds")
        ae.write_run(path, run)
        print(f"Rescored {path}\n")
        print(ce.format_summary(run))
        return 0
    plan = ce.estimate(dialogues, baseline, condense_usd=ce.CONDENSE_USD_ESTIMATE)
    print(json.dumps(plan, indent=1))
    if args.dry_run:
        return 0
    chunks_path, _ = output_paths(settings.chunks_dir, repo, settings.target_repo_commit)
    wanted = {e for i in items for g in i.resolved_gold for e in g.equivalents}
    chunk_lines = {c.chunk_id: c for c in iter_chunks(chunks_path) if c.chunk_id in wanted}
    langfuse = _optional_langfuse(settings, args.no_trace)
    try:
        from codegraph.agent.graph import build_agent
        from codegraph.conversation.condenser import Condenser

        agent = build_agent(settings, langfuse=langfuse, use_cache=not args.no_cache)
        condenser = Condenser.from_settings(settings, langfuse=langfuse)
        manifest = json.loads(paths.manifest.read_text(encoding="utf-8"))
        done = [0]

        def progress(record: dict) -> None:  # type: ignore[type-arg]
            done[0] += 1
            m = record["metrics"]
            print(
                f"  {done[0]:>3} {record['dialogue']} {record['kind']:<10} -> {record['id']:<16} "
                f"{record['answer']['status']:<8} through={m['passed_through']:.0f} "
                f"entities={m['entities_kept']} ${m['dialogue_cost_usd']:.4f}\n"
                f"      asked:  {record['final_question']}\n"
                f"      agent:  {record['interpreted_as']}",
                flush=True,
            )

        run = ce.run_conversation_eval(
            dialogues,
            by_id,
            agent,
            condenser,
            agent.components.toolkit.chunks,
            window=settings.app_conversation_window,
            dataset={"name": name, "version": manifest["version"], "sha256": manifest["sha256"]},
            conversation_set=conversation_set,
            chunk_lines=chunk_lines,
            concurrency=args.concurrency,
            on_dialogue=progress,
        )
        run["cache"] = not args.no_cache
        if langfuse is not None:
            print("\nReading the final turns' traces back from Langfuse ...", flush=True)
            for qid, found in ae.check_traces(langfuse, run["questions"]).items():
                for problem in found:
                    print(f"  trace {qid}: {problem}")
        if not args.no_judge:
            print("\nJudging the final answers ...", flush=True)
            info = ensure_repo(settings)
            points = jd.read_points(jd.points_path(paths.root))
            judge = jd.Judge.from_settings(settings, langfuse=langfuse, use_cache=not args.no_cache)
            jd.judge_run(run, by_id, points, judge, jd.RepoLines(info.path))
    except MissingSecretError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    finally:
        if langfuse is not None:
            langfuse.flush()
    run["estimate"] = plan
    run["summary"] = ce.summarize(run, baseline)
    run["agent_summary"] = ae.summarize(run["questions"])
    path = ce.run_path(paths.root, args.tag)
    ae.write_run(path, run)
    print(f"\nWrote {path}\n")
    print(ce.format_summary(run))
    return 0


def _eval_release(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Eval 1: the release set (78 cases by reference to the frozen sets) in one run, judged;
    ``release-build`` freezes the set's manifest. ``--dry-run`` prices the run and stops."""
    from codegraph.evaluation import agent_eval as ae
    from codegraph.evaluation import judge as jd
    from codegraph.evaluation import release as rl
    from codegraph.evaluation.conversation_eval import SetError
    from codegraph.evaluation.dataset import DatasetError
    from codegraph.ingestion.chunk import iter_chunks
    from codegraph.ingestion.pipeline import output_paths
    from codegraph.ingestion.repo import repo_name

    v1 = _dataset_paths(settings)
    try:
        version = args.set
        if args.eval_command == "release-build":
            if version == "v2" and not rl.manifest_path(v1, version).exists():
                info = ensure_repo(settings)
                chunks = list(
                    iter_chunks(
                        output_paths(
                            settings.chunks_dir,
                            repo_name(settings.target_repo_url),
                            settings.target_repo_commit,
                        )[0]
                    )
                )
                print(f"Built {rl.build_new_items(v1, chunks, info.path)} new items")
            manifest = rl.build_manifest(v1, version)
            print(
                f"Release set {manifest['set']}: {manifest['cases']} cases {manifest['categories']}"
                f", sha256 {manifest['sha256'][:12]}; wrote {rl.manifest_path(v1, version)}"
            )
            return 0
        cases, manifest = rl.read_release(v1, version)
        if args.eval_command == "release-drift":
            return _release_drift(args, settings, cases)
        if args.case:
            cases = [c for c in cases if c.id in set(args.case)]
        runs = {
            k: ae.read_run(v1.root / folder / f"{name}.json")
            for k, (folder, name) in rl.PRICE_RUNS.items()
        }
    except (DatasetError, SetError, FileNotFoundError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    if version == "v1":
        plan = rl.estimate(cases, runs, references=not args.no_references)
    else:  # judged by judge-v2 afterwards, so only the agent is priced here
        folder, name = rl.UNCACHED_RUN
        uncached = ae.read_run(v1.root / folder / f"{name}.json")
        plan = rl.estimate_uncached(cases, uncached, references=not args.no_references)
    print(json.dumps(plan, indent=1))
    if args.dry_run:
        return 0
    repo = repo_name(settings.target_repo_url)
    chunks_path, _ = output_paths(settings.chunks_dir, repo, settings.target_repo_commit)
    wanted = {e for c in cases for g in c.item.resolved_gold for e in g.equivalents}
    chunk_lines = {c.chunk_id: c for c in iter_chunks(chunks_path) if c.chunk_id in wanted}
    langfuse = _optional_langfuse(settings, args.no_trace)
    try:
        from codegraph.agent.graph import build_agent
        from codegraph.conversation.condenser import Condenser

        agent = build_agent(settings, langfuse=langfuse, use_cache=not args.no_cache)
        condenser = Condenser.from_settings(settings, langfuse=langfuse)
        done = [0]

        def progress(record: dict) -> None:  # type: ignore[type-arg]
            done[0] += 1
            a = record["answer"]
            cost = "?" if a["cost_usd"] is None else f"${a['cost_usd']:.3f}"
            print(
                f"  {done[0]:>3} {record['case']:<26} {record['release_category']:<13} "
                f"{a['status']:<8} {cost}",
                flush=True,
            )

        run = rl.run_release(
            cases,
            agent,
            condenser,
            agent.components.toolkit.chunks,
            window=settings.app_conversation_window,
            manifest=manifest,
            chunk_lines=chunk_lines,
            references=not args.no_references,
            concurrency=args.concurrency,
            on_record=progress,
        )
        run["cache"] = not args.no_cache
        run["estimate"] = plan
        if langfuse is not None:
            print("\nReading the traces back from Langfuse ...", flush=True)
            for qid, found in ae.check_traces(langfuse, run["questions"]).items():
                for problem in found:
                    print(f"  trace {qid}: {problem}")
        if version == "v1" and not args.no_judge:
            print("\nJudging the answers ...", flush=True)
            info = ensure_repo(settings)
            judge = jd.Judge.from_settings(settings, langfuse=langfuse, use_cache=not args.no_cache)
            jd.judge_run(  # a reference is judged as its target, which a dialogue already holds
                run, rl.items_by_id(cases), rl.key_points(v1), judge, jd.RepoLines(info.path)
            )
    except MissingSecretError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    finally:
        if langfuse is not None:
            langfuse.flush()
    run["summary"] = rl.summarize(run)
    path = rl.run_path(v1, args.tag, version)
    ae.write_run(path, run)
    print(f"\nWrote {path}\n")
    print(rl.format_summary(run))
    if version != "v1":
        print(f"\nNext: codegraph eval judge {path.stem} --dataset release --judge v2 --batch")
    return 0


def _eval_release_baseline(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Eval 2, Phase 5: saved runs of one release set side by side, under one judge. Free."""
    from codegraph.evaluation import agent_eval as ae
    from codegraph.evaluation import baseline as bl
    from codegraph.evaluation import judge_v2 as j2
    from codegraph.evaluation import release as rl

    v1 = _dataset_paths(settings)
    model = args.model or settings.judge_v2_llm_model
    try:
        files = [rl.results_dir(v1) / f"{name.removesuffix('.json')}.json" for name in args.runs]
        runs = [ae.read_run(f) for f in files]
        judgments = [ae.read_run(j2.judgments_path(f, model)) for f in files]
        older = [c.id for c in rl.read_release(v1)[0]]
        text = bl.report([f.stem for f in files], runs, judgments, older, rl.case_cost)
    except (FileNotFoundError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    path = rl.results_dir(v1) / f"{args.name}.{model}.md"
    path.write_text(text, encoding="utf-8")
    print(text)
    print(f"Wrote {path}")
    return 0


def _eval_release_compare(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Eval 2: two systems on the same cases, from their saved judgments. Free."""
    from codegraph.evaluation import agent_eval as ae
    from codegraph.evaluation import baseline as bl
    from codegraph.evaluation import judge_v2 as j2
    from codegraph.evaluation import release as rl

    v1 = _dataset_paths(settings)
    model = args.model or settings.judge_v2_llm_model

    def load(name: str) -> dict:  # type: ignore[type-arg]
        folders = (rl.results_dir(v1), v1.root / "results" / "agent")
        for folder in folders:
            path = j2.judgments_path(folder / f"{name.removesuffix('.json')}.json", model)
            if path.exists():
                return ae.read_run(path)
        raise FileNotFoundError(f"no judgments of {name} by {model}")

    try:
        before, after = [load(n) for n in args.before], [load(n) for n in args.after]
        names = (args.names[0], args.names[1])
        text = bl.compare_systems(before, after, names)
        saved = bl.compare_systems(before, after, names, name_cases=False)
    except (FileNotFoundError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(text)
    if args.write:
        path = rl.results_dir(v1) / f"{args.write}.{model}.md"
        path.write_text(saved, encoding="utf-8")
        print(f"Wrote {path}, with the changed cases counted and not named")
    return 0


def _release_drift(args, settings, cases) -> int:  # type: ignore[no-untyped-def]
    """Eval 2 (D4): the cases whose essential gold a newer release changed. Free."""
    import subprocess

    from codegraph.evaluation import release as rl

    repo = ensure_repo(settings).path
    base = settings.target_repo_commit
    found = subprocess.run(
        ["git", "-C", str(repo), "diff", "-U0", "--no-color", base, args.to, "--"],
        capture_output=True,
        text=True,
        check=False,
    )
    if found.returncode:
        print(f"error: {found.stderr.strip()}", file=sys.stderr)
        return 1
    ids = rl.drifted(cases, rl.changed_lines(found.stdout))
    print(f"{len(ids)} of {len(cases)} cases rest on code or docs that {args.to[:12]} changed:")
    print("  " + ", ".join(ids))
    return 0


def _eval_judge(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Stage 8.2: judge a saved agent run's answers; scores go into the file and Langfuse."""
    from codegraph.evaluation import agent_eval as ae
    from codegraph.evaluation import judge as jd
    from codegraph.evaluation.dataset import DatasetError

    try:
        if args.dataset == "release":  # Eval 1: the release run's cases, from their sources
            from codegraph.evaluation import release as rl

            v1 = _dataset_paths(settings)
            run_file = Path(args.run)
            if not run_file.exists():
                name = args.run if args.run.endswith(".json") else f"{args.run}.json"
                run_file = rl.results_dir(v1) / name
            run = ae.read_run(run_file)
            if (run.get("dataset") or {}).get("version") != "v1":
                raise DatasetError("a release-v2 run is judged with --judge v2 only")
            cases, _ = rl.read_release(v1)
            items, points = list(rl.items_by_id(cases).values()), rl.key_points(v1)
        else:
            paths = _dataset_paths(settings, args.dataset)
            run_file = _agent_run_file(settings, args.run, args.dataset)
            run = ae.read_run(run_file)
            items, _ = _frozen_items(paths)
            points = jd.read_points(jd.points_path(paths.root))
        info = ensure_repo(settings)
    except (DatasetError, FileNotFoundError, ValueError, RepoPinError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    by_id = {i.id: i for i in items}
    only = set(args.question) if args.question else None
    wanted = [by_id[q["id"]] for q in run["questions"] if only is None or q["id"] in only]
    problems = jd.points_problems(wanted, points, need_review=not args.allow_unreviewed)
    if problems:
        print("error: some questions cannot be judged yet:", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1
    langfuse = _optional_langfuse(settings, args.no_trace)

    def progress(record, judgment) -> None:  # type: ignore[no-untyped-def]
        m = judgment["metrics"]
        c = judgment["correctness"] or {}
        print(
            f"  {record['id']:<16} {record['answer']['status']:<8} "
            f"{c.get('label', '-'):<15} correctness={_fmt(m['correctness'])} "
            f"faithfulness={_fmt(m['faithfulness'])} cites={_fmt(m['citation_support'])}"
            + (f"  ERRORS {judgment['errors']}" if judgment["errors"] else ""),
            flush=True,
        )

    try:
        judge = jd.Judge.from_settings(settings, langfuse=langfuse, use_cache=not args.no_cache)
        summary = jd.judge_run(
            run, by_id, points, judge, jd.RepoLines(info.path), only=only, on_question=progress
        )
    except MissingSecretError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    finally:
        if langfuse is not None:
            langfuse.flush()
    if args.dataset == "release":
        run["summary"] = rl.summarize(run)
        ae.write_run(run_file, run)
        print(f"\nWrote {run_file}\njudge: {summary}\n")
        print(rl.format_summary(run))
        return 1 if summary["failed"] else 0
    run["summary"] = ae.summarize(run["questions"])
    ae.write_run(run_file, run)
    print(f"\nWrote {run_file}")
    print(f"judge: {summary}\n")
    print(ae.format_run(run))
    return 1 if summary["failed"] else 0


def _eval_judge_v2(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Eval 2: judge a saved run's answers with judge-v2, into a judgments file beside the run
    (which is not changed), and compare with judge-v1's scores case by case."""
    from codegraph.decider import Prices
    from codegraph.evaluation import agent_eval as ae
    from codegraph.evaluation import judge as jd
    from codegraph.evaluation import judge_v2 as j2
    from codegraph.evaluation import points_v2 as p2
    from codegraph.evaluation import release as rl
    from codegraph.evaluation.dataset import DatasetError
    from codegraph.graph.context import ChunkStore
    from codegraph.retrieval.cache import BytesCache
    from codegraph.target import IndexTarget

    v1 = _dataset_paths(settings)
    try:
        if args.dataset == "release":
            name = args.run if args.run.endswith(".json") else f"{args.run}.json"
            run_file = Path(args.run) if Path(args.run).exists() else rl.results_dir(v1) / name
        else:
            run_file = _agent_run_file(settings, args.run, args.dataset)
        run = ae.read_run(run_file)
        v1_items, verified_items, _ = rl.load_sources(v1)
        items = {**v1_items, **verified_items}
        v1_points = rl.key_points(v1)
        edits = p2.read_edits(v1.root)
        version = (run.get("dataset") or {}).get("version") if args.dataset == "release" else "v1"
        if version == "v2":
            rl.read_release(v1, "v2")  # refused when a file is not the frozen one
            items |= rl.load_new(v1)[0]
        points = rl.points_v2(v1, version)
        info = ensure_repo(settings)
    except (DatasetError, FileNotFoundError, ValueError, RepoPinError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    records = j2.cases_of(run, set(args.question) if args.question else None)
    stale = [
        r["id"]
        for r in records
        if points[r["id"]].reference_sha256 != jd.reference_sha256(items[r["id"]])
    ]
    if stale:
        print(f"error: key points are stale: {', '.join(stale)}", file=sys.stderr)
        return 1
    target = IndexTarget.evaluation(settings)
    contexts = j2.Contexts(
        ChunkStore.from_path(target.chunks_path, info.path),
        jd.RepoLines(info.path),
        j2.trim_of(run),
    )
    model = args.model or settings.judge_v2_llm_model
    roles = {qid: [p.role for p in kp.points] for qid, kp in v1_points.items()}
    v1_judged = all((r.get("judge") or {}).get("correctness") for r in records)
    if args.dry_run:
        inputs = [
            contexts.input(r, items[r["id"]], points[r["id"]])
            for r in records
            if not j2.by_rule(r, items[r["id"]], points[r["id"]])
        ]
        prices = Prices(settings.llm_prices_per_mtok)
        print(json.dumps(j2.estimate(inputs, model, prices, batch=args.batch), indent=1))
        if v1_judged:
            rows = {j2.case_id(r): {"answerable": items[r["id"]].answerable} for r in records}
            print(j2.format_changes(j2.changes(records, roles, points, rows)))
        return 0
    if edits.reviewed_by is None and not args.allow_unreviewed:
        print(
            f"error: {v1.root / p2.POINTS_V2_FILE} is not reviewed yet (reviewed_by is null)",
            file=sys.stderr,
        )
        return 1

    def progress(row) -> None:  # type: ignore[no-untyped-def]
        print(f"  {row['case']:<18} {row.get('failed') or row['label']}", flush=True)

    langfuse = _optional_langfuse(settings, args.no_trace)
    try:
        judge = j2.JudgeV2.from_settings(
            settings, langfuse=langfuse, use_cache=not args.no_cache, model=model
        )
        if args.no_cache:  # a batch needs a store: one of this run's own, never shared
            judge.cache = BytesCache(settings.cache_dir / f"judge-only-{run_file.stem}.sqlite")
        judge.max_usd = args.max_usd
        judgments = j2.judge_saved(
            run,
            records,
            items,
            points,
            judge,
            contexts,
            run_name=run_file.stem,
            run_sha256=j2.file_sha256(run_file),
            batch=args.batch,
            batch_id=args.resume_batch,
            on_case=progress,
        )
    except (MissingSecretError, jd.JudgeError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    finally:
        if langfuse is not None:
            langfuse.flush()
    if v1_judged:
        rows = {row["case"]: row for row in judgments["cases"]}
        judgments["against_v1"] = j2.changes(records, roles, points, rows)
    print("\n" + j2.format_summary(judgments))
    if args.question:
        print("(some questions only: no file written)")
        return 1 if judgments["summary"]["failed"] else 0
    path = j2.judgments_path(run_file, model)
    ae.write_run(path, judgments)
    if v1_judged:
        print("\n" + j2.format_changes(judgments["against_v1"]))
    print(f"\nWrote {path}")
    return 1 if judgments["summary"]["failed"] else 0


def _judge_sheet_answers(  # type: ignore[no-untyped-def]
    args, settings, directory, chosen, runs, items, points, contexts
) -> int:
    """One model's judge-v2 marks for the sheet's answers. Prints no verdict: some of these
    answers are still to be graded blind."""
    from codegraph.decider import Prices
    from codegraph.evaluation import agent_eval as ae
    from codegraph.evaluation import judge as jd
    from codegraph.evaluation import judge_v2 as j2

    if args.half:
        chosen = [c for c in chosen if c.half == args.half]
    model = args.model or settings.judge_v2_llm_model
    where = {c.label: contexts[c.run] for c in chosen}
    records = [
        {**runs[c.run][c.record], "case": c.label, "release_category": c.group} for c in chosen
    ]

    class Where:
        def input(self, record, item, kp):  # type: ignore[no-untyped-def]
            return where[record["case"]].input(record, item, kp)

    if args.dry_run:
        inputs = [Where().input(r, items[r["id"]], points[r["id"]]) for r in records]
        prices = Prices(settings.llm_prices_per_mtok)
        print(json.dumps(j2.estimate(inputs, model, prices, batch=args.batch), indent=1))
        return 0
    langfuse = _optional_langfuse(settings, args.no_trace)
    try:
        judge = j2.JudgeV2.from_settings(settings, langfuse=langfuse, model=model)
        judge.max_usd = args.max_usd
        judgments = j2.judge_saved(
            {},
            records,
            items,
            points,
            judge,
            Where(),
            run_name="check-v2",
            run_sha256=j2.file_sha256(directory / "packet.md"),
            batch=args.batch,
        )
    except (MissingSecretError, jd.JudgeError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    finally:
        if langfuse is not None:
            langfuse.flush()
    s, j = judgments["summary"], judgments["judge"]
    print(
        f"{len(records)} answers by {model}: {len(s['failed'])} failed, "
        f"{len(s['not_found_unscored'])} with 'not found' unscored; "
        f"${j['cost_usd']:.4f}, {j['calls']} calls, {j['cached']} cached"
    )
    if args.half:
        print("(one half only: no file written)")
        return 0
    path = directory / "judgments" / f"{j['prompt_version']}.{model}.json"
    ae.write_run(path, judgments)
    print(f"Wrote {path}")
    return 0


def _compare_judges(directory, points) -> int:  # type: ignore[no-untyped-def]
    """Every model's marks against the sheet. The withheld answers' details are not printed."""
    import yaml

    from codegraph.evaluation import judge_compare as jp
    from codegraph.evaluation import judge_sheet as js

    rules = jp.read_rules(directory)
    key = json.loads((directory / "key.json").read_text(encoding="utf-8"))
    chosen = [js.SheetItem(**i) for i in key["items"]]
    sheet = yaml.safe_load((directory / "sheet.yaml").read_text(encoding="utf-8"))
    rows = {
        path.stem: {r["case"]: r for r in json.loads(path.read_text(encoding="utf-8"))["cases"]}
        for path in sorted((directory / "judgments").glob("*.json"))
    }
    shared = {c.label for c in chosen if all("marks" in r[c.label] for r in rows.values())}
    results = {
        name: jp.compare(chosen, points, sheet, marks, rules, counted=shared)
        for name, marks in rows.items()
    }
    if not results:
        print("error: no judgments yet (--judge)", file=sys.stderr)
        return 1
    head = (
        f"Sheet: {rules.graded_by}. The grader had seen {rules.grader_had_seen}. The counts are "
        f"over the {len(shared)} answers every model scored.\n"
    )
    counts = "\n".join(jp.format_comparison(r, m) for m, r in results.items())
    shown = jp.format_differences(results, None, but=rules.withheld)
    others = [c.label for c in chosen if c.label not in rules.withheld]
    held = jp.format_differences(results, rules.withheld, but=others)
    (directory / "comparison.md").write_text(
        f"# judge-v2 against the sheet\n\n{head}\n{counts}\n# Every difference, without the "
        f"{len(rules.withheld)} answers a person will still grade\n\n{shown}",
        encoding="utf-8",
    )
    (directory / "withheld-do-not-open-before-grading.md").write_text(
        f"# Differences on the answers a person will still grade blind\n\n{head}\n{held}",
        encoding="utf-8",
    )
    print(counts)
    print(f"Wrote comparison.md and the withheld details in {directory}")
    return 0


def _eval_judge_sheet(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Eval 2: write the blind grading sheet, or (``--check``) list what is still to grade."""
    import yaml

    from codegraph.evaluation import agent_eval as ae
    from codegraph.evaluation import judge as jd
    from codegraph.evaluation import judge_sheet as js
    from codegraph.evaluation import judge_v2 as j2
    from codegraph.evaluation import points_v2 as p2
    from codegraph.evaluation import release as rl
    from codegraph.graph.context import ChunkStore
    from codegraph.target import IndexTarget

    v1 = _dataset_paths(settings)
    points = p2.apply_edits(rl.key_points(v1), p2.read_edits(v1.root))
    directory = v1.root / js.SHEET_DIR
    if args.check:
        key = json.loads((directory / "key.json").read_text(encoding="utf-8"))
        sheet = yaml.safe_load((directory / "sheet.yaml").read_text(encoding="utf-8")) or {}
        problems = js.sheet_problems(
            sheet, {c["label"]: points[c["question_id"]] for c in key["items"]}
        )
        print("\n".join(problems[:40]) or "every answer is graded")
        if len(problems) > 40:
            print(f"... and {len(problems) - 40} more")
        return 1 if problems else 0
    if args.compare:
        return _compare_judges(directory, points)
    files = [name for names in js.RUNS.values() for name in names]
    raw = {name: ae.read_run(v1.root / f"{name}.json") for name in files}
    runs = {n: {js.record_key(q): q for q in run["questions"]} for n, run in raw.items()}
    release = ae.read_run(rl.results_dir(v1) / "release-v1-dstar-fix1.json")
    chosen = js.select(runs, j2.cases_of(release))
    v1_items, verified_items, _ = rl.load_sources(v1)
    info = ensure_repo(settings)
    store = ChunkStore.from_path(IndexTarget.evaluation(settings).chunks_path, info.path)
    contexts = {
        n: j2.Contexts(store, jd.RepoLines(info.path), j2.trim_of(run)) for n, run in raw.items()
    }
    items = {**v1_items, **verified_items}
    if args.judge:
        return _judge_sheet_answers(
            args, settings, directory, chosen, runs, items, points, contexts
        )
    js.write_sheet(directory, chosen, runs, items, points, contexts)
    print(f"Wrote {len(chosen)} answers to {directory}")
    return 0


def _eval_judge_check(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Stage 8.3: prepare the hand-grading packet, or compare the filled sheet with the judge."""
    from codegraph.evaluation import agent_eval as ae
    from codegraph.evaluation import judge as jd
    from codegraph.evaluation import judge_check as jc
    from codegraph.evaluation.build import DatasetPaths
    from codegraph.evaluation.dataset import DatasetError
    from codegraph.ingestion.repo import repo_name

    paths = DatasetPaths.for_repo(
        settings.eval_dir, repo_name(settings.target_repo_url), settings.target_repo_commit
    )
    directory = jc.check_dir(paths.root)
    try:
        items, _ = _frozen_items(paths)
        points = jd.read_points(jd.points_path(paths.root))
        by_id = {i.id: i for i in items}
        if args.prepare:
            if not args.run or len(args.run) < 2:
                raise ValueError("--prepare needs two or more --run files")
            sheet_file = directory / "sheet.yaml"
            if sheet_file.exists() and not args.force:
                filled = [
                    v
                    for e in jc.read_sheet(directory).values()
                    for v in (e["correctness"]["points"] or {}).values()
                    if v is not None
                ]
                if filled:
                    raise ValueError(f"{sheet_file} has grades in it; pass --force to replace it")
            runs = {
                _agent_run_file(settings, r).stem: ae.read_run(_agent_run_file(settings, r))
                for r in args.run
            }
            check = jc.select_items(runs, by_id)
            info = ensure_repo(settings)
            packet, sheet = jc.build_packet(check, runs, by_id, points, jd.RepoLines(info.path))
            jc.write_check(directory, check, packet, sheet)
            halves = {h: sum(c.half == h for c in check) for h in ("tune", "held")}
            print(
                f"Wrote {directory}/packet.md, sheet.yaml and key.json: {len(check)} answers "
                f"{halves}, faithfulness graded on {sum(c.faithfulness for c in check)}"
            )
            return 0
        check = jc.read_key(directory)
        sheet = jc.read_sheet(directory)
        problems, warnings = jc.sheet_problems(sheet, check, points)
        for warning in warnings:
            print(f"warning: {warning}", file=sys.stderr)
        if problems:
            print("error: the sheet is not complete:", file=sys.stderr)
            for problem in problems[:40]:
                print(f"  {problem}", file=sys.stderr)
            return 1
        names = sorted({c.run for c in check})
        runs = {n: ae.read_run(_agent_run_file(settings, n)) for n in names}
        versions = {r.get("judge", {}).get("prompt_version") for r in runs.values()}
        if args.repeat:
            info = ensure_repo(settings)
            judge = jd.Judge.from_settings(settings, use_cache=False)
            again = jc.repeatability(check, runs, by_id, points, judge, jd.RepoLines(info.path))
            print(f"Judge ({', '.join(sorted(map(str, versions)))}) against itself, uncached:")
            for name, a in again.items():
                kappa = "-" if a["kappa"] is None else f"{a['kappa']:.2f}"
                print(f"  {name}: n={a['n']}, agree {100 * a['agree']:.1f}%, kappa {kappa}")
            print(f"judge requests: {judge.spend.as_dict()}")
            return 0
        report = jc.compare_check(check, sheet, runs, points)
    except (DatasetError, FileNotFoundError, ValueError, RepoPinError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(jc.format_check(report, ", ".join(sorted(str(v) for v in versions))))
    return 0


def _fmt(value) -> str:  # type: ignore[no-untyped-def]
    return "-" if value is None else f"{value:.2f}"


def _eval_replay(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Stage 8.5: the answer step again on a saved run's contexts, with a variant."""
    from codegraph.agent.answer import make_answer_model
    from codegraph.agent.graph import AgentComponents, AgentConfig
    from codegraph.decider import Prices, make_decider
    from codegraph.evaluation import agent_eval as ae
    from codegraph.evaluation import agent_report as ar
    from codegraph.evaluation import replay as rp
    from codegraph.evaluation import retrieval_eval as rev
    from codegraph.evaluation.build import DatasetPaths
    from codegraph.evaluation.dataset import DatasetError
    from codegraph.evaluation.freeze import read_manifest
    from codegraph.graph.context import ChunkStore
    from codegraph.ingestion.pipeline import output_paths
    from codegraph.ingestion.repo import repo_name

    repo = repo_name(settings.target_repo_url)
    paths = DatasetPaths.for_repo(settings.eval_dir, repo, settings.target_repo_commit)
    chunks_path, _ = output_paths(settings.chunks_dir, repo, settings.target_repo_commit)
    try:
        source_file = _agent_run_file(settings, args.source)
        source = ae.read_run(source_file)
        variant = rp.read_variants(rp.variants_path(paths.root)).get(args.variant)
        if variant is None:
            raise DatasetError(f"no answer variant {args.variant!r}")
        items, name = _frozen_items(paths)
        manifest = read_manifest(paths.manifest)
        info = ensure_repo(settings)
        chunks = ChunkStore.from_path(chunks_path, info.path)
        if ar.needs_backfill(source):  # a run from before 8.1: its labels are in the traces
            from codegraph.tracing import get_langfuse

            client = get_langfuse(settings)
            filled = ar.backfill_from_traces(
                source, lambda trace_id: ae.fetch_observations(client, trace_id)
            )
            print(f"Filled {filled} questions' grades from their Langfuse traces.")
        records = [
            q for q in source["questions"] if not args.question or q["id"] in set(args.question)
        ]
        if args.threshold is not None and args.round is None:
            raise ValueError("--threshold needs --round")
        recorded = {q["id"]: rp.recorded_context(q, args.round, args.threshold) for q in records}
    except (DatasetError, FileNotFoundError, ValueError, RepoPinError, MissingSecretError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    run_settings = settings.model_copy(update=variant.answer.settings_update())
    lines = rp.WindowedLines(chunks)
    contexts = {
        qid: rp.apply_policy(r, variant.context, chunks, lines)[0] for qid, r in recorded.items()
    }
    if variant.context != rp.ContextPolicy():
        before = sum(rp.context_size(r, chunks, lines) for r in recorded.values())
        kept = sum(len(c.chunk_ids) for c in contexts.values())
        total = sum(len(r.chunk_ids) for r in recorded.values())
        print(
            f"context policy {variant.context.model_dump(exclude_defaults=True)}: "
            f"{kept} of {total} chunks kept; recorded contexts {before:,} tokens"
        )
        by_id = {i.id: i for i in items}
        found = [
            (
                ar.essential_found(by_id[q], recorded[q].chunk_ids),
                ar.essential_found(by_id[q], c.chunk_ids),
            )
            for q, c in contexts.items()
            if q in by_id and by_id[q].answerable and c.status != "refused"
        ]
        print(
            f"essential gold groups in the contexts: {sum(a[0] for a, _ in found)} of "
            f"{sum(a[1] for a, _ in found)} recorded, {sum(b[0] for _, b in found)} kept"
        )
    sizes = {qid: rp.context_size(r, chunks, lines) for qid, r in contexts.items()}
    answered = {qid: n for qid, n in sizes.items() if contexts[qid].status != "refused"}
    prices = Prices(settings.llm_prices_per_mtok)
    estimate = rp.estimate_cost(list(answered.values()), run_settings.answer_llm_model, prices)
    known = [(qid, n) for qid, n in answered.items() if contexts[qid].context_tokens is not None]
    same = sum(contexts[qid].context_tokens == n for qid, n in known)
    print(
        f"{len(contexts)} questions from {source_file.name}, round "
        f"{'final' if args.round is None else args.round}; {len(answered)} need an answer; "
        f"context {sum(answered.values()):,} tokens; rebuilt contexts matching the recorded "
        f"size: {same} of {len(known)}"
    )
    for qid, n in known:
        if contexts[qid].context_tokens != n:
            print(f"  {qid}: recorded {contexts[qid].context_tokens}, rebuilt {n}")
    cost = "unknown (no price)" if estimate is None else f"${estimate:.3f}"
    print(f"estimated answer cost with {run_settings.answer_llm_model}: {cost} (judging extra)")
    if args.dry_run:
        return 0
    langfuse = _optional_langfuse(settings, args.no_trace)
    try:
        components = AgentComponents(
            decider=make_decider(settings, langfuse=langfuse, use_cache=not args.no_cache),
            writer=None,
            retriever=None,
            toolkit=None,
            planner=None,
            answer_model=make_answer_model(run_settings),
            lines=lines,
        )
        callbacks = None
        if langfuse is not None:
            from langfuse.langchain import CallbackHandler

            callbacks = [CallbackHandler()]
        replay = rp.Replay(
            components,
            AgentConfig.from_settings(run_settings),
            {contexts[q["id"]].question: contexts[q["id"]] for q in records},
            variant=variant,
            source=source_file.stem,
            round_=args.round,
            prices=prices,
            langfuse=langfuse,
            callbacks=callbacks,
        )
        wanted = {q["id"] for q in records}
        selected = [i for i in items if i.id in wanted]
        runner = (
            rev.LocalBackend()
            if langfuse is None
            else rev.LangfuseBackend(
                langfuse,
                name,
                manifest["sha256"],
                metrics=[m for m in ae.METRICS if m != "trace_ok"],
            )
        )
        run = ae.run_agent_eval(
            replay,
            selected,
            runner,
            split="all",
            dataset={"name": name, "version": manifest["version"], "sha256": manifest["sha256"]},
        )
        run["split"] = source["split"]
        run["cache"] = not args.no_cache
        if langfuse is not None:
            print("\nReading the traces back from Langfuse ...", flush=True)
            for qid, found in ae.check_traces(langfuse, run["questions"]).items():
                for problem in found:
                    print(f"  trace {qid}: {problem}")
    except (MissingSecretError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    finally:
        if langfuse is not None:
            langfuse.flush()
    run["summary"] = ae.summarize(run["questions"])
    path = (
        ae.results_dir(paths)
        / f"{rp.replay_name(variant.name, source_file.stem, args.round, args.threshold)}.json"
    )
    ae.write_run(path, run)
    print(f"\nWrote {path}\n")
    print(ae.format_run(run))
    return 0


def _eval_rewrites(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Stage 8.7: a run's rewrites written again (uncached) with each writer setting."""
    from codegraph.decider import make_query_writer
    from codegraph.evaluation import agent_eval as ae
    from codegraph.evaluation import agent_report as ar
    from codegraph.evaluation import rewrite_check as rc
    from codegraph.evaluation.build import DatasetPaths
    from codegraph.evaluation.dataset import DatasetError
    from codegraph.ingestion.repo import repo_name
    from codegraph.retrieval.filters import SearchFilter
    from codegraph.retrieval.retriever import DEFAULT_CONFIG, HybridRetriever
    from codegraph.tracing import get_langfuse

    repo = repo_name(settings.target_repo_url)
    paths = DatasetPaths.for_repo(settings.eval_dir, repo, settings.target_repo_commit)
    try:
        run = ae.read_run(_agent_run_file(settings, args.source))
        items, _ = _frozen_items(paths)
        if ar.needs_backfill(run):
            client = get_langfuse(settings)
            ar.backfill_from_traces(run, lambda t: ae.fetch_observations(client, t))
        rewrites = rc.recorded_rewrites(run)
        retriever = HybridRetriever.from_settings(settings)
        config = DEFAULT_CONFIG.model_copy(update={"top_k": settings.agent_hybrid_top_k})
        writers = {}
        for effort in args.effort or ["medium", "low"]:
            thinking = "adaptive" if effort == "medium" else args.thinking
            name = effort if effort == "medium" else f"{effort}-{thinking}"
            writers[name] = make_query_writer(
                settings.model_copy(
                    update={"decider_llm_effort": effort, "decider_llm_thinking": thinking}
                ),
                use_cache=False,
            )
    except (DatasetError, FileNotFoundError, ValueError, MissingSecretError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(f"{len(rewrites)} rewrites in {args.source}; writers {list(writers)} (uncached)\n")

    def search(query: str) -> list[str]:
        return [c.chunk.chunk_id for c in retriever.search(query, config, SearchFilter()).chunks]

    report = rc.check_rewrites(rewrites, writers, search, {i.id: i for i in items})
    spent = sum(row[name]["cost_usd"] or 0.0 for row in report["rows"] for name in writers)
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(rc.format_check(report))
    print(f"\nwriter cost ${spent:.4f}")
    return 0


def _eval_loop_sim(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Stage 8.8: the loop's settings simulated on a run's recorded rounds."""
    from codegraph.evaluation import agent_eval as ae
    from codegraph.evaluation import agent_report as ar
    from codegraph.evaluation import loop_sim as ls
    from codegraph.evaluation.build import DatasetPaths
    from codegraph.evaluation.dataset import DatasetError
    from codegraph.ingestion.repo import repo_name
    from codegraph.tracing import get_langfuse

    repo = repo_name(settings.target_repo_url)
    paths = DatasetPaths.for_repo(settings.eval_dir, repo, settings.target_repo_commit)
    try:
        run = ae.read_run(_agent_run_file(settings, args.source))
        items, _ = _frozen_items(paths)
        if ar.needs_backfill(run):
            client = get_langfuse(settings)
            ar.backfill_from_traces(run, lambda t: ae.fetch_observations(client, t))
        records = run["questions"]
        replays = [
            (ls.replay_round(name), ae.read_run(_agent_run_file(settings, name)))
            for name in args.replays
        ]
    except (DatasetError, FileNotFoundError, ValueError, MissingSecretError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    grid = ls.default_grid()
    index = ls.replay_index(replays, records)
    needed = ls.needed_replays(records, grid, have=index)
    if args.needed or needed:
        for (round_, threshold), ids in needed.items():
            qs = " ".join(f"--question {q}" for q in ids)
            print(f"--round {round_} --threshold {threshold:.2f} {qs}")
        if needed:
            print(f"{len(needed)} replays still needed", file=sys.stderr)
            return 1
        return 0
    answerable = {i.id: i.answerable for i in items}
    results = [ls.combine(records, s, index, answerable) for s in grid]
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=1) + "\n", encoding="utf-8")
    print(ls.format_settings(results))
    return 0


def _eval_gate(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Stage 8.13: the regression gate on committed run files; exit 1 when it fails. A gated
    run may be on the verified set (Fix 1), checked against that set's files."""
    import dataclasses

    from codegraph.evaluation import gate as gt

    paths = _dataset_paths(settings)
    try:
        gate = gt.read_gate(paths.root / args.file)
        expected = gt.expected_for_gate(settings, paths.root, gate)
        runs = gt.load_runs(paths.root, gate)
    except (FileNotFoundError, ValueError, RuntimeError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    results = gt.check_gate(gate, runs, expected)
    if args.json:
        Path(args.json).write_text(
            json.dumps([dataclasses.asdict(r) for r in results], indent=1) + "\n",
            encoding="utf-8",
        )
    print(gt.format_gate(results, gate))
    return 0 if all(r.passed for r in results) else 1


def _eval_agent_table(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Stage 8.4: saved agent and pipeline runs in one table; ``--noise`` for repeats."""
    from codegraph.evaluation import agent_eval as ae
    from codegraph.evaluation import agent_report as ar

    try:
        runs = {name: ae.read_run(_agent_run_file(settings, name)) for name in args.runs}
        print(ar.format_table([ar.run_row(name, run) for name, run in runs.items()]))
        if args.noise:
            print()
            print(ar.format_noise(ar.repeat_noise({n: runs[n] for n in args.noise})))
    except (FileNotFoundError, ValueError, KeyError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    return 0


def _eval_decider(args, settings) -> int:  # type: ignore[no-untyped-def]
    """Stage 6.7: one backend, every decision, one split."""
    from codegraph.decider.factory import BACKENDS, _load
    from codegraph.decider.frame import CACHE_FILE, Decider, Prices
    from codegraph.evaluation import decider_eval as de
    from codegraph.evaluation import decider_gold as dg
    from codegraph.evaluation import decider_sets as ds
    from codegraph.evaluation import retrieval_eval as rev
    from codegraph.evaluation.build import DatasetPaths
    from codegraph.evaluation.dataset import DatasetError
    from codegraph.evaluation.freeze import read_manifest
    from codegraph.ingestion.chunk import iter_chunks
    from codegraph.ingestion.pipeline import output_paths
    from codegraph.ingestion.repo import repo_name
    from codegraph.retrieval.cache import BytesCache

    repo = repo_name(settings.target_repo_url)
    paths = DatasetPaths.for_repo(settings.eval_dir, repo, settings.target_repo_commit)
    chunks_path, _ = output_paths(settings.chunks_dir, repo, settings.target_repo_commit)
    decisions = [d.strip() for d in args.decisions.split(",") if d.strip()]
    unknown = sorted(set(decisions) - set(de.DECISIONS))
    if unknown:
        print(f"error: unknown decisions {unknown}; known: {list(de.DECISIONS)}", file=sys.stderr)
        return 2
    try:
        items, name = _frozen_items(paths)
        manifest = read_manifest(paths.manifest)
        if not chunks_path.exists():
            raise DatasetError(f"{chunks_path} is missing: run 'codegraph chunk'")
        inputs = de.Inputs(
            items,
            dg.read_test_policy(dg.test_policy_path(paths)),
            ds.read_grader_labels(ds.grader_labels_path(paths)),
            ds.read_sufficiency(ds.sufficiency_path(paths)),
            ds.read_grounding(ds.grounding_path(paths)),
            {c.chunk_id: c for c in iter_chunks(chunks_path)},
        )
        langfuse = _optional_langfuse(settings, args.no_trace)
        cache = None if args.no_cache else BytesCache(settings.cache_dir / CACHE_FILE)
        prices = Prices(settings.llm_prices_per_mtok)
        decider = Decider(
            [_load(args.backend, BACKENDS)(settings)],
            cache=cache,
            langfuse=langfuse,
            prices=prices,
            state_budget_tokens=settings.decider_state_budget_tokens,
        )
        writer = None
        if args.backend == "llm" and "entities" in decisions:
            from codegraph.decider.writer import QueryWriter
            from codegraph.graph.entities import EntityResolver
            from codegraph.graph.show import load_graph

            writer = QueryWriter(
                [_load("llm", BACKENDS)(settings)],
                resolver=EntityResolver(load_graph(settings), None),
                cache=cache,
                langfuse=langfuse,
                prices=prices,
            )
        filter_recall = _filter_recall(settings, paths) if args.filter_recall else None
    except (DatasetError, FileNotFoundError, MissingSecretError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    runner = (
        rev.LocalBackend()
        if langfuse is None
        else rev.LangfuseBackend(langfuse, name, manifest["sha256"], metrics=DECIDER_METRICS)
    )
    done = [0]

    def progress(record: dict) -> None:  # type: ignore[type-arg]
        done[0] += 1
        shown = ", ".join(f"{k} {v:.2f}" for k, v in record["metrics"].items() if v is not None)
        errors = f"  ERRORS {len(record['errors'])}" if record["errors"] else ""
        print(f"  {done[0]:>3} {record['id']:<16} {shown}{errors}", flush=True)

    config = {
        "backend": args.backend,
        "model_setting": decider.backends[0].model,
        "cache_identity": getattr(decider.backends[0], "cache_identity", ""),
        "state_budget_tokens": settings.decider_state_budget_tokens,
        "cache": not args.no_cache,
    }
    try:
        run = de.run_decider_eval(
            inputs,
            decider,
            runner,
            backend=args.backend,
            split=args.split,
            dataset={"name": name, "version": manifest["version"], "sha256": manifest["sha256"]},
            config=config,
            writer=writer,
            decisions=decisions,
            filter_recall=filter_recall,
            on_question=progress,
        )
    finally:
        if langfuse is not None:
            langfuse.flush()
    thresholds = None
    if args.split == "dev":
        thresholds = de.tuned_thresholds(run)
    else:
        dev_path = de.run_path(paths, args.backend, "dev")
        if dev_path.exists():
            thresholds = de.read_run(dev_path).get("thresholds")
    run["thresholds"] = thresholds
    run["summary"] = de.summarize(run, thresholds)
    path = de.run_path(paths, args.backend, args.split, args.tag)
    de.write_run(path, run)
    print(f"\nWrote {path}\n")
    print(de.format_comparison([run["summary"]]))
    return 0


def _filter_recall(settings, paths):  # type: ignore[no-untyped-def]
    """C's recall@10 with no filter (Stage 3's run files) and with the chosen test policy."""
    import json as json_

    from codegraph.evaluation import decider_eval as de
    from codegraph.evaluation import decider_sets as ds
    from codegraph.retrieval.filters import SearchFilter
    from codegraph.retrieval.retriever import DEFAULT_CONFIG, HybridRetriever

    base: dict[str, list[str]] = {}
    for split in ("dev", "test"):
        run = json_.loads(ds.run_file(paths, split).read_text(encoding="utf-8"))
        base.update({q["id"]: q["retrieved"] for q in run["questions"]})
    retriever = HybridRetriever.from_settings(settings)
    filters = {
        "exclude": SearchFilter(exclude_source_kinds=("test",)),
        "only": SearchFilter(source_kinds=("test",)),
    }

    def recall(item, policy):  # type: ignore[no-untyped-def]
        none = de.recall_at_10(item, base[item.id])
        if policy == "include":
            return {"none": none, "chosen": none}
        result = retriever.search(item.question, DEFAULT_CONFIG, filters[policy])
        return {"none": none, "chosen": de.recall_at_10(item, result.chunk_ids)}

    return recall


def _eval_decider_report(args, settings) -> int:  # type: ignore[no-untyped-def]
    from codegraph.evaluation import decider_eval as de
    from codegraph.evaluation.build import DatasetPaths
    from codegraph.ingestion.repo import repo_name

    paths = DatasetPaths.for_repo(
        settings.eval_dir, repo_name(settings.target_repo_url), settings.target_repo_commit
    )
    summaries, runs = [], {}
    for backend in ("jev", "llm"):
        path = de.run_path(paths, backend, args.split)
        if path.exists():
            runs[backend] = de.read_run(path)
            summary = runs[backend]["summary"]
            again = de.run_path(paths, backend, args.split, "r2")
            if again.exists():  # latency from the uncached repeat where the run was cached
                repeat = de.cost_and_latency(de.read_run(again))
                for decision, calls in summary["calls"].items():
                    if calls["p50_ms"] is None and decision in repeat:
                        calls["p50_ms"] = repeat[decision]["p50_ms"]
                        calls["p95_ms"] = repeat[decision]["p95_ms"]
            summaries.append(summary)
    if not summaries:
        print(f"error: no decider runs for {args.split}", file=sys.stderr)
        return 1
    print(de.format_comparison(summaries))
    for backend, run in runs.items():
        again = de.run_path(paths, backend, args.split, "r2")
        if again.exists():
            print(f"\nLabel flips, {backend}, {args.split} run 1 against run 2:")
            for key, value in de.flips(run, de.read_run(again)).items():
                print(f"  {key}: {value['flipped']} of {value['n']}")
    return 0


def _fetch_unanswerable_contexts(settings, paths, items) -> None:  # type: ignore[no-untyped-def]
    """C's top 20 for the unanswerable questions, saved once (cached embeddings and scores)."""
    from codegraph.evaluation import decider_sets as ds
    from codegraph.evaluation import retrieval_eval as rev
    from codegraph.retrieval.index import read_index_info
    from codegraph.retrieval.retriever import HybridRetriever

    spec = rev.read_specs(rev.configs_path(paths))[ds.RUN_CONFIG]
    retriever = HybridRetriever.from_settings(settings)
    info = read_index_info(retriever.client, retriever.collection)
    rankings = {
        item.id: list(retriever.search(item.question, spec.config, spec.filter).chunk_ids)
        for item in items
    }
    path = ds.unanswerable_contexts_path(paths)
    ds.write_text(
        path,
        ds.unanswerable_contexts_record(
            rankings, spec.config.model_dump(), info.fingerprint.model_dump()
        ),
    )
    print(f"Wrote C's rankings for {len(rankings)} unanswerable questions to {path}")


def _eval_graph_tools(args, settings, paths) -> int:  # type: ignore[no-untyped-def]
    from codegraph.evaluation import graph_tools_eval as gte
    from codegraph.evaluation import retrieval_eval as rev
    from codegraph.evaluation.dataset import DatasetError, read_items
    from codegraph.evaluation.freeze import frozen_change, read_manifest
    from codegraph.evaluation.tool_plans import check_tool_plans, read_tool_plans, tool_plans_path
    from codegraph.evaluation.upload import dataset_name
    from codegraph.graph.store import GraphMismatchError
    from codegraph.graph.tools import GraphToolkit

    try:
        manifest = read_manifest(paths.manifest)
        if manifest is None:
            raise DatasetError(f"{paths.manifest} is missing: the dataset must be frozen")
        if frozen_change(paths.manifest, paths.items.read_text(encoding="utf-8")) is not None:
            raise DatasetError(f"{paths.items} no longer matches its manifest's hash")
        items = read_items(paths.items)
        name = dataset_name(manifest)
        plans = read_tool_plans(tool_plans_path(paths))
        check_tool_plans(plans, items, name)
        langfuse = _optional_langfuse(settings, args.no_trace)
        toolkit = GraphToolkit.from_settings(settings, langfuse=langfuse, search=not args.no_search)
    except (DatasetError, FileNotFoundError, GraphMismatchError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    backend = (
        rev.LocalBackend()
        if langfuse is None
        else rev.LangfuseBackend(langfuse, name, manifest["sha256"], metrics=gte.GRAPH_METRICS)
    )
    done = [0]

    def progress(record: dict) -> None:  # type: ignore[type-arg]
        done[0] += 1
        recall = record["metrics"]["essential_recall"]
        print(f"  {done[0]:>3} {record['id']:<16} essential recall {recall:.2f}", flush=True)

    try:
        run = gte.run_graph_tools_eval(
            toolkit,
            plans,
            items,
            backend,
            split=args.split,
            dataset={"name": name, "version": manifest["version"], "sha256": manifest["sha256"]},
            hybrid_run=gte.read_hybrid_run(paths, args.split),
            on_question=progress,
        )
    finally:
        if langfuse is not None:
            langfuse.flush()
    run["entity_check"] = gte.entity_check(toolkit.resolver, items)
    path = gte.graph_run_path(paths, args.split)
    rev.write_run(path, run)
    print()
    print(gte.format_run(run))
    print()
    print(gte.format_misses(run))
    print()
    print(gte.format_entity_check(run["entity_check"]))
    print(f"\nwrote {path}")
    return 0


def _eval_retrieval_misses(args, settings, paths) -> int:  # type: ignore[no-untyped-def]
    from codegraph.evaluation import retrieval_eval as rev
    from codegraph.evaluation.dataset import DatasetError, read_items
    from codegraph.retrieval.retriever import HybridRetriever

    specs = rev.read_specs(rev.configs_path(paths))
    if args.config not in specs:
        raise DatasetError(f"no configuration {args.config!r}")
    spec = specs[args.config]
    if spec.searcher != "hybrid":
        raise DatasetError("the misses report needs the hybrid retriever's candidate ranks")
    run = rev.read_run(rev.run_path(paths, spec.name, args.split))
    retriever = HybridRetriever.from_settings(settings)
    misses = rev.find_misses(run, read_items(paths.items), retriever, spec)
    print(rev.format_misses(misses, rev.deep_config(spec.config).top_k))
    return 0


def _eval_retrieval_run(args, settings, paths) -> int:  # type: ignore[no-untyped-def]
    from codegraph.evaluation import retrieval_eval as rev
    from codegraph.evaluation.dataset import DatasetError, read_items
    from codegraph.evaluation.freeze import frozen_change, read_manifest
    from codegraph.evaluation.upload import dataset_name
    from codegraph.retrieval.index import read_index_info
    from codegraph.retrieval.retriever import HybridRetriever

    specs = rev.read_specs(rev.configs_path(paths))
    if args.config not in specs:
        raise DatasetError(f"no configuration {args.config!r}; known: {', '.join(specs)}")
    spec = specs[args.config]
    manifest = read_manifest(paths.manifest)
    if manifest is None:
        raise DatasetError(f"{paths.manifest} is missing: the dataset must be frozen")
    if frozen_change(paths.manifest, paths.items.read_text(encoding="utf-8")) is not None:
        raise DatasetError(f"{paths.items} no longer matches its manifest's hash")
    items = read_items(paths.items)
    name = dataset_name(manifest)

    langfuse = _optional_langfuse(settings, args.no_trace)
    try:
        retriever = HybridRetriever.from_settings(
            settings, langfuse=langfuse, use_cache=not args.no_cache
        )
    except MissingSecretError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    info = read_index_info(retriever.client, retriever.collection)
    assert info is not None and info.fingerprint is not None  # from_collection checked it
    searcher = retriever
    if spec.searcher == "qdrant-bm25":
        from codegraph.retrieval.qdrant_bm25 import QdrantBM25Searcher

        searcher = QdrantBM25Searcher(retriever.client, retriever.collection, langfuse=langfuse)
    backend = (
        rev.LocalBackend()
        if langfuse is None
        else rev.LangfuseBackend(langfuse, name, manifest["sha256"])
    )
    embedder, reranker = retriever.embedder, retriever.reranker
    context = rev.RunContext(
        dataset={"name": name, "version": manifest["version"], "sha256": manifest["sha256"]},
        index=info.fingerprint.model_dump(),
        usage=lambda: {
            "embedding": embedder.usage.as_dict(),  # type: ignore[attr-defined]
            "rerank": reranker.usage.as_dict() if reranker else {},
        },
        api_cache=not args.no_cache,
    )
    done = [0]

    def progress(record: dict) -> None:  # type: ignore[type-arg]
        done[0] += 1
        found = [g["rank"] for g in record["groups"] if g["role"] == "essential"]
        print(f"  {done[0]:>3} {record['id']:<16} essential ranks {found}", flush=True)

    try:
        run = rev.run_retrieval_eval(
            spec, items, searcher, backend, context, split=args.split, on_question=progress
        )
    finally:
        if langfuse is not None:
            langfuse.flush()
    path = rev.run_path(paths, spec.name, args.split)
    rev.write_run(path, run)
    print(rev.format_summary(run, path))
    return 0


def _optional_langfuse(settings, no_trace: bool):  # type: ignore[no-untyped-def]
    if no_trace:
        return None
    from codegraph.tracing import get_langfuse

    try:
        return get_langfuse(settings)
    except MissingSecretError as err:
        print(f"warning: not tracing this run: {err}", file=sys.stderr)
        return None


def _index_update(args: argparse.Namespace) -> int:
    from qdrant_client.http.exceptions import UnexpectedResponse

    from codegraph.incremental import format_run, run_index_update
    from codegraph.ingestion.repo import RepoPinError
    from codegraph.ingestion.update import GitDiffError
    from codegraph.retrieval.embeddings import VoyageEmbeddings
    from codegraph.retrieval.index import IndexMismatchError
    from codegraph.retrieval.update import UpdateError

    settings = get_settings()
    if not args.to:
        print("error: --update needs --to REF (a tag, branch or commit)", file=sys.stderr)
        return 2
    if not args.collection:
        print(
            "error: --update needs --collection NAME. The evaluation index is "
            f"QDRANT_COLLECTION={settings.qdrant_collection}, pinned to the dataset's commit; "
            "name it explicitly only if you mean to move it.",
            file=sys.stderr,
        )
        return 2
    if args.recreate or args.reference_bm25:
        print(
            "error: --update cannot be combined with --recreate or --reference-bm25",
            file=sys.stderr,
        )
        return 2
    langfuse = None if args.dry_run else _optional_langfuse(settings, args.no_trace)
    try:
        embedder = VoyageEmbeddings.from_settings(
            settings, use_cache=not args.no_cache, langfuse=langfuse
        )
        run = run_index_update(
            settings,
            to_ref=args.to,
            collection=args.collection,
            dry_run=args.dry_run,
            refresh_bm25=args.refresh_bm25,
            embedder=embedder,
            langfuse=langfuse,
        )
    except (
        MissingSecretError,
        RepoPinError,
        GitDiffError,
        UpdateError,
        IndexMismatchError,
        UnexpectedResponse,
        subprocess.CalledProcessError,
    ) as err:
        detail = getattr(err, "stderr", None)
        print(
            f"error: {err}" + (f"\n{detail.strip()}" if isinstance(detail, str) else ""),
            file=sys.stderr,
        )
        return 1
    print(format_run(run))
    return 0


def _index_rebuild(args: argparse.Namespace) -> int:
    from codegraph.incremental import format_rebuild, run_rebuild
    from codegraph.retrieval.update import UpdateError

    settings = get_settings()
    if not args.at or not args.collection:
        print("error: --rebuild needs --at REF and --collection NAME", file=sys.stderr)
        return 2
    langfuse = _optional_langfuse(settings, args.no_trace)
    try:
        run = run_rebuild(
            settings,
            at_ref=args.at,
            collection=args.collection,
            bm25_from=args.bm25_from,
            langfuse=langfuse,
        )
    except (MissingSecretError, RepoPinError, UpdateError, subprocess.CalledProcessError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(format_rebuild(run))
    return 0


def _index_compare(args: argparse.Namespace) -> int:
    from codegraph.evaluation.dataset import read_items
    from codegraph.ingestion.repo import repo_name
    from codegraph.qdrant import connect_qdrant
    from codegraph.retrieval.compare import compare_collections, format_diff
    from codegraph.retrieval.embeddings import VoyageEmbeddings

    settings = get_settings()
    queries: list[str] = []
    vectors = None
    if args.queries == "dev":
        folder = (
            Path("evals")
            / f"{repo_name(settings.target_repo_url)}-{settings.target_repo_commit[:7]}"
        )
        queries = [i.question for i in read_items(folder / "v1.jsonl") if i.split == "dev"]
        try:
            embedder = VoyageEmbeddings.from_settings(settings)
        except MissingSecretError as err:
            print(f"error: {err}", file=sys.stderr)
            return 1
        vectors = [embedder.embed_query(q) for q in queries]
    client = connect_qdrant(settings, timeout=120)
    try:
        diff = compare_collections(
            client,
            *args.compare,
            dense_tolerance=args.dense_tolerance,
            queries=queries,
            query_vectors=vectors,
        )
    except ValueError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    finally:
        client.close()
    print(format_diff(diff))
    return 0 if diff.equal else 1


def _index(args: argparse.Namespace) -> int:
    from codegraph.qdrant import connect_qdrant

    if args.update:
        return _index_update(args)
    if args.rebuild:
        return _index_rebuild(args)
    if args.compare:
        return _index_compare(args)

    from codegraph.ingestion.chunk import read_chunks
    from codegraph.ingestion.pipeline import output_paths
    from codegraph.ingestion.repo import repo_name
    from codegraph.retrieval.embeddings import VoyageEmbeddings
    from codegraph.retrieval.index import (
        IndexFingerprint,
        IndexMismatchError,
        build_index,
        file_sha256,
        plan_index,
    )

    settings = get_settings()
    repo, commit = repo_name(settings.target_repo_url), settings.target_repo_commit
    chunks_path, _ = output_paths(settings.chunks_dir, repo, commit)
    if not chunks_path.exists():
        print(f"error: {chunks_path} is missing: run 'codegraph chunk'", file=sys.stderr)
        return 1
    chunks = read_chunks(chunks_path)
    if args.reference_bm25:
        from codegraph.retrieval.qdrant_bm25 import build_reference_index, reference_collection

        client = connect_qdrant(settings, timeout=120)
        try:
            avg_len = build_reference_index(
                client,
                settings.qdrant_collection,
                chunks,
                progress=lambda done, total: print(f"  {done}/{total} chunks", flush=True),
            )
            points = client.count(reference_collection(settings.qdrant_collection)).count
        finally:
            client.close()
        name = reference_collection(settings.qdrant_collection)
        print(f"{name}: {points} points with Qdrant's qdrant/bm25 (avg_len {avg_len:.1f})")
        return 0 if points == len(chunks) else 1
    langfuse = None if args.dry_run else _optional_langfuse(settings, args.no_trace)
    try:
        embedder = VoyageEmbeddings.from_settings(settings, langfuse=langfuse)
    except MissingSecretError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1

    plan = plan_index(chunks, embedder)
    cost = "unknown" if plan.cost_usd is None else f"${plan.cost_usd:.2f}"
    print(
        f"{plan.chunks} chunks -> {plan.texts} texts to embed with {settings.embedding_model} "
        f"({settings.embedding_dimension} dims): {plan.cached} cached, "
        f"{plan.texts - plan.cached} to send, {plan.tokens_to_send:,} tokens, {cost} at list price"
    )
    if args.dry_run:
        return 0

    fingerprint = IndexFingerprint(
        repo=repo,
        commit=commit,
        chunks_sha256=file_sha256(chunks_path),
        embedding_model=settings.embedding_model,
        embedding_dimension=settings.embedding_dimension,
        bm25_k1=settings.bm25_k1,
        bm25_b=settings.bm25_b,
    )
    client = connect_qdrant(settings, timeout=120)
    try:
        report = build_index(
            client,
            settings.qdrant_collection,
            chunks,
            embedder,
            fingerprint,
            recreate=args.recreate,
            langfuse=langfuse,
            progress=lambda done, total: print(f"  {done}/{total} chunks", flush=True),
        )
    except IndexMismatchError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    finally:
        client.close()
        if langfuse is not None:
            langfuse.flush()
    usage = report.embedding
    print(
        f"{report.collection}: {report.points} points "
        f"({'created' if report.recreated else 'updated'}); "
        f"sent {usage['sent']} texts in {usage['requests']} requests, "
        f"{usage['tokens']:,} tokens, ${usage['cost_usd']:.4f}; "
        f"checked {len(report.checked_ids)} chunks read back unchanged"
    )
    return 0


def _graph_build(args: argparse.Namespace) -> int:
    from codegraph.graph.build import format_summary, run_graph_build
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
    common = {
        "repo": repo,
        "commit": info.commit,
        "include": settings.index_include,
        "exclude": settings.index_exclude,
        "chunks_path": chunks_path,
        "graph_dir": settings.graph_dir,
    }
    langfuse = _optional_langfuse(settings, args.no_trace)
    output = run_graph_build(info.path, langfuse=langfuse, **common)
    print(format_summary(output))
    if not args.check:
        return 0

    from codegraph.graph.check import check_build, format_report

    def rebuild():  # type: ignore[no-untyped-def]
        with tempfile.TemporaryDirectory() as tmp:
            return run_graph_build(info.path, **{**common, "graph_dir": Path(tmp)}).build

    print("\nChecking the graph against Python's ast:")
    results = check_build(output.build, rebuild=rebuild)
    print(format_report(results))
    return 0 if all(r.passed for r in results) else 1


def _graph_dependencies(_: argparse.Namespace) -> int:
    """The names that the target's locked dependencies define, beside its code graph."""
    from codegraph.graph.dependencies import LockError, build, dependencies_path
    from codegraph.target import IndexTarget

    settings = get_settings()
    try:
        info = ensure_repo(settings)
        data = build(info.path / "uv.lock", settings.target_dependencies)
    except (RepoPinError, LockError, OSError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    path = dependencies_path(IndexTarget.evaluation(settings).graph_path)
    path.write_text(json.dumps(data, separators=(",", ":")) + "\n", encoding="utf-8")
    versions = ", ".join(f"{name} {version}" for name, version in data["packages"].items())
    print(f"Wrote {path}: the names of {versions}, {len(data['modules'])} modules")
    return 0


def _graph_show(args: argparse.Namespace) -> int:
    from codegraph.graph.show import format_node, load_graph
    from codegraph.ingestion.repo import repo_name

    settings = get_settings()
    try:
        store = load_graph(settings)
    except (FileNotFoundError, RuntimeError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    nodes = store.find_nodes(args.name)
    if not nodes:
        print(f"error: no node named {args.name!r}", file=sys.stderr)
        return 1
    repo_root = settings.repos_dir / repo_name(settings.target_repo_url)
    for node in nodes[: args.limit]:
        text = format_node(
            store, node, types=args.type, min_confidence=args.min_confidence, repo_root=repo_root
        )
        print(text)
    if len(nodes) > args.limit:
        print(f"... and {len(nodes) - args.limit} more nodes named {args.name!r}")
    return 0


def _graph_query(args: argparse.Namespace) -> int:
    from pydantic import ValidationError

    from codegraph.graph.store import GraphMismatchError
    from codegraph.graph.tools import GraphToolkit

    settings = get_settings()
    langfuse = _optional_langfuse(settings, args.no_trace)
    try:
        toolkit = GraphToolkit.from_settings(settings, langfuse=langfuse, search=not args.no_search)
    except (FileNotFoundError, GraphMismatchError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    arguments: dict = {}
    if args.tool == "get_path":
        if not args.to:
            print("error: get_path needs --to TARGET", file=sys.stderr)
            return 2
        arguments.update(source=args.name, target=args.to, max_hops=args.max_hops)
    else:
        arguments.update(name=args.name, kind=args.kind)
    if args.tool != "find_entity":
        arguments.update(min_confidence=args.min_confidence, contexts=args.context)
    if args.tool not in ("find_entity", "get_path"):
        arguments.update(
            depth=args.depth, source_kinds=args.source_kind, within=args.within, limit=args.limit
        )
    if args.no_references and args.tool in ("get_callers", "get_callees", "get_path"):
        arguments["include_references"] = False
    arguments = {k: v for k, v in arguments.items() if v is not None}
    try:
        context = toolkit.call(args.tool, **arguments)
    except ValidationError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    finally:
        if langfuse is not None:
            langfuse.flush()
    print(context.content)
    print()
    print(f"chunks ({len(context.chunk_ids)}):")
    for chunk_id in context.chunk_ids:
        print(f"  {chunk_id}")
    return 0


def _graph_sample_path(settings, version: str) -> Path:  # type: ignore[no-untyped-def]
    from codegraph.ingestion.repo import repo_name

    stem = f"{repo_name(settings.target_repo_url)}-{settings.target_repo_commit[:7]}"
    return settings.eval_dir / stem / "graph" / f"edges-{version}.jsonl"


def _graph_validate(args: argparse.Namespace) -> int:
    from codegraph.graph import validate
    from codegraph.graph.show import load_graph
    from codegraph.ingestion.repo import repo_name

    settings = get_settings()
    path = _graph_sample_path(settings, args.version)
    if args.graph_command == "sample":
        try:
            store = load_graph(settings)
            records, meta = validate.draw_sample(
                store, settings.repos_dir / repo_name(settings.target_repo_url)
            )
            validate.write_sample(path, records, meta)
        except (FileNotFoundError, FileExistsError, RuntimeError, ValueError) as err:
            print(f"error: {err}", file=sys.stderr)
            return 1
        print(
            f"Wrote {len(records)} edges to {path}: "
            + ", ".join(f"{k} {v}" for k, v in meta["allocation"].items())
        )
        return 0
    try:
        records, meta = validate.read_sample(path)
        store = load_graph(settings)
        records, meta, dropped = validate.rescore(records, meta, store)
        report = validate.precision_report(records, meta)
    except (FileNotFoundError, RuntimeError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    report["builder_version"] = store.fingerprint.builder_version
    report["sampled_with_builder_version"] = meta["fingerprint"]["builder_version"]
    report["dropped"] = dropped
    builder = store.fingerprint.builder_version
    out = path.with_name(path.name.removesuffix(".jsonl") + f".precision-b{builder}.json")
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if dropped:
        print(
            f"Dropped {len(dropped)} sampled edges the current graph no longer has: "
            + ", ".join(dropped)
            + "\n"
        )
    print(validate.format_precision(report))
    print(f"\nwrote {out}")
    return 0


def _graph_runtime_check(args: argparse.Namespace) -> int:
    from codegraph.graph.build import build_graph
    from codegraph.graph.runtime_check import format_runtime, run_runtime_check
    from codegraph.graph.schema import GraphFingerprint
    from codegraph.ingestion.chunk import read_chunks
    from codegraph.ingestion.files import discover_files
    from codegraph.ingestion.pipeline import output_paths
    from codegraph.ingestion.repo import repo_name
    from codegraph.retrieval.index import file_sha256

    settings = get_settings()
    repo = repo_name(settings.target_repo_url)
    repo_root = settings.repos_dir / repo
    chunks_path, _ = output_paths(settings.chunks_dir, repo, settings.target_repo_commit)
    if not chunks_path.exists():
        print(f"error: {chunks_path} is missing: run 'codegraph chunk'", file=sys.stderr)
        return 1
    from codegraph.graph.build import BUILDER_VERSION

    fingerprint = GraphFingerprint(
        builder_version=BUILDER_VERSION,
        repo=repo,
        commit=settings.target_repo_commit,
        chunks_sha256=file_sha256(chunks_path),
    )
    files = discover_files(repo_root, settings.index_include, settings.index_exclude)
    build = build_graph(files, read_chunks(chunks_path), fingerprint)
    try:
        report = run_runtime_check(build, repo_root)
    except RuntimeError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    out = _graph_sample_path(settings, "v1").with_name("runtime-check.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report.to_json(), indent=2) + "\n", encoding="utf-8")
    print(format_runtime(report))
    print(f"\nwrote {out}")
    return 0


def _graph_unresolved(_: argparse.Namespace) -> int:
    from codegraph.graph import unresolved
    from codegraph.graph.store import graph_paths
    from codegraph.ingestion.repo import repo_name

    settings = get_settings()
    repo = repo_name(settings.target_repo_url)
    _, stats_path, unresolved_path = graph_paths(
        settings.graph_dir, repo, settings.target_repo_commit
    )
    if not stats_path.exists() or not unresolved_path.exists():
        print("error: no graph build found: run 'codegraph graph build'", file=sys.stderr)
        return 1
    stats = json.loads(stats_path.read_text(encoding="utf-8"))
    calls = unresolved.read_unresolved(unresolved_path)
    report = unresolved.unresolved_report(stats, calls)
    folder = _graph_sample_path(settings, "v1").parent
    builder = stats["builder_version"]
    precision_path = folder / f"edges-v1.precision-b{builder}.json"
    decision = None
    if precision_path.exists():
        precision = json.loads(precision_path.read_text(encoding="utf-8"))
        decision = unresolved.jedi_decision(report, precision["strata"]["CALLS/low"]["precision"])
    else:
        print(f"note: {precision_path.name} is missing: run 'codegraph graph precision'")
    report["jedi"] = decision
    out = folder / f"unresolved-b{builder}.json"
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(unresolved.format_report(report, decision))

    review_path = folder / "unresolved-review-v1.jsonl"
    if not review_path.exists():
        sample = unresolved.review_sample(calls, settings.repos_dir / repo)
        review_path.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in sample), encoding="utf-8"
        )
        print(f"\nwrote {len(sample)} unresolved library sites to review: {review_path}")
    else:
        review = unresolved.read_unresolved(review_path)
        checked = [r for r in review if r["reason_correct"] is not None]
        right = sum(r["reason_correct"] for r in checked)
        print(
            f"\nreview: {right} of {len(checked)} checked reasons are right ({len(review)} sites)"
        )
        current = {(c["file_path"], c["line"], c["callee"]) for c in calls}
        gone = [r["id"] for r in review if (r["file_path"], r["line"], r["callee"]) not in current]
        if gone:
            print(f"  no longer unresolved in this build: {', '.join(gone)}")
        for r in checked:
            if not r["reason_correct"]:
                print(
                    f"  - {r['id']} {r['file_path']}:{r['line']} {r['callee']} "
                    f"({r['reason']}): {r['note']}"
                )
    print(f"wrote {out}")
    return 0


def _doctor(_: argparse.Namespace) -> int:
    from codegraph.doctor import exit_code, format_report, run_doctor

    results = run_doctor(get_settings())
    print(format_report(results))
    return exit_code(results)


def _ask(args: argparse.Namespace) -> int:
    from dataclasses import replace

    from codegraph.agent.graph import build_agent
    from codegraph.agent.models import AgentOptions

    settings = get_settings()
    langfuse = _optional_langfuse(settings, args.no_trace)
    options = AgentOptions.from_settings(settings)
    if args.max_rewrites is not None:
        options = replace(options, max_rewrites=args.max_rewrites)
    try:
        agent = build_agent(settings, langfuse=langfuse, options=options)
        answer = agent.run(args.question)
    except MissingSecretError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    finally:
        if langfuse is not None:
            langfuse.flush()
    if args.json:
        print(answer.model_dump_json(indent=2))
        return 0
    print(answer.answer)
    print()
    grounded = {True: "yes", False: "NO", None: "not checked"}[answer.grounded]
    print(
        f"status: {answer.status}    grounded: {grounded}"
        + ("    (revised)" if answer.revised else "")
    )
    for sentence in answer.unsupported:
        print(f"  unsupported: {sentence}")
    confidence = (
        "" if answer.route_confidence is None else f", confidence {answer.route_confidence:.2f}"
    )
    print(
        f"route: {answer.route} ({answer.route_reason}{confidence})    rewrites: {answer.rewrites}"
    )
    print("path: " + " > ".join(answer.nodes))
    for call in answer.tool_calls:
        arguments = ", ".join(f"{k}={v!r}" for k, v in call.arguments.items())
        note = f"  [{call.error}]" if call.error else f"  {len(call.chunk_ids)} chunks"
        print(f"  {call.tool}({arguments}){note}")
    if answer.citations:
        print("citations:")
        for citation in answer.citations:
            where = citation.chunk_id or "OUTSIDE THE CONTEXT"
            print(f"  {citation.text}  ->  {where}")
    if args.show_context:
        print(f"context ({len(answer.chunk_ids)} chunks):")
        for chunk_id in answer.chunk_ids:
            print(f"  {chunk_id}")
    for error in answer.errors:
        print(f"handled error in {error.node}: {error.type}: {error.message}")
    cost = (
        "unknown (a model has no price)" if answer.cost_usd is None else f"${answer.cost_usd:.4f}"
    )
    print(f"cost: {cost}    time: {answer.elapsed_ms / 1000:.1f} s")
    if answer.trace_url:
        print(f"trace: {answer.trace_url}")
    return 0


def _serve_errors() -> tuple[type[BaseException], ...]:
    from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

    from codegraph.retrieval.index import UpdateInProgressError
    from codegraph.serving.bundle import BundleError
    from codegraph.target import ServeConfigError

    return (
        BundleError,
        ServeConfigError,
        UpdateInProgressError,
        UnexpectedResponse,
        ResponseHandlingException,
    )


def _serve_bundle(args: argparse.Namespace) -> int:
    from codegraph.serving.bundle import format_bundle, write_bundle

    try:
        report = write_bundle(
            get_settings(),
            args.collection,
            out_dir=args.out,
            release=args.release,
            snapshot=args.snapshot,
            force=args.force,
        )
    except _serve_errors() as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(format_bundle(report))
    return 0


def _serve_pack(args: argparse.Namespace) -> int:
    from codegraph.serving.bootstrap import pack_bundle

    try:
        sha, size = pack_bundle(args.bundle, args.out)
    except _serve_errors() as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(f"packed {args.out}: {size / 1e6:.1f} MB\nSERVE_BUNDLE_SHA256={sha}")
    return 0


def _serve_nightly(args: argparse.Namespace) -> int:
    from codegraph.serving.nightly import nightly

    code, decision = nightly(
        get_settings(),
        check_only=args.check,
        dry_run=args.dry_run,
        retry=args.retry,
        folder=args.folder,
        run_url=args.run_url,
    )
    output = os.environ.get("GITHUB_OUTPUT")
    if output and decision is not None:  # the Action's next steps read it
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"action={decision.action}\n")
    return code


def _serve_restore(args: argparse.Namespace) -> int:
    from codegraph.serving.bundle import restore_snapshot

    try:
        report = restore_snapshot(get_settings(), args.bundle, args.collection, force=args.force)
    except _serve_errors() as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(
        f"restored {report.collection}: {report.points} points at {report.commit[:7]}, "
        "fingerprint matches the bundle"
    )
    return 0


def _serve_check(args: argparse.Namespace) -> int:
    from codegraph.qdrant import connect_qdrant
    from codegraph.serving.bundle import open_served

    settings = get_settings()
    client = connect_qdrant(settings, timeout=30)
    try:
        served = open_served(settings, client, args.collection, bundle_dir=args.bundle_dir)
    except _serve_errors() as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    finally:
        client.close()
    m = served.bundle.manifest
    release = f" ({m.release})" if m.release else ""
    print(
        f"{served.collection}: {served.info.points} points at {m.commit[:7]}{release}; "
        f"bundle {served.bundle.root} verified ({len(m.source)} source files)"
    )
    return 0


def _serve_init(args: argparse.Namespace) -> int:
    from codegraph.doctor import SERVING_CHECKS, exit_code, format_report, run_doctor
    from codegraph.qdrant import connect_qdrant
    from codegraph.retrieval.embeddings import VoyageEmbeddings
    from codegraph.serving.init import plan_index_step, run_index_step, write_secrets

    settings = get_settings()
    dry = " (dry run: nothing written)" if args.dry_run else ""
    print(f"1. secrets in {args.secrets}{dry}")
    try:
        secrets_report = write_secrets(settings, args.secrets, dry_run=args.dry_run)
    except _serve_errors() as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    for name in secrets_report.written:
        print(f"   {'would write' if args.dry_run else 'wrote'} {name}")
    if secrets_report.kept:
        print(f"   kept {len(secrets_report.kept)} existing: {', '.join(secrets_report.kept)}")
    for note in secrets_report.notes:
        print(f"   {note}")
    for name in secrets_report.missing:
        print(f"   MISSING {name}: set {name.upper()} in .env and run again", file=sys.stderr)

    print("2. the served index")
    client = connect_qdrant(settings, timeout=600)
    embedder = None

    def make_embedder() -> VoyageEmbeddings:
        nonlocal embedder
        embedder = embedder or VoyageEmbeddings.from_settings(settings)
        return embedder

    try:
        step = plan_index_step(
            settings,
            client,
            make_embedder,
            bundle_root=args.bundle,
            collection=args.collection,
            force=args.force,
        )
        print(f"   {step.detail}")
        if args.dry_run:
            return 1 if secrets_report.missing else 0
        if step.action == "build" and step.cost_usd != 0 and not args.yes:
            print(
                "   not built: it costs money. Check the price above, then run again with --yes",
                file=sys.stderr,
            )
            return 1
        if step.action != "ready":
            done = run_index_step(settings, client, step, make_embedder, progress=_progress)
            print(f"   {done}")
    except (*_serve_errors(), MissingSecretError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    finally:
        client.close()

    if args.no_checks:
        return 1 if secrets_report.missing else 0
    print("3. checks")
    results = run_doctor(settings, SERVING_CHECKS)
    print("\n".join(f"   {line}" if line else "" for line in format_report(results).splitlines()))
    failed = exit_code(results) or bool(secrets_report.missing)
    if not failed:
        print("ready: docker compose up -d --build, then open http://127.0.0.1:8080")
    return 1 if failed else 0


def _progress(done: int, total: int) -> None:
    print(f"   {done}/{total} chunks", flush=True)


def _serve_key(args: argparse.Namespace) -> int:
    from codegraph.api.auth import hash_key, new_key

    key = new_key()
    entry = {"id": args.id, "sha256": hash_key(key), "kind": args.kind}
    print(f"key (shown once; give it to the caller, store it nowhere else): {key}")
    print("add this entry to APP_API_KEYS (or the secret file app_api_keys):")
    print(json.dumps(entry))
    return 0


def _users(args: argparse.Namespace) -> int:
    from codegraph.api.people_cli import run

    return run(args, get_settings())


def _serve_api(args: argparse.Namespace) -> int:
    import uvicorn

    settings = get_settings()
    if args.host is not None or args.port is not None:
        # The app checks APP_HOST (auth off only on loopback), so a --host must reach it.
        import os

        if args.host is not None:
            os.environ["APP_HOST"] = args.host
        if args.port is not None:
            os.environ["APP_PORT"] = str(args.port)
        get_settings.cache_clear()
        settings = get_settings()
    if settings.serve_bootstrap == "on":
        from codegraph.api.observability import configure_logging
        from codegraph.serving.bootstrap import bootstrap

        configure_logging(settings.app_log_level)
        try:
            bootstrap(settings)
        except _serve_errors() as err:
            print(f"error: the served index could not be prepared: {err}", file=sys.stderr)
            return 1
    config = uvicorn.Config(
        "codegraph.api.app:app_factory",
        factory=True,
        host=settings.app_host,
        port=settings.app_port,
        workers=1,  # one process: the run slots, limits and budget live in it (10.5)
        timeout_graceful_shutdown=45,
        limit_concurrency=64,  # a coarse backstop; the run slots are the API's own
        log_config=None,  # JSON logging, set up by app_factory (APP_LOG_LEVEL)
        access_log=False,  # the API writes its own access line
        proxy_headers=True,  # X-Forwarded-* from the reverse proxy (FORWARDED_ALLOW_IPS)
    )
    server = uvicorn.Server(config)
    with suppress(KeyboardInterrupt):
        server.run(sockets=_sockets(settings.app_host, settings.app_port))
    return 0 if server.started else 3  # uvicorn's own code for a failed startup


def _sockets(host: str, port: int) -> list[socket.socket] | None:
    """``APP_HOST=::`` means every address of both families (12.9: Railway's private network).
    asyncio alone would make that socket IPv6-only, which its IPv4 callers and the image's own
    health check cannot reach; None leaves any other host to uvicorn."""
    if host != "::" or not socket.has_dualstack_ipv6():
        return None
    return [socket.create_server(("::", port), family=socket.AF_INET6, dualstack_ipv6=True)]


def _serve_openapi(args: argparse.Namespace) -> int:
    from codegraph.api.contract import differs, openapi_document, render

    path = args.out
    if args.check:
        if differs(path):
            print(
                f"error: {path} differs from the app's OpenAPI document: "
                "run 'codegraph serve openapi' and review the change",
                file=sys.stderr,
            )
            return 1
        print(f"{path} matches the app")
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(openapi_document()), encoding="utf-8")
    print(f"wrote {path}")
    return 0


def _serve_examples(args: argparse.Namespace) -> int:
    from codegraph.api.examples import (
        EXAMPLES_PATH,
        HEADLINE_JUDGMENTS,
        HEADLINE_RUN,
        JUDGMENTS_PATHS,
        RUN_PATH,
        build_examples,
        build_headline,
        render,
        served_from_bundle,
    )
    from codegraph.serving.bundle import bundle_path, load_bundle

    run = json.loads(RUN_PATH.read_text(encoding="utf-8"))
    judgments = [json.loads(p.read_text(encoding="utf-8")) for p in JUDGMENTS_PATHS]
    settings = get_settings()
    root = bundle_path(settings.bundle_dir, "fastapi", run["config"]["config"]["commit"])
    try:
        bundle = load_bundle(root)
        headline = build_headline(
            json.loads(HEADLINE_RUN.read_text(encoding="utf-8")),
            json.loads(HEADLINE_JUDGMENTS.read_text(encoding="utf-8")),
            bundle.manifest.release or "",
        )
        examples = build_examples(run, judgments, bundle, served_from_bundle(bundle), headline)
    except (*_serve_errors(), ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    EXAMPLES_PATH.write_text(render(examples), encoding="utf-8")
    print(f"wrote {len(examples.examples)} recorded answers to {EXAMPLES_PATH}")
    return 0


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
    eval_build.add_argument(
        "--dataset",
        default="v1",
        choices=["v1", "verified"],
        help="v1 (default) or the verified set in verified/ (Fix 1)",
    )
    eval_check = eval_commands.add_parser("check", help="check the dataset and report its mix")
    eval_check.add_argument(
        "--strict", action="store_true", help="fail when a mix target is not met"
    )
    eval_split = eval_commands.add_parser(
        "split", help="assign dev and test to questions that have no split yet"
    )
    eval_split.add_argument(
        "--seed", type=int, default=SPLIT_SEED, help=f"shuffle seed (default {SPLIT_SEED})"
    )
    eval_split.add_argument(
        "--dev", type=int, default=DEV_SIZE, help=f"dev questions in all (default {DEV_SIZE})"
    )
    eval_freeze = eval_commands.add_parser(
        "freeze", help="freeze the dataset version: record the items file's hash"
    )
    eval_upload = eval_commands.add_parser(
        "upload", help="upload the frozen version to Langfuse and read it back"
    )
    eval_upload.add_argument(
        "--dataset",
        default="v1",
        choices=["v1", "verified"],
        help="v1 (default) or the verified set in verified/ (Fix 1)",
    )
    eval_generate = eval_commands.add_parser(
        "generate", help="draft candidate questions with an LLM into candidates/<kind>.yaml"
    )
    eval_generate.add_argument("--kind", required=True, choices=["lookup", "explanation", "test"])
    eval_generate.add_argument("--n", type=int, default=5, help="how many candidates (default 5)")
    eval_generate.add_argument(
        "--area", action="append", help="only these areas (repeatable; default: all)"
    )
    eval_generate.add_argument(
        "--seed", type=int, default=2, help="random seed for the seed order (default 2)"
    )
    eval_generate.add_argument(
        "--max-attempts", type=int, default=2, help="drafts per seed, repairs included (default 2)"
    )
    eval_generate.add_argument(
        "--dry-run", action="store_true", help="list the seeds without calling the model"
    )
    eval_generate.add_argument(
        "--show-prompt", action="store_true", help="with --dry-run, print the first prompt"
    )
    eval_retrieval = eval_commands.add_parser(
        "retrieval", help="run a named retrieval configuration over a split and score it"
    )
    eval_retrieval.add_argument(
        "--config", required=True, help="a name from retrieval-configs.yaml"
    )
    eval_retrieval.add_argument(
        "--no-cache",
        action="store_true",
        help="embed and rerank without the disk cache, to measure real latency and cost",
    )
    eval_graph = eval_commands.add_parser(
        "graph-tools", help="run the graph tools' plans on the structural questions and score them"
    )
    eval_graph.add_argument("--split", default="dev", choices=["dev", "test", "all"])
    eval_graph.add_argument(
        "--no-search", action="store_true", help="no hybrid-search fallback for names"
    )
    eval_graph.add_argument(
        "--no-trace", action="store_true", help="run locally, without a Langfuse experiment"
    )
    eval_graph.set_defaults(handler=_eval)
    eval_decider_gold = eval_commands.add_parser(
        "decider-gold", help="derive the decision layer's test-policy gold from the dataset"
    )
    eval_decider_gold.add_argument(
        "--check", action="store_true", help="fail if the committed file differs; write nothing"
    )
    eval_decider_gold.set_defaults(handler=_eval)
    eval_decider = eval_commands.add_parser(
        "decider", help="run one decider backend on every decision of a split and score it"
    )
    eval_decider.add_argument("--backend", required=True, choices=["jev", "llm"])
    eval_decider.add_argument("--split", default="dev", choices=["dev", "test", "all"])
    eval_decider.add_argument(
        "--decisions", default="plan,grade,ground,entities", help="comma list (default: all)"
    )
    eval_decider.add_argument(
        "--filter-recall",
        action="store_true",
        help="also C's recall@10 under the chosen test policy (Qdrant and Voyage)",
    )
    eval_decider.add_argument("--tag", default="", help="a suffix for the run file, such as r2")
    eval_decider.add_argument(
        "--no-cache", action="store_true", help="call the model even for cached decisions"
    )
    eval_decider.add_argument(
        "--no-trace", action="store_true", help="run locally, without a Langfuse experiment"
    )
    eval_decider.set_defaults(handler=_eval)
    eval_agent = eval_commands.add_parser(
        "agent", help="run the agent end to end on a split, and check its traces"
    )
    eval_agent.add_argument(
        "--option",
        action="append",
        help="a per-run option, KEY=VALUE (max_rewrites, force_route, grade, revise, ...)",
    )
    eval_pipeline = eval_commands.add_parser(
        "pipeline", help="run a baseline (one search, then the agent's answer step) on a split"
    )
    eval_pipeline.add_argument(
        "--config", required=True, help="a retrieval configuration (a-dense, b-hybrid, ...)"
    )
    for sub in (eval_agent, eval_pipeline):
        sub.add_argument("--split", default="dev", choices=["dev", "test", "all"])
        sub.add_argument(
            "--dataset",
            default="v1",
            choices=["v1", "verified"],
            help="v1 (default) or the verified set in verified/ (Fix 1)",
        )
        sub.add_argument("--question", action="append", help="only this question id (repeatable)")
        sub.add_argument("--tag", default="", help="a suffix for the run file, such as r2")
        sub.add_argument(
            "--concurrency",
            type=int,
            default=1,
            help="questions at once (wall time only; each question's numbers are unchanged)",
        )
        sub.add_argument(
            "--no-cache", action="store_true", help="call every service even when cached"
        )
        sub.add_argument(
            "--no-trace", action="store_true", help="run locally: no experiment, no trace check"
        )
        sub.set_defaults(handler=_eval)
    eval_agent_report = eval_commands.add_parser(
        "agent-report", help="where an agent run's cost, time and context went"
    )
    eval_agent_report.add_argument("run", help="a run file, or its name (agent-v2-dev)")
    eval_agent_report.add_argument(
        "--no-traces",
        action="store_true",
        help="do not fill an older run's per-round data from its Langfuse traces",
    )
    eval_agent_report.add_argument("--json", help="also write the report as JSON here")
    eval_agent_report.add_argument(
        "--dataset",
        default="v1",
        choices=["v1", "verified"],
        help="v1 (default) or the verified set in verified/ (Fix 1)",
    )
    eval_agent_report.set_defaults(handler=_eval)
    eval_agent_compare = eval_commands.add_parser(
        "agent-compare", help="paired differences between two agent runs (b minus a)"
    )
    eval_agent_compare.add_argument("a", help="the baseline run file, or its name")
    eval_agent_compare.add_argument("b", help="the run compared with it")
    eval_agent_compare.add_argument(
        "--dataset",
        default="v1",
        choices=["v1", "verified"],
        help="v1 (default) or the verified set in verified/ (Fix 1)",
    )
    eval_agent_compare.set_defaults(handler=_eval)
    eval_replay = eval_commands.add_parser(
        "replay", help="the answer step again on a saved run's contexts, with a variant"
    )
    eval_replay.add_argument("--from", dest="source", required=True, help="a run file or name")
    eval_replay.add_argument("--variant", required=True, help="a variant in answer-variants.yaml")
    eval_replay.add_argument(
        "--round", type=int, help="replay the pool after this grading round (default: final)"
    )
    eval_replay.add_argument(
        "--threshold",
        type=float,
        help="with --round: the round is sufficient when its p_sufficient reaches this (8.8)",
    )
    eval_replay.add_argument("--question", action="append", help="only this question id")
    eval_replay.add_argument(
        "--dry-run", action="store_true", help="rebuild and check the contexts; call no model"
    )
    eval_replay.add_argument("--no-cache", action="store_true", help="ask the decider again")
    eval_replay.add_argument("--no-trace", action="store_true", help="no Langfuse experiment")
    eval_replay.set_defaults(handler=_eval)
    eval_rewrites = eval_commands.add_parser(
        "rewrites", help="a run's recorded query rewrites written again with other settings"
    )
    eval_rewrites.add_argument("--from", dest="source", required=True, help="a run file or name")
    eval_rewrites.add_argument(
        "--effort",
        action="append",
        choices=["low", "medium", "high"],
        help="a writer at this effort (repeatable; default: medium and low)",
    )
    eval_rewrites.add_argument(
        "--thinking",
        choices=["adaptive", "disabled"],
        default="disabled",
        help="thinking for the writers other than medium (default: disabled)",
    )
    eval_rewrites.add_argument("--json", help="also write the report here")
    eval_rewrites.set_defaults(handler=_eval)
    eval_loop_sim = eval_commands.add_parser(
        "loop-sim", help="loop settings simulated on a run's rounds, answered by replays (8.8)"
    )
    eval_loop_sim.add_argument("--from", dest="source", required=True, help="a run file or name")
    eval_loop_sim.add_argument(
        "--replays", nargs="+", default=[], help="replay runs of the source (final or --round)"
    )
    eval_loop_sim.add_argument(
        "--needed", action="store_true", help="list the replays the grid still needs, and stop"
    )
    eval_loop_sim.add_argument("--json", help="also write the results here")
    eval_loop_sim.set_defaults(handler=_eval)
    eval_gate = eval_commands.add_parser(
        "gate", help="check committed runs against gate.yaml (CI; no services needed)"
    )
    eval_gate.add_argument("--json", help="also write the results here")
    eval_gate.add_argument(
        "--file", default="gate.yaml", help="another gate file (gate-v1.yaml: release-v1's)"
    )
    eval_gate.set_defaults(handler=_eval)
    eval_agent_table = eval_commands.add_parser(
        "agent-table", help="saved agent and pipeline runs side by side (Markdown)"
    )
    eval_agent_table.add_argument("runs", nargs="+", help="run files, or their names")
    eval_agent_table.add_argument(
        "--noise", nargs="+", help="runs that repeat one configuration: their spread"
    )
    eval_agent_table.set_defaults(handler=_eval)
    eval_judge_points = eval_commands.add_parser(
        "judge-points", help="propose the judge's key points for questions without them"
    )
    eval_judge_points.add_argument(
        "--redo", action="append", help="propose this question's points again (repeatable)"
    )
    eval_judge_points.add_argument(
        "--check", action="store_true", help="report missing, stale or unreviewed points"
    )
    eval_judge = eval_commands.add_parser(
        "judge", help="judge a saved agent run's answers (correctness, faithfulness, citations)"
    )
    eval_judge.add_argument("run", help="a run file, or its name (agent-v2-dev)")
    eval_judge.add_argument("--question", action="append", help="only this question id")
    eval_judge.add_argument(
        "--allow-unreviewed", action="store_true", help="judge with unreviewed key points"
    )
    eval_judge.add_argument(
        "--dataset",
        default="v1",
        choices=["v1", "verified", "release"],
        help="v1 (default) or the verified set in verified/ (Fix 1)",
    )
    eval_judge.add_argument(
        "--judge",
        default="v1",
        choices=["v1", "v2"],
        help="judge-v1 (default) or judge-v2 (Eval 2)",
    )
    eval_judge.add_argument("--model", help="judge-v2: this model, not JUDGE_V2_LLM_MODEL")
    eval_judge.add_argument(
        "--batch", action="store_true", help="judge-v2: use the Batch API (half the price)"
    )
    eval_judge.add_argument(
        "--max-usd", type=float, help="judge-v2: stop asking once this much is spent"
    )
    eval_judge.add_argument("--resume-batch", metavar="ID", help="judge-v2: pick up a sent batch")
    eval_judge.add_argument(
        "--dry-run", action="store_true", help="judge-v2: price the judging and stop"
    )
    eval_judge_sheet = eval_commands.add_parser(
        "judge-sheet", help="judge-v2's blind grading sheet (Eval 2); a sheet there is kept"
    )
    eval_judge_sheet.add_argument(
        "--check", action="store_true", help="list what is still to grade"
    )
    eval_judge_sheet.add_argument(
        "--judge", action="store_true", help="judge the sheet's answers with judge-v2 ($)"
    )
    eval_judge_sheet.add_argument("--model", help="this model, not JUDGE_V2_LLM_MODEL")
    eval_judge_sheet.add_argument("--batch", action="store_true", help="use the Batch API")
    eval_judge_sheet.add_argument("--dry-run", action="store_true", help="price it and stop")
    eval_judge_sheet.add_argument("--max-usd", type=float, help="stop asking past this much")
    eval_judge_sheet.add_argument("--half", choices=["tune", "held"], help="only this half")
    eval_judge_sheet.add_argument(
        "--compare", action="store_true", help="compare every model's marks with the sheet"
    )
    eval_judge_sheet.add_argument("--no-trace", action="store_true", help="no Langfuse traces")
    eval_judge_sheet.set_defaults(handler=_eval)
    eval_release = eval_commands.add_parser(
        "release", help="the release set (Eval 1): every case in one run, judged, for the gate"
    )
    eval_release.add_argument(
        "--dry-run", action="store_true", help="price the run from the committed runs and stop"
    )
    eval_release.add_argument("--case", action="append", help="only this case id (repeatable)")
    eval_release.add_argument("--tag", default="", help="a suffix for the run file")
    eval_release.add_argument("--concurrency", type=int, default=4, help="cases at once")
    eval_release.add_argument("--no-judge", action="store_true", help="do not judge")
    eval_release.add_argument(
        "--no-references",
        action="store_true",
        help="skip the follow-ups' targets asked alone (the reported gap)",
    )
    eval_release.add_argument(
        "--no-cache", action="store_true", help="call every service even when cached"
    )
    eval_release.add_argument(
        "--no-trace", action="store_true", help="run locally: no traces, no trace check"
    )
    eval_release.set_defaults(handler=_eval)
    eval_release_build = eval_commands.add_parser(
        "release-build", help="resolve and freeze the release set's manifest (Eval 1)"
    )
    eval_release_build.set_defaults(handler=_eval)
    eval_release_baseline = eval_commands.add_parser(
        "release-baseline", help="saved release runs side by side, with their spread (Eval 2)"
    )
    eval_release_baseline.add_argument("runs", nargs="+", help="run names in release/results")
    eval_release_baseline.add_argument("--model", help="the judge, not JUDGE_V2_LLM_MODEL")
    eval_release_baseline.add_argument("--name", default="baseline", help="the report's name")
    eval_release_baseline.set_defaults(handler=_eval)
    eval_release_compare = eval_commands.add_parser(
        "release-compare", help="two systems on the same cases: how to judge a change (Eval 2)"
    )
    eval_release_compare.add_argument("--before", nargs="+", required=True, help="judged runs")
    eval_release_compare.add_argument("--after", nargs="+", required=True, help="judged runs")
    eval_release_compare.add_argument(
        "--names", nargs=2, default=["Before", "After"], help="what to call the two"
    )
    eval_release_compare.add_argument("--model", help="the judge, not JUDGE_V2_LLM_MODEL")
    eval_release_compare.add_argument("--write", metavar="NAME", help="save it as NAME.<judge>.md")
    eval_release_compare.set_defaults(handler=_eval)
    eval_release_drift = eval_commands.add_parser(
        "release-drift", help="the cases whose evidence a newer FastAPI release changed (Eval 2)"
    )
    eval_release_drift.add_argument("--to", required=True, help="a commit or tag in the clone")
    eval_release_drift.set_defaults(handler=_eval)
    for sub in (eval_release, eval_release_build, eval_release_drift):
        sub.add_argument("--set", default="v1", choices=["v1", "v2"], help="which release set")
    eval_conversation = eval_commands.add_parser(
        "conversation", help="follow-up questions on the frozen conversation set (dev), judged"
    )
    eval_conversation.add_argument(
        "--dry-run", action="store_true", help="price the run from the baseline, start nothing"
    )
    eval_conversation.add_argument(
        "--dialogue", action="append", help="only this dialogue id (repeatable)"
    )
    eval_conversation.add_argument("--tag", default="", help="a suffix for the run file")
    eval_conversation.add_argument(
        "--rescore",
        metavar="TAG",
        help="recompute a saved run's metrics with this code, no calls ('' for the untagged run)",
    )
    eval_conversation.add_argument("--concurrency", type=int, default=4, help="dialogues at once")
    eval_conversation.add_argument("--no-judge", action="store_true", help="do not judge")
    eval_conversation.add_argument(
        "--no-cache", action="store_true", help="call every service even when cached"
    )
    eval_conversation.add_argument(
        "--no-trace", action="store_true", help="run locally: no traces, no trace check"
    )
    eval_conversation.set_defaults(handler=_eval)
    eval_judge_check = eval_commands.add_parser(
        "judge-check", help="check the judge against hand grades (prepare the sheet, or compare)"
    )
    eval_judge_check.add_argument(
        "--prepare", action="store_true", help="pick the answers and write the packet and sheet"
    )
    eval_judge_check.add_argument(
        "--run", action="append", help="with --prepare: a judged run file (two or more)"
    )
    eval_judge_check.add_argument(
        "--force", action="store_true", help="with --prepare: replace a sheet with grades in it"
    )
    eval_judge_check.add_argument("--json", help="also write the comparison as JSON here")
    eval_judge_check.add_argument(
        "--repeat",
        action="store_true",
        help="judge the check's answers again, uncached, and compare the judge with itself",
    )
    eval_judge_check.set_defaults(handler=_eval)
    for sub in (eval_judge_points, eval_judge):
        sub.add_argument("--no-cache", action="store_true", help="ask the judge model again")
        sub.add_argument("--no-trace", action="store_true", help="no Langfuse traces or scores")
        sub.set_defaults(handler=_eval)
    eval_decider_report = eval_commands.add_parser(
        "decider-report", help="compare the decider backends' saved runs"
    )
    eval_decider_report.add_argument("--split", default="dev", choices=["dev", "test", "all"])
    eval_decider_report.set_defaults(handler=_eval)
    eval_decider_sets = eval_commands.add_parser(
        "decider-sets", help="derive the context grader's and grounding check's labeled sets"
    )
    eval_decider_sets.add_argument(
        "--fetch",
        action="store_true",
        help="retrieve C's rankings for the unanswerable questions first (Qdrant and Voyage)",
    )
    eval_decider_sets.add_argument(
        "--check", action="store_true", help="validate every file and label; write nothing"
    )
    eval_decider_sets.set_defaults(handler=_eval)
    eval_compare = eval_commands.add_parser(
        "retrieval-compare", help="paired differences between two saved runs (b minus a)"
    )
    eval_compare.add_argument("a", help="the baseline configuration's name")
    eval_compare.add_argument("b", help="the configuration compared with it")
    eval_misses = eval_commands.add_parser(
        "retrieval-misses", help="where a saved run's missed essential groups ranked, and why"
    )
    eval_misses.add_argument("--config", required=True, help="the run's configuration name")
    eval_table = eval_commands.add_parser(
        "retrieval-table", help="a Markdown table of every saved run of a split"
    )
    eval_table.add_argument(
        "--metric",
        default="recall@10",
        choices=["recall@5", "recall@10", "recall@20", "complete@10", "mrr@20"],
        help="the per-category metric (default recall@10)",
    )
    for sub in (eval_retrieval, eval_compare, eval_table, eval_misses):
        sub.add_argument(
            "--split", default="dev", choices=["dev", "test", "all"], help="default dev"
        )
    for sub in (
        eval_build,
        eval_check,
        eval_split,
        eval_freeze,
        eval_upload,
        eval_generate,
        eval_retrieval,
        eval_compare,
        eval_table,
        eval_misses,
    ):
        sub.add_argument("--no-trace", action="store_true", help="do not send a trace to Langfuse")
        sub.set_defaults(handler=_eval)

    index = commands.add_parser("index", help="embed the chunks and build the Qdrant collection")
    index.add_argument(
        "--recreate", action="store_true", help="drop the collection first and build it anew"
    )
    index.add_argument(
        "--dry-run", action="store_true", help="print what would be embedded and its cost"
    )
    index.add_argument(
        "--reference-bm25",
        action="store_true",
        help="build only the reference collection for Qdrant's own BM25 (Stage 3.7)",
    )
    index.add_argument(
        "--update",
        action="store_true",
        help="move an index to the commit of --to, embedding only what changed (Stage 9)",
    )
    index.add_argument("--to", metavar="REF", help="with --update: the tag, branch or commit")
    index.add_argument(
        "--rebuild",
        action="store_true",
        help="build chunks, index and graph in full at --at into --collection (the reference "
        "an update is compared with; never QDRANT_COLLECTION)",
    )
    index.add_argument("--at", metavar="REF", help="with --rebuild: the tag, branch or commit")
    index.add_argument(
        "--bm25-from",
        metavar="COLLECTION",
        help="with --rebuild: encode with this collection's stored BM25 averages",
    )
    index.add_argument(
        "--compare",
        nargs=2,
        metavar=("A", "B"),
        help="compare two collections point by point and exit 1 if they differ",
    )
    index.add_argument(
        "--queries",
        choices=["dev", "none"],
        default="dev",
        help="with --compare: also compare the top 50 of the dev questions (default dev)",
    )
    index.add_argument(
        "--dense-tolerance",
        type=float,
        default=0.0,
        help="with --compare: allowed difference per dense component (default 0: bit-equal)",
    )
    index.add_argument(
        "--collection",
        metavar="NAME",
        help="with --update: the collection to update (required, even for QDRANT_COLLECTION)",
    )
    index.add_argument(
        "--refresh-bm25",
        action="store_true",
        help="with --update: re-encode every sparse vector with the new average lengths",
    )
    index.add_argument(
        "--no-cache",
        action="store_true",
        help="with --update: embed without the disk cache, so the cost and time are real",
    )
    index.add_argument("--no-trace", action="store_true", help="do not send a trace to Langfuse")
    index.set_defaults(handler=_index)

    graph = commands.add_parser("graph", help="the code graph")
    graph_commands = graph.add_subparsers(dest="graph_command", required=True)
    graph_build = graph_commands.add_parser("build", help="build the code graph into data/graph/")
    graph_build.add_argument(
        "--check", action="store_true", help="validate the graph with ast and a second build"
    )
    graph_build.add_argument(
        "--no-trace", action="store_true", help="do not send a trace to Langfuse"
    )
    graph_build.set_defaults(handler=_graph_build)
    graph_dependencies = graph_commands.add_parser(
        "dependencies", help="the names the target's locked dependencies define (R2)"
    )
    graph_dependencies.set_defaults(handler=_graph_dependencies)
    graph_show = graph_commands.add_parser(
        "show", help="a node's edges in and out, with sites, rules and confidence"
    )
    graph_show.add_argument("name", help="a qualified name, or a short name such as 'get'")
    graph_show.add_argument(
        "--type",
        action="append",
        choices=["CONTAINS", "IMPORTS", "CALLS", "INHERITS", "REFERENCES"],
        help="only these edge types (repeatable; default: all)",
    )
    graph_show.add_argument(
        "--min-confidence", default="low", choices=["low", "medium", "high"], help="default low"
    )
    graph_show.add_argument(
        "--limit", type=int, default=5, help="at most this many nodes for a short name"
    )
    graph_show.set_defaults(handler=_graph_show)
    graph_query = graph_commands.add_parser(
        "query", help="run one graph tool and print its outline and chunk ids"
    )
    graph_query.add_argument(
        "tool",
        choices=[
            "find_entity",
            "get_callers",
            "get_callees",
            "get_subclasses",
            "get_bases",
            "get_impact",
            "get_path",
        ],
    )
    graph_query.add_argument("name", help="a name or a description; get_path's source")
    graph_query.add_argument("--to", help="get_path's target")
    graph_query.add_argument(
        "--kind", choices=["module", "class", "function", "method", "external"]
    )
    graph_query.add_argument("--depth", type=int)
    graph_query.add_argument("--max-hops", type=int)
    graph_query.add_argument("--min-confidence", choices=["low", "medium", "high"])
    graph_query.add_argument(
        "--context",
        action="append",
        choices=["body", "decorator", "signature", "class_body", "module"],
        help="where calls count (repeatable; default body, decorator, module)",
    )
    graph_query.add_argument(
        "--source-kind",
        action="append",
        choices=["library", "test", "example"],
        help="only list these (repeatable; default all)",
    )
    graph_query.add_argument("--within", help="only list nodes under this qualified-name prefix")
    graph_query.add_argument("--limit", type=int)
    graph_query.add_argument(
        "--no-references", action="store_true", help="do not count Depends/Security as calls"
    )
    graph_query.add_argument(
        "--no-search", action="store_true", help="no hybrid-search fallback for names"
    )
    graph_query.add_argument(
        "--no-trace", action="store_true", help="do not send a trace to Langfuse"
    )
    graph_query.set_defaults(handler=_graph_query)
    graph_sample = graph_commands.add_parser(
        "sample", help="draw the stratified edge sample for hand labeling"
    )
    graph_precision = graph_commands.add_parser(
        "precision", help="edge precision from the labeled sample, with intervals"
    )
    for sub in (graph_sample, graph_precision):
        sub.add_argument("--version", default="v1", help="the sample's version (default v1)")
        sub.set_defaults(handler=_graph_validate)
    graph_runtime = graph_commands.add_parser(
        "runtime-check", help="compare library INHERITS and imports with the running code"
    )
    graph_runtime.set_defaults(handler=_graph_runtime_check)
    graph_unresolved = graph_commands.add_parser(
        "unresolved", help="unresolved calls by reason, a review sample, and the Jedi rule"
    )
    graph_unresolved.set_defaults(handler=_graph_unresolved)

    ask = commands.add_parser("ask", help="answer a question about the repo with the agent")
    ask.add_argument("question", help="the question, in quotes")
    ask.add_argument("--show-context", action="store_true", help="list the chunks the answer saw")
    ask.add_argument("--json", action="store_true", help="print the whole result as JSON")
    ask.add_argument(
        "--max-rewrites", type=int, default=None, help="query rewrites allowed (default 2)"
    )
    ask.add_argument("--no-trace", action="store_true", help="do not send a trace to Langfuse")
    ask.set_defaults(handler=_ask)

    serve = commands.add_parser("serve", help="what the app serves (Stage 10)")
    serve_commands = serve.add_subparsers(dest="serve_command", required=True)
    collection_help = "the served collection (default SERVE_COLLECTION; never QDRANT_COLLECTION)"
    serve_bundle = serve_commands.add_parser(
        "bundle", help="write the serving bundle of a collection's commit"
    )
    serve_bundle.add_argument("--collection", default=None, help=collection_help)
    serve_bundle.add_argument(
        "--out", type=Path, default=None, help="bundle folder (default SERVE_BUNDLE_DIR)"
    )
    serve_bundle.add_argument("--release", default=None, help="the release tag to record")
    serve_bundle.add_argument(
        "--snapshot", action="store_true", help="add a Qdrant snapshot (needs the server)"
    )
    serve_bundle.add_argument("--force", action="store_true", help="replace an existing bundle")
    serve_bundle.set_defaults(handler=_serve_bundle)
    serve_pack = serve_commands.add_parser(
        "pack", help="pack a bundle with its snapshot into the archive SERVE_BOOTSTRAP fetches"
    )
    serve_pack.add_argument("bundle", type=Path, help="the bundle folder (made with --snapshot)")
    serve_pack.add_argument("--out", type=Path, required=True, help="the .tar.gz to write")
    serve_pack.set_defaults(handler=_serve_pack)
    serve_nightly = serve_commands.add_parser(
        "nightly", help="move the live demo to the target's newest release (12.13)"
    )
    how = serve_nightly.add_mutually_exclusive_group()
    how.add_argument("--check", action="store_true", help="only say whether there is one ($0)")
    how.add_argument(
        "--dry-run", action="store_true", help="price the update too; change nothing ($0)"
    )
    serve_nightly.add_argument(
        "--retry", action="store_true", help="switch to an archive that did not go live before"
    )
    serve_nightly.add_argument(
        "--folder", type=Path, default=Path("data/nightly"), help="the job's own files"
    )
    serve_nightly.add_argument("--run-url", default=None, help="the job's page, for the email")
    serve_nightly.set_defaults(handler=_serve_nightly)
    serve_restore = serve_commands.add_parser(
        "restore", help="restore a bundle's Qdrant snapshot into a collection"
    )
    serve_restore.add_argument("bundle", type=Path, help="the bundle folder")
    serve_restore.add_argument("--collection", default=None, help=collection_help)
    serve_restore.add_argument(
        "--force", action="store_true", help="overwrite an existing collection"
    )
    serve_restore.set_defaults(handler=_serve_restore)
    serve_check = serve_commands.add_parser(
        "check", help="verify the served collection against its bundle"
    )
    serve_check.add_argument("--collection", default=None, help=collection_help)
    serve_check.add_argument(
        "--bundle-dir", type=Path, default=None, help="default SERVE_BUNDLE_DIR"
    )
    serve_check.set_defaults(handler=_serve_check)
    serve_init = serve_commands.add_parser(
        "init", help="bootstrap the Compose demo: secrets, the served index, checks"
    )
    serve_init.add_argument(
        "--secrets", type=Path, default=Path("secrets"), help="secret files (default ./secrets)"
    )
    serve_init.add_argument(
        "--bundle", type=Path, default=None, help="the bundle (default: the only one there is)"
    )
    serve_init.add_argument("--collection", default=None, help=collection_help)
    serve_init.add_argument(
        "--dry-run", action="store_true", help="show what would be written and its price"
    )
    serve_init.add_argument(
        "--yes", action="store_true", help="pay for embedding when the index must be built"
    )
    serve_init.add_argument(
        "--force", action="store_true", help="replace the served collection from the bundle"
    )
    serve_init.add_argument("--no-checks", action="store_true", help="skip the service checks")
    serve_init.set_defaults(handler=_serve_init)
    serve_key = serve_commands.add_parser(
        "key", help="make an API key and print its APP_API_KEYS entry"
    )
    serve_key.add_argument("--id", required=True, help="the key's id (logged, rate-limited)")
    serve_key.add_argument(
        "--kind", choices=["client", "ui", "metrics"], default="client", help="default client"
    )
    serve_key.set_defaults(handler=_serve_key)
    serve_api = serve_commands.add_parser("api", help="run the API service (uvicorn)")
    serve_api.add_argument("--host", default=None, help="default APP_HOST (127.0.0.1)")
    serve_api.add_argument("--port", type=int, default=None, help="default APP_PORT (8000)")
    serve_api.set_defaults(handler=_serve_api)
    serve_openapi = serve_commands.add_parser(
        "openapi", help="write the API contract (contracts/openapi-v1.json), or --check it"
    )
    serve_openapi.add_argument(
        "--out", type=Path, default=Path("contracts/openapi-v1.json"), help="the contract file"
    )
    serve_openapi.add_argument(
        "--check", action="store_true", help="fail if the file differs from the app"
    )
    serve_openapi.set_defaults(handler=_serve_openapi)

    serve_examples = serve_commands.add_parser(
        "examples", help="write the recorded answers the landing page shows (12.8; free)"
    )
    serve_examples.set_defaults(handler=_serve_examples)

    users = commands.add_parser("users", help="who may use the demo, and their budgets (12.6)")
    people = users.add_subparsers(dest="users_command", required=True)
    who = "the user's email address, or their number"
    listed = people.add_parser("list", help="everyone, with status, budget and last use")
    listed.add_argument(
        "--status", choices=["pending", "approved", "rejected", "revoked"], default=None
    )
    for name, text in (
        ("approve", "approve a request and email the link"),
        ("reject", "reject a pending request and email a short answer"),
        ("revoke", "end an approved user's access at once"),
        ("restore", "undo a revoke (no email)"),
        ("resend", "email an approved user a new link"),
        ("ledger", "every change to a user's money"),
    ):
        people.add_parser(name, help=text).add_argument("user", help=who)
    invite = people.add_parser("invite", help="approve an address that did not ask")
    invite.add_argument("email")
    invite.add_argument("--budget", type=float, default=None, help="USD (default: the usual)")
    budget = people.add_parser("budget", help="add to a budget, set it, or reset the spend")
    budget.add_argument("user", help=who)
    change = budget.add_mutually_exclusive_group(required=True)
    change.add_argument("--add", type=float, metavar="USD")
    change.add_argument("--set", type=float, metavar="USD")
    change.add_argument("--reset-spent", action="store_true")
    delete = people.add_parser("delete", help="delete a user and their data")
    delete.add_argument("user", help=who)
    delete.add_argument("--yes", action="store_true", help="do not ask first")
    probe = people.add_parser("test-email", help="send a test email")
    probe.add_argument("to", nargs="?", default=None, help="default APP_ADMIN_EMAIL")
    users.set_defaults(handler=_users)

    doctor = commands.add_parser("doctor", help="check every external service")
    doctor.set_defaults(handler=_doctor)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
