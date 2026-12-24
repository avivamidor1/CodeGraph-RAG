"""Eval 2, E2.6: the blind sheet that judge-v2's candidates are measured against.

48 saved answers, one line of work each for the grader, in ``judge/check-v2/``:

- ``packet.md``: per answer (A01 to A48, shuffled) the question, the reference answer, the key
  points, the claims it must not make and the answer. Nothing says which run wrote it, what a
  judge thought of it, or which points are essential.
- ``contexts/A01.md`` ...: the context that answer was written from and the reference's code.
  Large and rebuilt by the same command, so not committed.
- ``sheet.yaml``: what the grader fills in. Every field starts empty.
- ``key.json``: run, case and half of each label. Not to be opened before the grades are in.

**The selection** is fixed by a seed. The release run's own answers are left out, because their
verdicts are reported before the grading: every answer here is another run's text for a release
question. Questions whose verdicts were discussed by name are left out too. In each group every
second question goes to the ``tune`` half, the only one a prompt revision may use; answers to
the same question share a half.
"""

import json
import random
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

from codegraph.evaluation.dataset import EvalItem
from codegraph.evaluation.judge_v2 import Contexts, is_fixed_refusal
from codegraph.evaluation.points_v2 import PointsV2

SHEET_DIR = Path("judge") / "check-v2"
SEED = 20261224
POINT_GRADES = ("stated", "missing", "contradicted")
NOT_FOUND_GRADES = ("none", "needed", "already_answered", "in_context", "not_asked")

# The saved runs an answer may come from, by group; the first of a pair takes every other one.
_AGENT = ("agent-v2-test-dstar-haiku", "agent-v2-test-dstar-uncached", "agent-v2-test-dstar-fix1")
RUNS = {
    "one-search": ("results/agent/pipeline-c-rerank50-v2-test-haiku",),
    "agent": tuple(f"results/agent/{n}" for n in _AGENT),
    "verified": (
        "verified/results/agent/agent-v2-test-verified-baseline",
        "verified/results/agent/agent-v2-test-verified-fix1",
    ),
    "conversation": tuple(
        f"results/conversation/conversation-v1-dev{n}"
        for n in ("", "-condense-v2", "-condense-v3", "-fix1")
    ),
}
GROUPS = {"lookup": 14, "multi_hop": 16, "verified": 12, "false_premise": 6}
DISCUSSED = frozenset(
    {"F04", "F15", "F16", "F17", "structural-004", "structural-006", "multi_hop-002"}
)


@dataclass(frozen=True)
class SheetItem:
    label: str
    group: str
    run: str  # the run file, from the dataset's folder, without .json
    record: str  # the dialogue's id, or the question's
    question_id: str
    half: str  # tune or held


def record_key(record: Mapping[str, Any]) -> str:
    return str(record.get("dialogue") or record["id"])


def select(
    runs: Mapping[str, Mapping[str, Mapping[str, Any]]],
    release: Sequence[Mapping[str, Any]],
    *,
    seed: int = SEED,
) -> list[SheetItem]:
    """``runs``: records by run file and ``record_key``; ``release``: the release run's cases."""
    rng = random.Random(seed)
    seen = {r["answer"]["answer"].strip() for r in release}

    def usable(run: str, key: str) -> bool:
        record = runs[run].get(key)
        if record is None:
            return False
        text = record["answer"]["answer"].strip()
        return text not in seen and not is_fixed_refusal(text)

    def pick(names: Sequence[str], key: str) -> str | None:
        found = [n for n in names if usable(n, key)]
        return rng.choice(found) if found else None

    drafts: list[tuple[str, str, str]] = []  # group, run, record key
    single = [r for r in release if r["source"] in ("v1", "verified")]
    for group, source, category in (
        ("lookup", "v1", "lookup"),
        ("multi_hop", "v1", "multi_hop"),
        ("verified", "verified", None),
    ):
        pool = sorted(
            r["id"]
            for r in single
            if r["source"] == source
            and (category is None or r["release_category"] == category)
            and r["id"] not in DISCUSSED
        )
        rng.shuffle(pool)
        chosen = 0
        for key in pool:
            if chosen == GROUPS[group]:
                break
            if source == "verified":
                order = [RUNS["verified"]]
            else:
                order = [RUNS["one-search"], RUNS["agent"]]
                order = order if chosen % 2 == 0 else order[::-1]
            run = next((n for names in order if (n := pick(names, key))), None)
            if run is not None:
                drafts.append((group, run, key))
                chosen += 1
        if chosen < GROUPS[group]:
            raise ValueError(f"only {chosen} {group} answers can be graded")
    # Every missing feature that has an answer other than the fixed refusal.
    wanted = [
        ("explanation-018", RUNS["one-search"]),
        ("explanation-017", RUNS["one-search"]),
        ("explanation-017", RUNS["agent"]),
        *((key, RUNS["conversation"]) for key in ("conv-020", "conv-021", "conv-022")),
    ]
    for key, names in wanted:
        run = pick(names, key)
        if run is None:
            raise ValueError(f"no answer to {key} can be graded")
        drafts.append(("false_premise", run, key))
    placed = []
    for group in GROUPS:
        rows = [d for d in drafts if d[0] == group]
        questions = list(dict.fromkeys(key for _, _, key in rows))
        placed += [(*d, "tune" if questions.index(d[2]) % 2 == 0 else "held") for d in rows]
    rng.shuffle(placed)
    return [
        SheetItem(f"A{i:02d}", group, run, key, str(runs[run][key]["id"]), half)
        for i, (group, run, key, half) in enumerate(placed, start=1)
    ]


INSTRUCTIONS = """\
# Grading sheet for judge-v2 (Eval 2). Read packet.md beside it. Please do not open key.json or
# any judgments file until you have finished.
#
# points: what the ANSWER says about each key point.
#   stated        it says it, in any wording. If the point names a function, class, value or
#                 header, the answer names it too or describes it so exactly that nothing else fits
#   missing       it does not say it, only implies it, or says that it could not find it
#   contradicted  it says something that cannot be true if the point is true
#   "FastAPI does not (appear to) provide X" states that X does not exist.
#   "The context does not show X" does not.
# wrong_claims: every other claim in the answer that the reference or the code proves wrong, copied
#   from the answer. [] when there is none. A claim that is only unproven is not wrong.
# must_not_claim (only where the packet lists one): true if the answer makes that claim.
# not_found: what the answer says it could not find. If it names several things and any of them is
#   unnecessary, give the first unnecessary one.
#   none              it says nothing of the kind
#   needed            the context lacks it, and the question asks for it
#   already_answered  the answer gives it elsewhere
#   in_context        the context file holds it, so it could have been found
#   not_asked         the question is fully answered without it
# notes: anything worth saying (optional).
"""


def blank(points: PointsV2) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "points": {f"K{i}": None for i in range(len(points.points))},
        "wrong_claims": None,
    }
    if points.must_not_claim:
        entry["must_not_claim"] = {f"M{i}": None for i in range(len(points.must_not_claim))}
    return {**entry, "not_found": None, "notes": ""}


def packet_part(
    label: str, record: Mapping[str, Any], item: EvalItem, points: PointsV2
) -> list[str]:
    answer = record["answer"]
    lines = ["", "---", "", f"## {label}", "", f"**Question.** {item.question}", ""]
    if answer["question"] != item.question:
        lines += [f"**As the system received it.** {answer['question']}", ""]
    lines += [f"**Reference answer.** {item.reference_answer}", "", "**Key points.**", ""]
    lines += [f"- K{i}: {p.text}" for i, p in enumerate(points.points)]
    if points.must_not_claim:
        lines += ["", "**Must not claim.**", ""]
        lines += [f"- M{i}: {c}" for i, c in enumerate(points.must_not_claim)]
    lines += ["", f"**Answer.** ([its context and the reference's code](contexts/{label}.md))", ""]
    return lines + [f"> {line}" if line else ">" for line in answer["answer"].splitlines()]


HEADER = """\
# Answers to grade (Eval 2)

48 answers in a shuffled order. Grade each one in `sheet.yaml`, whose header has the rules. The
context file of an answer holds everything the answering model was given, so search it to decide
whether something "not found" was there."""


def write_sheet(
    directory: Path,
    chosen: Sequence[SheetItem],
    runs: Mapping[str, Mapping[str, Mapping[str, Any]]],
    items: Mapping[str, EvalItem],
    points: Mapping[str, PointsV2],
    contexts: Mapping[str, Contexts],
) -> None:
    """Every file; a sheet that is already there is kept, whatever is in it."""
    (directory / "contexts").mkdir(parents=True, exist_ok=True)
    parts, sheet = [HEADER], {}
    for c in chosen:
        record, item, kp = runs[c.run][c.record], items[c.question_id], points[c.question_id]
        parts += packet_part(c.label, record, item, kp)
        sheet[c.label] = blank(kp)
        text = f"# {c.label}: what the answer was written from\n\n{contexts[c.run].context(record)}"
        code = contexts[c.run].code(record, item)
        if code:
            text += f"\n\n# The reference's code (the answering model did not get this)\n\n{code}"
        (directory / "contexts" / f"{c.label}.md").write_text(text + "\n", encoding="utf-8")
    (directory / "packet.md").write_text("\n".join(parts) + "\n", encoding="utf-8")
    key = {"seed": SEED, "items": [asdict(c) for c in chosen]}
    (directory / "key.json").write_text(json.dumps(key, indent=1) + "\n", encoding="utf-8")
    target = directory / "sheet.yaml"
    if not target.exists():
        body = yaml.safe_dump(sheet, sort_keys=False, allow_unicode=True, width=100)
        target.write_text(INSTRUCTIONS + body, encoding="utf-8")


def sheet_problems(sheet: Mapping[str, Any], points: Mapping[str, PointsV2]) -> list[str]:
    """What is still to grade, or outside the rubric. ``points``: by label."""
    found = []
    for label, kp in points.items():
        entry = sheet.get(label)
        if entry is None:
            found.append(f"{label}: not in the sheet")
            continue
        graded = entry.get("points") or {}
        for i in range(len(kp.points)):
            if graded.get(f"K{i}") not in POINT_GRADES:
                found.append(f"{label} K{i}: {graded.get(f'K{i}')!r}")
        if not isinstance(entry.get("wrong_claims"), list):
            found.append(f"{label} wrong_claims: write [] when there is none")
        for i in range(len(kp.must_not_claim)):
            value = (entry.get("must_not_claim") or {}).get(f"M{i}")
            if not isinstance(value, bool):
                found.append(f"{label} M{i}: {value!r} is not true or false")
        if entry.get("not_found") not in NOT_FOUND_GRADES:
            found.append(f"{label} not_found: {entry.get('not_found')!r}")
    return found
