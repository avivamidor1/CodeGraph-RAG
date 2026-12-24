# Results

Every number here comes from a run file committed in [evals/](../evals/) or from the stage file named with it. All are for FastAPI 0.165.2 (commit `0124309`).

**The live site answers from a newer version.** It follows FastAPI's releases and served 0.168.4 (commit `2d6a884`) on 24 December 2026. No score here was measured on that version. For 15 of the 78 release cases, code or docs that prove the answer have changed since 0.165.2 (`codegraph eval release-drift`), and nobody has checked whether their reference answers still hold there.

**How to read them.** Scores are percentages, and brackets hold a 95% interval. **The scoring changed in December 2026** ([Eval 2](stages/eval-02-honest-scoring.md)). The release test below uses the new one. Older experiments used the share of needed facts an answer covers, which hid incomplete answers and wrong claims. For those, this page gives only differences between two systems, marked "older scoring". The two scorings are not comparable.

## In short
- **Of the 102 cases of the release test, 65.2% are answered fully correctly** [57, 73] by Haiku's judging, the average of three runs that ranged from 60.4 to 69.6. A stricter judge, Sonnet, finds **59.8%** [50, 70] on the first run.
- **Answers with a wrong claim: 6.9% by Haiku, 16.7% by Sonnet.** Haiku misses many, so the true rate is probably nearer the second.
- **It invented no feature** in 60 answers about things FastAPI does not have.
- **It says "not found" too often:** in 57.9% of answers, about something it had or was not asked for.
- **The agent beats one search** with the same answer model on 50 held-out questions: 75.5% fully correct against 63.3, +12.2 [+2.0, +22.4]. **It also says "not found" without need far more often:** 46.9% of answers against 14.3.
- **It costs $5.05 per 1,000 questions, and a typical one takes 8.8 seconds,** measured with nothing cached ([Cost and time](#cost-and-time)).

## The questions

| Set | Size | Written by | Role |
|---|---|---|---|
| v1 dev | 20 | Claude | Tuning |
| v1 test | 50 | Claude | Held out from tuning, used to compare final versions |
| Verified set | 20 | Outside the project | Held out, never edited |
| Conversations | 33 dialogues | Claude, reviewed by the project's owner | Follow-ups, built on dev questions |
| **Release test, v2** | **102 cases** | 43 v1 test, 20 verified, 25 dialogues, 14 questions about missing features | What the scores above are measured on |

Each question names the code that proves its answer, and has a list of facts a right answer must contain. A judge model marks each fact as stated, missing or contradicted. **Evidence** is the share of the needed code the agent found, checked by ordinary code. The [guide](../evals/README.md) has the details.

## The release test
Three runs on 24 December 2026 of the same agent, with every cache off, judged by Claude Haiku 5.5 with `judge-v2.1`.

- **Fully correct:** every essential fact is stated and nothing in the answer is wrong.
- **Completeness:** the share of all listed facts stated, supporting ones included.
- **Wrong claims:** answers with at least one claim the reference or the code proves wrong. **Likely an undercount:** this judge found 2 of 5 such answers in a graded sample.
- **Unneeded "not found":** answers that say something was not found although they state it, had it in front of them, or were not asked for it.

| | Run 1 | Run 2 | Run 3 | Average | Between runs (sd) |
|---|---|---|---|---|---|
| **Fully correct** | 65.7 | 69.6 | 60.4 | **65.2** [57, 73] | 4.6 |
| **Completeness** | 72.6 | 74.1 | 70.5 | **72.4** [67, 77] | 1.8 |
| **Wrong claims** | 8.8 | 5.9 | 5.9 | **6.9** [3, 11] | 1.8 |
| **Unneeded "not found"** | 61.8 | 56.9 | 55.0 | **57.9** [50, 66] | 3.5 |

| Average of three runs | Cases | Fully correct | Completeness | Wrong claims | Unneeded "not found" |
|---|---|---|---|---|---|
| The 78 cases of the first release test | 78 | 68.2 | 78.4 | 7.3 | 60.7 |
| The 24 new cases | 24 | 55.6 | 52.9 | 5.6 | 48.6 |
| Lookup and understanding | 28 | 83.3 | 79.1 | 2.4 | 57.1 |
| Multi-hop and structural | 33 | 56.1 | 84.7 | 12.2 | 69.3 |
| Conversation | 25 | 62.7 | 65.5 | 9.3 | 48.6 |
| Missing features, dialogues included | 20 | 51.7 | 41.6 | 0.0 | 45.8 |

- **Invented features: none,** in 60 answers about 20 missing features.
- **The answers move a lot from run to run.** 49 of 102 cases were fully correct every time, 21 never, and 32 changed. Only 6 answers were the same text in all three runs.
- **The agent's own label means something:** 84% of the answers it calls `answered` are fully correct, against 55% of those it calls `partial`.
- **The gate catches only large drops.** CI checks a committed run against 17 limits, plus zero invented features. They sit two run-to-run deviations below the average, so a real loss of 10 points in fully correct answers still passes about half the time. To judge a change, compare the same cases before and after: `codegraph eval release-compare`.
- **One answer could not be scored** (structural-015 in run 3): the judge twice gave a quote that is not in the reference.

**Both judges, side by side.** They mark the same answers by the same rules, and must not be averaged.

| | Haiku 5.5, three runs | Haiku 5.5, run 1 | Sonnet 5.6, run 1 |
|---|---|---|---|
| **Fully correct** | **65.2** [57, 73] | 65.7 | **59.8** [50, 70] |
| **Completeness** | 72.4 [67, 77] | 72.6 | 71.7 [66, 77] |
| **Wrong claims** | **6.9** [3, 11] | 8.8 | **16.7** [10, 25] |
| **Unneeded "not found"** | 57.9 [50, 66] | 61.8 | 60.8 [52, 70] |

**Sonnet by category,** run 1 only.

| Run 1, by Sonnet 5.6 | Cases | Fully correct | Completeness | Wrong claims | Unneeded "not found" |
|---|---|---|---|---|---|
| **All** | 102 | **59.8** [50, 70] | **71.7** [66, 77] | **16.7** [10, 25] | **60.8** [52, 70] |
| The 78 cases of the first release test | 78 | 57.7 | 76.6 | 20.5 | 65.4 |
| The 24 new cases | 24 | 66.7 | 55.6 | 4.2 | 45.8 |
| Lookup and understanding | 28 | 78.6 | 78.0 | 10.7 | 67.9 |
| Multi-hop and structural | 33 | 36.4 | 80.9 | 33.3 | 69.7 |
| Conversation | 25 | 64.0 | 68.9 | 12.0 | 52.0 |
| Missing features, dialogues included | 20 | 65.0 | 41.6 | 0.0 | 40.0 |

Sonnet finds a wrong claim in a third of the multi-hop answers, where Haiku finds one in an eighth. Every number: [Haiku's report](../evals/fastapi-0124309/release/results/release-v2-baseline.claude-haiku-5-5.md), [Sonnet's](../evals/fastapi-0124309/release/results/release-v2-baseline.claude-sonnet-5-6.md).

## The agent against one search
v1 test split, 50 questions, Haiku 5.5 answering both. "One search" is hybrid search with reranking, then the agent's own answer step. The answers are Stage 8's, judged again with the new scoring on 2026-12-24 by Haiku. One run each; one question is left out because the judge failed on it. Bold differences are clear of the noise.

| All (49) | One search | The agent | Difference |
|---|---|---|---|
| Fully correct | 63.3 | 75.5 | **+12.2 [+2.0, +22.4]** |
| Completeness | 70.1 | 77.0 | **+6.9 [+0.9, +13.6]** |
| Wrong claims (lower is better) | 2.0 | 6.1 | +4.1 [−4.1, +12.2] |
| Unneeded "not found" (lower is better) | 14.3 | 46.9 | **+32.7 [+16.3, +49.0]** |

| Fully correct, by category | One search | The agent | Difference |
|---|---|---|---|
| lookup (14) | 100.0 | 100.0 | 0 |
| explanation (12) | 75.0 | 100.0 | +25.0 [0, +50.0] |
| structural (11) | 72.7 | 72.7 | 0 [−27.3, +27.3] |
| multi-hop (12) | 0.0 | 25.0 | +25.0 [0, +50.0] |

- **The gain is real but small in questions:** seven became fully correct and one stopped being so.
- **Multi-hop stays hard:** the agent covers more of the needed points (62.5 against 50.4, **+12.1 [+1.5, +22.9]**), but only 3 of 12 answers are fully correct.
- **The cost is new:** the older scoring did not count unneeded "not found" remarks, so it did not show that the agent makes far more of them.
- **Whether the agent makes more wrong claims is open:** 3 answers against 1, and Haiku misses many.

The older scoring gave +6.7 [+0.9, +13.6] in needed facts covered. Every number: [the comparison](../evals/fastapi-0124309/release/results/one-search-comparison.claude-haiku-5-5.md).

It also found more of the evidence, which ordinary code checks: 86.5 against 78.9, clear. A later fix to how the agent merges results ([Fix 1](stages/fix-01-graph-merge.md)) left its answers' score unchanged and brought more evidence to multi-hop questions: +13.9 [+4.9, +24.3].

## Finding the evidence
Recall at 10 on the 48 answerable test questions: the share of the needed evidence in the first ten results.

| Search | All | lookup | explanation | structural | multi-hop | p50 |
|---|---|---|---|---|---|---|
| Words (BM25) | 44.6 | 57.1 | 53.0 | 55.3 | 12.5 | 26 ms |
| A: meaning (voyage-code-4) | 62.1 | 85.7 | 57.6 | 58.8 | 41.7 | 270 ms |
| B: both, merged | 60.9 | 78.6 | 71.2 | 68.2 | 24.3 | 278 ms |
| **C: B, reranked (rerank-3)** | **78.9** | **100.0** | **83.3** | **82.9** | **46.5** | 789 ms |

- **The reranker is what matters:** +18.0 over B [+8.9, +27.4]. Adding word search to meaning did not help by itself (−1.1, not clear).
- **The header in front of each chunk** clearly helps word search (+6.8) and the reranker's ordering (MRR +7.9).
- **The code-aware tokenizer did not beat Qdrant's standard one** (0.5 apart).
- **Hiding tests** lost 19 points on questions that only a test answers.

Details: [Stage 3](stages/stage-03-hybrid-retrieval.md).

## The code graph

| Check | Result |
|---|---|
| A random sample of edges, checked against the source by Claude | 47 of 48 correct |
| The library's base classes against FastAPI running | 124 of 124 agree |
| The library's imports against FastAPI running | 805 of 805 agree |
| Library calls that could not be resolved | 14.3% |

**The graph tools** find 97.7% of the evidence for the 11 structural test questions, against 82.9 for reranked search. This uses tool calls written in advance, so it measures the tools and not the agent's choice of them. Details: [Stage 4](stages/stage-04-code-graph.md), [Stage 5](stages/stage-05-graph-tools.md).

## The decisions
Test split, each model alone:

| | Jev | Claude Haiku 5.5 |
|---|---|---|
| Right route | 86.0 | 84.0 |
| Chunk grades, agreement with labels (kappa) | 0.54 | 0.52 |
| Incomplete context called enough | **8.7** | 23.2 |
| False claims caught / true ones flagged | 97.9 / 4.2 | 100 / 8.5 |
| Time per decision (p50) | **0.2 s** | 2.1 to 4.2 s |
| Cost per 1,000 questions | **$0.41** | $1.89 |

Close on quality, so the faster and cheaper one goes first. Details: [Stage 6](stages/stage-06-decision-layer.md).

## Cost and time
The 50 test questions, one at a time, Haiku answering:

| | $ per 1,000 questions | Median | 95th percentile |
|---|---|---|---|
| One search (3 of 50 searches cached) | 1.82 | 4.6 s | 6.5 s |
| **The agent, nothing cached** | **5.05** | **8.8 s** | **21.2 s** |

- **It depends on the question.** The median is 7.3 s when text search is enough, and 16 to 19 s when the code graph is used. The dearest question cost $0.013.
- **Where the money goes:** writing the answer 36%, text search and reranking 29%, grading 12%, the code graph 11%.
- **Other runs recorded less,** because they reused stored decisions and searches: 8.12's run shows $3.31 and 7.5 s. Compare costs only between runs with the same cache use. [`scripts/estimate_uncached.py`](../scripts/estimate_uncached.py) estimates what the others would cost.

This run (`agent-v2-test-dstar-uncached`, 2026-12-24) was made for cost and time, and its answers were not judged. It found 89.2% of the evidence, in line with the earlier runs.

On the dev questions, the first full agent (Sonnet 5.5 answering, two retries) cost $38.40 per 1,000 and took 13.9 s, also with nothing cached. The current settings are estimated at $4.70 and 10.2 s there.

**Haiku or Sonnet for the answer?** On dev, equally correct (0.2 points apart, older scoring), but Sonnet stays closer to its citations: faithfulness 92.3 against 87.0. It costs about six times as much per question (estimated with nothing cached), so Haiku is the default.

## What was tried
Dev split, 20 questions, older scoring. The number is the change in the share of needed facts covered, against that experiment's own baseline. Only those marked "clear" are larger than the noise.

| Idea | Result |
|---|---|
| No retry, instead of two | −11.0, clear |
| One retry, instead of two | +1.5, and 2.5 s faster. **Kept** |
| Haiku for the decisions | +1.7 (one question), but slower and more expensive |
| Rerank 25 instead of 50 | −10.0, clear |
| Leave out tests when the model says so | −7.8 |
| Weight tests at 0.85 | −13.2, clear |
| Drop chunks graded only partly relevant | −5.6 |
| Less effort for the answer | −3.9 |
| Search both ways when the route is uncertain | No change |

Not tried: local embedding and reranking models, and Opus 5.5 for answers. Details: [Stage 8](stages/stage-08-full-evaluation.md).

## Follow-up questions
On 22 dev follow-ups, answers cover 6.3 points fewer of the needed facts in a conversation than when the same question is asked alone [−3.0, +16.3] (older scoring). **The target was 5 points or less, so it was missed.** Self-contained questions reached the agent unchanged in 10 of 11 cases. Details: [Stage 10](stages/stage-10-serving-ui.md).

## Updating the index
Four FastAPI releases, each compared with a full rebuild, with nothing cached:

| Update | Texts embedded | Share of a full build's tokens | Cost | Time |
|---|---|---|---|---|
| 0.165.2 to 0.166.0 | 1,157 | 13.6% | $0.056 | 26.7 s |
| 0.166.0 to 0.167.0 | 897 | 11.7% | $0.048 | 22.6 s |
| 0.167.0 to 0.168.0 | 719 | 8.6% | $0.036 | 19.7 s |
| 0.168.0 to 0.168.1 | 608 | 7.9% | $0.033 | 16.2 s |
| Full build | 19,431 | 100% | $0.41 | about 105 s |

Every update equalled the rebuild exactly. Details: [Stage 9](stages/stage-09-incremental-indexing.md).

## How far to trust this
- **No person reviewed the 70 v1 questions' reference answers or key facts.** Claude wrote and checked them. An outside review in December 2026 checked the release set's answers and found none wrong.
- **Claude did much of the other checking.** It labeled the graph sample, and Claude models write and judge the answers. In the release test one model, Haiku 5.5, does both; Sonnet 5.6 judged one run as a check. The checks from outside are the verified set, the comparison with FastAPI running, and the owner's own grading.
- **The judge** was compared with 48 answers **graded by Claude with code checks; human review pending**. Haiku agreed on 93.6% of fully-correct verdicts and Sonnet on 91.5%, but Haiku found only 2 of the 5 answers with a wrong claim, and Sonnet 3. The choice of judge is provisional until the owner has graded 12 of them blind.
- **One codebase.** A test on a second repository was planned and skipped, so nothing shows that these scores carry over.
- **Three runs are few.** One run can be 5 points off the average on fully correct answers, and more in a single category.
- **The new questions are not blind.** Claude wrote them after seeing where this system fails, though without looking at its answers to them.
- **Not measured:** the agent through the API, and the service under load.

## Reproduce it
```bash
uv run codegraph eval gate                          # check the committed release run (free)
uv run codegraph eval retrieval-table --split test  # the search table, from its run files (free)
uv run python scripts/estimate_uncached.py          # what cached runs would cost uncached (free)
uv run codegraph eval release-baseline release-v2-baseline-1 release-v2-baseline-2 release-v2-baseline-3 --name release-v2-baseline   # the table above (free)
uv run codegraph eval release --set v2 --no-cache --dry-run             # price a new run
```
