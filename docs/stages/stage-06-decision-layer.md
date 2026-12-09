# Stage 6: The decision layer

**Status:** Planned; sub-tasks below, to be agreed before 6.1.

## Goal
The `Decider` interface with its **Jev** (TypeSafe, `typesafe-sdk`) and **Haiku structured-output** implementations, covering:
- the router (lookup, structural or both, with confidence)
- the context relevance grader
- metadata filter selection
- the grounding check

Haiku also handles entity extraction and query rewriting, because Jev does not generate text.

Metadata filter selection includes **when to include test chunks**, starting from the default that Stage 3's test-chunk experiment picked (3.8): **test chunks included, with no weighting**. On the test split, leaving tests out unless the question is about tests (the gold label used as a perfect filter) gained 1.2 points of recall@10 on the 41 questions not answered from tests and lost 19 on the 7 that are, three of which do not ask about tests at all. So the filter should leave tests out only when the question is clearly about library code, not whenever it is not about tests. A soft weight of 0.85 on test chunks cost nothing measurable and cut their share of the top 10 from 27% to 10%; Stage 8 compares it end to end.

**Measured on its own:** route accuracy, filter accuracy, agreement between the grader and hand labels, and latency and cost for each implementation.

## What earlier stages leave for this stage
- **Labels already in the dataset** (`evals/fastapi-0124309/v1.jsonl`, frozen): `gold_route` on all 70 questions (dev: 11 lookup, 5 structural, 4 both; test: 27, 11, 12), `about_tests` (1 dev, 4 test), `entities` (9 dev and 23 test questions name at least one), the derived `answer_source` (library, doc, test, example, mixed, none), and the gold groups with their resolved chunks. The route label follows the category exactly (lookup and explanation → `lookup`, structural → `structural`, multi-hop → `both`), so route accuracy also measures whether the router can tell the categories apart.
- **Stage 3's run files** (`evals/fastapi-0124309/results/retrieval/`): configuration C's ranked chunks for every question, so the grader can be labeled and measured on the context the agent will really see, with no new retrieval calls.
- **The filter mechanism:** `codegraph.retrieval.filters.SearchFilter` (source kinds in or out, chunk kinds, modules, files, `is_test`), turned into Qdrant filters. This stage chooses the values.
- **Entity resolution** (`codegraph.graph.entities.EntityResolver`): takes a short name, a dotted name or a description, without an LLM. Entity extraction here only has to pull the names out of the question; resolution checks them.
- **Jev access** (`uv run codegraph doctor` asks it one `Choice`), the `DECIDER_BACKEND` (`jev` or `llm`), `JEV_MODEL` and `FAST_LLM_MODEL` settings, and Stage 2's Anthropic structured-output call (`client.beta.messages.parse` with a Pydantic `output_format`, traced as our own `generation` with cost) to reuse for Haiku.
- **What the SDK offers** (`typesafe-sdk` 0.7.6, read from the installed package): `client.system_one(state, questions)` answers several named questions about one state in a single request. Question types: `Choice` (labels with descriptions → `choice`, `confidence`, `probabilities`), `Noul` (yes/no → a probability), `Score` (an ordered rubric → expected score, `confidence`, `probabilities`). The response reports the concrete `model` and token `usage`, not cost.

## Decisions for this stage
To be agreed before 6.1.

- **Two interfaces, not one.** `Decider` holds the four decisions both backends can make (route, filter, grade, ground). Entity extraction and query rewriting produce text, so they live in a separate `QueryWriter`, always Haiku, shared by both deciders. Stage 7 builds one of each.
- **What each decision returns** (Pydantic models, the same for both backends):

  | Method | Input | Output |
  |---|---|---|
  | `plan(question)` | the question | `RetrievalPlan`: `route` (`lookup`, `structural`, `both`) and `tests` (`include`, `exclude`, `only`), each with a confidence and the label probabilities |
  | `grade_context(question, documents)` | the question and up to 10 chunks | `ContextGrade`: per chunk a relevance (`relevant`, `partial`, `irrelevant`) with a confidence, and `sufficient` (can the question be answered from these chunks?) with a confidence |
  | `check_grounding(question, answer, documents)` | the answer split into sentences, and the chunks it was given | `GroundingResult`: per sentence `supported` with a confidence, and `grounded` (every sentence that makes a claim is supported) |

  Every result also carries the backend, the concrete model the response reports (`jev-1.14.0`, `claude-haiku-5-5-…`), tokens, cost and elapsed time.
- **Route and filter in one request.** Both are read from the question alone, so `plan` asks them together (two `Choice` questions in one `system_one` call; one structured-output call for Haiku). They are still scored apart.
- **The filter decision is the test policy only.** `include` (the Stage 3 default: no filter), `exclude` (library, docs and examples only: for questions clearly about library code), `only` (tests only: the question asks about FastAPI's own tests). Module and file filters stay out of scope: a wrong module filter loses the answer outright, and the graph tools' `within` already narrows by name. The soft weight (0.85) stays Stage 8's.
- **Confidence.** Jev returns label probabilities; Haiku is asked for a confidence from 0 to 1 in its structured output, which is self-reported and reported as such. Accuracy is broken down by confidence bucket for both, so Stage 8 can choose a threshold for falling back to `both`.
- **Jev's prompts are its criteria.** The label descriptions in each `Choice` and `Noul` are the prompt; they and Haiku's system prompts live in one versioned module (`codegraph.decider.prompts`, with a `PROMPT_VERSION`), so a run file records which text produced it. Both backends get the same label descriptions, so a difference in results is the model's, not the wording's.
- **Long contexts.** The grader and the grounding check send chunks to Jev as JSON state (id, qualified name, location, source). Chunks are cut to a token budget per chunk (set in 6.1 after probing Jev's input limit), and the same cut chunks go to Haiku.
- **Errors and fallback.** A `FallbackDecider(primary, fallback)` sends a decision to the fallback backend when the primary raises (timeout, rate limit, server error) and records that it did. Default with `DECIDER_BACKEND=jev`: Jev, then Haiku. A failed decision is never turned into a silent default.
- **Cache.** Decisions are cached in `data/cache/decider/`, keyed by backend, model setting, prompt version and input hash, like Stage 3's embeddings, so re-running an evaluation costs nothing. Cached results keep their original latency and cost, marked as cached; latency figures come from uncached runs only.
- **Tracing.** Each decision is one Langfuse `span` named `decide.plan`, `decide.grade_context` or `decide.check_grounding` (input: the question and chunk ids; output: the decision, its confidence and the backend), with the model call inside it as a `generation` carrying the reported model, tokens and cost. Jev calls are recorded as our own generations too. The decider does not go through LangChain models, so Stage 7's LangChain handler will not record the same call again.
- **Prices in configuration:** `DECIDER_PRICES_PER_MTOK` (USD per million input and output tokens per model), with Jev's price taken from TypeSafe's price page in 6.1 and Haiku's from Anthropic's. Cost per 1,000 decisions is computed from these and the reported tokens.

## Evaluation plan
Fixed in 6.1, before either backend runs. Tuning (prompt wording, label descriptions, chunk budget) only on **dev**; **test** is run once per backend at the end and reported, as in Stages 3–5. A change made after seeing test is noted, re-measured on both splits and kept apart.

| Decision | Gold | Metrics |
|---|---|---|
| Route | `gold_route` (70 questions) | accuracy, per-route recall and precision, confusion matrix, accuracy by confidence bucket |
| Test policy | derived by a rule written in 6.1 from `about_tests` and the gold: `only` when `about_tests`; `include` when any essential gold is a test chunk; otherwise `exclude` or `include` both count as correct (the question is about library code or docs) | **safe rate** (the policy keeps every essential group reachable: the number that matters), the share of safe decisions that narrow (`exclude` or `only`), and recall@10 of configuration C with each backend's chosen filters against C with none (cached embeddings; new rerank calls only for changed candidate lists) |
| Context grader, per chunk | hand labels on C's top 5 per question (6.2) | agreement (accuracy and Cohen's kappa) with the hand labels, recall of `relevant` chunks |
| Context grader, sufficiency | built from gold (6.2): C's top 10 is sufficient when it holds every essential group; a second set per answerable question with the essential chunks removed is insufficient by construction; unanswerable questions are insufficient | accuracy, and the false "sufficient" rate (the error that skips a rewrite) |
| Grounding | 6.2's set: each reference answer against its gold chunks (supported), and one hand-made variant per answer with one claim made false (unsupported, the sentence known) | answer-level accuracy, the share of false claims caught, the share of true answers wrongly flagged |
| Entity extraction (Haiku) | `entities` (32 questions name one) | recall and precision of the names after `EntityResolver` resolves them to qualified names; false names on the 38 with none |
| All decisions | – | p50 and p95 latency (uncached), tokens, cost per 1,000 decisions, fallback count, per backend |

Query rewriting has no gold of its own; 6.6 checks it on the dev questions where C misses an essential group (recall@10 of the rewritten query against the original), and Stage 8 measures it inside the loop.

## Sub-tasks
Effort: **medium** for standard sub-tasks, **high** for hard ones that need more reasoning. Unit tests need no API keys: both backends run against fake clients that return recorded responses; tests that call Jev or Anthropic are marked `integration`.

| # | Sub-task | Details | Effort |
|---|---|---|---|
| 6.1 | **Evaluation plan, gold rules and API checks** | Check the current `typesafe-sdk` docs (limits on state size and questions per request, error types, retries, whether a LangChain integration exists and is worth using) and Anthropic structured output for Haiku 5.5; probe Jev once with a long chunk to set the per-chunk token budget; read both price pages. Write the test-policy gold rule and a loader that derives it for all 70 questions (`evals/fastapi-0124309/decider/`), and fix every metric above in this file before any decider runs. Record decisions that the checks change | high |
| 6.2 | **Hand-labeled grader and grounding sets** | `grader-labels-v1.yaml`: C's top 5 per question from Stage 3's run files (350 pairs); gold chunks are labeled `relevant` by rule, the rest by hand (`relevant`, `partial`, `irrelevant`) with a one-line reason, read against the question and the chunk. The sufficiency sets built from gold as above. `grounding-v1.yaml`: for each of the 65 answerable questions, the reference answer with its gold chunks, and one variant with one claim made false (a wrong default, a wrong function, an invented parameter, a wrong line range), the changed sentence marked. A loader and schema checks; the user spot-checks about 30 labels in the pull request. Committed before any decider runs | high |
| 6.3 | **The `Decider` interface and its frame** | `codegraph.decider`: the result models, the `Decider` and `QueryWriter` protocols, `codegraph.decider.prompts` (label descriptions and system prompts, `PROMPT_VERSION`), chunk-to-state formatting with the token budget, sentence splitting for the grounding check (citations kept with their sentence), the cache, the tracing spans, `FallbackDecider`, `make_decider(settings)` and `make_query_writer(settings)`, and the price settings in `Settings` and `.env.example`. A shared **contract test suite** that every backend must pass (valid labels, confidences in range, one grade per chunk, one verdict per sentence, the cache, the fallback on an error, the trace's input and output), run here on a scripted fake backend | high |
| 6.4 | **Jev backend** | `JevDecider` over `TypeSafeClient.system_one`: `plan` as two `Choice` questions in one request; `grade_context` as one `Choice` per chunk plus one `Noul` for sufficiency in one request (split into several requests if 6.1 finds a limit); `check_grounding` as one `Noul` per sentence. Confidences from the answers' probabilities; the reported model and usage into the generation. Retries and timeouts from settings; errors raised for the fallback. Passes the contract suite on recorded Jev responses; `integration` tests call the real service once per decision | medium |
| 6.5 | **Haiku backend** | `LLMDecider` over Anthropic structured output (`messages.parse` with Pydantic output models, as Stage 2's generator does), on `FAST_LLM_MODEL`, with the same label descriptions as Jev and a self-reported confidence. Prompt caching on the system prompt. Passes the contract suite on recorded responses; `integration` tests as for Jev | medium |
| 6.6 | **`QueryWriter`: entity extraction and query rewriting** | Haiku structured output: `extract_entities(question)` returns the code names as the question writes them (and descriptions marked as such), each checked through `EntityResolver`; `rewrite_query(question, grade)` returns a new search query from the grader's verdict (what is missing), and for a structural question can propose a graph tool call's entity. Traced like the decisions. Tests on fakes; a dev check of extraction against `entities` and of rewriting on the dev questions C misses | medium |
| 6.7 | **Evaluation run and failure analysis** | `uv run codegraph eval decider --backend jev\|llm --decision plan\|grade\|ground\|entities\|all --split dev\|test [--no-cache] [--no-trace]`: scores as planned, writes run files to `evals/fastapi-0124309/results/decider/`, records a Langfuse experiment per backend and decision on `fastapi-0124309-v1`, and prints the comparison table (accuracy, safe rate, kappa, latency p50/p95, cost per 1,000). Dev first, with any tuning of prompts or the chunk budget recorded; then test once per backend. The filter's effect on C's recall@10. Every wrong route on test and every missed false claim read and given a cause. Results tables into this file | high |
| 6.8 | **Update the docs** | README (the decision layer, the `eval decider` command, the results), `docs/HLevelP.md` (the decisions taken here and the results row), the Stage 7 file (what the agent gets: the interfaces, the fallback, confidences, what tracing already records), the Stage 8 file (the threshold and fallback-to-`both` experiment, starting from these results), `evals/README.md` (the new label files), `CLAUDE.md` | medium |

## Done when
Both implementations pass the same tests and can be switched in configuration, and route accuracy, test-policy accuracy, grader agreement, grounding accuracy, latency and cost are measured for each on the test split.
