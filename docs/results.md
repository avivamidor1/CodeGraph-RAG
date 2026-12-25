# Results

Every number here comes from a run file committed in [evals/](../evals/) or from the stage file named with it. All are for FastAPI 0.165.2 (commit `0124309`).

**The live site answers from a newer version.** It follows FastAPI's releases and served 0.168.4 (commit `2d6a884`) on 25 December 2026. No score here was measured on that version. For 15 of the 78 cases of the first release test, code or docs that prove the answer have changed since 0.165.2 (`codegraph eval release-drift`), and nobody has checked whether their reference answers still hold there.

**How to read them.** Scores are percentages, and brackets hold a 95% interval. **The scoring changed in December 2026** ([Eval 2](stages/eval-02-honest-scoring.md)). The release test below uses the new one. Older experiments used the share of needed facts an answer covers, which hid incomplete answers and wrong claims. For those, this page gives only differences between two systems, marked "older scoring". The two scorings are not comparable.

## In short
- **The headline, on 90 common developer questions: an average answer score of 92 out of 100, no wrong claim found in 97% of the answers, and no invented feature** in the 12 questions about things FastAPI does not have. Claude Haiku 5.5 answered, and Claude Sonnet 5.6 judged. [The run in full](#90-common-questions).
- **On the 50 of them that no older test set of the project overlaps:** 91 out of 100.
- **A harder test of 102 cases scores lower:** 80 out of 100 by Sonnet and 84 by Haiku, with no wrong claim found in 88% and 95%. [The harder test](#the-harder-test-102-cases).
- **Two goals on the harder test were missed:** 75% fully correct (it is 60.8% by Sonnet, 66.3% by Haiku), and half as many wrong claims.
- **No person has reviewed the grades,** and each of these numbers comes from one run.
- **An earlier version of the agent beat one search** with the same answer model on 50 held-out questions: 75.5% fully correct against 63.3, +12.2 [+2.0, +22.4].
- **A question costs about half a cent.** A typical one took 8.8 seconds, measured on an earlier version with nothing cached ([Cost and time](#cost-and-time)).

## 90 common questions
One run on 25 December 2026 of the final agent, exactly as it runs on the live site, on FastAPI 0.165.2, with nothing cached. **The plan was committed before the run, with the promise to publish whatever came out.** Haiku 5.5 answered and Sonnet 5.6 judged, by the rules explained [below](#the-harder-test-102-cases).

| | All 90 | The 50 new questions |
|---|---|---|
| **Answer score** (out of 100) | **91.7** [86, 97] | **91.0** [82, 98] |
| **No wrong claim found** | **96.7%** (87) | 94.0% (47) |
| **Fully correct** | 91.1% (82) [84, 97] | 90.0% (45) [80, 98] |
| **Incomplete** | 5.6% (5) | 4.0% (2) |
| **Has a wrong claim** | 3.3% (3) [0, 8] | 6.0% (3) [0, 14] |
| **Unneeded "not found"** | 15.6% (14) [9, 23] | 16.0% (8) [6, 26] |
| **Invented features** | 0 of 12 | 0 of 6 |

| By category | Questions | Answer score | No wrong claim found | Fully correct | Incomplete | Unneeded "not found" |
|---|---|---|---|---|---|---|
| Lookup | 34 | 97.1 | 34 | 33 | 1 | 3 |
| Multi-hop | 22 | 95.5 | 22 | 21 | 1 | 8 |
| Conversation | 22 | 93.2 | 20 | 20 | 0 | 1 |
| Missing features | 12 | 66.7 | 11 | 8 | 3 | 2 |

- **The questions:** 34 single facts, 22 that need several pieces, 22 follow-ups and 12 about features that do not exist. A Claude session that did not know this system wrote them, and a second one checked them, mostly by running code. **40 of the 90 overlap with the project's older test and development sets, so this is not an unseen set.**
- **Missing features are the weak spot.** It invented none, but four of the 12 answers did not say clearly that the thing does not exist. Two of those four trace back to the live site not having [the names of Starlette and Pydantic](#the-last-change-to-the-agent): one of them wrongly suggested that a method comes from Starlette.
- **Sonnet misses some wrong claims too:** in a graded sample it found 3 of 5 such answers. So 97% is what the judge found, and not the share of answers that are right.
- **The reference answers behind the 8 answers that were not fully correct** were checked again on FastAPI 0.165.2, and all of them hold.
- **Cost:** $1.38, of which $0.41 for the 90 answers.

The questions, the plan, every answer and every mark: [evals/fastapi-0124309/typical](../evals/fastapi-0124309/typical/README.md).

## The questions

| Set | Size | Written by | Role |
|---|---|---|---|
| v1 dev | 20 | Claude | Tuning |
| v1 test | 50 | Claude | Held out from tuning, used to compare final versions |
| Verified set | 20 | Outside the project | Held out, never edited |
| Conversations | 33 dialogues | Claude, reviewed by the project's owner | Follow-ups, built on dev questions |
| **Common questions** | **90** | A Claude session that did not know this system. 40 overlap with the sets above | The headline. Asked once |
| **Release test, v2** | **102 cases** | 43 v1 test, 20 verified, 25 dialogues, 14 questions about missing features | The harder test, and the one CI checks |
| New questions, December 2026 | 36 | A Claude session that had seen earlier results | One comparison of the old and the new agent. Kept outside this repository |

Each question names the code that proves its answer, and has a list of facts a right answer must contain. A judge model marks each fact as stated, missing or contradicted. **Evidence** is the share of the needed code the agent found, checked by ordinary code. The [guide](../evals/README.md) has the details.

**The 102-case release test is hard on purpose.** 82 of its 102 cases have an answer, and for 40 of those the needed evidence lies in two or more files. 77 of the 102 need at least two separate facts, and 45 need three or more. 20 ask about a feature that does not exist. 15 are follow-ups that make no sense alone.

## The harder test: 102 cases
**After** is one run of the final agent on 25 December 2026. **Before** is the agent of 24 December: three runs for Haiku, and the first of them for Sonnet. Nothing was cached, and the judge's rules are `judge-v2.1` throughout.

The words mean the same in every test on this page:
- **Answer score:** the share of the essential facts stated, halved if the answer has a wrong claim, and 0 if it invents a feature. **A new metric,** added in the last stage. It is not an improvement of the system.
- **Fully correct:** every essential fact is stated and nothing in the answer is wrong.
- **Incomplete:** nothing is wrong, but an essential fact is missing. These two and the next add up to 100.
- **Has a wrong claim:** at least one claim that the reference or the code proves wrong. **Both judges miss some:** in a graded sample Haiku found 2 of 5 such answers, and Sonnet 3.
- **Unneeded "not found":** the answer says something was not found although it states it, had it in front of it, or was not asked for it.
- **Completeness:** the share of all listed facts stated, supporting ones included.

| 102 cases | Haiku, before | Haiku, after | Sonnet, before | Sonnet, after |
|---|---|---|---|---|
| **Answer score** (out of 100) | 79.7 [74, 85] | **83.7** [78, 89] | 76.9 [71, 83] | **79.8** [74, 85] |
| **Fully correct** | 65.2 [57, 73] | **66.3** [57, 75] | 59.8 [50, 70] | **60.8** [51, 70] |
| **Incomplete** | 27.9 [21, 35] | 28.7 [20, 38] | 23.5 [16, 32] | 27.5 [19, 36] |
| **Has a wrong claim** | 6.9 [3, 11] | 5.0 [1, 10] | 16.7 [10, 25] | 11.8 [6, 19] |
| **Unneeded "not found"** | 57.9 [50, 66] | **23.8** [16, 33] | 60.8 [52, 70] | **26.5** [19, 35] |
| **Completeness** | 72.4 [67, 77] | 72.4 [67, 78] | 71.7 [66, 77] | 71.8 [67, 77] |
| **Invented features** (20 questions) | 0 | 0 | 0 | 0 |

**Only the drop in unneeded "not found" is a clear improvement:** −34.0 [−43.8, −24.2] by Haiku and −34.3 [−44.1, −24.5] by Sonnet, on the same cases. The other differences are small enough to be chance. For example, fully correct moved +0.7 [−7.7, +9.0] and +1.0 [−9.8, +10.8].

| After, by category | Cases | Fully correct, Haiku / Sonnet | Wrong claim, Haiku / Sonnet | Unneeded "not found", Haiku / Sonnet |
|---|---|---|---|---|
| Lookup and understanding | 28 | 71.4 / 64.3 | 10.7 / 17.9 | 17.9 / 14.3 |
| Multi-hop and structural | 33 | 59.4 / 48.5 | 6.2 / 21.2 | 34.4 / 39.4 |
| Conversation | 25 | 68.0 / 68.0 | 0.0 / 0.0 | 20.0 / 20.0 |
| Missing features, dialogues included | 20 | 70.0 / 70.0 | 0.0 / 0.0 | 20.0 / 30.0 |

- **Lookup questions scored lower than before:** 71.4 against 83.3 by Haiku, and 64.3 against 78.6 by Sonnet. Neither fall is clear, but both judges point the same way.
- **One answer could not be scored** by Haiku, which twice failed its own checks.
- **The agent's own label means something:** 27 of the 31 answers it calls `answered` are fully correct, against 34 of 61 it calls `partial`.
- **Answers move from run to run.** The three runs before gave 60.4, 65.7 and 69.6 fully correct with nothing changed between them, and there is only one run after.
- **The gate catches only large drops.** CI checks this run against 17 limits, plus zero invented features. A real loss of 10 points still passes about half the time. To judge a change, compare the same cases before and after: `codegraph eval release-compare`.

The two judges mark the same answers by the same rules, and must not be averaged. Every number: [Haiku](../evals/fastapi-0124309/release/results/release-v2-final.claude-haiku-5-5.md) and [Sonnet](../evals/fastapi-0124309/release/results/release-v2-final.claude-sonnet-5-6.md) after, [Haiku](../evals/fastapi-0124309/release/results/release-v2-baseline.claude-haiku-5-5.md) and [Sonnet](../evals/fastapi-0124309/release/results/release-v2-baseline.claude-sonnet-5-6.md) before.

## The last change to the agent
December 2026, the project's last stage. The [full record](stages/retrieval-v2.md) has every experiment.

**The problem.** The agent was careful in the wrong way. In more than half of its answers it said it "did not find" something that it had, or that nobody had asked about. A third of its answers also missed a needed fact or got one wrong.

**The diagnosis.** We traced each of the 106 failing answers of three test runs to the first step that went wrong.
- **Half of them failed in the writing, not in the search.** In 53 of the 106 the first fault was in the text: it left something out, stated a rule too broadly, or hedged.
- **An instruction caused most of the "not found" remarks.** When the search doubted itself, the writing step was ordered to end with one, needed or not. 169 of the 176 unneeded remarks came from there.
- **Missing features were described as gaps.** Asked about an option that does not exist, the agent wrote "the context does not show it", with the complete list of options in front of it. That was 25 of the 106.

**What we changed.**
- **R1: say "not found" only for a real gap.** The order is gone. The agent now adds the remark only when part of the question is still unanswered.
- **R2: say plainly when something does not exist.** Before the answer is written, code looks up every code name in the question in the code graph. The answer can then say "FastAPI has no such option" as a fact. We checked the lookup on 15,200 real FastAPI names, and it denied none of them.

**The model experiment.** The same questions were answered by the agent with R1 only, with R1 and R2, and with R1, R2 and Claude Sonnet 5.6 as the writer. Claude checked the wrong claims against the code without seeing which agent wrote what.
- **R2 helped:** fully correct answers rose from 60 to 78% on these deliberately hard questions, mostly on missing features. Wrong claims did not change: 9 of 60 answers each.
- **Sonnet:** no wrong claim in 30 answers. It was not shown to be more often fully correct.
- **We stayed with Haiku.** With Sonnet a question costs about ten times as much, and a user's budget on the live site would last about 6 questions instead of 60. The choice can be changed with one setting.

**What improved, and what did not.** Unneeded "not found" remarks fell by more than half, by both judges. Fully correct answers and wrong claims did not clearly change. Two of the four goals were met: no invented features, and "not found" at 25% or less (by Haiku; Sonnet says 26.5%). Two were missed: 75% fully correct, and half as many wrong claims.

**A check on 36 new questions:** 34 fully correct, against 29 for the old agent. That is a good sign and not a proof: one run, judged by Haiku only, and written by a Claude session that had seen earlier results.

**Why we stopped.** The new agent was not worse anywhere we could show, and clearly better in one way. The other planned fixes (R3 to R9) would each have needed their own paid test, with gains too small to measure reliably on 102 questions. They are listed as possible future work.

**One thing the live site does not have.** The lookup can also use a file with the names that Starlette and Pydantic define. The 102-case test used it. The live site does not have it, and the 90 common questions were run without it. Without the file, an invented method on the app is no longer ruled out: the answer says that it "may come from" Starlette. Nothing about FastAPI's own names changes. The lookup's result differs for 3 of the 102 questions, for none of the 36, and for 4 of the 90 common ones. **It cost two answers there:** two missing features that the file would have ruled out were not.

**Chunking, embeddings, search and the code graph did not change.** Neither did choosing a search, grading what it finds, or follow-up questions. The live index needs no rebuild. The lookup only reads the code graph.

| Production file | What it does | What changed | Why |
|---|---|---|---|
| [`agent/prompts.py`](../src/codegraph/agent/prompts.py) | The instructions for the writing step, and the refusal texts | "Not found" only for a real gap; a missing feature is stated as a fact; a refusal no longer denies a name that may come from another library | R1, R2 |
| [`agent/answer.py`](../src/codegraph/agent/answer.py) | Writes the answer | Runs the name lookup first, gives its result to the model, and takes the hidden list of gaps out of the reply | R1, R2 |
| [`agent/gaps.py`](../src/codegraph/agent/gaps.py) (new) | Reads the list of gaps that the model returns | New. The list is saved with the run and never shown | R1 |
| [`graph/names.py`](../src/codegraph/graph/names.py) (new) | Looks up the question's code names in the code graph, with no AI model | New | R2 |
| [`graph/dependencies.py`](../src/codegraph/graph/dependencies.py) (new) | Reads the names that Starlette and Pydantic define | New. **Not active on the live site,** which has no such file | R2 |
| [`agent/grounding.py`](../src/codegraph/agent/grounding.py) | Checks each sentence of the answer | Accepts the lookup's result as evidence | Otherwise it would reject "FastAPI has no ..." |
| [`agent/graph.py`](../src/codegraph/agent/graph.py) | Connects the agent's steps | Passes the lookup to the writing step, with a switch to turn it off | R2 |
| [`agent/models.py`](../src/codegraph/agent/models.py) | The shapes of the agent's data | Fields for the gaps and the lookup. The API does not return them | R1, R2 |
| [`graph/tools.py`](../src/codegraph/graph/tools.py) | Loads the code graph for the agent | Also loads the names file, when there is one | R2 |
| [`graph/context.py`](../src/codegraph/graph/context.py) | Gives access to the code pieces | Can list all of them | The lookup needs it |
| [`config/settings.py`](../src/codegraph/config/settings.py), [`.env.example`](../.env.example) | Settings | `AGENT_NAME_LOOKUP`, `TARGET_DEPENDENCIES` | R2 |
| [`cli.py`](../src/codegraph/cli.py) | The command line | `codegraph graph dependencies` builds the names file | R2 |
| [`api/examples.py`](../src/codegraph/api/examples.py), `api/examples.json` | The examples on the landing page | Six unedited answers of the final run | The old ones were an earlier agent's |
| [`landing.py`](../ui/src/codegraph_ui/landing.py) (UI) | The landing page | Calls them "Selected examples" and gives the final run's share | So nobody takes them for the norm |

Not in the table: tests, evaluation code and data (`evaluation/`, `evals/`, `scripts/`), and documents.

## The agent against one search
v1 test split, 50 questions, Haiku 5.5 answering both. **The agent here is an earlier version,** from before the last change. "One search" is hybrid search with reranking, then the agent's own answer step. The answers are Stage 8's, judged again with the new scoring on 2026-12-24 by Haiku. One run each; one question is left out because the judge failed on it. Bold differences are clear of the noise.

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
The 50 test questions, one at a time, Haiku answering. **Measured before the last change.** The final agent's run of the 102-case test cost the same: $5.05 per 1,000 single questions. Its times are not comparable, because it ran four questions at once.

| | $ per 1,000 questions | Median | 95th percentile |
|---|---|---|---|
| One search (3 of 50 searches cached) | 1.82 | 4.6 s | 6.5 s |
| **The agent, nothing cached** | **5.05** | **8.8 s** | **21.2 s** |

- **It depends on the question.** The median is 7.3 s when text search is enough, and 16 to 19 s when the code graph is used. The dearest question cost $0.013.
- **Where the money goes:** writing the answer 36%, text search and reranking 29%, grading 12%, the code graph 11%.
- **Other runs recorded less,** because they reused stored decisions and searches: 8.12's run shows $3.31 and 7.5 s. Compare costs only between runs with the same cache use. [`scripts/estimate_uncached.py`](../scripts/estimate_uncached.py) estimates what the others would cost.

This run (`agent-v2-test-dstar-uncached`, 2026-12-24) was made for cost and time, and its answers were not judged. It found 89.2% of the evidence, in line with the earlier runs.

On the dev questions, the first full agent (Sonnet 5.5 answering, two retries) cost $38.40 per 1,000 and took 13.9 s, also with nothing cached. The current settings are estimated at $4.70 and 10.2 s there.

**Haiku or Sonnet for the answer?** Tested twice. In Stage 8, Sonnet 5.5 was equally correct (0.2 points apart, older scoring) and closer to its citations: faithfulness 92.3 against 87.0. In the last stage, Sonnet 5.6 made fewer wrong claims (0 of 30 answers against 9 of 60) and was not shown to be more often fully correct. A question would cost about ten times as much, so Haiku is the default.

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
- **No person reviewed the 70 v1 questions' reference answers or key facts.** Claude wrote and checked them; the owner reviewed the changes made to the key facts in December. An outside review in December 2026 checked the release set's answers and found none wrong.
- **No person has reviewed the grades yet.**
- **Claude did much of the other checking.** It labeled the graph sample, and Claude models write and judge the answers. In the release test one model, Haiku 5.5, does both; Sonnet 5.6 judged the same answers as a check. The checks from outside are the verified set, the comparison with FastAPI running, and the owner's blind grades of 24 answers, which checked the earlier judge.
- **The judge** was compared with 48 answers **graded by Claude with code checks; human review pending**. Haiku agreed on 93.6% of fully-correct verdicts and Sonnet on 91.5%, but Haiku found only 2 of the 5 answers with a wrong claim, and Sonnet 3. The choice of judge is provisional until the owner has graded 12 of them blind.
- **One codebase.** A test on a second repository was planned and skipped, so nothing shows that these scores carry over.
- **Every test of the final agent is one run.** One run can be 5 points off on fully correct answers, and more in a single category.
- **The 90 common questions are not unseen:** 40 overlap with older sets. The other 50 score about the same (91.0 against 91.7).
- **The 36 new questions are a weak check:** few, one run, judged by Haiku only, and written by a Claude session that had seen earlier results.
- **The 102-case run could look names up in Starlette and Pydantic, and the live site cannot.** The 90 common questions were run as the live site runs ([what that changes](#the-last-change-to-the-agent)).
- **The 24 questions added for the 102-case test are not blind.** Claude wrote them after seeing where this system fails, though without looking at its answers to them.
- **Not measured:** the agent through the API, and the service under load.

## Reproduce it
```bash
uv run codegraph eval gate                          # check the committed run of the harder test (free)
uv run codegraph eval retrieval-table --split test  # the search table, from its run files (free)
uv run python scripts/estimate_uncached.py          # what cached runs would cost uncached (free)
uv run python scripts/heldout.py report evals/fastapi-0124309/typical/typical-v1.yaml --tags live --model claude-sonnet-5-6   # the headline (free)
uv run codegraph eval release-baseline release-v2-final --name release-v2-final   # the harder test, by Haiku (free)
uv run codegraph eval release-compare --before release-v2-baseline-1 release-v2-baseline-2 release-v2-baseline-3 --after release-v2-final   # before and after (free)
uv run codegraph eval release --set v2 --no-cache --dry-run             # price a new run
```
