# judge-v2 against the sheet

Sheet: graded by Claude with code checks; human review pending. The grader had seen the summary reports and the older judge-v1 results, but no verdicts on these 48 answers. The counts are over the 47 answers every model scored.

## judge-v2.1.claude-haiku-5-5

1 answers failed; 0 with 'not found' unscored.

**with borderline marks, both halves**

| | n | Agree % | Kappa | Too lenient | Too strict | Other |
|---|---|---|---|---|---|---|
| Key points | 187 | 95.7 | 0.89 | 5 | 3 | 0 |
| Fully correct | 47 | 93.6 | 0.86 | 1 | 2 | 0 |
| Has a wrong claim | 47 | 91.5 | 0.46 | 3 | 1 | 0 |
| "Not found" unnecessary or not | 47 | 89.4 | 0.82 | 3 | 2 | 0 |
| "Not found", exact mark | 47 | 85.1 | 0.77 | 3 | 2 | 2 |

**with borderline marks, tune**

| | n | Agree % | Kappa | Too lenient | Too strict | Other |
|---|---|---|---|---|---|---|
| Key points | 97 | 94.8 | 0.88 | 4 | 1 | 0 |
| Fully correct | 24 | 100.0 | 1.00 | 0 | 0 | 0 |
| Has a wrong claim | 24 | 87.5 | 0.00 | 3 | 0 | 0 |
| "Not found" unnecessary or not | 24 | 83.3 | 0.74 | 2 | 2 | 0 |
| "Not found", exact mark | 24 | 83.3 | 0.76 | 2 | 2 | 0 |

**with borderline marks, held**

| | n | Agree % | Kappa | Too lenient | Too strict | Other |
|---|---|---|---|---|---|---|
| Key points | 90 | 96.7 | 0.90 | 1 | 2 | 0 |
| Fully correct | 23 | 87.0 | 0.64 | 1 | 2 | 0 |
| Has a wrong claim | 23 | 95.7 | 0.78 | 0 | 1 | 0 |
| "Not found" unnecessary or not | 23 | 95.7 | 0.91 | 1 | 0 | 0 |
| "Not found", exact mark | 23 | 87.0 | 0.77 | 1 | 0 | 2 |

**without borderline marks, both halves**

| | n | Agree % | Kappa | Too lenient | Too strict | Other |
|---|---|---|---|---|---|---|
| Key points | 179 | 97.2 | 0.93 | 3 | 2 | 0 |
| Fully correct | 47 | 95.7 | 0.91 | 0 | 2 | 0 |
| Has a wrong claim | 47 | 91.5 | 0.46 | 3 | 1 | 0 |
| "Not found" unnecessary or not | 46 | 91.3 | 0.85 | 2 | 2 | 0 |
| "Not found", exact mark | 46 | 87.0 | 0.80 | 2 | 2 | 2 |

**without borderline marks, tune**

| | n | Agree % | Kappa | Too lenient | Too strict | Other |
|---|---|---|---|---|---|---|
| Key points | 94 | 95.7 | 0.90 | 3 | 1 | 0 |
| Fully correct | 24 | 100.0 | 1.00 | 0 | 0 | 0 |
| Has a wrong claim | 24 | 87.5 | 0.00 | 3 | 0 | 0 |
| "Not found" unnecessary or not | 23 | 87.0 | 0.80 | 1 | 2 | 0 |
| "Not found", exact mark | 23 | 87.0 | 0.81 | 1 | 2 | 0 |

**without borderline marks, held**

| | n | Agree % | Kappa | Too lenient | Too strict | Other |
|---|---|---|---|---|---|---|
| Key points | 85 | 98.8 | 0.96 | 0 | 1 | 0 |
| Fully correct | 23 | 91.3 | 0.75 | 0 | 2 | 0 |
| Has a wrong claim | 23 | 95.7 | 0.78 | 0 | 1 | 0 |
| "Not found" unnecessary or not | 23 | 95.7 | 0.91 | 1 | 0 | 0 |
| "Not found", exact mark | 23 | 87.0 | 0.77 | 1 | 0 | 2 |

## judge-v2.1.claude-sonnet-5-6

0 answers failed; 0 with 'not found' unscored.

**with borderline marks, both halves**

| | n | Agree % | Kappa | Too lenient | Too strict | Other |
|---|---|---|---|---|---|---|
| Key points | 187 | 96.3 | 0.90 | 3 | 4 | 0 |
| Fully correct | 47 | 91.5 | 0.82 | 0 | 4 | 0 |
| Has a wrong claim | 47 | 85.1 | 0.38 | 2 | 5 | 0 |
| "Not found" unnecessary or not | 47 | 93.6 | 0.89 | 1 | 2 | 0 |
| "Not found", exact mark | 47 | 93.6 | 0.90 | 1 | 2 | 0 |

**with borderline marks, tune**

| | n | Agree % | Kappa | Too lenient | Too strict | Other |
|---|---|---|---|---|---|---|
| Key points | 97 | 96.9 | 0.93 | 2 | 1 | 0 |
| Fully correct | 24 | 91.7 | 0.83 | 0 | 2 | 0 |
| Has a wrong claim | 24 | 75.0 | 0.11 | 2 | 4 | 0 |
| "Not found" unnecessary or not | 24 | 91.7 | 0.87 | 0 | 2 | 0 |
| "Not found", exact mark | 24 | 91.7 | 0.87 | 0 | 2 | 0 |

**with borderline marks, held**

| | n | Agree % | Kappa | Too lenient | Too strict | Other |
|---|---|---|---|---|---|---|
| Key points | 90 | 95.6 | 0.87 | 1 | 3 | 0 |
| Fully correct | 23 | 91.3 | 0.78 | 0 | 2 | 0 |
| Has a wrong claim | 23 | 95.7 | 0.78 | 0 | 1 | 0 |
| "Not found" unnecessary or not | 23 | 95.7 | 0.91 | 1 | 0 | 0 |
| "Not found", exact mark | 23 | 95.7 | 0.92 | 1 | 0 | 0 |

**without borderline marks, both halves**

| | n | Agree % | Kappa | Too lenient | Too strict | Other |
|---|---|---|---|---|---|---|
| Key points | 179 | 97.8 | 0.94 | 2 | 2 | 0 |
| Fully correct | 47 | 91.5 | 0.82 | 0 | 4 | 0 |
| Has a wrong claim | 47 | 85.1 | 0.38 | 2 | 5 | 0 |
| "Not found" unnecessary or not | 46 | 93.5 | 0.89 | 1 | 2 | 0 |
| "Not found", exact mark | 46 | 93.5 | 0.90 | 1 | 2 | 0 |

**without borderline marks, tune**

| | n | Agree % | Kappa | Too lenient | Too strict | Other |
|---|---|---|---|---|---|---|
| Key points | 94 | 97.9 | 0.95 | 1 | 1 | 0 |
| Fully correct | 24 | 91.7 | 0.83 | 0 | 2 | 0 |
| Has a wrong claim | 24 | 75.0 | 0.11 | 2 | 4 | 0 |
| "Not found" unnecessary or not | 23 | 91.3 | 0.86 | 0 | 2 | 0 |
| "Not found", exact mark | 23 | 91.3 | 0.87 | 0 | 2 | 0 |

**without borderline marks, held**

| | n | Agree % | Kappa | Too lenient | Too strict | Other |
|---|---|---|---|---|---|---|
| Key points | 85 | 97.6 | 0.93 | 1 | 1 | 0 |
| Fully correct | 23 | 91.3 | 0.75 | 0 | 2 | 0 |
| Has a wrong claim | 23 | 95.7 | 0.78 | 0 | 1 | 0 |
| "Not found" unnecessary or not | 23 | 95.7 | 0.91 | 1 | 0 | 0 |
| "Not found", exact mark | 23 | 95.7 | 0.92 | 1 | 0 | 0 |

# Every difference, without the 12 answers a person will still grade

## judge-v2.1.claude-haiku-5-5: 11 differences

- **A04 K1** (F06, held, essential, borderline): sheet stated, model missing (**strict**)
  - optional fields receive a copied default
  - Sheet: K0: gives the 422 'missing' result but not the Undefined check or get_missing_field_error. K1 borderline: says the default is used, not that it is copied.
  - Model: (no words quoted)
- **A16 K1** (lookup-003, held, essential): sheet stated, model missing (**strict**)
  - The test replaces common_parameters with an override that has its own sub-dependency, and calling the route without query parameter k returns a 422 error with "Field required".
  - Sheet: K1: gives the 'missing' error type, which is the 'Field required' error.
  - Model: (no words quoted)
- **A27 wrong claim** (F03, held): sheet not listed, model wrong (**strict**)
  - Malformed text sent with a non-JSON content type is handled differently, since it fails with `model_attributes_type` instead
  - Sheet: (no note)
  - Model: The test that produces model_attributes_type sends valid JSON, not malformed text, so calling it malformed is wrong. Proof: 'data = \'{"name": "Foo", "price": 50.5}\''
- **A35 K1** (structural-012, tune, essential): sheet contradicted, model missing (**lenient**)
  - The APIRouter methods that bump the routes version after changing the routes are add_route, add_websocket_route, frontend, add_api_route, add_api_websocket_route and include_router.
  - Sheet: K1: lists three methods as the ones that bump the counter; there are six. Not repeated under wrong_claims.
  - Model: (no words quoted)
- **A41 not_found** (structural-011, tune): sheet none, model in_context (**strict**)
  - Sheet: (no note)
  - Model: 'its class line is unnumbered in the context'. Proof: 'class APIRouter(routing.Router): ...'
- **A43 K4** (multi_hop-012, tune, essential): sheet stated, model missing (**strict**)
  - add_api_route appends the new route to the router's routes and bumps the routes version.
  - Sheet: app.get never reaches FastAPI.api_route: it calls router.get, then router.api_route (checked by running it). K4: gives the append but not the version bump. app.get itself is needed; where _populate_api_route_state is called is not asked.
  - Model: (no words quoted)
- **A43 not_found** (multi_hop-012, tune): sheet not_asked, model needed (**lenient**)
  - Sheet: app.get never reaches FastAPI.api_route: it calls router.get, then router.api_route (checked by running it). K4: gives the append but not the version bump. app.get itself is needed; where _populate_api_route_state is called is not asked.
  - Model: 'The context does not show `app.get` itself'.
- **A43 wrong claim** (multi_hop-012, tune): sheet wrong, model not listed (**lenient**)
  - Once it reaches `FastAPI.api_route`
  - Sheet: app.get never reaches FastAPI.api_route: it calls router.get, then router.api_route (checked by running it). K4: gives the append but not the version bump. app.get itself is needed; where _populate_api_route_state is called is not asked.
  - Model: (no words quoted)
- **A45 not_found** (multi_hop-004, held): sheet already_answered, model needed (**lenient**)
  - Sheet: K5 borderline: 'serialized into the page's JavaScript config' without naming SwaggerUIBundle.
  - Model: 'the context does not show the line that stores it on `self`'.
- **A47 K2** (F02, held, essential, borderline): sheet missing, model stated (**lenient**)
  - strict_content_type defaults to true in get_request_handler
  - Sheet: K2 borderline: gives the default True, but cites the app and router and never names get_request_handler. Missing under the naming rule.
  - Model: Its default is `True`
- **A48 not_found** (lookup-020, held): sheet already_answered, model not_asked (**other**)
  - Sheet: (no note)
  - Model: "Not found in the context: any parameter or setting that caches a `fastapi.routing.APIRouter.get` route's response or sets a time-to-live such as `cache_ttl`.".

## judge-v2.1.claude-sonnet-5-6: 11 differences

- **A03 wrong claim** (multi_hop-014, held): sheet not listed, model wrong (**strict**)
  - `security_scopes.scopes` is `["me", "items"]` for `read_own_items`
  - Sheet: (no note)
  - Model: The path operation's "items" scope is passed down as a parent scope and "me" is the own scope of get_current_user's declaration, and parent scopes come first, so the list is ["items", "me"]. Proof: 'current_scopes = (parent_oauth_scopes or []) + (own_oauth_scopes or [])'
- **A04 K1** (F06, held, essential, borderline): sheet stated, model missing (**strict**)
  - optional fields receive a copied default
  - Sheet: K0: gives the 422 'missing' result but not the Undefined check or get_missing_field_error. K1 borderline: says the default is used, not that it is copied.
  - Model: (no words quoted)
- **A09 not_found** (lookup-019, tune): sheet needed, model not_asked (**strict**)
  - Sheet: Only says the context does not show it, and then that it cannot say whether FastAPI offers one.
  - Model: 'or documentation'.
- **A10 K1** (explanation-017, held, supporting, borderline): sheet missing, model stated (**lenient**)
  - FastAPI leaves the choice of database library to the developer.
  - Sheet: K1 borderline: says any database, not any database library. K2: what it says is about SQLModel models, not FastAPI. not_found borderline: the phrase 'the context does not show it mapping models' follows a direct denial.
  - Model: you can use any database you want
- **A16 K1** (lookup-003, held, essential): sheet stated, model missing (**strict**)
  - The test replaces common_parameters with an override that has its own sub-dependency, and calling the route without query parameter k returns a 422 error with "Field required".
  - Sheet: K1: gives the 'missing' error type, which is the 'Field required' error.
  - Model: (no words quoted)
- **A30 wrong claim** (explanation-018, tune): sheet not listed, model wrong (**strict**)
  - The only app-level decorator shown is `@app.middleware("http")`
  - Sheet: (no note)
  - Model: The context also shows other app-level decorators, such as `@app.get`, `@app.post()` and `@app.put()`. Proof: 'The `@app.get("/")` tells **FastAPI** that the function right below is in charge of handling requests'
- **A35 K1** (structural-012, tune, essential): sheet contradicted, model missing (**lenient**)
  - The APIRouter methods that bump the routes version after changing the routes are add_route, add_websocket_route, frontend, add_api_route, add_api_websocket_route and include_router.
  - Sheet: K1: lists three methods as the ones that bump the counter; there are six. Not repeated under wrong_claims.
  - Model: (no words quoted)
- **A40 wrong claim** (F19, tune): sheet not listed, model wrong (**strict**)
  - the implementations of `ModelField.validate` and `serialize` for the other Pydantic compatibility layer
  - Sheet: (no note)
  - Model: The answer presupposes a second Pydantic compatibility layer with its own ModelField, but this version of FastAPI does not support Pydantic v1. Proof: '"pydantic.v1 models are no longer supported by FastAPI."'
- **A41 not_found** (structural-011, tune): sheet none, model not_asked (**strict**)
  - Sheet: (no note)
  - Model: 'its class line is unnumbered in the context'.
- **A43 K4** (multi_hop-012, tune, essential): sheet stated, model missing (**strict**)
  - add_api_route appends the new route to the router's routes and bumps the routes version.
  - Sheet: app.get never reaches FastAPI.api_route: it calls router.get, then router.api_route (checked by running it). K4: gives the append but not the version bump. app.get itself is needed; where _populate_api_route_state is called is not asked.
  - Model: (no words quoted)
- **A45 not_found** (multi_hop-004, held): sheet already_answered, model needed (**lenient**)
  - Sheet: K5 borderline: 'serialized into the page's JavaScript config' without naming SwaggerUIBundle.
  - Model: 'the context does not show the line that stores it on `self`'.
