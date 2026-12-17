"""Stage 8.3: checking the answer judge against hand grades.

``prepare_check`` picks the answers to grade and writes three files into
``evals/<dataset>/judge/check-v1/``:

- ``packet.md``, what the grader reads: for each answer, labelled A01 to A24 in a shuffled
  order, the question, the reference answer, the key points and the answer, and for half of
  them the answer's sentences numbered as the judge numbers them, each with the lines it
  cites. Nothing says which run wrote an answer or what the judge thought of it.
- ``sheet.yaml``, what the grader fills in, with the judge's rubric: a verdict per key point
  (covered, missing, contradicted) and any other errors, and, where asked, a verdict per
  sentence (claim or not; supported, partly, unsupported).
- ``key.json``, which answer each label is (run file and question), its half and whether its
  faithfulness is graded. The grader should not open it.

**The selection** is fixed in advance, not chosen by looking at the judge's verdicts: the
questions both runs answered without refusing (a refusal is scored by rule, with no judge
call), three per category picked by a seeded shuffle, both answers of each question. Both
answers of a question go into the same half, so a question used to revise the judge's prompt
is not also used to measure the revision: half the questions are for tuning, half are held
out. Faithfulness is graded on one answer per question, alternating between the runs.

``compare_check`` reads the filled sheet and the judge's verdicts in the run files and reports,
per half: agreement and Cohen's kappa on the key-point verdicts and on the correctness label
(derived from the verdicts by the judge's own rule), the mean absolute difference in
correctness, and agreement and kappa on the sentence verdicts; then every disagreement.
"""

import json
import random
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

from codegraph.evaluation.dataset import EvalItem
from codegraph.evaluation.judge import (
    KeyPoints,
    RepoLines,
    answer_sentences,
    score_correctness,
)

CHECK_DIR = "check-v1"
SEED = 8_3
PER_CATEGORY = 3
CATEGORIES = ("lookup", "explanation", "structural", "multi_hop")
POINT_VERDICTS = ("covered", "missing", "contradicted")
SENTENCE_VERDICTS = ("supported", "partly", "unsupported")


@dataclass(frozen=True)
class CheckItem:
    label: str  # A01 ...
    run: str  # the run file's name, such as agent-v2-dev
    question_id: str
    half: str  # tune or held
    faithfulness: bool  # whether the grader grades its sentences


def check_dir(dataset_root: Path) -> Path:
    return dataset_root / "judge" / CHECK_DIR


# --- choosing the answers ---------------------------------------------------------------------


def select_items(
    runs: Mapping[str, Mapping[str, Any]], items: Mapping[str, EvalItem], *, seed: int = SEED
) -> list[CheckItem]:
    """Three questions per category that every run answered without refusing, both (all)
    answers of each, halves by question, labels in a shuffled order."""
    names = sorted(runs)
    by_run = {n: {q["id"]: q for q in runs[n]["questions"]} for n in names}
    common = set.intersection(*(set(b) for b in by_run.values()))
    eligible = sorted(
        qid for qid in common if all(by_run[n][qid]["answer"]["status"] != "refused" for n in names)
    )
    rng = random.Random(seed)
    chosen: list[str] = []
    for category in CATEGORIES:
        pool = [qid for qid in eligible if items[qid].category == category]
        rng.shuffle(pool)
        if len(pool) < PER_CATEGORY:
            raise ValueError(f"only {len(pool)} {category} questions can be checked")
        chosen.extend(pool[:PER_CATEGORY])
    drafts = []
    for position, qid in enumerate(chosen):
        half = "tune" if position % 2 == 0 else "held"
        graded = names[position % len(names)]  # faithfulness on one answer, alternating runs
        drafts.extend((n, qid, half, n == graded) for n in names)
    rng.shuffle(drafts)
    return [
        CheckItem(f"A{i:02d}", run, qid, half, faith)
        for i, (run, qid, half, faith) in enumerate(drafts, start=1)
    ]


# --- the packet and the sheet -----------------------------------------------------------------

INSTRUCTIONS = """\
# Grading sheet for the answer judge (Stage 8.3). Read packet.md beside it; do not open key.json
# or the run files' "judge" fields until you have finished.
#
# For each answer:
#   correctness.points: one verdict per key point K0, K1, ... as listed in the packet
#     covered      the answer states it, in any wording (more specific still counts)
#     missing      it does not (saying it could not be found counts as missing)
#     contradicted it states something incompatible with it
#   correctness.errors: other claims the reference directly contradicts, as short texts.
#     A claim the reference does not mention is not an error, nor is something the answer
#     mentions only to say it does not apply. Ignore style, length and citations.
#   faithfulness (only where the packet asks): for each sentence S0, S1, ...
#     claim: true if it states something about FastAPI's code, tests or docs
#     verdict: supported (its own cited lines, or for an uncited sentence all the answer's
#       cited lines, show everything it states), partly (some of it), unsupported (none)
#     Judge only against the cited lines shown, not your knowledge of FastAPI.
#   notes: anything worth saying (optional).
"""


def _excerpt_block(ref: str, excerpt: str) -> str:
    return f"<details><summary><code>{ref}</code></summary>\n\n```\n{excerpt}\n```\n</details>"


def build_packet(
    check: Sequence[CheckItem],
    runs: Mapping[str, Mapping[str, Any]],
    items: Mapping[str, EvalItem],
    points: Mapping[str, KeyPoints],
    repo: RepoLines,
) -> tuple[str, dict[str, Any]]:
    """The packet's Markdown and the blank sheet."""
    by_run = {n: {q["id"]: q for q in r["questions"]} for n, r in runs.items()}
    parts = [
        "# Judge check: answers to grade (Stage 8.3)",
        "",
        "Fill in `sheet.yaml` (its header has the rubric). Answers are in a shuffled order; "
        "two answers to the same question come from different runs. The key points are the "
        "judge's, taken from the reference answer and reviewed.",
    ]
    sheet: dict[str, Any] = {}
    for c in sorted(check, key=lambda c: c.label):
        item, kp = items[c.question_id], points[c.question_id]
        answer = by_run[c.run][c.question_id]["answer"]["answer"]
        parts += [
            "",
            "---",
            "",
            f"## {c.label} · {item.category}",
            "",
            f"**Question.** {item.question}",
            "",
            f"**Reference answer.** {item.reference_answer}",
            "",
            "**Key points.**",
            "",
            *[f"- K{i} ({p.role}): {p.text}" for i, p in enumerate(kp.points)],
            "",
            "**Answer.**",
            "",
            *[f"> {line}" if line else ">" for line in answer.splitlines()],
        ]
        entry: dict[str, Any] = {
            "correctness": {"points": {f"K{i}": None for i in range(len(kp.points))}, "errors": []},
        }
        if c.faithfulness:
            evidence = answer_sentences(answer, repo)
            parts += ["", "**Faithfulness: grade each sentence.**", ""]
            for i, s in enumerate(evidence.sentences):
                cites = ", ".join(f"c{j}" for j in s.citations) or "no citation of its own"
                parts.append(f"- **S{i}** ({cites}): {s.text}")
            if evidence.absences:
                parts.append(f"- (not graded, states an absence) {evidence.absences[0]}")
            parts += ["", "Cited lines:", ""]
            parts += [
                f"c{j} {_excerpt_block(cited.ref, cited.excerpt)}"
                for j, cited in enumerate(evidence.cited)
            ]
            entry["faithfulness"] = {
                f"S{i}": {"claim": None, "verdict": None} for i in range(len(evidence.sentences))
            }
        entry["notes"] = ""
        sheet[c.label] = entry
    return "\n".join(parts) + "\n", sheet


def write_check(
    directory: Path, check: Sequence[CheckItem], packet: str, sheet: Mapping[str, Any]
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "packet.md").write_text(packet, encoding="utf-8")
    text = yaml.safe_dump(dict(sheet), sort_keys=False, allow_unicode=True, width=100)
    (directory / "sheet.yaml").write_text(INSTRUCTIONS + text, encoding="utf-8")
    key = {"seed": SEED, "items": [asdict(c) for c in check]}
    (directory / "key.json").write_text(json.dumps(key, indent=1) + "\n", encoding="utf-8")


def read_key(directory: Path) -> list[CheckItem]:
    raw = json.loads((directory / "key.json").read_text(encoding="utf-8"))
    return [CheckItem(**c) for c in raw["items"]]


def read_sheet(directory: Path) -> dict[str, Any]:
    return yaml.safe_load((directory / "sheet.yaml").read_text(encoding="utf-8")) or {}


def sheet_problems(
    sheet: Mapping[str, Any],
    check: Sequence[CheckItem],
    points: Mapping[str, KeyPoints] | None = None,
) -> tuple[list[str], list[str]]:
    """(problems, warnings): blanks, values outside the rubric and missing essential points
    stop the comparison; a missing supporting point is a warning, and that point is left out
    (it does not change the correctness score)."""
    problems: list[str] = []
    warnings: list[str] = []
    for c in check:
        entry = sheet.get(c.label)
        if entry is None:
            problems.append(f"{c.label}: missing")
            continue
        graded = entry["correctness"]["points"] or {}
        for kid, v in graded.items():
            if v not in POINT_VERDICTS:
                problems.append(f"{c.label} {kid}: {v!r} is not one of {POINT_VERDICTS}")
        if points is not None:
            for i, point in enumerate(points[c.question_id].points):
                if f"K{i}" not in graded:
                    message = f"{c.label} K{i}: not in the sheet ({point.role} point)"
                    (problems if point.role == "essential" else warnings).append(message)
        for sid, s in (entry.get("faithfulness") or {}).items():
            if s.get("claim") not in (True, False):
                problems.append(f"{c.label} {sid}: claim must be true or false")
            elif s["claim"] and s.get("verdict") not in SENTENCE_VERDICTS:
                problems.append(f"{c.label} {sid}: {s.get('verdict')!r} not in {SENTENCE_VERDICTS}")
    return problems, warnings


# --- agreement --------------------------------------------------------------------------------


def cohen_kappa(a: Sequence[str], b: Sequence[str]) -> float | None:
    """Cohen's kappa for two raters' labels on the same items; None when it is undefined
    (no items, or both raters used one and the same label throughout)."""
    if len(a) != len(b):
        raise ValueError("the raters labelled different numbers of items")
    n = len(a)
    if n == 0:
        return None
    observed = sum(x == y for x, y in zip(a, b, strict=True)) / n
    ca, cb = Counter(a), Counter(b)
    expected = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    if expected == 1.0:
        return None
    return (observed - expected) / (1 - expected)


def _agreement(pairs: Sequence[tuple[str, str]]) -> dict[str, Any]:
    if not pairs:
        return {"n": 0, "agree": None, "kappa": None}
    a, b = [p[0] for p in pairs], [p[1] for p in pairs]
    return {
        "n": len(pairs),
        "agree": sum(x == y for x, y in pairs) / len(pairs),
        "kappa": cohen_kappa(a, b),
        "confusion": dict(Counter(f"{x}->{y}" for x, y in pairs if x != y)),
    }


def compare_check(
    check: Sequence[CheckItem],
    sheet: Mapping[str, Any],
    runs: Mapping[str, Mapping[str, Any]],
    points: Mapping[str, KeyPoints],
) -> dict[str, Any]:
    """Human (first) against judge (second), per half and overall."""
    by_run = {n: {q["id"]: q for q in r["questions"]} for n, r in runs.items()}
    rows = []
    for c in check:
        human = sheet[c.label]
        judged = by_run[c.run][c.question_id].get("judge") or {}
        kp = points[c.question_id].points
        jc = judged.get("correctness")
        if jc is None:
            raise ValueError(f"{c.label}: {c.run} {c.question_id} has not been judged")
        graded = human["correctness"]["points"]
        kept = [i for i in range(len(kp)) if f"K{i}" in graded]  # a missing point is left out
        h_points = [graded[f"K{i}"] for i in kept]
        j_points = [jc["points"][i]["verdict"] for i in kept]
        h_errors = list(human["correctness"].get("errors") or [])
        h_score = score_correctness([kp[i] for i in kept], h_points, h_errors)
        row: dict[str, Any] = {
            "label": c.label,
            "run": c.run,
            "question": c.question_id,
            "half": c.half,
            "points": list(zip(h_points, j_points, strict=True)),
            "point_ids": [f"K{i}" for i in kept],
            "ungraded": [f"K{i}" for i in range(len(kp)) if i not in kept],
            "label_pair": (h_score["label"], jc["label"]),
            "score_pair": (h_score["score"], jc["score"]),
            "errors": (h_errors, list(jc.get("errors") or [])),
            "sentences": [],
            "notes": human.get("notes") or "",
        }
        hf = human.get("faithfulness")
        jf = judged.get("faithfulness")
        if hf is not None and jf is not None:
            for i, js in enumerate(jf["sentences"]):
                hs = hf.get(f"S{i}")
                if hs is None:
                    raise ValueError(f"{c.label}: the sheet has no S{i}; regenerate the packet")
                h_v = hs["verdict"] if hs["claim"] else "no claim"
                j_v = js["verdict"] if js["claim"] else "no claim"
                row["sentences"].append(
                    {"index": i, "text": js["text"], "pair": (h_v, j_v), "reason": js["reason"]}
                )
        rows.append(row)

    def summary(subset: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        scores = [r["score_pair"] for r in subset]
        return {
            "answers": len(subset),
            "points": _agreement([p for r in subset for p in r["points"]]),
            "labels": _agreement([r["label_pair"] for r in subset]),
            "correctness_mae": sum(abs(h - j) for h, j in scores) / len(scores) if scores else None,
            "sentences": _agreement([s["pair"] for r in subset for s in r["sentences"]]),
        }

    return {
        "halves": {
            name: summary([r for r in rows if name == "all" or r["half"] == name])
            for name in ("tune", "held", "all")
        },
        "rows": rows,
    }


def repeatability(
    check: Sequence[CheckItem],
    runs: Mapping[str, Mapping[str, Any]],
    items: Mapping[str, EvalItem],
    points: Mapping[str, KeyPoints],
    judge: Any,
    repo: RepoLines,
) -> dict[str, Any]:
    """The judge against itself: the check's answers judged again (pass a judge without a
    cache) and compared with the verdicts in the run files. Writes nothing."""
    from codegraph.evaluation.judge import judge_record

    by_run = {n: {q["id"]: q for q in r["questions"]} for n, r in runs.items()}
    point_pairs, label_pairs, sentence_pairs = [], [], []
    for c in check:
        record = by_run[c.run][c.question_id]
        first = record.get("judge") or {}
        again = judge_record(record, items[c.question_id], points[c.question_id], judge, repo)
        fc, ac = first.get("correctness"), again["correctness"]
        if fc and ac:
            point_pairs += [
                (x["verdict"], y["verdict"])
                for x, y in zip(fc["points"], ac["points"], strict=True)
            ]
            label_pairs.append((fc["label"], ac["label"]))
        ff, af = first.get("faithfulness"), again["faithfulness"]
        if c.faithfulness and ff and af:
            for x, y in zip(ff["sentences"], af["sentences"], strict=True):
                sentence_pairs.append(
                    (
                        x["verdict"] if x["claim"] else "no claim",
                        y["verdict"] if y["claim"] else "no claim",
                    )
                )
    return {
        "points": _agreement(point_pairs),
        "labels": _agreement(label_pairs),
        "sentences": _agreement(sentence_pairs),
    }


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{100 * value:.1f}"


def _k(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f}"


def format_check(report: Mapping[str, Any], judge_version: str) -> str:
    out = [
        f"Judge ({judge_version}) against hand grades: agreement % and Cohen's kappa",
        "",
        "| Half | Answers | Key points (n, agree, kappa) | Label (agree, kappa) | "
        "Correctness MAE | Sentences (n, agree, kappa) |",
        "|---|---|---|---|---|---|",
    ]
    for name, s in report["halves"].items():
        p, lab, sen = s["points"], s["labels"], s["sentences"]
        out.append(
            f"| {name} | {s['answers']} | {p['n']}, {_pct(p['agree'])}, {_k(p['kappa'])} | "
            f"{_pct(lab['agree'])}, {_k(lab['kappa'])} | {_num(s['correctness_mae'])} | "
            f"{sen['n']}, {_pct(sen['agree'])}, {_k(sen['kappa'])} |"
        )
    out += ["", "Disagreements (human -> judge):"]
    for r in sorted(report["rows"], key=lambda r: (r["half"], r["label"])):
        lines = []
        for kid, (h, j) in zip(r["point_ids"], r["points"], strict=True):
            if h != j:
                lines.append(f"    {kid}: {h} -> {j}")
        if r["ungraded"]:
            lines.append(f"    not graded (left out): {', '.join(r['ungraded'])}")
        if r["label_pair"][0] != r["label_pair"][1]:
            lines.append(f"    label: {r['label_pair'][0]} -> {r['label_pair'][1]}")
        if bool(r["errors"][0]) != bool(r["errors"][1]):  # one side found an error
            lines.append(f"    errors: {r['errors'][0]} -> {r['errors'][1]}")
        for s in r["sentences"]:
            if s["pair"][0] != s["pair"][1]:
                lines.append(
                    f"    S{s['index']}: {s['pair'][0]} -> {s['pair'][1]} ({s['reason'] or '-'})"
                    f" | {s['text'][:100]}"
                )
        if lines:
            out.append(f"  {r['label']} ({r['half']}, {r['question']}, {r['run']})")
            out += lines
            if r["notes"]:
                out.append(f"    notes: {r['notes']}")
    return "\n".join(out)


def _num(value: float | None) -> str:
    return "-" if value is None else f"{value:.3f}"
