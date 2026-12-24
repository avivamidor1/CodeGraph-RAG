"""The cases retrieval-v2 starts from (Eval 2): written from the committed baseline, free.

    uv run python scripts/retrieval_v2_cases.py

Writes ``docs/retrieval-v2-cases.md``: the release-v2 cases that were never fully correct in the
three baseline runs, those that changed between runs, and every wrong claim Sonnet 5.6 found in
the first run with its proof. It lists; it judges and fixes nothing.
"""

import json
from pathlib import Path
from typing import Any

from codegraph.evaluation import release as rl
from codegraph.evaluation.build import DatasetPaths

ROOT = Path("evals/fastapi-0124309")
RESULTS = ROOT / "release/results"
OUT = Path("docs/retrieval-v2-cases.md")
NAMES = [f"release-v2-baseline-{n}" for n in (1, 2, 3)]

HEAD = """\
# Cases for retrieval-v2

Written by `scripts/retrieval_v2_cases.py` from the three baseline runs of release-v2 (24 December 2026). Nothing here is fixed or explained; it is where to start looking.

**These are release cases. Do not tune on them.** Use them to see what kinds of failure there are, then work on dev questions that fail in the same way. A case that has guided a change no longer tests that change: for the final word, the fresh held-out questions are needed.

**How to read it.** *Evidence* is the share of the essential code that reached the answer model, per run, checked by code: a low number points at the search, 100 at the answer step. A dash means the question has no evidence, because the feature does not exist. *Yes* is fully correct, *wrong* means a wrong claim, as Haiku 5.5 judged it.

**Also known:** the code graph has no edge for a function passed as an argument, so nothing links `FastAPI.__init__` to `request_validation_exception_handler`, which it gives to `setdefault` ([Eval 2](stages/eval-02-honest-scoring.md)).
"""  # noqa: E501


def load(name: str) -> Any:
    return json.loads((RESULTS / name).read_text(encoding="utf-8"))


def main() -> None:
    v1 = DatasetPaths(ROOT)
    points = rl.points_v2(v1)
    asked = {c.id: c for c in rl.read_release(v1, "v2")[0]}
    runs = [{q["case"]: q for q in load(f"{n}.json")["questions"]} for n in NAMES]
    haiku = "judge-v2.1.claude-haiku-5-5"
    marks = [{r["case"]: r for r in load(f"judgments/{n}.{haiku}.json")["cases"]} for n in NAMES]

    def verdict(row: Any) -> str:
        if "metrics" not in row:
            return "unscored"
        said = {"fully correct": "yes", "incomplete": "no", "wrong claim": "wrong"}
        return said[row["label"]]

    def evidence(case: str) -> str:
        found = [r[case]["metrics"].get("pool_recall") for r in runs]
        return " / ".join("-" if v is None else f"{100 * v:.0f}" for v in found)

    def question(case: str) -> str:
        c = asked[case]
        text = c.dialogue.question if c.dialogue else c.item.question
        return f"{text} *(target: {c.item.question})*" if c.dialogue else text

    verdicts = {c: [verdict(m[c]) for m in marks] for c in marks[0]}
    never = [c for c, v in verdicts.items() if "yes" not in v]
    moved = [c for c, v in verdicts.items() if "yes" in v and set(v) - {"yes", "unscored"}]
    out = [HEAD, f"## Never fully correct ({len(never)})", ""]
    for c in never:
        kp = points[asked[c].item.id].points
        lines = []
        for i, p in enumerate(kp):
            if p.role != "essential":
                continue
            seen = [m[c]["marks"]["points"][i]["verdict"] for m in marks if "marks" in m[c]]
            bad = [v for v in seen if v != "stated"]
            if bad:
                kinds = " and ".join(sorted(set(bad)))
                lines.append(f"  - {kinds} in {len(bad)} of {len(seen)}: {p.text}")
        out += [
            f"- **{c}** ({marks[0][c]['category']}; {', '.join(verdicts[c])}; evidence "
            f"{evidence(c)}): {question(c)}",
            *lines,
        ]
    out += ["", f"## Changed between runs ({len(moved)})", ""]
    out += ["| Case | Category | Run 1 | Run 2 | Run 3 | Evidence | Question |", "|---" * 7 + "|"]
    for c in moved:
        text = question(c).replace("|", "\\|")
        cells = " | ".join(verdicts[c])
        out.append(f"| {c} | {marks[0][c]['category']} | {cells} | {evidence(c)} | {text} |")
    sonnet = load(f"judgments/{NAMES[0]}.judge-v2.1.claude-sonnet-5-6.json")["cases"]
    wrong: list[str] = []
    count = 0
    for row in sonnet:
        if "marks" not in row or not row["wrong"]:
            continue
        count += len(row["wrong"])
        known = "" if marks[0][row["case"]].get("wrong") else "; Haiku found none here"
        wrong.append(f"- **{row['case']}** ({row['category']}{known})")
        kp = points[row["id"]].points
        for m in row["marks"]["points"]:
            if m["verdict"] == "contradicted":
                wrong.append(
                    f'  - "{m["quote"]}"\n    - Contradicts the fact: {kp[m["index"]].text}'
                )
        for w in row["marks"]["wrong_claims"]:
            proof = " ".join(w["evidence"].split())
            wrong.append(f'  - "{w["quote"]}"\n    - {w["why"]}\n    - Proof: `{proof}`')
    out += [
        "",
        f"## Wrong claims Sonnet 5.6 found in run 1 ({count})",
        "",
        "As Sonnet gave them. Code checked that each quote is in the answer and each proof in the "
        "reference or the code, not that the reasoning is right.",
        "",
        *wrong,
    ]
    OUT.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"Wrote {OUT}: {len(never)} never, {len(moved)} changed, {count} wrong claims")


if __name__ == "__main__":
    main()
