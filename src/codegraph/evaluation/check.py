"""Check the evaluation dataset and report its mix against the targets.

``check_dataset`` reads the questions, builds the items in memory, and reports:

- **problems** (the check fails): a questions file that breaks the schema, a build
  problem (an unknown gold reference or entity, a citation outside the gold, an
  essential group that is not cited), a built items file that is missing or
  out of date, or a frozen version whose items file no longer matches its hash;
- **the mix** against the targets in ``evals/README.md``: per category, answers in
  the tests, unanswerable questions, splits, library modules, provenance and name
  leaks. A target that is not met is a **warning** while questions are still being
  written, and a problem with ``strict=True`` (used once version 1 is frozen).
"""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from codegraph.evaluation.build import BuildError, DatasetPaths, FileLines, build_items
from codegraph.evaluation.dataset import (
    CATEGORIES,
    DatasetError,
    EvalItem,
    dump_items_jsonl,
    read_questions,
)
from codegraph.evaluation.freeze import content_hash, read_manifest
from codegraph.ingestion.chunk import Chunk

CATEGORY_TARGETS = {"lookup": 20, "explanation": 18, "structural": 16, "multi_hop": 16}
IN_TESTS_MIN = {"lookup": 3, "explanation": 2, "structural": 2, "multi_hop": 1}
UNANSWERABLE_TARGETS = {"lookup": 2, "explanation": 2, "structural": 0, "multi_hop": 1}
SPLIT_TARGETS = {"dev": 20, "test": 50}
MIN_LIBRARY_MODULES = 10
MAX_SUBJECT_SHARE = 0.30
MIN_HAND_SHARE = 0.40


def module_of(file_path: str) -> str:
    """``fastapi/security/http.py`` -> ``fastapi.security.http``; a package's ``__init__``
    is the package."""
    parts = file_path.removesuffix(".py").split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def answer_in_tests(item: EvalItem) -> bool:
    """Some essential group can only be found in test chunks."""
    return any(
        group.role == "essential" and all(c.source_kind == "test" for c in group.chunks)
        for group in item.resolved_gold
    )


def library_modules(item: EvalItem) -> set[str]:
    return {
        module_of(chunk.file_path)
        for group in item.resolved_gold
        for chunk in group.chunks
        if chunk.source_kind == "library"
    }


@dataclass
class DatasetReport:
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    mix: dict[str, Any] = field(default_factory=dict)
    frozen: bool = False

    @property
    def passed(self) -> bool:
        return not self.problems


def compute_mix(items: Sequence[EvalItem]) -> dict[str, Any]:
    """The dataset's mix: counts per category and the coverage figures."""
    per_category = {}
    for category in CATEGORIES:
        mine = [item for item in items if item.category == category]
        per_category[category] = {
            "questions": len(mine),
            "answer_in_tests": sum(answer_in_tests(item) for item in mine),
            "unanswerable": sum(not item.answerable for item in mine),
            "about_tests": sum(item.about_tests for item in mine),
            "hand": sum(item.provenance == "hand" for item in mine),
            "name_leak": sum(item.name_leak for item in mine),
        }
    subjects = Counter(item.subject for item in items if item.subject)
    top_subject, top_count = subjects.most_common(1)[0] if subjects else (None, 0)
    modules = sorted(set().union(*(library_modules(item) for item in items)) if items else [])
    return {
        "questions": len(items),
        "per_category": per_category,
        "answer_source": dict(sorted(Counter(i.answer_source or "none" for i in items).items())),
        "split": dict(sorted(Counter(i.split or "unassigned" for i in items).items())),
        "provenance": dict(sorted(Counter(i.provenance for i in items).items())),
        "library_modules": modules,
        "top_subject": top_subject,
        "top_subject_share": round(top_count / len(items), 3) if items else 0.0,
        "name_leak_rate": round(sum(i.name_leak for i in items) / len(items), 3) if items else 0.0,
    }


def target_gaps(mix: dict[str, Any]) -> list[str]:
    """Every mix target that is not met, as a sentence."""
    gaps = []
    for category, target in CATEGORY_TARGETS.items():
        row = mix["per_category"][category]
        if row["questions"] != target:
            gaps.append(f"{category}: {row['questions']} questions, target {target}")
        if row["answer_in_tests"] < IN_TESTS_MIN[category]:
            gaps.append(
                f"{category}: {row['answer_in_tests']} answered from the tests, "
                f"at least {IN_TESTS_MIN[category]}"
            )
        if row["unanswerable"] != UNANSWERABLE_TARGETS[category]:
            gaps.append(
                f"{category}: {row['unanswerable']} unanswerable, "
                f"target {UNANSWERABLE_TARGETS[category]}"
            )
    for split, target in SPLIT_TARGETS.items():
        if mix["split"].get(split, 0) != target:
            gaps.append(f"split {split}: {mix['split'].get(split, 0)} questions, target {target}")
    if mix["split"].get("unassigned"):
        gaps.append(f"{mix['split']['unassigned']} questions have no split yet")
    if len(mix["library_modules"]) < MIN_LIBRARY_MODULES:
        gaps.append(
            f"{len(mix['library_modules'])} library modules touched, at least {MIN_LIBRARY_MODULES}"
        )
    if mix["top_subject_share"] > MAX_SUBJECT_SHARE:
        gaps.append(
            f"{mix['top_subject']} is the subject of {mix['top_subject_share']:.0%} "
            f"of the questions, at most {MAX_SUBJECT_SHARE:.0%}"
        )
    total = mix["questions"]
    hand = mix["provenance"].get("hand", 0)
    if not total or hand / total < MIN_HAND_SHARE:
        gaps.append(f"{hand} of {total} questions are hand-written, at least {MIN_HAND_SHARE:.0%}")
    return gaps


def check_dataset(
    paths: DatasetPaths,
    chunks: Sequence[Chunk],
    file_lines: FileLines,
    *,
    strict: bool = False,
) -> DatasetReport:
    report = DatasetReport()
    try:
        questions = read_questions(paths.questions)
    except (DatasetError, FileNotFoundError) as err:
        report.problems.append(str(err))
        return report
    try:
        items = build_items(questions, chunks, file_lines)
    except BuildError as err:
        report.problems.extend(err.problems)
        return report

    if not paths.items.exists():
        report.problems.append(f"{paths.items} is missing: run 'codegraph eval build'")
    elif paths.items.read_text(encoding="utf-8") != dump_items_jsonl(items):
        report.problems.append(f"{paths.items} is out of date: run 'codegraph eval build'")
    try:
        manifest = read_manifest(paths.manifest)
    except DatasetError as err:
        report.problems.append(str(err))
        manifest = None
    if (
        manifest is not None
        and paths.items.exists()
        and content_hash(paths.items.read_text(encoding="utf-8")) != manifest["sha256"]
    ):
        report.problems.append(
            f"{paths.items} does not match the hash frozen in {paths.manifest.name}"
        )
    report.frozen = manifest is not None

    report.mix = compute_mix(items)
    gaps = target_gaps(report.mix)
    (report.problems if strict else report.warnings).extend(gaps)
    return report


def format_report(report: DatasetReport) -> str:
    lines = []
    mix = report.mix
    if mix:
        header = f"{'category':<12} {'questions':>12} {'in tests':>10} {'unanswer.':>10}"
        header += f" {'about tests':>12} {'hand':>6} {'name leak':>10}"
        lines.append(header)
        for category in CATEGORIES:
            row = mix["per_category"][category]
            lines.append(
                f"{category:<12} {row['questions']:>5} / {CATEGORY_TARGETS[category]:<4}"
                f" {row['answer_in_tests']:>5} / {IN_TESTS_MIN[category]}+"
                f" {row['unanswerable']:>6} / {UNANSWERABLE_TARGETS[category]}"
                f" {row['about_tests']:>12} {row['hand']:>6} {row['name_leak']:>10}"
            )
        lines.append(f"{'total':<12} {mix['questions']:>5} / {sum(CATEGORY_TARGETS.values())}")
        lines.append(f"answer source: {_inline(mix['answer_source'])}")
        lines.append(f"split: {_inline(mix['split'])} (target dev 20, test 50)")
        lines.append(f"provenance: {_inline(mix['provenance'])}")
        lines.append(
            f"library modules touched: {len(mix['library_modules'])} "
            f"(at least {MIN_LIBRARY_MODULES})"
        )
        if mix["top_subject"]:
            lines.append(
                f"top subject: {mix['top_subject']} ({mix['top_subject_share']:.0%}, "
                f"at most {MAX_SUBJECT_SHARE:.0%})"
            )
        lines.append(f"name-leak rate: {mix['name_leak_rate']:.0%}")
    if report.frozen:
        lines.append("frozen: the items file matches its manifest's hash")
    if report.warnings:
        lines.append(f"\n{len(report.warnings)} target(s) not met yet:")
        lines.extend(f"  - {warning}" for warning in report.warnings)
    if report.problems:
        lines.append(f"\nFAILED: {len(report.problems)} problem(s):")
        lines.extend(f"  - {problem}" for problem in report.problems)
    else:
        lines.append("\nPASSED")
    return "\n".join(lines)


def _inline(counts: dict[str, int]) -> str:
    return ", ".join(f"{key} {value}" for key, value in counts.items()) or "none"
