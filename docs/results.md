# Results

Every number here comes from a run file committed in [evals/](../evals/) or from the stage file named with it. All are for FastAPI 0.165.2 (commit `0124309`).

**The live site answers from a newer version.** It follows FastAPI's releases and served 0.168.4 (commit `2d6a884`) on 24 December 2026. No score here was measured on that version. For 15 of the 78 release cases, code or docs that prove the answer have changed since 0.165.2 (`codegraph eval release-drift`), and nobody has checked whether their reference answers still hold there.

**How to read them.** Scores are percentages. "Clear" means the 95% interval (paired bootstrap over the same questions) excludes zero. Running the same setup twice moves a question's correctness by 7.2 points on average, so differences of a few points on 20 questions mean little.

## In short
- **On 50 held-out questions the agent scores 91.6 for correctness, against 84.9 for one search** with the same answer model: +6.7 [+0.9, +13.6].
- **The gain is largest on multi-hop questions:** 78.6 against 68.1, +10.6 [+2.8, +20.0].
- **The release test** (78 cases, today's agent) averages 91.1. Of its answers, 59 are fully correct, 15 partly correct and 4 incorrect.
- **It costs $5.05 per 1,000 questions, and a typical one takes 8.8 seconds,** measured with nothing cached ([Cost and time](#cost-and-time)).

## The questions

| Set | Size | Written by | Role |
|---|---|---|---|
| v1 dev | 20 | Claude | Tuning |
| v1 test | 50 | Claude | Held out from tuning, used to compare final versions |
| Verified set | 20 | Outside the project | Held out, never edited |
| Conversations | 33 dialogues | Claude, reviewed by the project's owner | Follow-ups, built on dev questions |
| **Release test** | **78 cases** | 43 v1 test, 20 verified, 15 dialogues | What a change to the agent must pass |

Each question names the code that proves its answer, and has a list of facts a right answer must contain. **Correctness** is the share of those facts covered, marked by a judge model (Claude Haiku 5.5). **Evidence** is the share of the needed code the agent found, checked by ordinary code. The [guide](../evals/README.md) has the details.

## The agent against one search
v1 test split, 50 questions, Haiku 5.5 answering both. "One search" is hybrid search with reranking, then the agent's own answer step.

| | One search | The agent | Difference |
|---|---|---|---|
| **Correctness, all** | 84.9 | **91.6** | **+6.7 [+0.9, +13.6]** |
| lookup (14) | 100.0 | 100.0 | 0 |
| explanation (13) | 84.6 | 97.4 | +12.8 [−5.1, +35.9] |
| structural (11) | 84.5 | 88.2 | +3.6 [−5.5, +16.4] |
| multi-hop (12) | 68.1 | 78.6 | **+10.6 [+2.8, +20.0]** |
| Evidence found | 78.9 | 86.5 | +7.6, clear |
| Faithfulness (mean) | 86.2 | 87.4 | |
| Unanswerable questions refused | 0 of 2 | 1 of 2 | |

This is the agent as chosen in Stage 8. A later fix to how it merges results ([Fix 1](stages/fix-01-graph-merge.md)) left correctness unchanged (91.5) and brought more evidence to multi-hop questions: +13.9 [+4.9, +24.3].

## The release test
Run of 2026-12-21, the current agent. CI checks 17 minimums, each set at the measured level minus normal variation.

| | Cases | Measured | Minimum |
|---|---|---|---|
| **Correctness, all** | 78 | **91.1** | 85 |
| Lookup and understanding | 28 | 94.6 | 90 |
| Multi-hop and structural | 33 | 88.5 | 81 |
| Verified set | 20 | 91.7 | 82 |
| Evidence found, multi-hop and structural | | 81.0 | 76 |
| Evidence found, verified set | 20 | 74.5 | 70 |
| Answers whose sentences all passed the agent's own check | | 100 | 95 |
| Self-contained questions left unchanged in a conversation | 6 | 83.3 | 83 |

The agent calls an answer `partial` when it is not sure it found everything. It did so for 49 of 78, which averaged 87.5, against 96.8 for the 26 it called `answered`. It refused 3.

**Where it fails.** Three of the four incorrect answers were to questions that ask for a complete list, such as every caller of a function: they missed or miscounted items. The fourth, on generating OpenAPI 3.0, gave a setting that only changes the version label. It did warn that the schema itself stays the same, so the verdict is a strict one.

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

**Haiku or Sonnet for the answer?** On dev, equally correct (89.2 and 89.4), but Sonnet stays closer to its citations: faithfulness 92.3 against 87.0. It costs about six times as much per question (estimated with nothing cached), so Haiku is the default.

## What was tried
Dev split, 20 questions. The number is the change in correctness against that experiment's own baseline. Only those marked "clear" are larger than the noise.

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
On 22 dev follow-ups, answers score 86.7 in a conversation and 93.0 when the same question is asked alone: a gap of 6.3 [−3.0, +16.3]. **The target was 5 points or less, so it was missed.** Self-contained questions reached the agent unchanged in 10 of 11 cases. Details: [Stage 10](stages/stage-10-serving-ui.md).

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
- **Claude did much of the other checking.** It labeled the graph sample, and Claude models write and judge the answers. In the release test one model, Haiku 5.5, does both. The checks from outside are the verified set, the comparison with FastAPI running, and the owner's own grading.
- **The judge** was compared with the owner's blind grades of 24 dev answers. They agreed on 95.8% of correctness labels (kappa 0.90), but on only 83.2% of single sentences (kappa 0.34). So faithfulness is used only as an average.
- **One codebase.** A test on a second repository was planned and skipped, so nothing shows that these scores carry over.
- **Small categories.** Each has 11 to 14 test questions, and only two test questions are unanswerable.
- **Not measured:** the agent through the API, and the service under load.

## Reproduce it
```bash
uv run codegraph eval gate                          # check the committed release run (free)
uv run codegraph eval retrieval-table --split test  # the search table, from its run files (free)
uv run python scripts/estimate_uncached.py          # what cached runs would cost uncached (free)
uv run codegraph eval release --dry-run             # price a new release run (about $0.42)
```
