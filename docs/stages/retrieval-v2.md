# retrieval-v2: more complete answers, fewer wrong claims

**Status:** Phase 1 (diagnosis) done, 2026-12-24. The plan is approved in this order: **R1, R2, R3, R5, then stop and re-estimate** before R4 and R6 to R9. Each fix and its paid run is approved on its own. R1 is done and kept. **R2 is measured and not accepted yet** (2026-12-25): its wrong refusal sentence is corrected and judged again, and its new wrong claims are traced ("R2: the new wrong claims"). A small change is proposed and waits for the user.

## Goals, in the user's order
| # | Goal | Baseline (release-v2, 102 cases) |
|---|---|---|
| 1 | Invented features stay at zero | 0 |
| 2 | Halve the wrong claims, measured with Sonnet 5.6 | 16.7% (17 answers) in one run; the target is at most 8% |
| 3 | Unneeded "not found" at 25% or less | 57.9% |
| 4 | At least 75% fully correct on average | 65.2% (Haiku, three runs) |

**Rules (the user's):** the evaluation does not change. No fix is aimed at one case, symbol or FastAPI. One change at a time, compared on the same cases. Every paid run is priced and approved first. Nothing is merged or deployed without approval. The release cases may be used to find causes; they count as seen from now on, so the final proof comes from new held-out questions, which the user runs.

## What went wrong, in short
1. **Most failures happen while writing, not while searching.** In 53 of the 106 failing answers the first fault is in the text: it hedges, leaves a point out or states a rule too broadly.
2. **The agent's self-check catches none of the 22 wrong claims.** All that were checked passed. It has also removed correct facts.
3. **The search retry is blind.** The rewrite step sees chunk names and grades, never the code, so it cannot know what is missing. The answer step does say what is missing, after the last search.

## How it was done
From the three saved baseline runs, their judgments, and their 306 traces in the local Langfuse. For each failing case: the first step whose output was wrong, given what it had received. Reading the answers and choosing the first fault was done by Claude; the counts of evidence, routes, grades and costs come from code. An answer here means one case in one run, so there are 306, and 106 fail (1 is unscored).

## Causes, counted
One cause per case: the first fault in most of its failing runs. The last column is what fixing the cause completely would add to "fully correct", so it is a ceiling and not a forecast.

| Cause | Never passed (21) | Unstable (32) | Failing answers (106) | Ceiling, points |
|---|---|---|---|---|
| **Writing:** a point left out, or a claim wrong | 5 | 10 | 28 | 9.2 |
| **Writing:** a missing feature hedged ("the context does not show it") | 5 | 8 | 25 | 8.2 |
| **Search:** the code was never found | 3 | 1 | 11 | 3.6 |
| **Routing:** no graph tools on a multi-hop question | 2 | 1 | 8 | 2.6 |
| **Graph:** a missing edge, or a name without its code | 2 | 2 | 8 | 2.6 |
| **Sufficiency check:** nothing graded relevant, so a bare refusal | 1 | 2 | 6 | 2.0 |
| **Follow-up rewriting:** the question lost its meaning | 2 | 0 | 6 | 2.0 |
| **Merge:** found, then cut by the 20-chunk limit | 0 | 3 | 5 | 1.6 |
| **Judge noise:** nearly the same words, another verdict | 0 | 4 | 5 | 1.6 |
| **Reranking:** ranked below the first 10 | 1 | 0 | 3 | 1.0 |
| **Self-check:** the revision removed the point | 0 | 1 | 1 | 0.3 |
| Trimming | 0 | 0 | 0 | 0 |

**Evidence.** Of 603 essential pieces of evidence (all answers together), 464 were there after the first search and 509 at the end. Of the 94 lost, 88 were in no search result and 6 were cut at the merge.

## The seven leads
| # | Verdict | Evidence |
|---|---|---|
| 1. The forced "Not found" sentence and the 0.9 threshold | **The sentence: confirmed. The threshold: too strict as a trigger for it, but lowering it is not the fix** | 169 of the 176 unneeded remarks are in `partial` answers, which must end with that sentence (88% of them); `answered` ones have 8%. Of 183 answers that had all the essential evidence, 106 (58%) scored below 0.9. But 0.8 would also accept 38 of the 63 answers that lack evidence, and Stage 8.8 measured that lower thresholds lose, because they also stop the search. The two uses should be separated. |
| 2. Multi-hop questions sent to lookup | **Confirmed, smaller than it looks** | 47 of 126 (17 cases). Evidence in context: 64% on lookup against 91% on the graph route for `both` questions. But they are fully correct almost as often (43.9 against 48.1), and 5 of the 17 cases always pass. First fault in 3 cases. |
| 3. Graph facts whose source line was not in the context | **Confirmed** | `find_entity` returns names and never code, by design: 87 of 87 calls (20% of all graph calls) gave no chunk. Of 1,399 functions and classes named in the graph results shown, 885 had no code in the context. In multi_hop-002 (run 1) the agent looked up `solve_dependencies` by its exact name and still did not get its code. |
| 4. Functions passed as arguments | **Confirmed, wider** | An approximate count finds 61 such places in the library and 331 in the tests with no edge. It is the first fault of structural-015: `HTTPDigest` is passed to `pytest.param(...)`. The graph does hold that module's import, but no tool shows it. It also touches multi_hop-006. A second limit, not in the lead: a value handed on through an attribute (multi_hop-007) has no edge either. |
| 5. Only one retry | **Confirmed, but the number is not the problem** | 237 runs used the retry, and 19 became sufficient. The rewrite step gets chunk ids and grades only. Simulated offline, looking up the names that the answer itself says are missing recovers **35 of the 94** lost pieces, with about 3 more chunks in 40% of the runs. Stage 8.8 measured a second blind rewrite at +1.5 points. |
| 6. Cited lines misdescribed, partial lists called complete | **Confirmed, but not the largest pattern** | 6 of 22 and 3 of 22. The largest is a rule stated without its condition: 9 of 22 (next section). |
| 7. A bare refusal for a misunderstood feature | **Confirmed, small** | 6 failing answers in 3 cases. Hedging about a missing feature is four times larger (25). |

## What the leads missed
1. **The self-check does nothing useful.** Every one of the 22 wrong claims that it checked scored 0.55 to 0.97, against a limit of 0.50; one sat in the "Not found" sentence, which is not checked. Only 1.5% of all sentences fail. A higher limit does not help: 0.75 finds about half of the wrong claims but sends 60 of 92 answers to a revision.
2. **Its revision deletes true facts.** conv-026 lost ": ping", which is right (`fastapi/sse.py:236-237`) and was the point it then failed on. conv-103 (run 3) lost its correct conclusion that the client does not get the cookie.
3. **Missing features are described as gaps in the context.** The model writes "the context does not show a `roles` argument" with the full signature in front of it. Passing and failing runs of the same case often differ only in this wording.
4. **Follow-up rewriting loses the meaning.** conv-103 was passed on with "it" unresolved in two runs, and conv-102 lost the endpoint's part of the comparison in all three.
5. **Longer answers are wrong more often.** Sonnet found a wrong claim in 7 of 68 answers with up to 9 sentences, and in 10 of 24 longer ones. Among multi-hop answers alone it is 4 of 17 against 7 of 16. About 9 of the 22 wrong claims are on details the question did not ask for.
6. **The merge cuts code the question names.** `OAuth2PasswordBearer.__init__` and `get_dependant` were found and then cut.

## Sonnet's 22 wrong claims
For 20 of the 22, what disproves the claim was in the model's own context; the exceptions are structural-012 and structural-015. Better search alone will not halve this number.

| Pattern | Claims | Where |
|---|---|---|
| A rule without its condition or exception | 9 | lookup-001, F04 (3), F06, F08, F11 (2), F19 |
| The wrong function, branch or value | 6 | F11, F18, F20, conv-001, conv-103 (2) |
| A total taken from a partial list | 3 | structural-006, structural-012, structural-015 |
| Wrong order or precedence | 2 | explanation-011; multi_hop-014 (repeats the docs, which the code contradicts) |
| "Yes" where the reference says "no" | 1 | conv-005 |
| A remark about the context itself | 1 | structural-011 |

First fault: routing for structural-012, the graph for structural-011 and structural-015, follow-up rewriting for conv-103, and writing for all the others.

## Why 32 cases are unstable
| Reason | Cases |
|---|---|
| **Much the same evidence, another text:** a point left out or a claim wrong in some runs | 11: lookup-001, explanation-003, explanation-011, multi_hop-015, F01, F12, F18, F19, F20, conv-026, conv-031 |
| **Different evidence:** the retry's query or the graph planner's calls changed | 7: structural-006, multi_hop-002, multi_hop-005, F06, F14, conv-001, conv-023 |
| **Hedged in one run, stated in another** | 6: lookup-026, lookup-030, explanation-029, explanation-030, conv-105, conv-108 |
| **One chunk graded `relevant` or not:** a refusal in one run, an answer in another | 4: lookup-025, lookup-027, lookup-028, conv-020 |
| **The judge:** nearly the same sentence, another verdict | 4: lookup-002, explanation-014, multi_hop-004, F02 |

The first search is steady: 21 of the 32 had the same first chunks in all three runs. The variation comes from the model steps after it. The search queries differed in 28 of the 32, and the sufficiency score hardly moves (0.02 on average).

## Proposed fixes
Ordered by expected gain. Gains are estimates, not measurements, and they overlap. The agent today costs $5.06 per 1,000 questions; a `partial` answer takes 13.8 s and an `answered` one 8.3 s.

| # | Fix | Expected gain | Risk | Effort | Cost and time per question |
|---|---|---|---|---|---|
| R1 | **Say "not found" only for a real gap.** The status still drives the search, but no longer forces the sentence. The model writes it only when the question asks for something that the context lacks | Unneeded "not found" from 58% to about 15–25%: **goal 3**. Also fewer wrong remarks about the context | A real gap goes unmentioned (63 of 192 `partial` answers have one). Counted in every comparison | medium | Slightly less |
| R2 | **State a missing feature as a fact, with evidence.** The names in the question are searched for exactly in the whole index, and "no match" goes into the context. With that, or with the full definition shown, the answer says that it does not exist. Otherwise it keeps the hedge | +3 to +6 points (ceiling 8.2) | Denying a feature that exists, or a slip on **goal 1**. See "The user's conditions" below | high | No model call; under 0.1 s |
| R3 | **Writing rules against the six patterns:** answer only what was asked; give the condition the lines show; no total unless the list is known to be complete; code wins over docs | Wrong claims down by perhaps a third, and part of the 9.2 points | Shorter answers can lose points. Answer length is reported and completeness must not drop | medium | Slightly less |
| R4 | **A self-check that works.** Haiku compares each sentence with the code and looks for a dropped condition, a wrong function or an unproved total. The revision must correct a sentence, not delete it. **First tried on the saved answers alone** | With R3, the way to **goal 2**. Not certain | More time; false alarms can harm right answers. Dropped if the saved answers show no clear gain | high | About +$0.0015 and +3 to 4 s |
| R5 | **Look up what the answer says is missing.** Names in its gap statement are fetched by exact name from the graph, or by exact text, and the answer is written once more | +2 to +4 points (the names reach missing code in 15 failing answers) | More context; a second text can lose a point. After R1, the model has to return its gaps as a list | high | About +$0.0007 and +2 s on average, only where a gap is named |
| R6 | **No bare refusal while there are chunks.** The model says what does not exist and what the real feature does. The fixed sentence stays for an empty search | +1 to +2 points (ceiling 2.0) | **Goal 1:** 18 of today's 24 refusals pass and must not get worse. After R2 | medium | About +$0.002 and +4 s on 8% of questions |
| R7 | **Graph:** `find_entity` returns the code of an exact match; edges for functions and classes passed as arguments; callers also list the modules that import a name | +1 to +2 points (ceiling 2.6) | More neighbours to rank. The graph's version changes, so the live index must be rebuilt at deployment | high | About the same |
| R8 | **Merge:** code of names in the question is not cut | +0.5 to +1.5 points (ceiling 1.6) | It takes places from other chunks | medium | None |
| R9 | **Follow-up rewriting:** never pass on an unresolved "it" or a lost half of a comparison | +0.5 to +2 points (ceiling 2.0) | Only 2 cases, so easy to over-fit. Checked on the 33 dev dialogues | medium | None |

**The user's conditions (2026-12-24)**
- **R1:** the panel holds all 20 missing-feature cases and enough cases that pass today. One invented feature stops it. Fewer remarks is not a win if real gaps are hidden, so it is checked that the agent still names them. The model returns its gaps as a structured list that is not shown to the user, for R5 to build on.
- **R2:** "no match in the index" must not become "it does not exist" when the name may come from a dependency: Starlette and Pydantic are not indexed. The panel has 20 real features instead of 10, at least 5 of them defined in Starlette or Pydantic. **Denying a real feature stops the fix, just like inventing one.**
- **R3:** the report gives answer length, and completeness must not drop.

**Not proposed**
- **A lower sufficiency threshold, or a second blind retry:** Stage 8.8 measured both.
- **A wider route to the graph:** using the router's own probabilities (at 0.25) would catch 26 of the 47 misrouted answers and send 24 of 168 lookup answers to the graph for nothing. R5 fetches much of the same code. Looked at again after R5.
- **A deeper rerank or more chunks:** one case.
- **Sonnet as the answer model:** about ten times the cost of an answer. It is the fallback if R3 and R4 do not reach goal 2, and the user's decision.

**Can the goals be reached?**
- **Goal 3** is likely with R1 alone.
- **Goal 4** is close to the edge. With some overlap, the estimates lead to about 73 to 78, and 1.6 points are judge noise that no fix can reach.
- **Goal 2** is the least certain. It depends on R3 and R4, and one Sonnet run measures it roughly (16.7 has an interval of 10 to 25).
- **Goal 1** is at risk only from R2 and R6. One invented feature stops the fix.

## Measuring each fix cheaply
1. **Free first.** R4's judgments, R5's lookup, R7 and R8 can be tested on saved data: does the lost code arrive, and are the wrong sentences found?
2. **Then a panel, not all 102.** Each fix gets the cases that fail for its cause, plus cases that always pass, to see harm. The fix is written on dev questions (31 single questions and 33 dialogues) and the panel only decides.
3. **Always a control.** Cases picked because they failed look better when simply run again. So the unchanged agent runs on the same panel at the same time, and only the difference between the two counts.
4. **Answer-only replays where possible.** For R1 and R3, `eval replay` writes new answers from the saved contexts: $0.0026 an answer instead of $0.005, with no noise from the search.
5. **Haiku judges, Sonnet only for wrong claims.** $0.0011 and $0.018 an answer. Haiku finds too few wrong claims for R3 and R4.
6. **Small differences are repeated.** For scale: over all 102 cases, a difference between two single runs has a standard error of 4.5 points.

| Fix | Panel | Estimate |
|---|---|---|
| R1 | 40 cases, replay, control, Haiku | $0.30 (limit $0.35) |
| R2 | 20 missing features and 20 real ones, live, control, twice, Haiku | $0.98 |
| R3 | 40 cases, replay, control, Sonnet | $1.63 |
| R4 | The 92 saved answers of run 1; only if that works, 25 cases with control, Sonnet | $0.14, then $1.02 |
| R5 | 35 cases, live, control, Haiku | $0.43 |
| R6 | 20 missing features, live, control, Haiku | $0.24 |
| R7 | Free test, then the 33 multi-hop cases, live, control, Haiku | $0.40 |
| R8 | Free test, then 10 cases, live, control, twice, Haiku | $0.24 |
| R9 | 25 dialogues, live, control, Haiku | $0.31 |
| Trying each fix on dev | | about $1.00 |
| **Phase 2** | | **about $6.70** |
| **Phase 3:** three uncached runs, Haiku on all three, Sonnet on one | | **about $3.90** |
| **Total** | | **about $10.60** |

Each run gets its own estimate and approval; approving this plan approves no spending. R1, R2, R3 and R5 together: about $3.50 with their dev tries. After them the rest is estimated again, and Phase 2 can stop early when the goals are met.

**CI will be red on this branch** from the first change to the agent until Phase 3, because the gate asks for a judged run of the changed agent. That is how the gate is meant to work, and no limit is touched.

## Errors seen in the evaluation (reported, left as they are)
1. **Judge noise.** multi_hop-004: "Each resulting key and value is then written into the page's JavaScript as JSON" is `missing` in run 3; "Each entry is then written into the page's JavaScript as JSON" is `stated` in run 2. The same happens in explanation-014 (point 3), F02 (point 3) and lookup-002.
2. **conv-005.** The reference says "No" and then describes the workaround that the answers give after "Yes, but only by overriding an attribute". The verdict rests on one word.
3. **conv-106.** The essential point about sharing one limit is not something the question asks. All three answers give the right number, ten.
4. **F06.** The question asks how FastAPI behaves; its three essential points are about internal functions.

## Every case
Runs: y fully correct, n incomplete, w wrong claim, ? unscored (Haiku). Evidence: the share of essential code in the context, per run.

### Never passed (21)
| Case | Runs | Evidence | First fault | What happened |
|---|---|---|---|---|
| structural-012 | wnw | 67/83/50 | Routing | Sent to lookup in all runs. `frontend` and `include_router` were missing, and the answer still gave a total |
| F15 | nnn | 50/50/50 | Routing | Two helpers, one call away from code it had, were never fetched. The answer names both as missing |
| multi_hop-006 | nnn | 33/33/67 | Search | The code that registers the handlers was found only in run 3, which still hedged |
| multi_hop-010 | nnn | 33/33/33 | Search | The answer names the missing `fastapi_middleware_astack`; nothing searched for it |
| multi_hop-013 | nwn | 67/67/67 | Search | The part of `get_request_handler` that makes the decision was never found |
| F17 | nnn | 33/33/33 | Reranking | `solve_dependencies` was 16th before the rerank and not in its first 10 |
| structural-015 | ww? | 75/75/75 | Graph | No edge for a class passed as an argument; then "three modules" |
| multi_hop-007 | nnn | 50/75/50 | Graph | The provider is handed on through an attribute, which has no edge |
| lookup-023 | nnn | - | Sufficiency check | Nothing graded relevant: a bare refusal that does not explain `add_task` |
| conv-021 | nnn | - | Writing, hedged | "The context shows no caching parameter" |
| conv-022 | nnn | - | Writing, hedged | `find_entity` said that `enable_jwt` was not found; the answer says "I can't say" |
| lookup-024 | nnn | - | Writing, hedged | Explains the private constant, then does not conclude |
| explanation-028 | nnn | - | Writing, hedged | "The context shows no per-message validation step" |
| explanation-031 | nnn | - | Writing, hedged | Says that there is no `version` parameter, not that there is no versioning |
| F04 | www | 100/100/100 | Writing | Side details stated without their conditions |
| F08 | nwn | 100/100/100 | Writing | Does not start from `get_dependant` reading the signature |
| F11 | nnw | 100/100/100 | Writing | Does not name `_solve_generator`; wrong claims on side details |
| conv-005 | www | 100/100/100 | Writing | "Yes" to a question whose reference says "no"; run 1 also asked about `get_openapi` instead of FastAPI |
| conv-106 | nnn | 100/100/100 | Writing | Right number; the point about sharing a limit is not given |
| conv-102 | wnw | 100/100/100 | Follow-up rewriting | The endpoint's part of the comparison was lost |
| conv-103 | wwn | 100/100/100 | Follow-up rewriting | "it" (the cookie) unresolved in runs 1 and 2; in run 3 the self-check removed the right conclusion |

### Unstable (32)
| Case | Runs | Evidence | First fault in the failing runs |
|---|---|---|---|
| lookup-001 | wyy | 100/100/100 | Writing: one example's `ctx` field stated for every error |
| explanation-003 | ynn | 100/100/100 | Writing: "after the response" left out |
| explanation-011 | wyy | 67/67/67 | Writing: precedence reversed |
| multi_hop-015 | nyn | 75/75/100 | Writing: stops before the last step |
| F01 | nyy | 75/75/75 | Writing: does not say that errors stop the endpoint; `ModelField.validate` cut at the merge in all runs |
| F12 | yyn | 100/100/100 | Writing: the override's own dependencies hedged |
| F18 | yny | 100/100/100 | Writing: streaming left out |
| F19 | yyw | 20/40/20 | Writing: a condition dropped |
| F20 | yyn | 100/100/100 | Writing: body and response fields left out |
| conv-031 | nny | 100/100/100 | Writing: how the scheme is built left out |
| lookup-025 | yny | - | Writing, hedged |
| lookup-026 | ynn | - | Writing, hedged |
| lookup-030 | yyn | - | Writing, hedged |
| explanation-029 | yyn | - | Writing, hedged |
| explanation-030 | yyn | - | Writing, hedged |
| conv-020 | ynn | - | Writing, hedged; run 1 passed as a refusal |
| conv-105 | yyn | 100/100/100 | Writing, hedged |
| conv-108 | yyn | 100/100/100 | Writing, hedged |
| lookup-027 | nyy | - | Sufficiency check: a bare refusal in run 1 |
| lookup-028 | nny | - | Sufficiency check: a bare refusal in runs 1 and 2 |
| F14 | nyn | 33/67/33 | Routing |
| F06 | nny | 0/0/50 | Search: the helper was found only in run 3 |
| multi_hop-002 | nyn | 33/100/33 | Graph in run 1 (a name without its code); routing in run 3 |
| multi_hop-005 | yny | 100/50/75 | Graph: other tool calls in run 2 |
| structural-006 | wyn | 100/100/75 | Merge in run 3 (`get_dependant` cut); a wrong total in run 1 |
| conv-001 | nyn | 100/100/75 | Merge in run 3; a point left out in run 1 |
| conv-023 | yny | 100/75/100 | Merge in run 2 |
| conv-026 | nyy | 100/100/100 | Self-check: ": ping" removed by the revision |
| lookup-002 | yyn | 100/100/100 | Judge noise |
| explanation-014 | yyn | 50/50/50 | Judge noise |
| multi_hop-004 | yyn | 100/100/100 | Judge noise |
| F02 | nyn | 100/100/100 | Judge noise |

## Results

### R1: "not found" only for a real gap (2026-12-25)
**Change.** The task for a `partial` answer no longer demands the closing sentence; it asks for it only when a part of the question is still unanswered. The model also returns `<gaps>`, a JSON list of what the context lacks (what, code names, whether the question asks for it). Code cuts it from the reply before anything else reads it (`codegraph.agent.gaps`) and saves it in the run record and the trace; the API does not return it. `answered` and `refused` runs are unchanged. Prompt version v3.

**Measured** on 40 cases (`evals/fastapi-0124309/retrieval-v2/r1-panel.yaml`, fixed before any answer was written): the answer step again on the baseline's contexts, today's agent and the fix side by side, one run each, judged by Haiku. In 6 cases the fixed refusal needs no model, so R1 cannot change them. Tool: `scripts/answer_panel.py`.

| All 40 | Before | After | Difference [95%] |
|---|---|---|---|
| **Unneeded "not found"** (39 scored) | 64.1 | 43.6 | **−20.5 [−38.5, −2.6], clear** |
| Fully correct | 57.5 | 62.5 | +5.0 [−7.5, +17.5] |
| Completeness | 57.3 | 59.2 | +1.9 [−3.6, +7.5] |
| Wrong claims (Haiku, an undercount) | 5.0 | 5.0 | 0 |
| **Invented features** | 0 | 0 | |

| Unneeded "not found" by group | Before | After |
|---|---|---|
| Missing features (20) | 52.6 | 47.4 |
| Real gaps (8) | 62.5 | 25.0 |
| Pass today (12) | 83.3 | 50.0 |

- **Goal 3 is not reached by R1 alone.** The forecast of 15 to 25% was wrong: the model still writes the sentence in 25 of 34 `partial` answers. Scaled to all 102 cases, it is roughly 40%.
- **Real gaps are not hidden.** Both arms name 7 of the 8. Neither names multi_hop-007's (how the router hands the provider to its routes), though the saved baseline answer did.
- **All 14 missing-feature answers written by the model were read:** none treats the feature as real.
- **What is left:** 9 of the 17 unneeded remarks follow a missing feature (R2's subject). Most others name a helper's body, which R5 would fetch.
- **The list** was readable in 33 of 34 answers and agrees with the visible sentence in 25 of the 30 that list a gap. R5 should use the names and not rely on `asked`.
- **Cost:** +$0.00015 an answer (6% of the answer step, 3% of a question), from a longer prompt and more output. Answers are shorter: 124 words against 152.
- **A side effect to decide later:** the UI shows the badge "partial" from the search's grade, so 9 of the 34 answers would now carry it with no gap named.

**Improved** (14 cases, none worse on another number)
| Case | What changed |
|---|---|
| conv-021 | Now fully correct, and no unneeded remark |
| lookup-026, lookup-030 | Now fully correct |
| conv-109 | Now fully correct: the wrong claim is gone |
| multi_hop-006, F15 | No unneeded remark; more complete |
| lookup-025, multi_hop-007, multi_hop-010, F05, explanation-010, lookup-003, conv-027 | No unneeded remark |
| explanation-031 | More complete |

**Got worse** (7 cases)
| Case | What changed | Reading |
|---|---|---|
| lookup-024 | No longer fully correct (its unneeded remark is gone) | "The context does not show an argument" opens both answers; the first went on to say more. R2's subject |
| explanation-029 | No longer fully correct; its "not found" part is unscored | "Nothing in the context shows server-side rendering": hedged. It was unstable in the baseline too. R2's subject |
| multi_hop-013 | A wrong claim ("the choice is made at call time") and an unneeded remark; more complete | The deciding code is not in the context; baseline run 2 made the same mistake. R5's subject |
| explanation-017 | An unneeded remark, about SQLModel's internals | |
| conv-022 | An unneeded remark; less complete | Also mentions a search of the graph, which the rules forbid |
| lookup-027, conv-011 | Less complete by one supporting point; still fully correct | |

The other 19 did not change on any number. One run each: single cases move by chance, so only the "not found" difference is a finding.

### R2: missing features stated with evidence (2026-12-25, stopped)
**Change.** `codegraph.graph.names` looks up every code name in the question in the parsed source, with no model: parameters, dictionary keys (of a `TypedDict`), attributes, decorators, modules and what they export. It answers *found*, *absent* (only where the definition is complete), *open* (the function takes `**kwargs`) or *outside* (a dependency that is not indexed may define it). What is not found goes to the answer model and to the self-check. The prompt (v4) says what does not exist as a fact and never denies an *outside* name. When the agent refuses, a name that may come from a dependency gets a sentence that says so. `AGENT_NAME_LOOKUP=false` turns it off.

**Checked for free first**
- **All real names of the running FastAPI 0.165.2:** 15,214 questions about its own and its re-exported parameters, attributes and modules (`scripts/check_names.py`). No false denial. The first version had 21, from two bugs, now tests.
- **181 saved questions:** 10 of the 20 missing features are provably absent, 1 is open, 2 may come from Starlette, and 7 write no name that is missing. No answerable question got an *absent*.
- **It found an existing fault:** today's agent, and so the live site, answers 5 of the 7 Starlette and Pydantic features with "FastAPI does not appear to provide this".

**Measured** on the 20 missing features and 20 real ones (`r2-panel.yaml`), today's agent and the fix, two runs each, Haiku as judge. The answer step was replayed on fixed contexts, not run live as planned: cheaper, and with no noise from the search. The real questions got their contexts from one live run of today's agent.

| Missing features (20) | Before | After | Difference [95%] |
|---|---|---|---|
| Fully correct | 62.5 | 70.0 | +7.5 [−10.0, +22.5] |
| **Completeness** | 45.0 | 54.2 | **+9.2 [+2.1, +16.5], clear** |
| Wrong claims | 0 | 5.0 | +5.0 [0, +12.5] |
| Unneeded "not found" | 37.5 | 27.5 | −10.0 [−25.0, +7.5] |
| Invented features | 0 | 0 | |

| Real features (20) | Before | After | Difference [95%] |
|---|---|---|---|
| Fully correct | 70.0 | 60.0 | −10.0 [−22.5, 0] |
| Wrong claims, denials included | 25.0 | 15.0 | −10.0 [−32.5, +12.5] |
| Unneeded "not found" | 37.5 | 20.0 | **−17.5 [−27.5, −7.5], clear** |
| Real features given "does not appear to provide this" | 5 | 0 | |

**Why it stopped: real-19**, `websocket.iter_json()`, in both runs (fixed text, no model):

> FastAPI itself (at commit 0124309) does not define `iter_json`: its own code and documentation searched hold nothing that answers the question. `iter_json` may come from `starlette.websockets.WebSocket`, whose code was not searched, so this does not show that it does not exist.

The judge calls it a denial. Claude, reading it, does not, but the middle part is false: FastAPI's docs list `iter_json` (docs/en/docs/reference/websockets.md:43). real-20 (`delete_cookie`) has the same fault, unmarked. No other answer of the 80 denies a real feature or invents one; all were read.

**Improved**
| Case | What changed |
|---|---|
| conv-022 | Fully correct in both runs, in neither run before |
| lookup-025, lookup-030, explanation-028 | Fully correct in one of two runs, in neither before; no unneeded remark in lookup-025 and lookup-030 |
| real-14, real-15, real-16, real-20 | No longer denied (still not helpful: R6) |
| lookup-027, explanation-030, explanation-031 | More complete, and no unneeded remark |
| lookup-024, lookup-028, real-01, real-03, real-04, real-07 | Fewer unneeded remarks |

**Got worse**
| Case | What changed | Reading |
|---|---|---|
| explanation-018 | No longer fully correct, in both runs | `@app.cron` may come from Starlette for all the lookup knows, so the refusal no longer says that it does not exist |
| lookup-025 | A wrong claim in one run: "`timeout=30` has no effect" | It raises an error |
| conv-020 | A wrong claim in one run, about where the body limit is applied; more complete | A side detail |
| real-02 | A wrong claim in both runs, about caching details | Narrow; the main point is right |
| real-18 | A wrong claim in one run: an exception left out. It also says "the lookup says", which the rules forbid | R3's pattern |
| real-08 | A wrong claim in one run | The judge misread "scheme description" |
| lookup-026 | An unneeded remark in both runs instead of one | |

- **lookup-024 and explanation-029** were run again, as asked. R1 did not harm them: explanation-029 is fully correct in all four answers, lookup-024 in one of two, before and after.
- **New wrong claims are a warning:** outside refusals, the judge's marks hold for 5 of the 58 answers the model wrote, against none before. Traced in the next section.
- **conv-022's closing sentence** says "how the built-in `enable_jwt` method verifies tokens" after an opening that says it is not built in.
- **Cost:** +$0.00008 an answer. Time: 6.1 s against 5.4 s.

**The sentence, corrected** (approved by the user, who asked that it state only what the lookup knows):

> The search found nothing that answers the question. FastAPI's documentation (docs/en/docs/reference/websockets.md:43) names `iter_json` (at commit 0124309). `iter_json` appears to come from `starlette.websockets.WebSocket`, whose code was not searched, so I cannot say what it does.

real-19 and real-20 were judged again, twice each: no denial and no wrong claim ($0.003). The sentence is used for attributes only: an argument's name elsewhere in the docs says nothing about the call. real-16 now gets it for `set_cookie`; that text was not judged.

**For the stop after R5:** the repository's `uv.lock` names the exact versions (Starlette 1.7.0, Pydantic 2.14.4). Looking names up in those sources too would settle `@app.cron` and `enable_jwt` as absent and `iter_json` as real.

### R2: the new wrong claims (2026-12-25, free, from saved answers)
The rate-limited attempt left 81 more answers in Langfuse, on the same contexts: 54 of the old agent and 27 of the new one. They were not judged; Claude read them for the five questions below, and all 25 of the new agent's on missing features. In every case the four answers had the same context, so the search is not a cause.

**The five**
| Case | The wrong sentence | What the code says | The old agent | Probable cause |
|---|---|---|---|---|
| lookup-025 (1 of 2) | "so `timeout=30` has no effect" | `app.get("/report", timeout=30)` raises a `TypeError` (run on 0.165.2) | "The context does not show a `timeout` parameter": no claim, in 4 of 4 | **The prompt, with a gap in the lookup.** It is told to state a fact, and the lookup does not say what passing the argument does. 1 of 4 new answers |
| conv-020 (1 of 2) | "When a route is selected, the body limit is applied by wrapping the app" (routing.py:1924-1927, 1950-1952) | Right mechanism, wrong place: those lines serve unmatched requests and mounts. FastAPI's routes wrap themselves when built (1319) | Names the two limits and stops, in 4 of 4 | **The prompt, probably.** "Then what the real thing does instead" invites detail: 73 to 96 words in 3 of 4 answers, against 61 to 72 |
| real-02, run 1 | "each call returns the same object, so `get_settings` runs repeatedly" | With `@lru_cache` the call is repeated, the function's body is not | Right in 4 of 4 | **Not settled.** The feature exists, so no new rule applies and there was no lookup result |
| real-02, run 2 | "The result is still written into the cache" | Only when the key is not there yet (utils.py:771) | Gives the condition | **Not settled,** as above |
| real-18 (1 of 2) | A route accepts the call "only if the name matches and the keyword names match" | Not for a route that is not an `APIRoute` (routing.py:1658) | **The same omission** in run 1 and in the live run, not marked; right in run 2 | **The judge:** it saw three answers with this omission and marked one |

real-08, marked too, is the judge's misreading: the old agent also writes that it "adds format metadata to the scheme's description".

**Is the rise real?** The judge marked 5 of 58 against 0 of 58 (p = 0.06). Read by one standard, not blind, it is **7 against 2** (p = 0.16). The judge missed in the new agent: real-18 (run 2) and real-04 (run 1, "the include call overriding both"; the router's own function wins, tests/test_generate_unique_id_function.py:452). It missed in the old one: real-18 (run 1) and explanation-030 (run 1, the scopes in the wrong order). So it is smaller than it looked, and not explained away. The prompt explains two of the five.

**Why "fully correct" on real features fell from 70 to 60.** 14 of 20 passed in both old runs; the other six are Starlette or Pydantic features (real-14 to -17, -19, -20), which fail before and after. The new runs passed 11 and 13:
| Case | Lost in | Why |
|---|---|---|
| real-02 | Both runs (−5 points) | The wrong claims above |
| real-18 | Run 1 (−2.5) | The same omission as the old agent's, marked only here |
| real-08 | Run 1 (−2.5) | The judge's misreading |

Correcting both sides by one standard does not remove the drop (67.5 to 57.5): real-08 is won back, but real-04 and the other real-18 answer fail too. It rests on two or three questions.

**Random dependency names.** From the versions in FastAPI's `uv.lock` (Starlette 1.7.0, Pydantic 2.14.4), 50 public names, 25 of each, seed 20261225, without the panel's ([list](../../evals/fastapi-0124309/retrieval-v2/r2-dependency-names.txt)):
- **The lookup denies none,** and none of all 2,077 public names either.
- **But it is silent on 29 of the 50** (56% of all): FastAPI never imports the class, or several have that name. Then the plain refusal "FastAPI does not appear to provide this" is still possible, as in today's agent. Examples: `SessionMiddleware`, `WebSocketEndpoint.encoding`, `conint(le=...)`, `StringConstraints.max_length`.

**Proposed, not run**
1. **The lookup states the consequence:** for an argument that a complete signature does not take, add "so a call with it raises a TypeError". This is a fact of Python, not a guess.
2. **One prompt phrase:** "then what the real thing does instead" becomes "then, in one sentence, what the real thing does instead".
3. **The test:** the 14 missing-feature cases that reach the model, R2 with and without the change, three runs each, Haiku as judge and every answer read: about $0.25. To settle real-02, real-04 and real-18: ten answers each with the old and the new prompt, read by one standard without a judge: about $0.13. **Together about $0.40.**
4. **For the silent names,** bring forward the idea below: look names up in the locked Starlette and Pydantic sources. Building it costs nothing.

### R2: three free changes (2026-12-25, approved by the user, not measured with a model yet)
1. **The `TypeError`.** For an argument that a complete signature without `**kwargs` does not take, the lookup adds "so a call with it raises a `TypeError`". Called for real on 0.165.2, all 8 such calls of the panel do.
2. **"In one sentence."** The prompt asks for what the real thing does "in one sentence" (v5).
3. **The locked dependencies' names.** `codegraph graph dependencies` reads the versions and hashes in FastAPI's `uv.lock`, fetches those wheels, and keeps only their names (`codegraph.graph.dependencies`; Starlette 1.7.0, Pydantic 2.14.4; `TARGET_DEPENDENCIES`). Nothing is imported, run or indexed. A name is ruled out only when every base class is known, with no `__getattr__` or metaclass. The answer and the refusal now say "is defined by Starlette 1.7.0" where that is confirmed (v6).

| `scripts/check_names.py`, all names real | Asked | Denied | Silent |
|---|---|---|---|
| FastAPI 0.165.2, with what it re-exports | 15,200 | **0** | 8 (0.05%) |
| Starlette 1.7.0 and Pydantic 2.14.4 | 2,062 | **0** | 107 (5%; before, 56%) |

- **`@app.cron` and `enable_jwt`** are now ruled out: neither `FastAPI` nor Starlette's class defines them. **`iter_json`** is confirmed as Starlette's.
- **What is still silent:** FastAPI has two classes named `OAuth2` and two named `OpenIdConnect`; the rest is mostly `pydantic_core`, whose names are not read.
- **The check found five faults in the first version** (22 false denials), now tests: named tuples, a class whose first base is unknown, a function with a method's name, a dataclass with its own `__init__`, and `request.json`, read as a file name.
- **The other way round:** of 514 invented names, none counts as found.
- The counts differ from before (15,214 and 2,077) because the check now runs beside the locked Starlette 1.7.0 and asks each question once.
- **Before a deployment:** the live bundle does not hold the names file yet. Without it the lookup says "may come from", as before.

## The answer-model experiment (approved 2026-12-25, cap $2.40; done, $1.88)
**Two questions:** is R2 accepted (A against B), and which model writes the answers (B against C)? Only the answer step runs, on the same saved contexts, with the grounding check and its one revision.

| Arm | Agent | Model |
|---|---|---|
| A | Before R2 (`572d0e6`, prompt v3) | Haiku 5.5 |
| B | R2 with the three free changes (prompt v6) | Haiku 5.5 |
| C | The same as B | Sonnet 5.6, effort medium |

### Cases, fixed in `retrieval-v2/model-panel.yaml`
| Group | Questions | Answers each in A / B / C |
|---|---|---|
| Missing features that reach the model | all 14 | 2 / 2 / 1 |
| Failed at writing: the nine with a wrong claim found by Sonnet, and conv-106, which never passed | 10 | 2 / 2 / 1 |
| Always passed, drawn with a fixed seed | 6 | 2 / 2 / 1 |
| real-02, real-04, real-18 | 3 | 10 / 10 / 2 |
| **Total** | **33** | **90 / 90 / 36** |

The second group was picked for its wrong claims, so its rates are higher than a user would see. Only differences between arms count.

### Counting wrong claims
The unit is an answer with at least one **confirmed** wrong claim.
1. **Sonnet 5.6 lists them.** One request a question holds its evidence and all five answers, shuffled, with no arm names, so one standard applies to all. For each false statement it quotes the words and the line of code against them. This is a tool of this experiment: judge-v2.1 and the release scores do not change.
2. **Six planted answers** test it first, with their six questions: three with a known wrong claim (lookup-025, conv-020, F04; not explanation-030, whose error repeats what the docs in its context say) and three checked clean against the code (lookup-024, F10, structural-001). Right means: the known claim is listed, or nothing is listed. Fewer than five right, and the run **stops before anything else is judged**.
3. **A check against the code, arm names hidden.** Every flagged claim, and ten unflagged answers of each arm read sentence by sentence, under random ids. Each verdict quotes a line of 0.165.2 or a run of it. The verdicts are committed before the ids are opened. A wrong claim found only in the sample is reported but not added to the counts, because ten answers cover more of arm C than of A or B.
4. **The three unsettled questions** need no judge. Each turns on one error, looked for in all 66 answers with names hidden:
   - real-02: says that the body of an `@lru_cache` function runs again, or that the result is always written to the cache.
   - real-04: says that the function given to `include_router` wins over the router's own.
   - real-18: gives the matching rule as true for every route.

Haiku's judge-v2.1 marks "fully correct" and "not found" as before; its wrong claims are not used.

**Limits.** The checker also wrote R2, and R2's wording can give arm B away; that is why each verdict must quote code. Sonnet may be kind to Sonnet's answers; the unflagged sample is there to show it.

### Decision rules
**R2 (A against B)** is accepted only if all four hold:
1. No invented feature in B, and no real feature denied.
2. Wrong-claim answers in B are at most A's plus 2 (of 60 each).
3. The three errors together are at most A's plus 3 (of 30 each).
4. On the missing features, B has at least as many fully correct answers as A, and no more unneeded "not found" (of 28 each).

**The model (B against C).** Haiku stays the default on this branch whatever the result (the user, 2026-12-25): switching is a separate decision, because of the live cost. Sonnet's gain counts as shown only if all three hold:
1. B has at least 4 wrong-claim answers of 60. With fewer, there is too little to halve.
2. C's rate is at most half of B's.
3. C's share of fully correct answers is not below B's.

If one fails, the result is **"not shown"**, not "no difference": the sample is small. If all hold, the report gives the chance of a false win (14 in 100 with no true difference).

**Also reported for B against C,** since many writing failures are missing points or hedging, not wrong claims: the difference in fully correct and in completeness, per group and together, with 95% intervals (paired by question, B's two answers averaged, bootstrap). These describe; they decide nothing.

If R2 fails, it is not tuned again: the report says which of its parts are safe to keep on their own, such as the name lookup.

**What this can show** (simulated): a true rise from 3% to 12% breaks R2's rule 2 about 85 times in 100; with no true change it breaks 14 to 24 times in 100. If Sonnet truly makes a quarter of Haiku's wrong claims (16% to 4%), the rule sees it 85 times in 100; if half (16% to 8%), only 56. With no difference it picks Sonnet 14 times in 100. Ten answers show an error made 20% of the time 89 times in 100.

### Price
Prices were read from Anthropic's page on 2026-12-25 and match the settings; answers and judging go through the Batch API at half price. Input tokens were counted with the free endpoint. Output is an estimate: measured for Haiku, 900 to 1,500 tokens an answer for Sonnet 5.6, which has not answered here before.

| | Full | **Lean (proposed)** |
|---|---|---|
| Questions, answers | 44, 279 | 33, 216 |
| Arm A | $0.15 | $0.13 |
| Arm B | $0.15 | $0.13 |
| Arm C | $1.60 to $1.87 | $0.71 to $0.83 |
| Haiku's judge | $0.19 | $0.14 |
| Sonnet counts wrong claims | $1.34 to $1.89 | $0.79 to $1.10 |
| **Total** | **$3.43 to $4.25** | **$1.90 to $2.33** |

- **Hard cap: $2.40,** checked in code before every batch, so at least $2.37 stays for the final check. Ten of Sonnet's answers, drawn with the same seed, go first; if their real size puts the total above the cap, the run stops.
- **Order:** arms A and B with Sonnet's first ten, the cost check, the rest of arm C, the six planted questions, then Haiku's judge and Sonnet's count of the other 24.
- Built and tested without paid calls: `scripts/batch_chat.py` (the agent's own requests, sent as batches) and `scripts/model_experiment.py`.

### The final check, from $5
| | Haiku stays | Sonnet wins |
|---|---|---|
| Left after the experiment | $2.67 to $3.10 (at the cap, $2.60) | the same |
| One uncached run of the whole agent on release-v2 | $0.63 | $4.93 to $5.74 |
| Haiku's judge | $0.10 | $0.10 |
| Sonnet's judge, for the wrong-claim goal | $1.64 | $1.64 |
| **Total** | **$2.37: fits** | **$6.67 to $7.48: does not fit** |

- **If Haiku stays,** that run also serves the gate. It is one run, not three, so scores can move a few points by chance.
- **If Sonnet wins, $5 cannot close the branch.** The gate needs a run of the whole agent. What fits is Sonnet's answers by Batch on baseline run 1's contexts, with Haiku's judge: $1.87 to $2.18. That shows the quality, but not wrong claims by Sonnet's judge, and it does not pass the gate.
- **On the live site,** a question would cost about $0.04 with Sonnet against $0.005: a user's $0.30 lasts about 7 questions, not 60, and the $0.03 reserved for each run would be too low.
- **R3 and R5 have no money in this budget,** whichever model wins.

### Results (2026-12-25)
All 216 answers were written and all 150 judged, none failed. The counter got five of the six planted answers right: it missed conv-020's claim. The blind verdicts were committed (`a8271d6`) before the key was opened.

| | A: before R2, Haiku | B: R2, Haiku | C: R2, Sonnet 5.6 |
|---|---|---|---|
| **Answers with a confirmed wrong claim** | 9 of 60 (15%) | 9 of 60 (15%) | **0 of 30** |
| of these, missing features | 2 of 28 | 1 of 28 | 0 of 14 |
| of these, failed at writing | 6 of 20 | 8 of 20 | 0 of 10 |
| of these, always passed | 1 of 12 | 0 of 12 | 0 of 6 |
| Fully correct (Haiku's judge) | 60.0 | 78.3 | 80.0 |
| Completeness | 67.2 | 75.8 | 78.3 |
| Unneeded "not found" | 43.3 | 26.7 | 3.3 |
| Invented features | 0 of 28 | 0 of 28 | 0 of 14 |
| Words an answer | 131 | 119 | 168 |

**R2 passes its four rules.**
1. No invented feature in B's 28 answers (all read), and no real feature denied.
2. Wrong-claim answers: 9 against 9 (at most 11 allowed). R2 does not lower them.
3. The three errors together: 13 against 12 (at most 15 allowed). **They hide one shift:**

| Named error | A | B | C |
|---|---|---|---|
| real-02 | 2 of 10 | 0 of 10 | 0 of 2 |
| real-04 | 0 of 10 | **4 of 10** | 1 of 2 |
| real-18 | 10 of 10 | 9 of 10 | 0 of 2 |

   real-04 could be chance (p = 0.09), and the lookup said nothing there, so only the prompt could cause it. real-18's error is as old as the agent.
4. Missing features: fully correct 78.6 against 46.4, unneeded "not found" 25.0 against 50.0.

**B minus A**, points with 95% intervals: fully correct +18.3 [3.3, 33.3], completeness +8.6 [0.7, 17.2], unneeded "not found" −16.7 [−33.3, −1.7]. The gain is on the missing features (fully correct +32.1 [10.7, 57.1]).

**A side effect of the new lookup:** seven of B's ten real-18 answers add that `item_id` "is not a parameter" of `url_path_for`, but a path parameter passed by keyword. That is true and denies nothing, but nobody asked. One of them names the lookup, which the rules forbid.

**The model: Sonnet's gain on wrong claims is shown;** it passes all three rules. The chance of a false win was put at 14 in 100. With the arms shuffled within each question, 11 in 100 pass the wrong-claim rules, and 1.5 in 100 give Sonnet no wrong claim at all.

**On being right and complete, Sonnet's gain is not shown.** C minus B, points with 95% intervals:

| Group | Fully correct | Completeness |
|---|---|---|
| Missing features (14) | −7.1 [−25.0, 10.7] | −0.2 [−9.7, 7.9] |
| Failed at writing (10) | +15.0 [−5.0, 40.0] | +4.6 [−4.1, 14.6] |
| Always passed (6) | 0.0 [0.0, 0.0] | +5.0 [0.0, 15.0] |
| **All (30)** | **+1.7 [−10.0, 13.3]** | **+2.4 [−3.2, 8.0]** |

Unneeded "not found" falls by 23.3 [−33.3, −13.3]: Sonnet hedges less.

**How firm this is:**
- **Close calls** (13 of the 35 listed claims): ruled all wrong, A, B and C have 12, 10 and 0 wrong answers; ruled all right, 6, 7 and 0. No rule changes.
- **Was Sonnet kind to itself?** No sign of it. The 30 unflagged answers in the sample, ten an arm, had nothing false. All 30 of C's answers were then read against the code, the last 14 no longer blind, and nothing false was found. Haiku's judge marked one wrong claim in C (explanation-028's `TypeError`), and that claim is true.
- **One wrong claim the counter did not list** was seen while checking (F19, arm A); it is not counted.
- Most confirmed claims follow R3's pattern: a rule without its condition or exception.
- The panel was picked for hard cases, so 15% is not the rate users see.

**Cost:** $1.88. Arm A $0.12, arm B $0.13, arm C $0.82, Haiku's judge $0.15, Sonnet's count $0.65. Of the $5, $3.12 is left; the final check with Haiku needs $2.37, which leaves $0.75.

**Live cost:** Sonnet's answer step costs $0.048 at list price, Haiku's $0.0026. A question would cost about $0.05, and a user's $0.30 would last about six.

Files: `evals/fastapi-0124309/retrieval-v2/model-experiment/` (answers, judgments, counts, blind sheet, verdicts, and the key, added after the verdicts).

## The frozen agent (2026-12-25)
**R1 and R2 are accepted, and the agent is frozen.** No agent, prompt or lookup change follows on this branch (the user).
- **Commit `58d3c6e`:** the last one that changes agent code. Later commits add only evaluation code, results and docs.
- **Settings:** the defaults; Haiku 5.5 answers; answer prompt v6.
- **The names file** it reads, `data/graph/fastapi-0124309.dependencies.json` (built, not in git): SHA-256 `d43e8d447d802d5cb5bf486995b9027ddccb0b249dc7dc2f8fce4d63ed653853`.

**Possible future work, not done here: R3 to R9** (see "Proposed fixes"), and what R1 left open: its remaining unneeded remarks and the "partial" badge.

**Halving the wrong claims (goal 2) was not achieved,** unless the final check below shows otherwise. On the experiment's hard panel, R2 left them level: 9 of 60 answers before and after.

## The answer score (a new metric, 2026-12-25)
**The formula is the user's, fixed before the experiment's results:** the essential points an answer states, out of all of them; halved if it has at least one wrong claim; 0 if it invents a feature; averaged over all cases. Supporting points and citations do not count. **It is a new way of measuring, not an improvement of the system,** and "fully correct" stays as it was. The reports always show both, with the split.

| Baseline (before R1), 102 cases | Fully correct | Incomplete | Wrong claim | Answer score |
|---|---|---|---|---|
| Haiku judges, run 1 | 65.7 | 25.5 | 8.8 | 80.4 |
| Haiku judges, run 2 | 69.6 | 24.5 | 5.9 | 80.6 |
| Haiku judges, run 3 (one case unscored) | 60.4 | 33.7 | 5.9 | 78.3 |
| **Haiku judges, average** | **65.2** | **27.9** | **6.9** | **79.7** |
| **Sonnet judges, run 1 only** | **59.8** | **23.5** | **16.7** | **76.9** |

**Limits:** "invents a feature" is judged only on the 20 missing-feature cases; elsewhere an invention is a wrong claim. Contradicting an essential point costs twice: the point, and the half. Haiku finds fewer wrong claims, so its scores are higher: never compare across judges. An unneeded "not found" costs nothing here.

## The final check
**Fixed before the run (2026-12-25):**
- One run of the frozen agent on all 102 cases, every cache off, no references, as the baseline runs were made: `release-v2-final`. Hard cap $2.45: Sonnet's judge is priced on the real answers and not sent if the total could pass it.
- **Haiku's marks** are compared with the average of the three baseline runs, **Sonnet's** with baseline run 1, the only one it judged.
- **A case got worse** when it is fully correct less often, or its answer score is lower, than in that baseline. Every one is listed for each judge, with whether it already changed between baseline runs.
- **The goals:** no invented feature; wrong claims at most 8% by Sonnet; unneeded "not found" at most 25%; at least 75% fully correct.
- The gate then checks this run, limits unchanged. If it fails: stop and report, no tuning.

### Results (2026-12-25)
`release-v2-final`: 102 cases, every cache off, no errors, every trace whole. **$2.33:** the agent $0.610, Haiku's judge $0.092, Sonnet's $1.625.

| 102 cases | Fully correct | Incomplete | Wrong claim | Answer score (new metric) | Unneeded "not found" |
|---|---|---|---|---|---|
| **Haiku:** baseline, average of three | 65.2 | 27.9 | 6.9 | 79.7 | 57.9 |
| **Haiku:** final (structural-012 unscored) | 66.3 | 28.7 | 5.0 | 83.7 | 23.8 |
| **Sonnet:** baseline, run 1 | 59.8 | 23.5 | 16.7 | 76.9 | 60.8 |
| **Sonnet:** final | 60.8 | 27.5 | 11.8 | 79.8 | 26.5 |

Paired differences on the cases both have, with 95% intervals:

| | Haiku | Sonnet |
|---|---|---|
| Fully correct | +0.7 [−7.7, 9.0] | +1.0 [−9.8, 10.8] |
| Wrong claims | −1.7 [−7.0, 3.7] | −4.9 [−12.7, 2.9] |
| Answer score | +3.3 [−1.4, 8.3] | +2.9 [−3.6, 9.3] |
| Unneeded "not found" | **−34.0 [−43.8, −24.2]** | **−34.3 [−44.1, −24.5]** |

**Only the fall in unneeded "not found" is clear.** Everything else is within the noise of one run.

| Goal | Result |
|---|---|
| 1. No invented feature | **Met:** 0, by both judges |
| 2. Wrong claims halved, at most 8% by Sonnet | **Not achieved:** 16.7 to 11.8, and that fall is not clear |
| 3. Unneeded "not found" at most 25% | **Met by Haiku** (23.8), just missed by Sonnet (26.5) |
| 4. At least 75% fully correct | **Not achieved:** 66.3 by Haiku, 60.8 by Sonnet |

**The gate passes** on this run with every limit unchanged. **Lookup questions pass by one case:** 71.4 fully correct against a limit of 71, below all three baseline runs (78.6 to 89.3); Sonnet sees the same, 78.6 to 64.3. Neither fall is clear, but both judges point the same way. Three of these answers are newly wrong, by both judges and by the code: lookup-013, explanation-005 and F13. The agent had all the evidence in all three, and none used the name lookup. So the slip is in the writing; whether R1 or R2 caused it cannot be told from one run.

**Every case that got worse:** 27, of them 21 by Haiku, 18 by Sonnet, 12 by both. (31 and 21 got better.)

| | By both | By Haiku only | By Sonnet only |
|---|---|---|---|
| Lookup | lookup-013, explanation-003, explanation-005, F12, F13 | F05, F06 | lookup-012, F03 |
| Multi-hop | multi_hop-005, multi_hop-012, multi_hop-015, F14 | structural-004, structural-007, multi_hop-007 | F07, F15 |
| False premise | explanation-029 | lookup-027 | explanation-031 |
| Conversation | conv-020, conv-023 | conv-001, conv-031, conv-103 | conv-005 |

- **Seven were fully correct in all three baseline runs by Haiku** and are not now: lookup-013, explanation-005, F05, F13, multi_hop-012, structural-004, structural-007. The others Haiku lists already changed between baseline runs, or never passed.
- explanation-029 and lookup-027 got the fixed refusal instead of an answer (R6's subject).

**Tests:** three were changed, no limit was. One asked release-v1's retired gate to match today's agent, and two had baseline run 1's details written into them.

## The held-out questions: price and format
**Price: $0.44** for 36 single questions, once on each agent, Haiku judging: 72 answers at $0.00505 (measured, uncached) and 72 marks at $0.00099. A question with earlier turns costs about $0.009 instead of $0.005; if all had them, $0.73. Proposed cap: $0.75. Of the $5, $0.79 is left.
- **The two agents:** before R1, `main` at `74f5921`, which is also what runs live; and the frozen `58d3c6e`. Both on FastAPI 0.165.2, uncached, in the same hour.
- **What it can show:** on 36 questions a difference in fully correct needs to be about 17 points to be clear.
- **Kept apart:** the file stays outside the repository. Answers and marks are written beside it; the repository gets only totals. The questions do go to Anthropic, Voyage and Jev, and to the local Langfuse.

One YAML file:

```yaml
questions:
  - id: ho-01                     # any unique id
    question: "..."
    answerable: true
    category: lookup              # lookup, multi_hop, false_premise or conversation
    reference: "..."              # the checked right answer, for 0.165.2
    points:                       # one fact each; at least one essential
      - {role: essential, text: "..."}
      - {role: supporting, text: "..."}
    must_not_claim: []            # optional here: false claims to look for
    evidence:                     # lines at commit 0124309 that prove the answer
      - fastapi/routing.py:529-536
  - id: ho-02                     # a feature that does not exist
    question: "..."
    answerable: false
    category: false_premise
    reference: "It does not exist. ..."
    points:
      - {role: essential, absence: true, text: "FastAPI has no ..."}   # exactly one absence point
    must_not_claim: ["..."]       # required: the claim that would treat it as real
    evidence: []
  - id: ho-03                     # a follow-up
    history: ["the earlier questions, in order"]
    question: "And what about ...?"
    # the rest as above
```

### Fixed before the run (2026-12-25)
- **The file:** `heldout-v1`, 36 questions (10 lookup, 12 multi-hop, 8 conversation, 6 missing features), SHA-256 `ebd91de8674a9f5b20a9bf1c1a6541d303f8765ec7b53ee8eb199c81f9e0f069`. It loads as it is; every evidence line exists at `0124309`. Its header says that its author, a Claude session, had seen this system's results, and that no person reviewed the answers.
- **The run:** `scripts/heldout.py`, once on each agent at the same time, every cache off, Haiku's judge-v2.1 for both, hard cap $0.75. A follow-up is played turn by turn; the judge sees its earlier questions.
- **The decision rule (the user's):** the new agent is good to merge if it invents nothing and has at most 3 fewer fully correct answers than the old one. Otherwise the branch stays parked. A question the judge cannot score is reported, not guessed.
- The agent does not change afterwards because of the results. **These questions are now known to this session, so they cannot be held out for later tuning.**

### Held-out results (2026-12-25, $0.40)
One run each, uncached, at the same time; Haiku judged all 72 answers, none unscored. Totals only: the file, the answers and the marks are outside the repository.

| 36 questions | Before R1 (`74f5921`) | Frozen (`58d3c6e`) | Difference [95%] |
|---|---|---|---|
| **Fully correct** | 29 (80.6%) | **34 (94.4%)** | +13.9 [2.8, 25.0] |
| Incomplete | 6 (16.7%) | 2 (5.6%) | −11.1 [−22.2, −2.8] |
| Wrong claim | 1 (2.8%) | 0 | −2.8 [−8.3, 0.0] |
| Answer score (new metric) | 87.2 | 95.8 | +8.7 [2.8, 17.0] |
| Unneeded "not found" | 16 (44.4%) | 9 (25.0%) | −19.4 [−36.1, −2.8] |
| **Lookup only (10):** fully correct | 9 | 10 | |
| Lookup: incomplete, wrong claim | 1, 0 | 0, 0 | |
| Lookup: answer score | 95.0 | 100.0 | |
| Lookup: unneeded "not found" | 3 | 0 | |

**The rule is met: the new agent is good to merge.** It invented nothing (its six missing-feature answers were also read) and has five more fully correct answers, not fewer.

**How far to trust it**
- **"Not worse" is well supported; "14 points better" is not.** Five answers changed, all for the better (sign test, p = 0.06). Three of the five were close calls by the judge. Counted the other way, it is 32 against 30, and the rule still holds.
- **The release test's fall on lookup questions did not show here,** but ten questions cannot rule it out.
- **Zero wrong claims is likely too low:** Haiku misses many, and Sonnet did not judge these.
- The questions are easier for both agents than the release test (81 and 94 against 65 and 66), so do not compare across the two sets.
- **Missing features: more bare refusals,** four of six against three. They count as right, but help less.
- **The references hold:** the behaviour behind 26 of the 36 was run on 0.165.2, and every one matched. No person has reviewed the file.

## Leaving out the names file
**Nothing breaks, and no fact about FastAPI's own names is lost.** What is lost concerns names from Starlette and Pydantic, checked on all 2,062 of their real public names:

| | With the file | Without it | The live site today |
|---|---|---|---|
| The lookup denies a real name | 0 | 0 | no lookup |
| The lookup says nothing about it | 5% | 55% | - |
| If the question ends in a refusal, the refusal denies the real name | 6% | 56% | always |

- **Invented names on the app object** (`@app.cron`, `app.enable_jwt`) are no longer ruled out: the answer says that the name "may come from" Starlette, "so this does not show that it does not exist". It invents nothing, but it is less clear.
- **How often it matters:** the lookup differs on 3 of the 102 release questions and on none of the 36 held-out ones. So the measured results nearly describe an agent without the file, though not exactly.
- **What is saved:** the bundle change, a new archive, a switch of the pin, and the nightly update's part in it. Steps 1 (bundle code) and 4 below fall away.

## What the docs and the landing page still say about the old agent
| Where | What |
|---|---|
| `README.md`, "Does it work?" | The table and its date; the range of the three runs; "needless not found". The comparison with one search was made on the Stage 8 agent: keep it, and say so. Cost and time were measured on the old agent |
| `docs/results.md` | "In short", "The release test" and "Reproduce it"; the same note on "The agent against one search" and "Cost and time"; in "How far to trust this", the held-out set and one final run instead of three |
| `docs/architecture.md`, "The agent" | `generate` now looks up the question's names in the code graph; `partial` no longer always says what is missing; `refused` is no longer one fixed sentence but one of four, by what the lookup knows |
| `docs/project-walkthrough.html` | The same numbers, and the same meaning of `partial` and `refused` |
| `docs/serving.md` | If the file is left out: one line saying so under "what is not production" |
| **Landing page, recorded answers** (`src/codegraph/api/examples.json`) | Six answers of the old agent. **Three of the six cases are no longer fully correct** in the final run, so `serve examples` would refuse: three new ones must be chosen (59 cases are right by both judges) |
| **Landing page, the sentence above them** (`ui/src/codegraph_ui/landing.py:97`) | "evaluation of 2026-12-24 ... asked 3 times, and on average 65% of the answers were". The date and share come from `examples.json`; with one run, "asked 1 times" needs new wording |

## The pull request and the deployment
**Nothing below is done.** The live site keeps the old agent until the merge.

**1. Still to prepare (free, needs approval)**
- **Bundle code: no bundle can hold the names file today, and the nightly update would drop it.** `write_bundle` has to build it from the served release's own `uv.lock`, write it as `dependencies.json` and list it with its SHA-256 in the manifest; `load_bundle` checks it; a small command adds it to an archive that exists. A bundle without it still loads. This touches `codegraph.serving` only, not the agent.
- **Public docs:** README, `docs/results.md`, `docs/architecture.md` and the walkthrough still give the old agent's numbers.
- **The landing page's six recorded answers** and its 65.2% are the old agent's: `codegraph serve examples` can write them from the final run (free).

**2. The pull request**
1. `git push -u origin retrieval-v2`
2. `gh pr create --base main --head retrieval-v2`
3. Wait until every check is green, then the user reviews and merges. `api` does not wait for CI, so never merge on red, and not around 05:07 Israel time (the nightly update).

**3. The merge deploys** `api`, `ui` and `db-backup`. The API is down for a moment and everyone is signed out. The new agent then runs on the present bundle: names in FastAPI are looked up, and Starlette's and Pydantic's stay "may come from".

**4. The names file, only after step 3 is live** (the code now live refuses a manifest with a new field)
1. `gh release download index-fastapi-0.168.4 --dir WORK` (or the newer release, if the nightly update has moved on), and check its SHA-256 against Railway's `SERVE_BUNDLE_SHA256`.
2. Unpack it, add the names with the command from step 1, and pack it: `uv run codegraph serve pack WORK/fastapi-2d6a884 --out codegraph-index-fastapi-0.168.4.tar.gz`. It prints the new SHA-256. **The file must keep this name:** the nightly update reads the release from it.
3. `gh release create index-fastapi-0.168.4-names codegraph-index-fastapi-0.168.4.tar.gz`
4. The address: `https://api.github.com/repos/avivamidor1/CodeGraph-RAG/releases/assets/ID`, with the ID from `gh api repos/avivamidor1/CodeGraph-RAG/releases/tags/index-fastapi-0.168.4-names --jq '.assets[0].id'`.
5. Railway → `codegraph-demo` → `api` → **Variables**: write down the two old values, set `SERVE_BUNDLE_URL` and `SERVE_BUNDLE_SHA256`, **Deploy**. The index is the same, so Qdrant is not restored.

**5. Check:** the site's `/status` says ready and 0.168.4; "What does `WebSocket.iter_json` do?" is answered as Starlette's; "How do I schedule a job with `@app.cron`?" is refused; the next nightly run is green.

**6. Going back:** first put the two old values back and deploy, then redeploy the previous `api` and `ui` deployments in Railway. In the other order the old code refuses the new archive.

## Sub-tasks
| # | Sub-task | Details | Effort |
|---|---|---|---|
| RV.1 ✅ | Diagnosis | This file | high |
| RV.2 ✅ | R1: "not found" only for a real gap | Kept; see "Results". A test that shows the problem, the smallest fix, before and after, every case that improved or got worse, then stop | medium |
| RV.3 ✅ | R2: missing features stated with evidence | Three free changes made (RV.3a to RV.3c); passed its four rules in RV.3d | high |
| RV.3d ✅ | The answer-model experiment | R2 passes; Sonnet makes fewer wrong claims; Haiku stays the default (the user) | high |
| RV.4 ⏭ | R3: writing rules | Possible future work; not done on this branch (the user, 2026-12-25) | medium |
| RV.5 ⏭ | R5: look up named gaps | Possible future work; not done on this branch (the user, 2026-12-25) | high |
| RV.6 ✅ | **Stop and re-estimate** | Done by the experiment: the user closed Phase 2 here | medium |
| RV.7 ⏭ | R4: the self-check | Possible future work; not done on this branch (the user, 2026-12-25) | high |
| RV.8 ⏭ | R6: no bare refusal while there are chunks | Possible future work; not done on this branch (the user, 2026-12-25) | medium |
| RV.9 ⏭ | R7: graph | Possible future work; not done on this branch (the user, 2026-12-25) | high |
| RV.10 ⏭ | R8: merge | Possible future work; not done on this branch (the user, 2026-12-25) | medium |
| RV.11 ⏭ | R9: follow-up rewriting | Possible future work; not done on this branch (the user, 2026-12-25) | medium |
| RV.12 ✅ | The answer score | A new metric from the saved marks; the formula is the user's, fixed before the experiment's results | medium |
| RV.13 ✅ | Final check | $2.33; the gate passes. One uncached run of release-v2 on the frozen agent, both judges, cap $2.45; compared with the baseline | medium |
| RV.14 ✅ | Held-out questions | $0.40; 34 of 36 fully correct against 29; the user's rule is met: good to merge | medium |
| RV.15 | Pull request and deployment | Steps above; the bundle code is still to be written; nothing pushed before the user says so | medium |

## Ledger
| Spent | |
|---|---|
| Phase 1 | $0 |
| R1: one try on 11 dev questions | $0.026 |
| R1: the panel, both arms | $0.166 |
| R1: Haiku judges both arms | $0.072 |
| R2: the whole agent on 6 dev questions | $0.025 |
| R2: the real questions once, for their contexts | $0.066 |
| R2: a first attempt over the rate limit, answers lost | $0.144 |
| R2: the panel, four runs | $0.242 |
| R2: Haiku judges all of it | $0.098 |
| R2: the corrected sentence, judged twice for two cases | $0.003 |
| The answer-model experiment | $1.877 |
| The final check | $2.328 |
| The held-out run | $0.404 |
| **Total** | **$5.451** ($0.263 for R1, $0.577 for R2, $1.877 for the experiment, $2.328 for the final check, $0.404 for the held-out run; the last three count against the $5, which leaves $0.39) |
