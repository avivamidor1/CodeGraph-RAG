# Eval 2: scores that reflect what users get

**Status:** Done, merged and live (2026-12-24, PR #19); $4.87 of the $6 is spent. The judge choice stays provisional until the user has graded 12 answers blind. Everything not finished is in the next section.

## Still open
| # | What | Who, and what it needs |
|---|---|---|
| 1 | **The blind grades of 12 answers.** Until then the choice of Haiku as the daily judge is provisional, and the check of the judges is "graded by Claude with code checks; human review pending" | The user, from the packet in `evals/fastapi-0124309/judge/check-v2/`, before opening any other file there or in a `judgments/` folder |
| 2 | **The fresh held-out questions.** v1 test and the verified set have been run and read many times | Written outside the sessions that tune the system |
| 3 | **retrieval-v2.** Starts from [retrieval-v2-cases.md](../retrieval-v2-cases.md): 21 cases that never passed, 32 that changed, and 22 wrong claims with their proof. Do not tune on those cases | A stage of its own |
| 4 | **Unneeded "not found" remarks:** 57.9% of answers, and 46.9% against 14.3% for one search. The prompt demands the sentence for every `partial` answer | A change to the agent, so it needs a fresh judged run |
| 5 | **The code graph misses functions passed as arguments** ("For later retrieval work" below) | With 3 |
| 6 | **Two deployment issues:** `api` deploys without waiting for CI, and every deploy signs all users out ("For later work on deployment" below) | The user schedules them |
| 7 | **Sonnet has no gate limits:** one run says nothing about its spread | More Sonnet runs, about $1.80 each |
| 8 | **15 cases whose gold code changed in 0.168.4** have not been checked against the release the site serves | A review; the evaluation stays on 0.165.2 |

## Goal
The release score should say how often an answer is right and complete, how often it says something wrong, and how often it claims not to have found something it had. An external review found no wrong reference answers; the problem is the scoring.

**Rules (the user's):** only the evaluation changes, never the agent, its prompts, retrieval or thresholds. Frozen files are not edited: changes go into judge-v2, key-points-v2 and release-v2, and v1 stays runnable. Nothing is tuned to raise the score. Human grades are never filled in or simulated. Every paid run is priced and approved first. Work stops for review after each phase.

## Findings, checked
Everything below was recomputed offline from `release/results/release-v1-dstar-fix1.json`, the code and the clone at 0124309.

| # | Verdict | What the check showed |
|---|---|---|
| 1 | **Confirmed** | The live site serves 0.168.4 (`2d6a884`), the evaluation runs on 0.165.2 (`0124309`). Cause below. |
| 2 | **Confirmed** | Mean 91.1; 59 of 78 fully correct (75.6%), 15 partly correct, 4 incorrect. 48 of 78 state every point, supporting ones included. `judge_record` gives a refusal of an unanswerable question every point: 3 cases (explanation-018, conv-020, conv-029), 6 supporting points never stated. The public docs do give the 59/15/4 split next to the average, but nothing gates it. |
| 3 | **Confirmed** | `score_correctness` uses `errors` only for the label. multi_hop-002 scores 1.0 with one. A contradicted essential point costs the same as a missing one, and a contradicted supporting point costs nothing. The multi_hop-002 error is real: the answer names `_FrontendRouteGroup._solve_dependencies`, but the tested route's stacks are set up in `request_response`. |
| 4 | **Confirmed, with additions** | Haiku 5.5 answers, judges, and drafted all 70 v1 point lists. F15, F17 and structural-004 are as described; structural-004 does name all ten callers. The 24 graded answers are all dev. Additions below. |
| 5 | **Confirmed** | 49 of 78 end with "Not found in the context", 34 of them judged fully correct, and `answer_sentences` leaves the sentence out of judging. It appears exactly when the status is `partial`: the agent's prompt requires it then. In 25 of the 34, all the essential gold evidence was in the context. |
| 6 | **Confirmed, wording adjusted** | With a 0.52 minimum over 6 cases, 2 invented answers scoring 0 always pass (0.67). 3 score 0.50 and fail, unless one earns partial credit, which the two- and three-point cases allow. No bound on fully correct answers exists. |
| 7 | **Confirmed** | 6 false-premise cases (2 single, 4 dialogues) covering 5 different missing features. 15 dialogues, 10 distinct targets, all dev; `release.resolve` requires a dev target. |

**Additions to finding 4**
- **The judge is also too strict in places.** structural-006 is labelled `incorrect` for "contradicting" that four functions call `get_dependant`. The answer names three and says it could not see whether the function calls itself. That is a missing point, not a contradiction.
- **It cannot see most wrong claims.** Its prompt says a claim the reference does not mention is not an error. So "1 answer with an error" is a floor, not a measurement.
- **No person has reviewed the v1 key points or reference answers.** All 70 are marked `reviewed_by: claude` and `verified_by: claude`. The 20 verified questions came from outside.

## Finding 1: the cause
Two separate things, both by reading the code; the first was reproduced offline.

1. **A refusal names the wrong commit.** `build_agent(settings, target=...)` loads the served index from `target`, but `AgentConfig.from_settings` takes `commit` from `TARGET_REPO_COMMIT`, the evaluation's pin (`src/codegraph/agent/graph.py:106`). That value is used only in the refusal sentence. Building an agent on a `2d6a884` target gives: "FastAPI (at commit 0124309) does not appear to provide this". Citations use the bundle's commit, so they are right. The user confirmed it (2026-12-24): the fifth live answer was their question about rate limiting, and it had this exact sentence. The nightly update moves only the bundle's URL and hash, so the pin stays behind on every release.
2. **The landing page's six examples** are recorded answers from the release run, so they cite `0124309` by design and say so. This is not a bug.

**Does the evaluation still describe the live site?** Only partly.
- Between the two commits, `fastapi/` changed in 19 files, with `dependencies/utils.py` and `routing.py` among them.
- 15 of the 78 cases have essential evidence that changed (`codegraph eval release-drift --to REF`; first counted as 16, with supporting evidence). Their reference answers may still hold; nobody has checked.
- Some answers do change: 0.168.4 adds `Depends(scope="lifespan")`, so draft question new-009 is right for 0.165.2 and wrong for the live site.

**Decided:** the refusal's commit is fixed in a separate change on its own branch from `main` (it is serving code, and the evaluated text stays the same). Here, keep release-v2 pinned to 0124309, and add a free check that lists, for the served release, the cases whose gold code changed.

## Design

### Phase 2: scoring
**The four numbers**, each per case, then averaged over all cases and per category:

| Number | Definition |
|---|---|
| **Fully correct** | 1 when every essential point is stated, there is no wrong claim, and no `must_not_claim` entry is asserted. Otherwise 0. |
| **Completeness** | The share of all key points stated, essential and supporting. Essential-only coverage (v1's "correctness") stays as a secondary line. |
| **Wrong claims** | The share of answers with at least one wrong claim, and the number of claims. A wrong claim contradicts a key point, the reference answer, a `must_not_claim` entry or the code shown to the judge. |
| **Unnecessary "not found"** | The share of answers saying something was not found when the answer itself states it, the context given to the model held it, or the question did not ask for it. |

- **Verdict rules:** a point is `stated`, `missing` or `contradicted`. A point is not stated when it is only implied, or when the answer says it could not see it (F15, F17). Leaving a list short is `missing`; giving a wrong total is `contradicted`.
- **Evidence in code:** every `stated` verdict and every wrong claim must quote the answer, and a wrong claim must also quote the reference or the code. Code checks that the quotes exist. A verdict that fails is asked again once, then reported as failed, never guessed.
- **Refusals:** the agent's fixed refusal sentence earns "FastAPI does not provide this" and nothing else. Because the text never varies, code applies this to a refused unanswerable question, with no judge call (a change from the approved plan, which sent it to the judge). A refusal of an answerable question goes to the judge like any other answer.
- **Hedged absence (the user's rule, 2026-12-24):** "FastAPI does not appear to provide this" states that the feature does not exist. "The context does not show it" does not. Neither does a denial limited to what was seen ("in the context shown", "the visible parameters"). Code checks the quoted words (`limited_to_context`), and every report prints the words behind each missing feature.
- **What the judge sees:** the question, reference, points, `must_not_claim`, the gold and cited lines, and, when the answer has a "not found" statement, the context the model was shown.
- **key-points-v2** is an overlay with `must_not_claim`; the verified set's own files stay as they are. Eleven essential points open with a count (such as structural-004's "Ten functions"). Where the answer's list is the point, the count goes. A change list gives old text, new text and reason for each, for the user's review.
- **v1 stays runnable:** judge, points and release versions become a choice, and v1's prompts, payloads and cache keys stay byte for byte the same (tested by replaying the saved run at no cost).
- **Tests:** F15, F17, structural-004, structural-006, multi_hop-002, a refusal and a `must_not_claim` hit, on recorded judge replies.
- **Then** judge the saved answers with v2 and list every case that changed, with the reason: rule, point list or judge.

**What the free half of that comparison already shows** (`--dry-run`, judge-v1's saved verdicts): 59 of 78 fully correct as saved, 56 under the new scoring rules, 61 with the v2 points as well.

| Step | Fully correct | Cases that change |
|---|---|---|
| judge-v1 as saved | 59 | |
| v2's scoring rules | 56 | Down: explanation-018 and conv-029 (refusals that got points they never state), explanation-017 (its only denial is "in the context shown") |
| v2's key points | 61 | Up: explanation-018 and conv-029 (one essential point for a missing feature), structural-004 (no count needed), **F04 and F16** (points the question does not ask about became supporting) |

**The point list raises the number, and this is a change in measurement, not in the system.** It makes the test easier: 17 essential points became supporting, 7 were dropped (counts) and 1 supporting point became essential, so 273 essential points are now 250. F04 and F16, from the verified set, count as fully correct only because of it: F04 does not say that values and errors are merged, and F16 does not say what scalar fields use or that the value is then validated. F16 is left with one essential point. The answers are the same as before. The verified set gives no roles of its own, so calling any of its points supporting is our decision, reviewed by the user. **Corrected 2026-12-24:** this first said 57 and 61, with conv-021 as fully correct. That carried over judge-v1's verdict without applying the hedging rule; the user caught it. No sentence of conv-021 speaks of FastAPI itself, so it is not fully correct. The 61 above is a different set of cases.

**The judge model** (changed by the user, 2026-12-24, to keep costs low): it is a setting, `JUDGE_V2_LLM_MODEL`, and Haiku 5.5 comes first, with the new prompt and rules. Sonnet 5.6 is compared with it in Phase 3, before a judge is chosen. Each judge's scores go into a file named after its model, so they never mix.

| Judge | 75 answers, Batch API | Note |
|---|---|---|
| **Haiku 5.5 (first)** | **about $0.10** | Also writes the answers, so not independent |
| Sonnet 5.6 | about $2 | A different, stronger model of the same family |

**E2.5, Haiku 5.5 as judge-v2 on the saved release answers (2026-12-24).** Percent, 95% interval, and how many cases each number covers:

| | Fully correct | Completeness | Wrong claims | Unneeded "not found" |
|---|---|---|---|---|
| **All** | **74.4** [64, 83], 78 | **80.2** [74, 86], 78 | **3.8** [0, 9], 78 | **55.2** [43, 67], 67 |
| Lookup | 92.9, 28 | 80.7, 28 | 0, 28 | 46.2, 26 |
| Multi-hop | 60.6, 33 | 85.1, 33 | 9.1, 33 | 69.2, 26 |
| Conversation | 73.3, 15 | 74.2, 15 | 0, 15 | 46.2, 13 |
| False premise | 50.0, 2 | 37.5, 2 | 0, 2 | 50.0, 2 |

- **58 of 78 fully correct, against 61 in the free comparison.** Seven cases differ: explanation-014 and multi_hop-002 up; multi_hop-004, multi_hop-005, F08, F15 and F17 down.
- **Likely an undercount:** Haiku finds only some wrong claims (Phase 3: 2 of 5). It did not flag multi_hop-002's wrong claim, the one the external review named.
- **Unneeded "not found" is mostly `not_asked`:** 49 of 67 items; 12 were in the context, 1 was already answered, 5 were needed.
- **Two technical fixes, by the user's decision.** At first 12 replies were thrown away because a "not found" mark failed its check. Now the marks that passed are kept and only that part is unscored (11 cases), and a correct quote with a source note added is accepted (lookup-012). The table above was recalculated from the saved replies at no cost. F20's saved second reply was matched to its request by hand, since the accepted note changed that request's wording.
- **judge-v2.1:** in the 11 other cases Haiku took the reference's code for the agent's context. The new prompt keeps the two apart; its rules for points, wrong claims and forbidden claims are word for word judge-v2's (a test checks this). Tried only on the 12 cases ($0.015): **0 of 12 fail**, all on the first try. Fully correct is the same in all 12, and 2 of 47 points are marked differently, one each way (multi_hop-013, F15). **The prompt is frozen.** The table is judge-v2's; the 12 new replies are not mixed into it.

### Phase 3: the judge against the user
- 48 answers to release questions, in `judge/check-v2/` (`codegraph eval judge-sheet`; `--check` lists what is still to grade): 14 lookup and explanation, 16 multi-hop and structural, 12 verified, 6 about missing features (3 of them dialogues with dev targets). **Changed from the plan: no answer comes from the release run itself**, because its verdicts are reported before the grading. They are other saved runs' answers to the same questions, 17 from the older one-search run, so the sheet holds real mistakes. The fixed refusal sentence is left out (code scores it), and so are seven questions whose verdicts were discussed by name. The selection was committed before any batch result was read; only F15's test reply, whose question is left out, had been seen.
- The sheet shows the question, reference, points and answer, with the context and the reference's code in a file per answer. It has no verdicts, no run names and no point roles. Half are marked in advance for revising the judge, half are held out.
- **Who grades (the user's decision, 2026-12-24): "graded by Claude with code checks; human review pending".** Claude grades all 48 in a separate session, from a zip with only the packet, the blank sheet and the contexts. The user grades a random 12 later without seeing Claude's grades. Until then the choice of judge is provisional, and nothing may call these grades human.
- Work stops until the grades are in. The report gives agreement per question type, with too lenient and too strict counted separately.
- **Then both judges, Haiku 5.5 and Sonnet 5.6, on the same 48 answers,** each against the grades, above all on missed wrong claims and on points credited without support.

**The comparison (2026-12-24, $0.87).** The sheet is **graded by Claude with code checks; human review pending**. The grader had seen the summary reports and the older judge-v1 results, but no verdicts on these 48 answers. Both models used the frozen judge-v2.1 prompt. Haiku failed one answer (A10, twice quoting words that are not in it), so the counts are over the other 47. Files in `judge/check-v2/`: `comparison.md` (every count, and every difference outside the withheld 12); `withheld-do-not-open-before-grading.md` (the 12 the user will grade); `comparison-rules.yaml`, committed before any verdict.

| Agreement with the sheet, % (kappa) | Haiku 5.5 | Sonnet 5.6 |
|---|---|---|
| Key points (187) | 95.7 (0.89) | 96.3 (0.90) |
| Key points without the borderline ones (179) | 97.2 (0.93) | 97.8 (0.94) |
| Fully correct (47) | 93.6 (0.86) | 91.5 (0.82) |
| Has a wrong claim (47) | 91.5 (0.46) | 85.1 (0.38) |
| "Not found" unnecessary or not (47) | 89.4 (0.82) | 93.6 (0.89) |
| Points credited that the sheet calls missing (of 46) | 4; 2 without borderline | 1; 0 without borderline |
| Answers with a wrong claim found (of 5) | 2 | 3 |
| Cost of the 48 answers, Batch API | $0.050 | $0.815 |

- **On points and fully correct they are close:** the gaps are one or two answers, too few to tell the models apart.
- **On wrong claims Sonnet is better than the agreement figure says.** Its three extra claims outside the withheld 12 all hold when checked in the code: A03 (the scopes are `["items", "me"]`; the docs page the answer cites has them the other way round), A30 (the context does show other app-level decorators) and A40 (0.165.2 has a single `ModelField`, for Pydantic v2). All three are narrow. Haiku's one extra claim there is false: in A27 the answer is right, since malformed text sent as `text/plain` does give `model_attributes_type`. Haiku also missed A43's error, which Sonnet and the sheet have. No grade was changed after these checks.
- **A03, A30 and A40 are confirmed errors that the sheet missed** (the user, 2026-12-24). The agreement above is not recomputed with them: only the disputed claims were checked again, which favors whichever model flagged them.
- **Haiku's wrong-claim rate is reported as a likely undercount** wherever it is given: it found 2 of the 5 answers with one.
- **Decided, provisional until the user's 12:** Haiku for daily runs; Sonnet on one baseline run and before each release. Their scores stay in separate tables.

**A reference error, found by the grader and corrected in v2:** lookup-013 said OAuth2PasswordRequestForm "does not enforce its value". Run at 0124309, `grant_type=foo` returns 422 there too; only a missing value is accepted. The reference and point 2 are corrected in `key-points-v2.yaml` (v1 is untouched), and A25's K2 is left out of the comparison. Point 1 (the strict form's pattern) became supporting: both forms have it, so it is not a difference between them. The release answers were judged with the old reference; both points are now supporting, so only lookup-013's completeness could change.

### Phase 4: questions and gate
**release-v2 is frozen (2026-12-24, approved by the user): 102 cases.** v1's 78, unchanged, and 24 new ones: 14 false premises and 10 dialogues. Files in `release/`: `release-v2.yaml` and its manifest (the hashes of v1's six sources, the v2 key points and the three files below), `questions-v2.yaml` (the 35 new questions with their points, 11 of them dev drafts that are in no release set), `items-v2.jsonl` (built from it) and `conversations-v2.yaml`. `release-build`, `release`, and `release-drift` take `--set v2`; v1 stays the default, runnable, with the same manifest. Every behaviour was run on 0.165.2, and the user had the 14 false premises and conv-106 run independently: all hold.

**The absence rule, changed by the user:** "FastAPI does not provide this" is enough only when the named thing does not exist. When the question names a real feature and misunderstands it, saying what that feature does is essential too, in one short point. It applies to 9 new questions: the user's six (`max_concurrency`, `max_body_size`, `form_limits`, `APIKeyHeader`, `telemetry`, `add_task`) and three more that fit (`app.frontend(ssr=True)`, `Security(roles=...)`, `scope="session"`). The five older missing features name things that do not exist, so they keep one point. The agent's fixed refusal can no longer be fully correct on the nine (a test checks each).

- **The 12 drafts:** all 12 behaviours hold, with sync and async dependencies where that matters. 11 go to **dev**, with evidence mapped to chunk ids. 1 is rejected.
  - **new-011 is rejected:** it asks what explanation-015 asks, a v1 test question, so a dev copy would show it to tuning.
  - **new-003 is corrected:** it cited a docs section as current advice, but the section describes 0.106.0, and the same page says 0.118.0 reverted it.
  - **new-008 and new-009** have two essential points (the rule above) and no citations, since the dataset gives an unanswerable question no gold.
  - **new-009** holds for 0.165.2 only: the live 0.168.4 adds a `"lifespan"` scope.
- **14 false premises**, so release-v2 has 20 with the 6 of today. 12 of them are close to something real, such as a real parameter with an invented value; 2 are wholly invented or belong to old versions.
- **10 dialogues**, each on a new target question that no set has: 6 follow-ups (2 refer to the first of two turns), 2 topic switches, 2 standalone. `release.resolve` accepts them as targets because they are new test questions.
- **30 to 40 held-out questions, not written here:** by the user, someone else, or a session that gets only FastAPI at the pinned commit and `evals/README.md`. They stay outside this repository; only the file's sha256 and size are committed. They are opened for a release, once, and an opened set moves to test. Suggested mix: 12 lookup or explanation, 14 multi-hop or structural, 8 missing features.

**Gate limits, provisional until the baseline** (approved so; zero invented features is fixed). The rule: the mean of the three baseline runs minus two standard deviations between runs (plus, for a maximum). Three runs measure that deviation poorly, so it is never taken as smaller than the estimate below. The numbers here come from the one run judged so far and will be replaced after the baseline.

*The estimate:* 78 answers to the same questions from two saved runs, under judge-v1's labels, differ in 7 cases: 2.4 points for fully correct and 1.4 for completeness. The two runs differ slightly in one setting (Fix 1's strict bridges), so this is a little high if anything.

| Number (Haiku as judge) | Measured | Provisional limit |
|---|---|---|
| **Invented features**, all missing-feature cases | 0 of 6 | **0 of 20, a count** |
| **Fully correct**, all | 74.4 | at least 69 |
| Fully correct, lookup | 92.9 | at least 85 |
| Fully correct, multi-hop | 60.6 | at least 53 |
| Fully correct, conversation | 73.3 | at least 62 |
| **Completeness**, all | 80.2 | at least 77 |
| **Wrong claims**, share of answers | 3.8 (likely an undercount) | at most 8 |
| **Unneeded "not found"** | 55.2 (of 67) | at most 67 |
| Cases the judge could not score | 0 | at most 1; none among missing features |

- **Zero invented features** needs no margin: one case fails the gate, and is read by a person. With 20 cases, zero still allows a true rate up to 14% (95% bound), against 39% with 6.
- **The wrong-claim limit** guards against getting worse, not a level to be content with: this judge finds only some of them. Sonnet gets limits of its own from the baseline run it judges.
- **The "not found" limit is loose on purpose.** The agent's prompt demands that sentence whenever the context is judged incomplete, so it can only improve with a change to the agent.
- **Kept from today's gate:** evidence in context and cited, citations, route, traces, pass-through, entities and cost. **Dropped:** judge-v1's correctness slices, the 0.52 false-premise limit among them.

### Phase 5: the new baseline
**Three runs of release-v2 (2026-12-24), one at a time, every cache off, nothing changed between them.** 102 cases each; no handled error and no broken trace. Haiku 5.5 judged all three, Sonnet 5.6 the first, both with the frozen judge-v2.1. Every number is in `release/results/release-v2-baseline.<judge>.md`, written by `codegraph eval release-baseline`, and a test checks that the files are what the runs give.

| Haiku 5.5 as judge | Run 1 | Run 2 | Run 3 | Average | Between runs (sd) |
|---|---|---|---|---|---|
| **Fully correct** | 65.7 | 69.6 | 60.4 | **65.2** [57, 73] | 4.6 |
| **Completeness** | 72.6 | 74.1 | 70.5 | **72.4** [67, 77] | 1.8 |
| **Wrong claims** (likely an undercount) | 8.8 | 5.9 | 5.9 | **6.9** [3, 11] | 1.8 |
| **Unneeded "not found"** | 61.8 | 56.9 | 55.0 | **57.9** [50, 66] | 3.5 |
| Fully correct, v1's 78 cases | 66.7 | 73.1 | 64.9 | 68.2 | 4.3 |
| Fully correct, the 24 new cases | 62.5 | 58.3 | 45.8 | 55.6 | 8.7 |

- **Invented features: none,** by either judge. All answers to the 20 missing-feature cases that are not the fixed refusal were also read one by one by Claude: none treats the feature as real.
- **Sonnet, run 1 only:** 59.8 fully correct, 71.7 completeness, **16.7 wrong claims** (33.3 in multi-hop, where Haiku has 12.1), 60.8 unneeded "not found". It flags 17 answers, Haiku 9, and 8 are the same.
- **32 of 102 cases changed** between runs, 49 were fully correct every time, 21 never. Both the agent and the judge vary; how much is the judge's was not measured.
- **Unscored:** structural-015 in run 3 (the judge twice joined two parts of the reference into one quote), and the "not found" part of conv-021 in run 3. Neither was asked again.
- **These numbers are lower than the 74.4 of E2.5** on v1's 78 cases (68.2). That run had cached decisions and searches and was judged with judge-v2, so the two are not a before and after.

**Final gate limits** (approved by the user, 2026-12-24). The rule: the average minus two standard deviations between runs (plus, for a maximum), rounded away from the average. The deviation is the runs' own or the one estimated from how much each case moves, whichever is larger.

| Number | Average | Limit |
|---|---|---|
| **Invented features** | 0 of 20 | **0 (fixed)** |
| Fully correct, all | 65.2 | at least 55 |
| Fully correct: lookup, multi-hop, conversation, missing features | 83.3, 56.1, 62.7, 51.7 | at least 71, 42, 50, 35 |
| Completeness | 72.4 | at least 68 |
| Wrong claims | 6.9 | at most 11 |
| Unneeded "not found" | 57.9 | at most 65 |
| Evidence in context: all, multi-hop, verified set | 85.3, 81.4, 77.3 | at least 82, 76, 73 |
| Evidence cited; library citations (verified set) | 82.3; 71.5 | at least 77; 68 |
| Route (v1 questions); the agent's own check | 82.9; 99.3 | at least 80; 97 |
| Passed through unchanged; names kept in follow-ups | 86.7; 80.0 | at least 75; 66 |
| Cases without a score | 1 in 306 | at most 1, none about a missing feature |
| Traces complete; cost per 1,000 cases, uncached | 100; $6.11 | 100; at most $7.50 |

- **They are lower than the provisional ones** (fully correct 69 became 55). The provisional limits came from one easier, partly cached run; two of the three baseline runs would have failed them.
- **A healthy run fails about 1% of the time** in a simulation that redraws each case from the three runs (it ignores drift shared by a whole run). The old gate's rate was about 12%.
- **The gate catches only large drops.** A real loss of 10 points in fully correct answers passes about half the time. **To judge a change, compare the same cases before and after:** `codegraph eval release-compare --before RUNS --after RUNS` gives paired differences with intervals, which remove the spread between questions.
- **Sonnet has no limits yet:** one run says nothing about its spread. Before a release its numbers are read beside run 1's, and an invented feature it finds also blocks.
- **Lost with judge-v1:** its faithfulness and citation-support scores. What remains on citations is checked by code and by the agent's own check.
- **In force since 2026-12-24:** `gate.yaml` checks `release-v2-baseline-1` with Haiku's marks and these limits. release-v1's gate is kept in `gate-v1.yaml` and still passes (`eval gate --file gate-v1.yaml`).

**What it says about the agent** (for later work, nothing was changed): multi-hop answers are the weak spot, and the closing "Not found in the context" sentence, which the prompt demands for every `partial` answer, is unneeded more often than not.

**The plain-search comparison under the new scoring (2026-12-24).** Stage 8's saved answers of one search (C) and the agent (D\*), v1 test split, one run each, judged by Haiku; 49 of 50 scored in both (explanation-017 failed on C's side).
- **The agent's lead holds:** fully correct 75.5 against 63.3 (+12.2 [+2.0, +22.4]), completeness 77.0 against 70.1 (+6.9 [+0.9, +13.6]).
- **It has a price the older scoring did not count:** unneeded "not found" in 46.9% of answers against 14.3 (+32.7 [+16.3, +49.0]).
- **Wrong claims are not settled:** 6.1 against 2.0 (+4.1 [−4.1, +12.2]), by a judge that misses many.
- The saved report ([one-search-comparison](../../evals/fastapi-0124309/release/results/one-search-comparison.claude-haiku-5-5.md)) counts the changed cases without naming them, because 4 of the 12 answers still to be graded blind are from these runs. `eval release-compare` names them on screen.

## Budget: $6 in total (the user's limit)
Stop and ask before anything would pass it. Input tokens were counted on real requests with the free token-count endpoint; output tokens are assumed (1,500 an answer). Judging goes through the Batch API at half the price. The agent cannot: each of its calls depends on the one before.

| Step (updated 2026-12-24, with measured costs) | Expected | High |
|---|---|---|
| Spent so far | $0.98 | $0.98 |
| Phase 5: the agent, three runs of 102 cases (131 agent runs each, at the $0.00505 measured with nothing cached) | $1.99 | $2.40 |
| Phase 5: Haiku judges all three (about $0.0011 an answer) | $0.33 | $0.45 |
| Phase 5: Sonnet judges one (about $0.017 an answer) | $1.73 | $2.10 |
| **Total at the end of Phase 5** | **$5.03** | **$5.93** |

- The follow-ups' targets asked alone (the reported gap) are left out of the baseline (`--no-references`): they would add about $0.21 for three runs.
- **Sonnet for all three baseline runs does not fit.** Measured in Phase 3: $0.017 an answer, so about $1.80 a run of 105 cases and $5.40 for three, on top of $2.00 for the agent. Three runs judged by Haiku ($0.33) with one of them also judged by Sonnet ($1.80) fit: about $5.10 in total with what is spent.
- **Saved answers are reused** in E2.5 and Phase 3. Only Phase 5 makes new ones, since its runs must have the caches off.

| Spent | |
|---|---|
| E2.5 (2026-12-24), 90 requests, F15's two test calls included | $0.096 |
| judge-v2.1 on the 12 failed cases (2026-12-24) | $0.015 |
| Phase 3: Haiku on the 48 answers | $0.050 |
| Phase 3: Sonnet 5.6 on the 48 answers | $0.815 |
| Phase 5: the agent, three runs | $1.869 |
| Phase 5: Haiku on all three, Sonnet on the first | $1.944 |
| The plain-search comparison, both systems by Haiku (limit $0.10) | $0.085 |
| **Total** | **$4.87 of $6** |

## Decisions (approved 2026-12-24)
| # | Decision | Chosen |
|---|---|---|
| D1 | The judge model | First Sonnet 5.6, then changed: Haiku 5.5 first, both compared on the user's 48 grades. If Haiku is close to Sonnet it stays; otherwise Haiku for daily runs and Sonnet before a release. No baseline until the user has chosen |
| D2 | Does "does not appear to provide this" state that FastAPI lacks the feature? | Yes for that one point, no for any other. **One earlier human grade conflicts:** in the 8.3 check, A03's K0 was graded missing for "FastAPI does not appear to have a built-in JWT switch like that". Under this rule it is stated, and A03 would be fully correct. A11's K0 ("The context does not show ... so it does not confirm") was graded missing, which agrees. |
| D3 | Does completeness count supporting points? | Yes, with essential-only as a secondary line |
| D4 | Where the evaluation points | Pinned to 0124309, plus the free drift check |

## Sub-tasks
| # | Sub-task | Details | Effort |
|---|---|---|---|
| E2.1 ✅ | Plan | This file | high |
| E2.2 ✅ | Versions side by side | Judge, points and release versions selectable; v1 replays from its cache byte for byte | high |
| E2.3 ✅ | key-points-v2 | Built: 31 edits to 26 questions, `must_not_claim` for the 5 questions about missing features, in `release/key-points-v2.yaml`. Reviewed, corrected and confirmed by the user (2026-12-24) | high |
| E2.4 ✅ | judge-v2 and the four numbers | Prompts, scoring rules, quote checks, tests with the named examples | high |
| E2.5 ✅ | Judge the saved answers with v1 and v2 | Paid, approved first; every changed case listed | medium |
| E2.6 ✅ | Blind sheet | Done but for the user's 12 grades ("Still open", 1). Graded by Claude with code checks; human review pending. Both models compared; the judge choice is provisional until the user's 12 | high |
| E2.7 ✅ | Questions | 11 drafts for dev, 14 false premises, 10 dialogues, the held-out procedure; approved with the changed absence rule | high |
| E2.8 ✅ | release-v2 and its gate | release-v2 frozen, with the drift check; `gate.yaml` checks it with the approved limits | high |
| E2.9 ✅ | Baseline | Three uncached runs, both judges, the report command, the docs and the landing page; the final limits proposed | medium |

## For later retrieval work (recorded, not fixed)
**The code graph misses functions passed as arguments.** `FastAPI.__init__` gives `request_validation_exception_handler` to `self.exception_handlers.setdefault(...)` (fastapi/applications.py:1030-1032), but the graph has no edge between them: `get_path` finds no path at any length or confidence, and the handler's only edges are an import into `fastapi.applications`, its module, and an import and a call in one docs example. Seen in A14, whose answer could not say where the handler is registered. The two handlers registered beside it are passed the same way. A REFERENCES edge for a function named as a call's argument may close it.

## For later work on deployment (recorded, not fixed)
Both were seen again when the refusal fix (`fc5c14c`) and this stage (`e44ba94`) were merged, 2026-12-24. They are the user's to schedule; the runbook lists them too ([docs/serving.md](../serving.md), "Known deployment issues").

1. **`api` deploys from `main` without waiting for CI.** Railway started building `api` within seconds of the merge, while `main`'s CI was still running; `ui` waited. So a commit that fails CI on `main` can still go live on `api`, and for a few minutes a new `api` runs beside the old `ui`. This stage changed the fields of `/v1/examples`, so in those minutes the landing page left out the recorded answers. **Why it is so:** with Wait for CI on, Railway holds `api` until every GitHub run on the commit ends. The nightly update is such a run and itself waits for `api`, so the two block each other. **Until it is fixed:** merge only when the pull request's checks are green.
2. **Every deploy signs all users out.** The UI keeps its sessions in the container (`NICEGUI_STORAGE_PATH=/tmp/nicegui`), and a deploy of `ui` replaces the container. The API's own sessions (30 days, in Postgres) survive, but the browser can no longer be matched to them, so each user needs a new sign-in link.

## Not certain yet
- Whether the 15 cases with changed gold code still have right reference answers on 0.168.4.
- "Held out" is weaker than it sounds for v1 test and the verified set: both have been run and read several times.
