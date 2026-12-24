# Eval 2: scores that reflect what users get (plan)

**Status:** Phase 1 approved by the user (2026-12-24) with all four recommendations. Phase 2 is in progress. Branch `eval-02-honest-scoring`.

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
- 16 of the 78 cases have gold code that changed (12 multi-hop, 4 lookup). Their reference answers may still hold; nobody has checked.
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
- **Hedged absence (the user's rule, 2026-12-24):** "FastAPI does not appear to provide this" states that the feature does not exist. "The context does not show it" does not.
- **What the judge sees:** the question, reference, points, `must_not_claim`, the gold and cited lines, and, when the answer has a "not found" statement, the context the model was shown.
- **key-points-v2** is an overlay with `must_not_claim`; the verified set's own files stay as they are. Eleven essential points open with a count (such as structural-004's "Ten functions"). Where the answer's list is the point, the count goes. A change list gives old text, new text and reason for each, for the user's review.
- **v1 stays runnable:** judge, points and release versions become a choice, and v1's prompts, payloads and cache keys stay byte for byte the same (tested by replaying the saved run at no cost).
- **Tests:** F15, F17, structural-004, structural-006, multi_hop-002, a refusal and a `must_not_claim` hit, on recorded judge replies.
- **Then** judge the saved answers with v2 and list every case that changed, with the reason: rule, point list or judge.

**The judge model.** Prices are from Anthropic's pricing page (2026-12-24). The cost per 78 answers is an estimate from judge-v1's measured tokens plus the added code and context; the first few calls will correct it.

| Judge | Per 78 answers | Note |
|---|---|---|
| Haiku 5.5 | about $0.15 | The answering model: not independent |
| **Sonnet 5.6 (recommended)** | **about $2.50** | A different, stronger model of the same family |
| Opus 5.6 | about $5 | For a second opinion on disputed cases |
| Another vendor | not priced | Most independent; needs a new API key and client |

The Batch API halves these prices. Sonnet is still a Claude model and may share Haiku's blind spots, which is what Phase 3 measures.

### Phase 3: the judge against the user
- 48 answers to test questions, chosen by a fixed seed before any v2 verdict is read: 14 lookup and explanation, 16 multi-hop and structural, 12 verified, and all 6 false-premise cases of the release set (the 4 dialogues have dev targets; the sheet says so). Some come from the older one-search run, so the sheet holds real mistakes.
- The sheet shows the question, reference, points, code and answer. It has no verdicts and no run names. Half are marked in advance for revising the judge, half are held out.
- Work stops until the user's grades are in. The report gives agreement per question type, with too lenient and too strict counted separately.

### Phase 4: questions and gate
- **The 12 drafts:** run each against the code, map evidence to chunk ids, and put them in **dev**: they came from this system's own answers.
- **More false premises:** about 14 new ones, so the release set has 20. With 6 cases, zero inventions still allows a true rate up to 39% (95% bound); with 20, up to 14%. Many should almost exist, such as a real parameter with an invented value.
- **Dialogues:** about 10 with new target questions that no tuning has used.
- **30 to 40 fresh held-out questions:** written by the user, someone else, or a session that sees only FastAPI at the pinned commit and the labeling guide. They are kept outside this repository; only the file's hash and size are committed. They are opened for a release, and a set that has been opened moves to test.
- **Gate:** zero invented features (a count, not an average), minimums for fully correct and completeness, maximums for wrong claims and unnecessary "not found". The numbers are set after Phase 5's three runs, from the measured level and spread. Until then v1's gate stays.

### Phase 5: the new baseline
Three runs of release-v2 with the answer and judge caches off, reporting the four numbers per category with intervals and the spread between runs. v1 and v2 scores are never shown as one series; the bridge is the same answers judged both ways.

## Estimated cost
| Step | Estimate |
|---|---|
| Phase 2: judge the 78 saved answers with v2 (Sonnet 5.6), once | $2.50 |
| Phase 2: recorded replies for tests, prompt trials on dev answers | $0.50 |
| Phase 3: judge the sheet's answers that are not in the release run | $0.80 |
| Phase 5 (Batch API if it does not change the results): three runs of about 105 cases (agent about $0.70, judge about $3.40 each) | $12 to $13, or about $7 with the Batch API |

These are estimates, not quotes. Each run is priced again and approved before it starts.

## Decisions (approved 2026-12-24)
| # | Decision | Chosen |
|---|---|---|
| D1 | The judge model | Sonnet 5.6 |
| D2 | Does "does not appear to provide this" state that FastAPI lacks the feature? | Yes for that one point, no for any other. **One earlier human grade conflicts:** in the 8.3 check, A03's K0 was graded missing for "FastAPI does not appear to have a built-in JWT switch like that". Under this rule it is stated, and A03 would be fully correct. A11's K0 ("The context does not show ... so it does not confirm") was graded missing, which agrees. |
| D3 | Does completeness count supporting points? | Yes, with essential-only as a secondary line |
| D4 | Where the evaluation points | Pinned to 0124309, plus the free drift check |

## Sub-tasks
| # | Sub-task | Details | Effort |
|---|---|---|---|
| E2.1 ✅ | Plan | This file | high |
| E2.2 | Versions side by side | Judge, points and release versions selectable; v1 replays from its cache byte for byte | high |
| E2.3 | key-points-v2 | Overlay, `must_not_claim`, change list; the user reviews it | high |
| E2.4 | judge-v2 and the four numbers | Prompts, scoring rules, quote checks, tests with the named examples | high |
| E2.5 | Judge the saved answers with v1 and v2 | Paid, approved first; every changed case listed | medium |
| E2.6 | Blind sheet | 48 answers; stop for the user's grades, then the agreement report | high |
| E2.7 | Questions | The 12 drafts checked and mapped; new false premises and dialogues proposed; held-out procedure | high |
| E2.8 | release-v2 and its gate | Frozen set, drift check, new bounds proposed from measured results | high |
| E2.9 | Baseline | Three uncached runs, paid, approved first; docs updated | medium |

## Not certain yet
- Whether the 16 cases with changed gold code still have right reference answers on 0.168.4.
- How many wrong claims v2 will find: v1 could not look for most of them.
- "Held out" is weaker than it sounds for v1 test and the verified set: both have been run and read several times.
