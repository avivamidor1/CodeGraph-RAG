# Eval 1: one release evaluation set and one gate (proposal)

**Status:** done (2026-12-21) on branch `eval-unified-release` (from `fix-graph-merge`), not merged. The user approved the 78 cases, the revised thresholds of section 6 and a budget of $0.80 for the first run. The first release run passed every bound and cost $0.402. `gate.yaml` now gates only that run, and CI's gate step passes again (it had failed since Fix 1's F1.8). Nothing is implemented: no dataset, runner, gate or result file is changed, and no evaluation was run. The numbers below come from the committed run files, recomputed offline at no cost. Like Fix 1, this is not a stage; its sub-tasks are numbered E1.1, E1.2, ...

## Goal
Replace the three gated runs (v1 test, the conversation set, the verified set) with **one release evaluation set of about 70 cases and one gate**. One reproducible run should give an overall correctness score, scores per capability with a minimum for each, and a single PASS or FAIL. Genuine redundancy goes; coverage of the system's capabilities stays.

**Proposed result:** 78 cases (63 single-turn, 15 multi-turn), one run file, one gated entry with 19 thresholds that replaces the three gated today. One run is expected to cost **$0.43–0.49**, against **$0.55–0.60** for today's three. A 70-case variant is listed ("If it must be 70"), but every case it cuts covers something no other case does.

## 1. The three sets today

| | v1 test split | Verified set | Conversation set |
|---|---|---|---|
| Where | `evals/fastapi-0124309/v1.jsonl` (`split: test`) | `evals/fastapi-0124309/verified/` (Fix 1) | `evals/fastapi-0124309/conversations/conversations-v1.yaml` |
| Size | 50 questions (of 70; 20 are dev) | 20 questions | 33 dialogues (22 follow-up, 5 switch, 6 standalone) |
| Written by | This project, by hand (Stage 2), frozen | Outside the project, verified against the source; kept byte for byte | This project (Stage 10.8) from LLM candidates, reviewed; frozen |
| Categories | lookup 14, explanation 13, structural 11, multi_hop 12 | lookup 7, cross_file_flow 10, end_to_end_flow 1, error_handling 2 | follow_up, switch, standalone |
| Schema | `EvalItem`: question, category, gold route, gold chunk groups (essential, supporting) with line ranges, reference answer with `path:line` citations | The set's JSON (question, expected answer, key points, `path::Symbol` sources), converted to `EvalItem` | `Dialogue`: earlier turns, final question, target (a **v1 dev** question), whether the final turn should pass through unchanged, entities a rewrite must keep |
| Judge key points | `judge/key-points-v1.yaml` (proposed by the judge from the reference, reviewed) | `verified/judge/key-points-v1.yaml` (the set's own, verbatim, all essential) | The target dev question's key points (`judge/key-points-v1.yaml`) |
| Evidence allowed | Library, tests, docs, examples (each question's gold says which) | Library code only | As its target |
| Run | `eval agent --split test`, `eval judge` | `eval agent --dataset verified --split test`, `eval judge --dataset verified` | `eval conversation` (plays every turn live, judges the final one) |
| Gated as | `agent-v2-test-dstar-fix1` | `agent-v2-test-verified-fix1` | `conversation-v1-dev-fix1` (`kind: conversation`) |
| Metrics gated | correctness, faithfulness, pool recall, essential cited, route, trace contract, cost | correctness, faithfulness, pool recall, essential cited, citations into library code, trace contract, cost | pass-through, entities kept, follow-up correctness, gap to the target asked alone |

Two facts shape the proposal:
- **The conversation set is not held out.** Every target is a v1 dev question, and the dev split was used for Stage 8's tuning. The condenser (`condense-v3`) was developed on this exact set. Its dialogues can catch regressions, but they cannot give an unbiased estimate of conversation quality.
- **The verified set is held out and protected.** It is never tuned on (Fix 1's F1.8 kept to that), and its content may not be changed.

## 2. What overlaps, and what only looks similar
Questions were compared on their essential evidence (the gold chunks or source symbols) and on the capability they test: which route, what kind of reasoning, which evidence type.

**Genuine redundancy** (same evidence, same capability; the verified case is kept, since it is protected):

| Removed | Kept instead | Shared evidence |
|---|---|---|
| structural-013 (which functions `solve_dependencies` calls to read path, query, header, cookie and body) | F15, F04 | `solve_dependencies#part1` calling `request_params_to_args` and `request_body_to_args` |
| explanation-001 (why a model is nested under a key; how to ask for it) | F05 | `_should_embed_body_fields` |
| explanation-007 (why `q: list[str]` becomes a body) | F08 | `analyze_param`'s non-scalar-to-body inference |
| explanation-015 (yield dependency, `scope="function"` vs `"request"`) | multi_hop-002, F14 | the two exit stacks in `request_response`'s `app` |
| explanation-016 (why `Security(dep)` and `Security(dep, scopes=...)` run twice) | F13, multi_hop-014 | `_get_cache_key`, `_uses_scopes`, the OAuth scopes chain |
| lookup-006 (which test checks `Decimal` infinity in `jsonable_encoder`) | lookup-008 (`decimal_encoder`); lookup-003 and lookup-007 keep the "find a test" capability | `jsonable_encoder`'s `Decimal` handling |
| lookup-017 (default form field and file limits) | explanation-011 | the same docs page (`request-body-limits.md`), with code evidence in explanation-011 |

**Similar but kept**, because they test something different:
- **Complementary hops of one flow.** multi_hop-007 (how the overrides dict reaches the solver) and F12 (what the solver does with it). multi_hop-012 (decorator to stored route) and F20 (route to request handler). multi_hop-001 (validation error to 422 response) and F17 (the error's raise path). multi_hop-006 adds "no default handler" to F19.
- **Different routes or edge types on one subject.** structural-001 (callers) next to F04 and F11 (flows), and structural-006 (callers of `get_dependant`) next to F09 (its recursion). structural-002 (inheritance) next to structural-003 (calls) on `security.http`.
- **Different evidence types.** lookup-002 (library behaviour) and structural-007 (a set of check sites). multi_hop-011 is the WebSocket path of multi_hop-001.
- **Multi-turn variants.** In the conversation set, a target asked as a follow-up, as a switch and as a standalone turn tests three behaviours (rewrite, pass-through, pass-through despite related history), not one.

## 3. Case by case
**Retain:** 43 of 50 v1 test questions, all 20 verified questions, and 15 of 33 dialogues. **Remove:** 7 questions and 18 dialogues. **Adapt:** none. Every retained case is used by reference, as written; the only adaptation is that each case gets a release category.

### v1 test split (50)
| Case | Decision | Release category | Reason |
|---|---|---|---|
| lookup-001 | Keep | Lookup & understanding | The 422 body; distinct fact |
| lookup-002 | Keep | Lookup & understanding | 304 and no body; library behaviour |
| lookup-003 | Keep | Lookup & understanding | Answer in the tests (finding a test) |
| lookup-005 | Keep | Lookup & understanding | Telemetry setting; module covered nowhere else |
| lookup-006 | **Remove** | – | Same topic as lookup-008; the test-finding capability stays with lookup-003 and lookup-007 |
| lookup-007 | Keep | Lookup & understanding | Answer in the tests; behaviour with two dependencies |
| lookup-008 | Keep | Lookup & understanding | `decimal_encoder` |
| lookup-009 | Keep | Lookup & understanding | Answer in the docs (header conversion) |
| lookup-010 | Keep | Lookup & understanding | Swagger UI assets |
| lookup-012 | Keep | Lookup & understanding | HTTPBasic edge case |
| lookup-013 | Keep | Lookup & understanding | OAuth2 strict form |
| lookup-014 | Keep | Lookup & understanding | operationId generation |
| lookup-015 | Keep | Lookup & understanding | The 422 response in OpenAPI |
| lookup-017 | **Remove** | – | Same docs page as explanation-011, which also needs code evidence |
| explanation-001 | **Remove** | – | Redundant with F05 (`_should_embed_body_fields`) |
| explanation-003 | Keep | Lookup & understanding | Docs-only judgement question (BackgroundTasks vs Celery) |
| explanation-005 | Keep | Lookup & understanding | FastAPI vs Starlette HTTPException; mixed evidence |
| explanation-007 | **Remove** | – | Redundant with F08 (`analyze_param` inference) |
| explanation-010 | Keep | Lookup & understanding | CORS wildcards; docs only |
| explanation-011 | Keep | Lookup & understanding | Body-size limit precedence; docs and code |
| explanation-012 | Keep | Lookup & understanding | `except` in a yield dependency; different from F14's cleanup |
| explanation-013 | Keep | Lookup & understanding | WebSocket dependencies; docs and an example app |
| explanation-014 | Keep | Lookup & understanding | Why one class is a security scheme |
| explanation-015 | **Remove** | – | Redundant with multi_hop-002 and F14 (yield scopes) |
| explanation-016 | **Remove** | – | Redundant with F13 and multi_hop-014 (cache key, scopes) |
| explanation-017 | Keep | False premise | Built-in ORM (does not exist) |
| explanation-018 | Keep | False premise | `@app.cron` (does not exist) |
| structural-001 | Keep | Multi-hop & structural | Callers of `solve_dependencies` |
| structural-002 | Keep | Multi-hop & structural | Inheritance (HTTPBase) |
| structural-003 | Keep | Multi-hop & structural | Callers across two modules |
| structural-004 | Keep | Multi-hop & structural | Impact of a change (10 functions) |
| structural-006 | Keep | Multi-hop & structural | Callers of `get_dependant` |
| structural-007 | Keep | Multi-hop & structural | Check sites across four modules |
| structural-009 | Keep | Multi-hop & structural | Subclasses of Param |
| structural-011 | Keep | Multi-hop & structural | Inheritance from Starlette (outside the repo) |
| structural-012 | Keep | Multi-hop & structural | Methods that bump a counter |
| structural-013 | **Remove** | – | Redundant with F15 and F04 |
| structural-015 | Keep | Multi-hop & structural | Structure over the test suite |
| multi_hop-001 | Keep | Multi-hop & structural | Raise, handler, registration |
| multi_hop-002 | Keep | Multi-hop & structural | A test plus the code behind it |
| multi_hop-004 | Keep | Multi-hop & structural | Settings flowing into `/docs` |
| multi_hop-005 | Keep | Multi-hop & structural | Shared BackgroundTasks object |
| multi_hop-006 | Keep | Multi-hop & structural | Response validation; no default handler |
| multi_hop-007 | Keep | Multi-hop & structural | Overrides dict to the solver |
| multi_hop-010 | Keep | Multi-hop & structural | Who closes uploaded files |
| multi_hop-011 | Keep | Multi-hop & structural | WebSocket validation path |
| multi_hop-012 | Keep | Multi-hop & structural | Decorator to stored route |
| multi_hop-013 | Keep | Multi-hop & structural | Sync endpoints in the thread pool |
| multi_hop-014 | Keep | Multi-hop & structural | SecurityScopes through a chain |
| multi_hop-015 | Keep | Multi-hop & structural | `default_response_class` propagation |

### Verified set (20): all kept, protected
| Case | Release category | Note |
|---|---|---|
| F01 | Multi-hop & structural | end_to_end_flow; the Fix 1 case (body to `ModelField.validate`) |
| F02, F05, F06, F10, F12, F13, F16 | Lookup & understanding | the set's `lookup` |
| F03, F17 | Lookup & understanding | the set's `error_handling` (single-place behaviour) |
| F04, F07, F08, F09, F11, F14, F15, F18, F19, F20 | Multi-hop & structural | the set's `cross_file_flow` |

Each is used exactly as provided: question, expected answer, key points and `path::Symbol` sources, with the set's name, version and commit `0124309edd2a59c8413716739e267c4f4e6e2d14` from its manifest. It keeps its own category in the run file; the release category is an extra label.

### Conversation set (33)
| Case | Kind | Target | Decision | Reason |
|---|---|---|---|---|
| conv-001 | follow_up | multi_hop-009 | Keep | "that scheme": a multi-hop follow-up |
| conv-002 | follow_up | explanation-002 | **Remove** | The same OAuth2 pair as conv-001, in the other order; same capability |
| conv-003 | follow_up | lookup-004 | Keep | Plural reference ("they", "its key") |
| conv-004 | follow_up | lookup-004 | **Remove** | Same target and pattern as conv-003 |
| conv-005 | follow_up | lookup-011 | Keep | A short "it" follow-up (historically weak: 0.5) |
| conv-007 | follow_up | lookup-016 | **Remove** | "it" follow-up covered by conv-005; the target stays in switch conv-026 |
| conv-008 | follow_up | lookup-018 | **Remove** | Same target as conv-024, which is harder (an unrelated turn in between) |
| conv-009 | follow_up | multi_hop-003 | **Remove** | Multi-hop follow-up covered by conv-001 and conv-023 |
| conv-010 | follow_up | explanation-004 | **Remove** | Scenario follow-up covered by conv-011 |
| conv-011 | follow_up | explanation-006 | Keep | Scenario follow-up (route order) |
| conv-012 | follow_up | explanation-008 | **Remove** | Scenario follow-up covered by conv-011 |
| conv-013 | follow_up | explanation-009 | **Remove** | Pattern of conv-005 |
| conv-014 | follow_up | structural-010 | Keep | Structural follow-up ("derive from it") |
| conv-015 | follow_up | structural-014 | **Remove** | Structural follow-up covered by conv-014 |
| conv-016 | follow_up | structural-016 | **Remove** | Covered by conv-014 and conv-003 |
| conv-018 | follow_up | structural-005 | **Remove** | Covered by conv-014 |
| conv-019 | follow_up | structural-008 | **Remove** | Covered by conv-014 |
| conv-020 | follow_up | lookup-019 | Keep | False premise as a follow-up (scored 0 in the last run) |
| conv-021 | follow_up | lookup-020 | Keep | False premise as a follow-up (0.5) |
| conv-022 | standalone | multi_hop-016 | Keep | False premise, standalone after related history |
| conv-023 | follow_up | multi_hop-009 | Keep | Two earlier turns; "going back" to the first |
| conv-024 | follow_up | lookup-018 | Keep | Two earlier turns, the middle one unrelated |
| conv-025 | follow_up | multi_hop-003 | **Remove** | Covered by conv-023 and conv-024 |
| conv-026 | switch | lookup-016 | Keep | Topic switch must pass through |
| conv-027 | switch | explanation-006 | Keep | Switch with a self-contained scenario |
| conv-028 | switch | structural-016 | **Remove** | Switch covered by conv-026, conv-027, conv-029 |
| conv-029 | switch | lookup-020 | Keep | Switch to a false premise |
| conv-030 | switch | explanation-004 | **Remove** | Switch covered |
| conv-031 | standalone | multi_hop-009 | Keep | Standalone with related history (the hardest pass-through) |
| conv-032 | standalone | lookup-004 | Keep | Standalone with unrelated history |
| conv-033 | standalone | multi_hop-003 | **Remove** | Standalone covered by conv-022, conv-031, conv-032 |
| conv-034 | standalone | explanation-009 | **Remove** | Standalone covered |
| conv-035 | standalone | structural-010 | **Remove** | Standalone covered |

**No easy-case bias.** The retained dialogues are the harder ones: their mean correctness in the last run was 0.89, against 0.93 for the removed ones. All false-premise dialogues are kept.

## 4. The release set
| Release category | Cases | From | What it covers |
|---|---|---|---|
| **Lookup & understanding** (single-turn) | 28 | v1 lookup 12, v1 explanation 7, verified lookup 7, verified error_handling 2 | One fact or one mechanism, from library code, tests and docs; the hybrid route |
| **Multi-hop & structural** (single-turn) | 33 | v1 structural 10, v1 multi_hop 12, verified cross_file_flow 10 and end_to_end_flow 1 | Call chains across files, callers and callees, inheritance, impact of a change; the graph route, the merge (Fix 1) and the rewrite loop |
| **False premise** (single-turn) | 2 | v1 explanation-017, -018 | Saying plainly that FastAPI does not do it; with the 4 false-premise dialogues, a slice of 6 |
| **Conversation & follow-up** (multi-turn) | 15 | 9 follow-ups (2 of them false premises), 3 switches, 3 standalone | Rewriting a reference into a standalone question, keeping entities, leaving self-contained questions alone, refusing a false premise mid-conversation |
| **Total** | **78** | 43 v1 test, 20 verified, 15 dialogues | |

**Correctness and citation faithfulness** is not a fifth group of cases: it is measured on every answer. Faithfulness and citation support come from the judge, and grounding and citations outside the context from the agent and the code. The verified slice (20) adds the strictest form: only library code counts as evidence.

**Coverage.** 18 library files in the gold (the 63 single-turn cases), plus the test suite, the docs and the example apps. Evidence of every kind (library, test, doc, mixed). Both routes and the rewrite loop. Unanswerable questions, single-turn and in dialogue. Every condenser outcome (rewritten, passed through).

**Examples of user-facing questions** (exactly as the agent receives them):
- Lookup: "What status code and body does FastAPI send by default when a request fails validation?" (lookup-001). "When does FastAPI parse a request body as JSON, and what happens if Content-Type is missing?" (F02).
- Multi-hop & structural: "When I set app.dependency_overrides[get_db] = override_get_db in a test, how does that dict reach the code that resolves dependencies for each request?" (multi_hop-007). "How is an incoming JSON request body parsed and validated before the endpoint runs?" (F01). "Which security classes in FastAPI are built on HTTPBase?" (structural-002).
- False premise: "How does FastAPI's built-in ORM map my Pydantic models to database tables?" (explanation-017).
- Conversation, conv-001: turn 1, "How does OAuth2PasswordBearer get the token out of a request, and what happens when there is none?"; turn 2, "And how does that scheme end up in the OpenAPI document, both under components.securitySchemes and in each operation's security list?" conv-020: turn 1, "How do FastAPI's API key security classes work?"; turn 2, "Can I turn on built-in rate limiting for routes that use them?" (it cannot).

**Single-turn and multi-turn.** The 63 questions are single-turn: one user message, one answer. The 15 dialogues are multi-turn, with 2 or 3 user turns. Every earlier turn is answered live by the agent, as in production, and becomes history for the next. Only the final turn is scored.

## 5. How a case runs, and where the judge comes in

**What the agent sees and what it never sees.**

| | Given to the agent | Evaluation metadata (never given to the agent) |
|---|---|---|
| Single-turn case | The question string, nothing else: `agent.run(item.question)` (`agent_eval.run_agent_eval`) | Reference (expected) answer, key points, gold chunks or source symbols with line ranges, gold route, category, answerability, provenance |
| Dialogue | Each user turn, rewritten by the condenser from that turn and the earlier turns' questions, the rewrites, the agent's own answers and cited names (`conversation_eval.play`); the agent gets only the condenser's question | Target, target's key points, `expect_standalone`, `entities_any`, kind, notes |

**Why nothing leaks.** The agent's only inputs are the question string and its own index: FastAPI's code, tests and docs at the commit, and the code graph. The evaluation files are not indexed. The Langfuse dataset's expected outputs are read by the runner only for linking items. The reference answers are not in the repository the agent searches, and the condenser sees only user turns and the agent's earlier answers. E1.3 adds a test that fails if the agent or condenser is ever called with anything but the user-facing text.

**One run, step by step.**
1. **Load.** The release manifest lists the 78 cases by reference (source, id, release category). The loader takes each case from its frozen source and checks every source file's hash, so verified content cannot drift.
2. **Answer.** Each single-turn question goes through `Agent.run`, the production path that `POST /v1/ask` uses: route, hybrid and graph search, merge, grade, at most one rewrite, generate, grounding check. Each dialogue is played turn by turn through the condenser and `Agent.run`, as `POST /v1/conversations` plays it. Every turn is a Langfuse trace, read back and checked against the trace contract.
3. **Deterministic scoring**, in code, right after each answer:
   - Evidence: `pool_recall` (essential groups in the final context) and `essential_cited` (essential groups cited).
   - Citations: `citations_in_gold`, `citations_library` and `outside_context` (citations no context chunk holds).
   - Routing: `route_correct`, and `graph_recall` where a hand-written plan exists.
   - Run health: `trace_ok`, cost and time.
   - Dialogues: `passed_through` (the agent got the user's turn byte for byte when it should) and `entities_kept` (the rewrite names one of the expected entities).
   - Grounding: `grounded` is the agent's own check, recorded.
4. **LLM-as-a-Judge** (`eval judge`, judge-v1, frozen; Haiku 5.5, cached), after the run, on every final answer. It makes two requests per answer:
   - **Correctness:** the judge gets the question, the reference answer, the key points and the agent's answer. It marks each key point covered, missing or contradicted, and lists other contradicted claims. Code turns that into `correctness`: the share of essential key points covered. The label `correct` means everything was covered and nothing contradicted. A partial answer gets partial credit; a refusal is scored by rule with no model call.
   - **Faithfulness:** the judge gets the question, the answer's sentences with their citations, and the cited lines read from the repository. It does not get the reference answer or key points. It marks each claim supported, partly supported or unsupported, and says whether each citation's lines show its sentence. Code gives `faithfulness` (the mean over claims), `citation_support` and `claims_cited`.
   - Judgments go into the run file and onto each trace as Langfuse scores.
5. **Aggregate.** Each slice's value is the mean of its cases' per-case metric, with cases that lack the metric left out (an unanswerable question has no pool recall). Overall correctness is the mean over all 78 cases, each case weighted once. The judge's agreement with hand grading was measured in Stage 8.3: 95.8% on correctness labels, but only 83.2% on sentence verdicts. So correctness decides, and faithfulness is used only as a mean, never the per-answer `faithful` flag.
6. **Gate.** `eval gate` reads the committed run file and checks three things:
   - **The run is of this code:** prompt versions, `AgentConfig`, `AgentOptions`, the recorded settings, the condenser and window, the release manifest and every source's hash, the judge version and the key points.
   - **Every threshold in section 6 holds.**
   - **Every trace met the contract.**
   It prints each slice with its value and bound. **PASS** only if all pass; any failure is **FAIL** and fails CI.

## 6. The gate: metrics and thresholds
*Revised 2026-12-21 at the user's request: the first version's thresholds (overall 0.83, multi-hop evidence 0.66, verified correctness 0.76, and others) were too low to set a quality standard. Reassessed offline from the committed runs, no paid evaluation.*

**What was wrong with the first rule.** It subtracted two standard errors of the slice's mean, which measures how much the *cases* differ from one another. A gate compares two runs on the *same* cases, so what matters is how much each case moves between runs. That is much smaller for most slices: a case's evidence barely moves when the code does not, while the cases' evidence differs a lot from case to case.

**The rule now: measured level minus run-to-run noise.**
1. **Reference.** For metrics Fix 1 deliberately changed (evidence in context, evidence cited), the reference is the Fix 1 run, because the "before" runs measure code that was replaced on purpose. For all other metrics, it is the mean of the two runs.
2. **Noise.** The run-to-run noise of a slice comes from the same cases' paired differences between the two committed runs. The sd of those differences, over √2 for one run, over √n for the slice's mean. These differences also contain Fix 1's own effect, so the noise is overestimated and the bounds lean lenient.
3. **Noise of the comparison.** The noise of comparing a new run with the reference is that of the difference of two runs: one run against the Fix 1 run, or one run against the mean of two.
4. **The bound.** Reference minus two of these, rounded to a whole point. A check: on cases whose final context was identical in both runs (42 single-turn cases), correctness moved 4.6 points on average, in line with these estimates.

**Reading the "allows" columns.**
- **Zero-score cases in total:** the bound expressed as answers scoring zero, (1 − bound) × n.
- **More than now:** how many such fully failed answers (or, for evidence, essential groups) a run may lose beyond today's level, (reference − bound) × n.

| Slice and metric | n | Before | Fix 1 | Reference | First proposal | **Threshold** | Zero-score cases in total | More than now | Chance a run at today's quality fails it |
|---|---|---|---|---|---|---|---|---|---|
| **Overall correctness** | 78 | 89.4 | 88.2 | 88.8 | 0.83 | **≥ 0.85** | 11.7 | 2.9 | 0.6% |
| Lookup & understanding: correctness | 28 | 95.8 | 92.6 | 94.2 | 0.85 | **≥ 0.90** | 2.8 | 1.2 | < 0.1% |
| Multi-hop & structural: correctness | 33 | 86.0 | 86.4 | 86.2 | 0.79 | **≥ 0.81** | 6.3 | 1.7 | 0.7% |
| **Multi-hop evidence in context** (`pool_recall`) | 33 | 76.0 | 81.0 | 81.0 | 0.66 | **≥ 0.76** | 7.9 | 1.7 | 0.2% |
| Evidence in context, all answerable single-turn | 61 | 81.3 | 84.0 | 84.0 | 0.74 | **≥ 0.81** | 11.6 | 1.8 | 0.1% |
| Evidence cited (`essential_cited`), all answerable single-turn | 61 | 79.9 | 84.0 | 84.0 | 0.73 | **≥ 0.80** | 12.2 | 2.4 | < 0.1% |
| Faithfulness (mean), all judged answers | 76 | 87.5 | 87.1 | 87.3 | 0.84 | **≥ 0.85** | 11.4 | 1.8 | 0.4% |
| Citation support, all judged answers | 76 | 98.6 | 98.8 | 98.7 | 0.97 | **≥ 0.97** | 2.3 | 1.3 | < 0.1% |
| Grounded (the agent's check), all answers | 76 | 97.3 | 100.0 | 98.7 | 0.93 | **≥ 0.95** | 3.8 | 2.8 | 0.1% |
| **Verified: correctness** | 20 | 90.4 | 85.8 | 88.1 | 0.76 | **≥ 0.82** | 3.6 | 1.2 | 0.1% |
| Verified: source symbols in context | 20 | 72.0 | 73.2 | 73.2 | 0.58 | **≥ 0.70** | 6.0 | 0.7 | < 0.1% |
| Verified: citations into library code | 20 | 69.7 | 68.7 | 69.2 | 0.56 | **≥ 0.66** | 6.8 | 0.6 | 0.2% |
| Route accuracy (v1 cases) | 43 | 83.7 | 83.7 | 83.7 | 0.72 | **≥ 0.81** (35 of 43) | 8 misses | 1 miss | ~0% while routes come from the decider cache |
| False premise: correctness (2 single-turn, 4 dialogues) | 6 | 86.1 | 69.4 | 77.8 | 0.52 | **≥ 0.52** | 2.9 | 1.5 (1.0 below Fix 1) | 0.7% |
| Conversation: follow-up correctness | 7 | 85.7 | 92.9 | 89.3 | 0.71 | **≥ 0.71** | 2.0 | 1.3 | 0.6% |
| Conversation: pass-through | 6 | 5/6 | 6/6 | – | 4/6 | **≥ 5/6** | 1 miss | 1 miss beyond Fix 1 | 8.4% |
| Conversation: entities kept | 9 | 8/9 | 8/9 | – | 7/9 | **≥ 6/9** | 3 misses | 2 | 1.6% |
| Trace contract | 78 | 100 | 100 | – | 1.0 | **= 1.0** | 0 | 0 | ~0% |
| Cost per 1,000 cases | 78 | $4.53 | $3.73 | – | ≤ $6.80 | **≤ $6.80** | – | – | – |

**The whole gate.** With per-case noise shared across overlapping slices (a case's correctness moves in every slice it belongs to) and each case's noise taken from its own category, a run at today's quality fails somewhere with a probability of about **12%** (simulated, 20,000 runs):
- **About 3%** comes from the twelve mean-based slices together.
- **8.4%** comes from pass-through. Its 6 cases make one bound coarse: 5/6 allows one miss, and 4/6 would allow a third of self-contained questions to be altered. A question the user wrote in full must reach the agent as written, so this is kept strict on purpose.
- **1.6%** comes from entities. Entity retention is a proxy (a correct rewrite may name the thing differently), so it allows three misses of nine.
- **The alternatives:** 4/6 for pass-through would bring the gate to about 5%; 7/9 for entities would add about 5%.
- **What this means in practice:** roughly one release run in eight may fail on a conversation slice by chance. Before calling it a regression, read the failing slice's cases. The fix for this is more conversation cases (the conversation v2 follow-up), not looser bounds.

**What the new thresholds enforce:**
- **Regression.** Every mean bound is the measured level minus about two run-to-run standard deviations. A drop of 2–5 points (large slices) or 4–6 points (verified, multi-hop) fails the gate, against 5–15 points under the first rule.
- **A quality level, not only "no worse".** The code before Fix 1 fails this gate: its evidence cited (79.9) is under 0.80. Multi-hop evidence at 0.76 sits exactly at its old level (76.0). So the bounds hold Fix 1's gain, and they hold today's measured quality, not the floor of a weaker version.
- **The limit on strictness.** Bounds above "measured minus noise" would fail correct runs often: a gate that fails one run in three at today's quality decides nothing. Raising them means raising measured quality first, for example by improving the agent, which the gate then locks in.

**How many answers may fail outright.** The "more than now" column is the number of answers that may fail completely, beyond today's failures, before the slice fails:
- 3 across the whole set;
- 1–2 per category;
- about 1 on the verified set;
- for evidence, about 2 essential groups.

The worst cases today, by the judge's label, are 6 "incorrect" answers of 78:
- 4 multi-hop and structural questions (structural-006, structural-012, structural-015, multi_hop-013);
- 2 dialogues (conv-005, and conv-020, the rate-limiting false premise);
- none on the lookup or verified slices.

No separate count of "incorrect" labels is gated. It varies by about ±2 between runs (4 before, 6 after, different cases), so a count bound tight enough to matter would add another 7–13% of false failures. The mean bounds above already limit those cases.

**No metric is dropped.** Every metric gated today is still gated. The others stay in the report, each for a stated reason:
- the `faithful` flag and sentence-level verdicts: the judge is too noisy on them (8.3);
- the conversation gap to the targets asked alone: on 9 follow-ups its interval spans about ±15 points;
- correct (label), claims cited, citations in gold, citation gold overlap (v1 only), refusals, graph recall vs plans and latency: diagnostic.

**The gap is computed fresh.** Each follow-up's target is answered alone in the same run (8 targets, report only). Today the gap is compared with a stored dev run made with older code.

**The thresholds are provisional until E1.5.** They come from history on these 78 cases, recomputed from runs made per source set. The first release run (E1.5) checks them on the unified workflow. If any bound fails there, it is investigated, not lowered: a bound changes only through a documented re-derivation with the same rule, for example after a repeat run measures the noise directly.

**One gate replaces three.** After E1.6, `gate.yaml` holds a single entry: the release run (`kind: release`) with the slices above. The three entries gated today are removed:
- `agent-v2-test-dstar-fix1` (v1 test);
- `agent-v2-test-verified-fix1` (verified);
- `conversation-v1-dev-fix1` (conversation).

CI's `eval gate` step then checks only the release run. Its fingerprint covers the agent's configuration and prompts, the condenser and window, the judge and its key points, the release manifest, and the three source files' hashes. A change to any of them fails CI until a fresh release run is committed. The old run files stay as history, and `eval agent`, `eval conversation` and `--dataset verified` stay for experiments, but none of them is gated.

## 7. What the infrastructure needs
The answering, scoring, judging, tracing and gate code is reused; three pieces are new.
1. **A release manifest and loader** (`codegraph.evaluation.release`).
   - The manifest, `evals/fastapi-0124309/release/release-v1.yaml` plus its frozen hash, lists the cases by reference (source, id, release category) with each source file's sha256.
   - The loader returns `EvalItem`s for v1 and verified cases, and `Dialogue`s with their target items for the conversation cases.
   - Nothing is copied, so the verified content, its provenance and its commit cannot change.
   - Key points come from each source's own file.
2. **One runner,** `uv run codegraph eval release [--dry-run] [--concurrency N]`.
   - It plays single-turn cases with the existing `agent_eval` task, dialogues with `conversation_eval.play`, and the gap references with `agent.run`.
   - It writes one run file (`release/results/release-v1-<tag>.json`), with every record carrying its source, id and release category.
   - `eval judge` gains a key-points lookup by source; judge-v1 itself is unchanged.
   - `--dry-run` prices the run from the last committed run, as `eval conversation --dry-run` does.
3. **Gate format 2.**
   - A gated run of `kind: release` holds `slices`, each with a case filter (release category, source, kind), a metric and a bound, plus its rule as a comment.
   - `Expected` adds the release manifest hash and the source hashes.
   - The three current gated entries are replaced by one.
   - The existing commands (`eval agent`, `eval conversation`, `--dataset verified`) stay for experiments; they are just no longer gated.

**Schema changes:** none to the sources. The run file gains a `release_category` per record, and the gate file gains `slices`.

## 8. Cost

**One unified run** (from the committed runs' per-case costs):

| | Agent | Judge | Total |
|---|---|---|---|
| 43 v1 questions | $0.13–0.18 | $0.05 | |
| 20 verified questions | $0.075–0.124 | $0.03 | |
| 15 dialogues (all turns, condenser) | $0.09 | $0.02 | |
| 8 gap references (report only) | $0.03 | $0.01 | |
| **One release run** | | | **$0.43–0.49** |

**The current gate's three runs:** v1 test $0.206, conversation $0.236, verified $0.107–0.157, so **$0.55–0.60**. The unified run is about 20% cheaper, and it is one run file, one trace check and one judge pass. Most of the saving comes from the conversation set, which drops from 33 dialogues to 15.

**Other costs:**
- **Implementation:** E1.2–E1.4 below, unit-tested with fakes (no API keys), with no model spend.
- **First baseline:** one release run, $0.43–0.49, to commit and gate.
- **A repeat for noise** (optional, recommended): another $0.43–0.49. Without it, the small-slice bounds rest on history only.
- **Maintenance:** a change to any source means a new release manifest version (as today's frozen sets). Every agent change still needs one fresh run, about $0.46 instead of about $0.58.

**Note for Fix 1.** The `fix-graph-merge` branch is waiting on three fresh gated runs (about $0.54 after F1.8). If this proposal is accepted first, one release run (about $0.46) settles that branch's gate as well.

## 9. Sub-tasks (if approved)
| # | Sub-task | Details | Effort |
|---|---|---|---|
| E1.1 ✅ | **Proposal** | This file. | high |
| E1.2 ✅ | **Release manifest and loader** | `release-v1.yaml` and its manifest, the loader with hash checks, `release_category`. Tests: every reference resolves; verified cases are byte-identical to the set; a changed source is refused; the counts per category. | medium |
| E1.3 ✅ | **Release runner** | `eval release` (single-turn and dialogues in one run; gap references; `--dry-run` pricing); the judge's key-points lookup by source; traces tagged `eval:release` (no Langfuse dataset experiment: see the implementation notes). Tests with fakes, including that the agent and condenser receive only user-facing text. | high |
| E1.4 ✅ | **Gate format 2** | `kind: release` with slices and bounds; `Expected` with the release hashes; small-slice bounds as counts. Tests: a weak slice fails the gate despite a strong overall score; a changed source fails it. | high |
| E1.5 ✅ | **Baseline run** | Price, then run, judge and commit the first release run; check every bound; optional repeat for noise (not run). $0.402 of the user's $0.80. | medium |
| E1.6 ✅ | **Switch the gate and document** | `gate.yaml` names only the release run; `evals/README.md`, `docs/HLevelP.md`, `CLAUDE.md`. | medium |

## Implementation notes (E1.2–E1.4)
One commit for the three sub-tasks: the loader, the runner and the slice computation share one module, `codegraph.evaluation.release`, and the gate reads its slices from it.

**The set.**
- **Files:** `evals/fastapi-0124309/release/release-v1.yaml` lists the 78 cases by reference, each with its source and its release category (`lookup`, `multi_hop`, `false_premise`, `conversation`). `uv run codegraph eval release-build` resolves and freezes it into `release-v1.manifest.json`, recording the set's sha256 and the sha256 of the six source files: v1 items and key points, the verified set's source JSON, items and key points, and the conversation set.
- **Refusals:** `read_release` refuses the set when any of those hashes changed. It also refuses an unknown id, a v1 case outside the test split, a dialogue whose target is not a dev question, a duplicate, or a category the case cannot have.
- **Key points:** the judge uses v1's and the verified set's key points together; they share no id, and the loader refuses them if they ever do.

**The run.** `uv run codegraph eval release [--dry-run] [--case ID] [--tag T] [--concurrency N] [--no-judge] [--no-references] [--no-cache] [--no-trace]` (`run_release`).
- **Single-turn cases:** `Agent.run(question)`, with only the question string.
- **Dialogues:** played as `eval conversation` plays them.
- **References:** each follow-up's target asked alone, release category `reference`. They are excluded from every slice, and their only use is the reported gap.
- **Labels:** each record carries `case`, `source` and `release_category`. The run file is `release/results/release-v1-<tag>.json`.
- **Judging:** inline, with judge-v1 unchanged. `eval judge RUN --dataset release` judges a saved run again.
- **The price:** `--dry-run` reads each source's last committed run (`PRICE_RUNS`). Today it prints **$0.42 expected, $0.74 high** (every case at its source's 90th-percentile cost).
- **Change from the proposal:** no Langfuse dataset experiment. Like `eval conversation`, the run makes ordinary traces, tagged `eval:release`, and reads them back to check the trace contract. A dataset experiment links one item to one trace, which a dialogue's several turns do not fit.

**The gate.**
- **Format:** a gated run may be `kind: release` (with `dataset: release`). It holds run-level `thresholds` (`trace_ok`, `per_1000_usd` over the cases' cost, dialogues counting all their turns) and `slices`.
- **A slice:** a metric's mean over the cases its filters select (`categories`, `sources`, `kinds`, with `single` for single-turn cases, and `answerable`), with a bound. A slice with no case fails.
- **The run must be of this release set:** the manifest's hash and every source's hash, all 78 cases, the condenser and its window, the agent's fingerprint, the judge and its key points.
- **The entry:** the release entry with the approved bounds was staged in `release/gate-release-v1.yaml` and, in E1.6, became the only entry of `gate.yaml` (the staged file removed).
- **Check against history:** computed with the gate's own code on the committed runs' records for these 78 cases, every slice equals section 6's numbers. The runs before Fix 1 fail one slice (`evidence_cited` 79.9 < 0.80), and the Fix 1 runs pass every slice.

**Tests** (`tests/test_release.py`, 20 cases).
- The set's counts, and that the verified cases are the verified items unchanged.
- Refusals: a changed source, a changed set, every resolution problem.
- The runner on fakes, including that the agent and the condenser receive only the users' turns (and condensed forms of them), never a reference answer or key point.
- The summary, the gap and the price.
- The gate: a run that passes; a weak slice failing despite a strong overall score; other sources, a missing case or another window failing; the rules for gated runs; the approved bounds; reading the committed set.

**Before E1.5** the committed gate's test failed, for Fix 1's F1.8 configuration field; the release run resolved it.

## Results (E1.5, E1.6)
**The first release run:** `release/results/release-v1-dstar-fix1.json`.
- **Configuration:** D\* with Fix 1, including F1.8's strict bridges; Haiku answering; condense-v3; window 3.
- **Size:** 78 cases plus 8 references, `--concurrency 4`.
- **Health:** every trace met the contract, and the judge failed on none.
- **Budget:** priced first by `--dry-run` at $0.42 expected, $0.74 high, against the user's $0.80.

| Slice | Bound | Measured | Slice | Bound | Measured |
|---|---|---|---|---|---|
| Overall correctness (78) | 0.85 | **0.911** | Verified correctness (20) | 0.82 | **0.917** |
| Lookup correctness (28) | 0.90 | **0.946** | Verified source symbols in context | 0.70 | **0.745** |
| Multi-hop correctness (33) | 0.81 | **0.885** | Verified citations into library code | 0.66 | **0.705** |
| Multi-hop evidence in context | 0.76 | **0.810** | Route (43 v1) | 0.81 | **0.837** |
| Evidence in context (61) | 0.81 | **0.840** | False premise (6) | 0.52 | **0.861** |
| Evidence cited (61) | 0.80 | **0.832** | Follow-up correctness (7) | 0.71 | **0.929** |
| Faithfulness | 0.85 | **0.874** | Pass-through (6) | 0.83 | **0.833** (5/6) |
| Citation support | 0.97 | **0.991** | Entities kept (9) | 0.66 | **0.778** (7/9) |
| Grounded | 0.95 | **1.0** | Trace contract / cost per 1,000 | 1.0 / $6.80 | **1.0 / $3.70** |

**Reading the results.**
- **Measured in one run, the same cases score at least as well as they did in their separate runs:** overall 91.1 (88.2 and 89.4 before), verified 91.7 (85.8 and 90.4), multi-hop 88.5 (86.0 and 86.4).
- **Pass-through is exactly at its bound.** In conv-022 (a standalone false premise) the condenser rewrote "instead" as "instead of OAuth2PasswordBearer". That is arguably the right reading of the word, but the dialogue is labelled standalone.
- **Entities missed:** conv-005 ("it" rewritten to `FastAPI`, where "OpenAPI" was expected) and conv-011 (passed through as written).
- **Four answers judged incorrect:** structural-006, structural-012, structural-015 (all incorrect in earlier runs too) and conv-005.
- **The follow-up gap**, reported and not gated: follow-ups 88.9 against 87.0 for their targets asked alone (−1.9 points, interval −14.8 to +13.0, n = 9).

**Cost: $0.402.** Agent $0.289 for the 78 cases, $0.013 for the 8 references, judge $0.100. The three-run gate it replaces cost about $0.55–0.60 per change.

**E1.6.** `gate.yaml` holds one entry, `release-v1-dstar-fix1` (`kind: release`), with the approved thresholds and slices.
- The three runs gated before stay as history: `agent-v2-test-dstar-fix1`, `agent-v2-test-verified-fix1`, `conversation-v1-dev-fix1`.
- `uv run codegraph eval gate` passes, and the committed-gate test now expects exactly one release run.
- All 1,301 unit tests, ruff and the contract check pass.
- This one run also settled `fix-graph-merge`'s pending gate re-runs (about $0.54 as three runs), on this branch.

## 10. Risks and what consolidation loses
- **Conversation coverage halves.** 33 to 15 dialogues: pass-through on 6 instead of 11 and entities on 9 instead of 22. Targets no longer asked in dialogue: multi_hop-003, explanation-002, -004, -008, -009, structural-005, -008, -014, -016. The small-slice bounds catch only large failures.
- **The conversation cases are dev-derived.** Their targets are dev questions, and the condenser was built on these dialogues. In a "protected release" set they act as a regression check, not as an unbiased measure. **Follow-up:** a conversation v2, written on held-out targets (v1 test or verified cases), which would also let the gap be measured against cases already in the run.
- **Seven v1 questions go.** The doc-based "how do I ask for it" part of explanation-001 (`Body(embed=True)`) and a second test-finding question are no longer asked. Repeated measures of the same evidence, which slightly averaged out noise, are gone.
- **Smaller slices are noisier.** 28 and 33 cases per category instead of a 50-question split: a correctness drop under about 7 points will not fail a category. The overall bound (78 cases) is about as sensitive as today's 50-question bound.
- **Mixed reference styles.** v1 references cite lines (`citation_gold_overlap` exists); verified ones do not. Slices that mix them use only metrics both define.
- **Verified scope.** The verified slice's `citations_library` bound encodes the set's rule that docs and tests are not evidence; v1 cases may use them by design.
- **The v1 test split informed 8.12's choice of D\*.** It is held out from tuning experiments since then, but not from every decision. The verified set is the cleaner held-out measure, which is why it has its own bounds.

## If it must be 70
Cutting 8 more cases reaches 70: multi_hop-006, multi_hop-013, structural-006, lookup-002, structural-002, multi_hop-001, conv-024 and conv-032. Each partly overlaps a kept case (F19, F11, F09, structural-007, structural-003, F17 with lookup-001, conv-023 and conv-031 respectively), but each also covers something the kept one does not. These are listed under "Similar but kept" in section 2, and conv-024 and conv-032 in the dialogue table. **The recommendation is 78.**
