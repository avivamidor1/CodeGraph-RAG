# typical-v1: 90 common developer questions

The project's headline number comes from these questions. **The plan below was committed before the first paid call.**

**The file:** `typical-v1.yaml`, SHA-256 `4154d1a1b7ee132d6cdc191560406443f2ecea8c80b84efc840406669c75650f`. 90 questions about FastAPI 0.165.2 (commit `0124309`): 34 lookup, 22 multi-hop, 22 conversation (each with one earlier question) and 12 about features that do not exist.

**Who wrote it:** a Claude session that did not know this system. A second Claude session checked it, 83 questions by running code and the rest by reading. No person has reviewed it.

**40 of the 90 overlap** with older test or development sets of this project, so the set is not unseen: ty-01, 05, 11, 13, 15, 16, 17, 21, 22, 28, 31, 32, 34, 37, 39, 42, 43, 44, 45, 47, 48, 49, 50, 52, 53, 55, 58, 59, 60, 62, 64, 68, 74, 78, 79, 83, 84, 86, 87, 89. The other 50 are also scored on their own.

## The plan (25 December 2026)
- **The agent:** frozen at `58d3c6e`, Haiku 5.5 answering, as it runs on the live site: without the names of Starlette and Pydantic. Every cache off. **One run.**
- **The judge:** Sonnet 5.6 only, with `judge-v2.1`.
- **The answer score,** its formula unchanged: the essential points an answer states out of all of them, halved if it has a wrong claim, 0 if it invents a feature, averaged over the questions.
- **Reported:** the answer score, answers with no wrong claim found, fully correct, incomplete, unneeded "not found", invented features in the 12 missing-feature questions; by category; and the 50 new questions apart.
- **Whatever the result is, it is published.** No second run, and no change to the agent because of it. A reference that looks wrong is reported with evidence, and scored as it is.
- **Hard cap $2.50.** Priced before: about $2.12 expected ($0.55 for the agent, $1.57 for the judge), $2.49 at worst. The judge's input is counted exactly after the agent has run, and nothing is judged if the worst case could pass the cap.

```bash
uv run python scripts/heldout.py run evals/fastapi-0124309/typical/typical-v1.yaml --tag live --without-names
uv run python scripts/heldout.py judge evals/fastapi-0124309/typical/typical-v1.yaml --tags live --model claude-sonnet-5-6 --cap 2.50
uv run python scripts/heldout.py report evals/fastapi-0124309/typical/typical-v1.yaml --tags live --model claude-sonnet-5-6   # free
```

## The result
Run once on 25 December 2026, as planned; $1.38 ($0.41 for the agent, $0.97 for the judge). The first attempt to judge stopped before any request was sent, because the free token count went over its rate limit; the answers had been committed by then and did not change.

| | All 90 | The 50 new | The 40 overlapping |
|---|---|---|---|
| Answer score | 91.7 | 91.0 | 92.5 |
| No wrong claim found | 87 | 47 | 40 |
| Fully correct | 82 | 45 | 37 |
| Incomplete | 5 | 2 | 3 |
| Unneeded "not found" | 14 | 8 | 6 |
| Invented features | 0 of 12 | 0 of 6 | 0 of 6 |

`results/live.json` holds the answers, `results/judgments.claude-sonnet-5-6.json` the marks. All of it explained: [docs/results.md](../../../docs/results.md#90-common-questions).
