# Evaluation dataset: FastAPI 0.165.2 (commit 0124309)

This folder holds the questions every later stage is measured on, and the guide for writing them. **Every question follows this guide.** When the guide and a question disagree, the question is wrong, or the guide is changed on purpose in its own commit.

| | |
|---|---|
| Repo | `fastapi/fastapi`, release 0.165.2, commit `0124309` |
| Chunks it refers to | `data/chunks/fastapi-0124309.jsonl` (built by `uv run codegraph chunk`) |
| Version | v1 (frozen once Stage 2 ends; changes go into v2) |
| Size | 70 questions: 20 dev, 50 test |
| Langfuse dataset | `fastapi-0124309-v1` in the `graphRAG` project |
| The live site | Serves a newer release (0.168.4 on 2026-12-24), so these questions do not measure exactly what its users get |

## Files
| File | What it is | Edited by |
|---|---|---|
| `fastapi-0124309/questions.yaml` | The questions, as written and reviewed | Hand |
| `fastapi-0124309/v1.jsonl` | The questions plus derived fields (line ranges, source kinds, equivalent chunks). What Stages 3–8, CI and Langfuse read | `uv run codegraph eval build` only |
| `fastapi-0124309/candidates/*.yaml` | LLM-written drafts from `uv run codegraph eval generate`, each accepted, edited or rejected with a reason. Not used in v1, which is written entirely by hand | The generator, then hand |
| `fastapi-0124309/decider/test-policy-v1.yaml` | The test policies each question accepts (`include`, `exclude`, `only`), derived from `about_tests` and the gold's source kinds (Stage 6.1) | `uv run codegraph eval decider-gold` only |
| `fastapi-0124309/decider/grader-labels-v1.yaml` | Configuration C's top 5 per question, each `relevant`, `partial` or `irrelevant`: gold chunks by rule, the rest by hand with a reason (Stage 6.2) | The skeleton from `eval decider-sets`, then hand |
| `fastapi-0124309/decider/sufficiency-v1.yaml` | 134 sets of 10 chunks, sufficient or not by construction from the gold (Stage 6.2) | `uv run codegraph eval decider-sets` only |
| `fastapi-0124309/decider/grounding-v1.yaml` | For each answerable question, its reference answer with one claim made false, and what the gold shows instead (Stage 6.2) | Hand |
| `fastapi-0124309/decider/contexts-unanswerable-v1.json` | C's ranking for the 5 unanswerable questions, which Stage 3's run files leave out (Stage 6.2) | `eval decider-sets --fetch`, once |

## Who uses which label
| Stage | Measures | Uses |
|---|---|---|
| 3 | Retrieval recall@k and MRR, per category; the test-chunk experiment | `gold`, `category`, `about_tests`, derived `answer_source` |
| 5 | Graph tools on structural questions | `entities`, `gold` |
| 6 | Router, filter, grader, grounding and entity-extraction accuracy | `gold_route`, `about_tests`, `entities`, the gold, `reference_answer`, and the files in `decider/` |
| 7–8 | Answer correctness, citation accuracy, refusals | `reference_answer`, derived gold line ranges, `answerable` |
| 8 | CI regression gate | The `test` split |

## A question, field by field

```yaml
- id: lookup-001
  question: What status code and body does FastAPI send by default when a request fails validation?
  category: lookup
  gold_route: lookup
  answerable: true
  about_tests: false
  entities: []
  gold:
    - role: essential
      any_of: [fastapi.exception_handlers.request_validation_exception_handler]
    - role: supporting
      any_of: ["docs/en/docs/tutorial/handling-errors.md#override-request-validation-exceptions"]
  reference_answer: >-
    It answers with status 422 and a JSON body {"detail": [...]}, where "detail" is the list of
    validation errors from exc.errors(), made JSON-safe with jsonable_encoder
    (fastapi/exception_handlers.py:20-26).
  provenance: hand
  generator_model: null
  verified_by: claude
  split: test
  notes: ""
```

| Field | Meaning |
|---|---|
| `id` | `<category>-NNN`, never reused, even after a question is dropped |
| `question` | What a user would type. See "Writing the question" |
| `category` | `lookup`, `explanation`, `structural` or `multi_hop` |
| `gold_route` | `lookup`, `structural` or `both`: the route a good router should pick |
| `answerable` | `false` only for the false-premise questions |
| `about_tests` | The question itself asks about FastAPI's own tests |
| `entities` | Qualified names of the code symbols the question names |
| `gold` | Groups of chunks that hold the evidence. See "Gold" |
| `reference_answer` | The correct answer, with a citation for every claim |
| `provenance` | `hand` or `llm`; `generator_model` names the model for `llm` |
| `verified_by` | Who checked the gold and the answer against the source |
| `split` | `dev` or `test`, set once by `uv run codegraph eval split`. Never edited by hand |
| `notes` | Why a label leaves its default, and for structural gold the `grep` or `ast` commands used |

## Categories
The category says what kind of work the answer needs, not what the question is about.

| Category | The answer needs | Essential groups | Default route |
|---|---|---|---|
| `lookup` | One fact, found in one place: where something is, what it returns, a default, a status code | 1–2 | `lookup` |
| `explanation` | How or why one mechanism behaves as it does, read from its code and usually its docs | 1–3 | `lookup` |
| `structural` | A set defined by relations in the code: callers, callees, subclasses, what is affected by a change, where `Depends(x)` is used | 1–10 | `structural` |
| `multi_hop` | A chain: a later step's target is only found through an earlier step's answer, crossing at least two files | 2–4 | `both` |

**Borderline cases:**
- "Explain X" stays `explanation` while everything needed sits in X's own code, its class, and its doc page. Once the answer depends on following a call into another module, it is `multi_hop`.
- A relation question whose answer is a single item ("which class does `APIRoute` inherit from?") is still `structural`: the work is following an edge, not finding a fact.
- "What does X call?" is `structural`. The evidence is X's own body, so X is the essential gold and the callees are supporting.
- A set over 10 items is too big to be a fair question. Narrow it ("which functions **in `fastapi/routing.py`** call …").

A different `gold_route` from the category's default is allowed with a one-line reason in `notes`, for example an explanation that is answered from a docs page plus one call into another file, where `both` really helps.

## Gold
`gold` is a list of **groups**. Each group is one piece of evidence the answer needs, with a `role`:
- **`essential`:** the answer is incomplete without it. Recall@k and MRR count essential groups only.
- **`supporting`:** helps, not needed (the docs page that repeats what the code shows, a helper's definition). Kept for graded metrics such as nDCG.

Inside a group, `any_of` lists chunks that each hold **the same evidence**. Finding any one finds the group. Use this when the same fact really sits in several places, such as a docstring and a docs page, or four near-identical tests.

**What to list (the evidence rule).** Gold chunks are where the evidence for a claim is: the call site, the `class` line with its base, the `raise`, the `setdefault` that registers a handler. A chunk that only mentions a name is not gold. The gold set is the **smallest** one that fully answers the question.

**How a chunk is named:**
- By its `qualified_name` (`fastapi.encoders.jsonable_encoder`). For a split definition this matches any of its parts.
- By `chunk_id` with `#partN` when only one part holds the evidence. Example: `FastAPI.__init__` is 7 parts, and only `fastapi.applications.FastAPI.__init__#part7` registers the default exception handlers. Naming the whole definition would count its first part, which is 177 lines of `Doc()` signature, as a hit.
- Doc sections by their doc ID (`docs/en/docs/tutorial/handling-errors.md#override-request-validation-exceptions`).
- The most specific chunk: the method, not its class; the nested function, not the function around it.

**Equivalent chunks are derived, not listed.** Nested functions appear twice: in their own chunk and inside their parent's text. So the build step adds, for each essential group, every chunk that shows all the lines the reference answer cites for that group exactly as they are in the file. A class skeleton's real lines count; its `def …: ...` stubs do not. This is why every essential group must be cited in the reference answer.

**Structural gold comes from the source,** with `grep` and Python's `ast`, never from the Stage 4 code graph, which it is meant to measure. Record the commands in `notes`. Watch for names that repeat: `fastapi.openapi.models.HTTPBearer` inherits from `fastapi.openapi.models.HTTPBase`, a different class from `fastapi.security.http.HTTPBase`.

## Writing the question
- Write it as a user would: someone building an app with FastAPI or reading its source, not someone looking at the chunk.
- **Do not name what the answer is.** Public API a user would type is fine to name (`OAuth2PasswordBearer`, `jsonable_encoder`, `Depends`). Private helpers (`_should_embed_body_fields`) and the symbol that *is* the answer are not, unless a user would plausibly know them. The build step flags questions that contain the bare name of their own gold ("name leak") and reports the rate per category.
- One question, one answer. No "and also" questions unless the parts form one chain (`multi_hop`).
- Facts must hold at commit `0124309`, not in general or in a newer release.

## Labels
- **`entities`:** fully qualified names of the code symbols the question names, resolved to where they are defined, not where they are re-exported (`OAuth2PasswordBearer` is `fastapi.security.oauth2.OAuth2PasswordBearer`, not `fastapi.security`). Empty when the question names none. Symbols only in the answer are not entities, and neither are symbols defined outside the repo (Starlette's `Request`, Pydantic's `BaseModel`), which have no chunk to resolve to.
- **`about_tests`:** `true` when the question asks about FastAPI's own test suite ("which test checks …", "is X tested …"). `false` for "how do I test my app?", which the testing docs answer. Whether the answer *is in* the tests is derived from the gold (`answer_source`), not labeled.
- **`answerable: false`:** the question has a false premise (a feature FastAPI does not have). It has no gold, no citations, and a reference answer that says plainly that FastAPI does not provide it. Confirm the absence with `grep` over the library and `docs/en` and note the command.

## The reference answer
- 2–6 sentences that answer the question directly, as a good answer from the agent should.
- **Every claim is cited** as `path:start-end` or `path:line`, using repo-relative paths. Each citation must fall inside a gold chunk's lines, and **every essential group is cited at least once**.
- Nothing beyond what the gold chunks show. If a true and useful fact needs another chunk, add that chunk to the gold or leave the fact out.
- Unanswerable questions: say that FastAPI (at this commit) does not provide it, with no citations.

## Mix and coverage (version 1)
| Category | Questions | Answer is in the tests (at least) | Unanswerable |
|---|---|---|---|
| lookup | 20 | 3 | 2 |
| explanation | 18 | 2 | 2 |
| structural | 16 | 2 | 0 |
| multi_hop | 16 | 1 | 1 |
| **Total** | **70** | **8** | **5** |

- Questions touch at least **10 library modules**, and no module is the main subject of more than **30%** of them (`routing` alone holds 191 of the 701 library chunks).
- At least **40%** are `provenance: hand`, including almost all `structural` and `multi_hop` questions. Version 1 is entirely hand-written.
- `uv run codegraph eval check` prints the mix against these targets.

## Version 1 (frozen)
Built and frozen in Stage 2.8 with `uv run codegraph eval split` (seed 2), `eval build`, `eval check --strict` and `eval freeze`.

| Category | Questions | Dev | Test | Answer is in the tests | Unanswerable | `about_tests` |
|---|---|---|---|---|---|---|
| lookup | 20 | 6 | 14 | 3 | 2 | 2 |
| explanation | 18 | 5 | 13 | 2 | 2 | 0 |
| structural | 16 | 5 | 11 | 2 | 0 | 2 |
| multi_hop | 16 | 4 | 12 | 1 | 1 | 1 |
| **Total** | **70** | **20** | **50** | **8** (1 dev, 7 test) | **5** (3 dev, 2 test) | **5** (1 dev, 4 test) |

- All 70 are `provenance: hand` and `verified_by: claude`. Answer sources: 41 library, 13 mixed, 5 doc, 5 test, 1 example (`docs_src`), 5 none (unanswerable).
- 22 library modules are touched; the top subject is `fastapi.routing` with 10 questions (14%, cap 30%). Name-leak rate: 7% (5 questions).
- `v1.manifest.json` records the sha256 of `v1.jsonl` (`322786f9…`). While it exists, `eval build` refuses to change `v1.jsonl` and `eval check` fails if the file no longer matches the hash.
- The split is stratified by category only, so the small groups fall unevenly: the test split holds 7 of the 8 questions answered from the tests but only 2 of the 5 unanswerable ones. Refusal results on test are therefore based on 2 questions; a v2 could stratify by answerability as well.

## Splits and versions
- **20 dev, 50 test**, stratified by category, assigned once with a fixed seed (`uv run codegraph eval split`; a question that has a split keeps it). Prompts, thresholds and settings in Stages 3–8 are tuned on **dev only**. Reported numbers and the CI gate use **test**.
- v1 is frozen when Stage 2 ends: `v1.jsonl` and its content hash are committed and uploaded (`uv run codegraph eval upload`: the Langfuse dataset's metadata holds the hash, item IDs are `fastapi-0124309-v1:<question id>`, and a second upload changes nothing). A fix to a v1 question goes into v2; v1 is never edited in place.

## Who checks
Every question is checked against the source by Claude (`verified_by: claude`): gold sets with `grep` and `ast`, and the reference answer line by line. **No person reviewed the v1 reference answers or key points:** a spot check of about 15 questions by the user was planned here, but was not done. When a version uses LLM drafts, rejected ones stay in `candidates/` with their reason, so the acceptance rate is reported honestly; v1 has none.

## The conversation set (Stage 10.8)
Measures follow-up questions: the condenser (`codegraph.conversation`) that turns a follow-up into a standalone question before the unchanged agent answers it. It lives in `fastapi-0124309/conversations/`: `candidates-v1.yaml` while it is reviewed, then `conversations-v1.yaml`, frozen like v1.

**Dev only.** Every dialogue is built on the 20 dev questions; the test split is never used, so the agent's test results stay untouched.

**A dialogue, field by field.**

| Field | Meaning |
|---|---|
| `id` | `conv-NNN`, never reused |
| `kind` | `follow_up`: the final turn leans on the conversation. `switch`: it changes the topic. `standalone`: it stays on the topic but names its own subject |
| `history` | The earlier turns' questions, asked in order and answered live by the agent (their answers are what the condenser sees, as in production). Written so they name their subject |
| `question` | The final turn, the one measured |
| `target` | The dev question that is the final turn's standalone form; its reviewed key points (`judge/key-points-v1.yaml`) judge the answer |
| `target_question` | The target's text, copied from `v1.jsonl`, for the reviewer |
| `expect_standalone` | `false` for `follow_up` (the condenser must rewrite); `true` for `switch` and `standalone` (the question must reach the agent byte for byte) |
| `entities_any` | `follow_up` only: the rewrite must contain at least one of these (case-insensitive): the names the follow-up refers to |
| `review` | `pending`, then `accepted`, `edited` or `rejected` with a reason |

**Writing a follow-up.**
- Its standalone form asks exactly the target question. It may word it differently, but asks for no more and no less.
- It leans on the conversation the way users do: a pronoun ("it", "them"), "that scheme", "the API key one", "one of those decorators", "going back to …".
- What it refers to must be findable from the history's questions alone, since the history's answers vary from run to run.
- Like v1, it does not name what the answer is.
- A few have two history turns and refer to the first, which is the harder case.

**`switch` and `standalone`** final turns are dev questions copied verbatim, so passing through means byte-identical.

**What is measured** (`uv run codegraph eval conversation --split dev`, 10.8):
1. Pass-through: the `switch` and `standalone` final turns reach the agent unchanged.
2. Entities: each `follow_up` rewrite keeps one of its `entities_any`.
3. End to end: the judged correctness (judge-v1, frozen) of the agent's answer to each follow-up, against its answer to the target asked on its own. The reference is 8.12's committed D\* Haiku dev run, which `eval gate` already ties to this code.

The thresholds are in the Stage 10 file.

**Who checks.** Claude drafts the dialogues; the user accepts, edits or rejects each. Rejected ones stay in the candidates file with their reason.

**Version 1 (frozen 2026-12-20).** 35 drafted, 33 accepted. `conv-006` and `conv-017` were rejected: an `entities_any` of just `[FastAPI]` checks nothing.
- The set holds 22 follow-ups (18 dev targets), 5 switches and 6 standalone turns.
- Referents match ignoring case, spaces, underscores, dots and hyphens.
- The runs are in `results/conversation/`. The gate names the condense-v3 run, and the results are in the Stage 10 file.

## Worked examples
All facts and line numbers are checked against commit `0124309`.

**lookup, the default is enough.** The `lookup-001` example above.

**lookup, a status code without a body.**
```yaml
question: If I raise an HTTPException with status 304, does the default handler send a JSON body?
category: lookup
gold_route: lookup
entities: [fastapi.exceptions.HTTPException]
gold:
  - role: essential
    any_of: [fastapi.exception_handlers.http_exception_handler]
  - role: supporting
    any_of: [fastapi.utils.is_body_allowed_for_status_code]
reference_answer: >-
  No. The default handler first checks whether the status code allows a body and, if not,
  returns a plain Response with only the status code and the exception's headers
  (fastapi/exception_handlers.py:11-17). 304 is one of the codes that may not have a body,
  along with 204, 205 and anything below 200 (fastapi/utils.py:39-40).
```

**explanation, code plus docs, private helper not named.**
```yaml
question: >-
  Why does FastAPI sometimes expect my Pydantic model nested under a key named after the
  parameter instead of as the whole body, and how do I ask for that on purpose?
category: explanation
gold_route: lookup
entities: []
gold:
  - role: essential
    any_of: [fastapi.dependencies.utils._should_embed_body_fields]
  - role: essential
    any_of: ["docs/en/docs/tutorial/body-multiple-params.md#embed-a-single-body-parameter"]
reference_answer: >-
  A single body parameter is read as the whole body unless FastAPI decides the body fields
  must be embedded: it embeds them when there is more than one body parameter, when the
  parameter is declared with embed, or for a Form field that is not a Pydantic model
  (fastapi/dependencies/utils.py:1086-1114). To ask for it, declare the parameter as
  Annotated[Item, Body(embed=True)], and FastAPI will then expect {"item": {...}}
  (docs/en/docs/tutorial/body-multiple-params.md:120-160).
```

**explanation, a named public class.** The essential groups sit in one class and its base class in the same file, so it stays an explanation.
```yaml
question: How does OAuth2PasswordBearer get the token out of a request, and what happens when there is none?
category: explanation
gold_route: lookup
entities: [fastapi.security.oauth2.OAuth2PasswordBearer]
gold:
  - role: essential
    any_of: [fastapi.security.oauth2.OAuth2PasswordBearer.__call__]
  - role: essential
    any_of: [fastapi.security.oauth2.OAuth2.make_not_authenticated_error]
  - role: supporting
    any_of: [fastapi.security.utils.get_authorization_scheme_param]
  - role: supporting
    any_of: ["docs/en/docs/tutorial/security/first-steps.md#what-it-does"]
reference_answer: >-
  It reads the Authorization header, splits it into scheme and value, and returns the value
  when the scheme is "bearer", case-insensitively (fastapi/security/oauth2.py:536-544). When the
  header is missing or uses another scheme it raises a 401 "Not authenticated" error with a
  "WWW-Authenticate: Bearer" header (fastapi/security/oauth2.py:417-421), or returns None if
  it was created with auto_error=False (fastapi/security/oauth2.py:540-543).
```

**structural, callers.** Each caller is its own essential group, cited at its call site. The recursive call counts.
```yaml
question: Which functions call solve_dependencies?
category: structural
gold_route: structural
entities: [fastapi.dependencies.utils.solve_dependencies]
gold:
  - role: essential
    any_of: ["fastapi.routing.get_request_handler.<locals>.app#part1"]
  - role: essential
    any_of: ["fastapi.routing.get_websocket_app.<locals>.app"]
  - role: essential
    any_of: [fastapi.routing._FrontendRouteGroup._solve_dependencies]
  - role: essential
    any_of: ["fastapi.dependencies.utils.solve_dependencies#part1"]
reference_answer: >-
  Four: the HTTP request handler built by get_request_handler (fastapi/routing.py:529), the
  WebSocket handler built by get_websocket_app (fastapi/routing.py:848),
  _FrontendRouteGroup._solve_dependencies (fastapi/routing.py:2392), and solve_dependencies
  itself, which calls itself for each sub-dependency (fastapi/dependencies/utils.py:723).
notes: grep -rn "solve_dependencies(" fastapi | grep -v "def "
```

**structural, subclasses, with a repeated name.**
```yaml
question: Which security classes in FastAPI are built on HTTPBase?
category: structural
gold_route: structural
entities: [fastapi.security.http.HTTPBase]
gold:
  - role: essential
    any_of: [fastapi.security.http.HTTPBasic]
  - role: essential
    any_of: [fastapi.security.http.HTTPBearer]
  - role: essential
    any_of: [fastapi.security.http.HTTPDigest]
reference_answer: >-
  Three classes in fastapi/security/http.py subclass HTTPBase: HTTPBasic
  (fastapi/security/http.py:107), HTTPBearer (fastapi/security/http.py:224) and HTTPDigest
  (fastapi/security/http.py:323).
notes: >-
  grep -rn "(HTTPBase)" fastapi docs_src. fastapi.openapi.models.HTTPBearer also matches,
  but its base is fastapi.openapi.models.HTTPBase, a different class.
```

**multi_hop, a chain across three files.** Raise, then handle, then register. Only part 7 of `FastAPI.__init__` holds the evidence.
```yaml
question: >-
  When a request's parameters fail validation, where is the error raised, which function turns
  it into the response, and where is that function hooked up?
category: multi_hop
gold_route: both
entities: []
gold:
  - role: essential
    any_of: ["fastapi.routing.get_request_handler.<locals>.app#part4"]
  - role: essential
    any_of: [fastapi.exception_handlers.request_validation_exception_handler]
  - role: essential
    any_of: ["fastapi.applications.FastAPI.__init__#part7"]
reference_answer: >-
  The request handler collects the validation errors and raises a RequestValidationError
  (fastapi/routing.py:809-816). The default handler for that exception,
  request_validation_exception_handler, returns a 422 JSON response with the errors
  (fastapi/exception_handlers.py:20-26). FastAPI.__init__ registers it with
  exception_handlers.setdefault, so a handler you pass yourself takes precedence
  (fastapi/applications.py:1026-1032).
```

**lookup, answer in the tests, with alternatives.** Four tests show the same behaviour, so they form one group.
```yaml
question: >-
  Is there a test showing that when an override has its own sub-dependency, that
  sub-dependency's parameters become required?
category: lookup
gold_route: lookup
about_tests: true
entities: []
gold:
  - role: essential
    any_of:
      - tests.test_dependency_overrides.test_override_with_sub_main_depends
      - tests.test_dependency_overrides.test_override_with_sub_decorator_depends
      - tests.test_dependency_overrides.test_override_with_sub_router_depends
      - tests.test_dependency_overrides.test_override_with_sub_router_decorator_depends
  - role: supporting
    any_of: [tests.test_dependency_overrides.overrider_dependency_with_sub]
reference_answer: >-
  Yes. test_override_with_sub_main_depends replaces common_parameters with
  overrider_dependency_with_sub, calls the route without k, and gets a 422 "Field required"
  error for the query parameter k (tests/test_dependency_overrides.py:216-231). k comes from
  the override's own sub-dependency, overrider_sub_dependency
  (tests/test_dependency_overrides.py:47). The same check is repeated for a decorator
  dependency (tests/test_dependency_overrides.py:260-275).
```

**Unanswerable, a false premise.**
```yaml
question: How do I turn on FastAPI's built-in rate limiting for a route?
category: lookup
gold_route: lookup
answerable: false
entities: []
gold: []
reference_answer: >-
  FastAPI has no built-in rate limiting at this release: neither the library nor its
  English docs provide one. It would have to come from your own middleware or dependency,
  or from a separate package.
notes: >-
  grep -rni "rate.limit\|throttl" fastapi docs/en/docs --include="*.py" --include="*.md"
  only matches release notes about GitHub API limits.
```

## The verified set (Fix 1)
A second question set, written and verified against the source outside this project: **"FastAPI Code RAG Evaluation Set", version 1**, 20 questions at commit `0124309` (`end_to_end_flow`, `cross_file_flow`, `lookup`, `error_handling`). It lives in `fastapi-0124309/verified/` with v1's layout and runs through the same commands with `--dataset verified`.

| File | What it is | Edited by |
|---|---|---|
| `verified/fastapi_code_rag_dataset.json` | The set, byte for byte as provided (its sha256 is in the manifest) | Nobody: a change is a new version |
| `verified/v1.jsonl` | The set as `EvalItem`s | `uv run codegraph eval build --dataset verified` only |
| `verified/v1.manifest.json` | Frozen on the first build: the items' and the source file's sha256 | The build, once |
| `verified/judge/key-points-v1.yaml` | The set's `key_points`, verbatim, all essential | The build only |
| `verified/results/agent/` | Agent runs on the set | `eval agent --dataset verified --split test`, then `eval judge RUN --dataset verified` |

**How it maps** (`codegraph.evaluation.verified`): `question`, `category` and `expected_answer` (as the reference answer) are verbatim. Each source `path::Symbol` is one essential gold group naming `module.Symbol`, which must resolve to library code. Derived, not given by the set: `gold_route` by category (so route accuracy here is not a quality measure), the `test` split for every item (the set is never tuned on), and each source's nested definitions as equivalent chunks. `entities` are not labeled.

**How answers are scored:** the judge's correctness against the set's key points (the share covered, so a partial answer gets partial credit, as the set allows); faithfulness of each sentence to its cited lines; `essential_cited`, the share of source symbols the answer cites; `citations_in_gold`, the share of citations inside the source symbols; and `citations_library`, the share of citations into library code (the set takes neither docs nor tests as evidence). The reference answers carry no line citations, so `citation_gold_overlap` is not measured here.

Workflow: `eval build --dataset verified` (repeatable; refuses to change a frozen set), `eval upload --dataset verified` (the Langfuse dataset `fastapi-0124309-verified-v1`), `eval agent --dataset verified --split test`, `eval judge RUN --dataset verified`, `eval agent-compare A B --dataset verified`. A gated run in `gate.yaml` names `dataset: verified`.

## The release set (Eval 1)
78 cases **by reference** to the three frozen sets: 43 v1 test questions, all 20 verified questions, and 15 dialogues of the conversation set. Each case has a release category: `lookup`, `multi_hop`, `false_premise` or `conversation`.
- **Files:** `release/release-v1.yaml` and `release/release-v1.manifest.json`, which records the set's hash and those of its six source files. A changed source refuses the set.
- **Build:** `uv run codegraph eval release-build`.
- **Run:** `uv run codegraph eval release --dry-run` first (it prices the run), then `eval release --tag T`. The run answers every case through the production path, judges it and writes `release/results/release-v1-T.json`.
- **Gate:** `gate-v1.yaml`, superseded by release-v2's and kept runnable (`eval gate --file gate-v1.yaml`). Rationale and thresholds: `docs/stages/eval-01-release-dataset.md`.

**release-v2 (Eval 2)** is a second set beside it, with `--set v2`: v1's 78 cases, 14 questions about features FastAPI does not have (`release/questions-v2.yaml`) and 10 dialogues on new targets (`release/conversations-v2.yaml`). It is judged by judge-v2 only, against `release/key-points-v2.yaml` and the new questions' own points. A question that names a real feature and misunderstands it has two essential points: what is missing, and what the feature really does. The baseline is three uncached runs (`release-v2-baseline-1` to `-3`), side by side in `release/results/release-v2-baseline.<judge>.md`. **The gate** (`gate.yaml`) checks one committed release-v2 run with its judge's marks. It catches only large drops: to judge a change, compare the same cases before and after with `eval release-compare`. Rationale: `docs/stages/eval-02-honest-scoring.md`.
