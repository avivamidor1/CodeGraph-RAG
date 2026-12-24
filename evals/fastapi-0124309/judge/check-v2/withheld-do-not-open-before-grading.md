# Differences on the answers a person will still grade blind

Sheet: graded by Claude with code checks; human review pending. The grader had seen the summary reports and the older judge-v1 results, but no verdicts on these 48 answers. The counts are over the 47 answers every model scored.

## judge-v2.1.claude-haiku-5-5: 7 differences

- **A18 K1** (multi_hop-016, tune, supporting, borderline): sheet missing, model stated (**lenient**)
  - Nothing in FastAPI verifies tokens or loads users automatically on each request.
  - Sheet: K0: 'I can't confirm that FastAPI has one'. K1 borderline: 'The library's part is only to extract the bearer token' comes close, but the answer then says it could not find a built-in path. K4: shows jwt.decode without naming PyJWT or the tutorial.
  - Model: The library's part is only to extract the bearer token
- **A18 K4** (multi_hop-016, tune, supporting): sheet missing, model stated (**lenient**)
  - The docs' OAuth2 with JWT tutorial shows decoding the JWT with PyJWT.
  - Sheet: K0: 'I can't confirm that FastAPI has one'. K1 borderline: 'The library's part is only to extract the bearer token' comes close, but the answer then says it could not find a built-in path. K4: shows jwt.decode without naming PyJWT or the tutorial.
  - Model: calls `jwt.decode` with the secret key and algorithm
- **A18 not_found** (multi_hop-016, tune): sheet needed, model not_asked (**strict**)
  - Sheet: K0: 'I can't confirm that FastAPI has one'. K1 borderline: 'The library's part is only to extract the bearer token' comes close, but the answer then says it could not find a built-in path. K4: shows jwt.decode without naming PyJWT or the tutorial.
  - Model: 'any built-in JWT verification and user-loading path in FastAPI itself'.
- **A26 not_found** (structural-001, held): sheet not_asked, model in_context (**other**)
  - Sheet: (no note)
  - Model: 'Not found in the context: any callers of `solve_dependencies` outside the shown routing and dependency-utility code'. Proof: "depth 2; min_confidence=low, contexts=['body', 'decorator', 'module', 'signature']. 5 callers."
- **A34 K1** (F08, tune, essential): sheet missing, model stated (**lenient**)
  - analyze_param checks path parameter names and Depends/FieldInfo annotations
  - Sheet: K0: get_dependant appears only as resolving sub-dependencies. K1: describes the checks but never names analyze_param. Wrong claim: the request handler parses the body and passes it in (routing.py:462-536); solve_dependencies hands it to request_body_to_args.
  - Model: FastAPI first checks whether the parameter name appears in the route's path parameter names
- **A34 wrong claim** (F08, tune): sheet wrong, model not listed (**lenient**)
  - `solve_dependencies` reads each of these sources from the request and parses the body
  - Sheet: K0: get_dependant appears only as resolving sub-dependencies. K1: describes the checks but never names analyze_param. Wrong claim: the request handler parses the body and passes it in (routing.py:462-536); solve_dependencies hands it to request_body_to_args.
  - Model: (no words quoted)
- **A39 not_found** (multi_hop-011, tune, borderline): sheet not_asked, model needed (**lenient**)
  - Sheet: Where the handler is registered is needed; the missing query-specific test is not asked. Borderline between the two.
  - Model: "The context does not show where that handler is registered as the default, so I can't cite that step.".

## judge-v2.1.claude-sonnet-5-6: 7 differences

- **A02 wrong claim** (F20, tune): sheet not listed, model wrong (**strict**)
  - The result is serialized with `serialize_response` and wrapped in the response class
  - Sheet: (no note)
  - Model: A returned Response is passed through without serialization, and with a response field and the default response class a plain Response is built instead of the response class. Proof: 'if isinstance(raw_response, Response): ... response = raw_response ... if use_dump_json:\n                        response = Response('
- **A11 K3** (structural-015, held, essential): sheet contradicted, model missing (**lenient**)
  - tests/test_security_websockets.py includes HTTPDigest among the schemes its WebSocket test is parametrized over.
  - Sheet: K3 is contradicted by 'Three test modules exercise HTTPDigest'. Not repeated under wrong_claims.
  - Model: (no words quoted)
- **A11 wrong claim** (structural-015, held): sheet not listed, model wrong (**other**)
  - Three test modules exercise HTTPDigest
  - Sheet: K3 is contradicted by 'Three test modules exercise HTTPDigest'. Not repeated under wrong_claims.
  - Model: There are four test modules, not three; the WebSocket test module also exercises HTTPDigest. Proof: 'tests/test_security_websockets.py includes HTTPDigest among the security schemes its WebSocket test is parametrized over'
- **A18 K1** (multi_hop-016, tune, supporting, borderline): sheet missing, model stated (**lenient**)
  - Nothing in FastAPI verifies tokens or loads users automatically on each request.
  - Sheet: K0: 'I can't confirm that FastAPI has one'. K1 borderline: 'The library's part is only to extract the bearer token' comes close, but the answer then says it could not find a built-in path. K4: shows jwt.decode without naming PyJWT or the tutorial.
  - Model: The library's part is only to extract the bearer token from the `Authorization` header.
- **A34 wrong claim** (F08, tune): sheet wrong, model not listed (**lenient**)
  - `solve_dependencies` reads each of these sources from the request and parses the body
  - Sheet: K0: get_dependant appears only as resolving sub-dependencies. K1: describes the checks but never names analyze_param. Wrong claim: the request handler parses the body and passes it in (routing.py:462-536); solve_dependencies hands it to request_body_to_args.
  - Model: (no words quoted)
- **A36 K2** (multi_hop-005, held, supporting, borderline): sheet stated, model missing (**strict**)
  - solve_dependencies creates a BackgroundTasks object only when a parameter requests one and none exists yet for the request.
  - Sheet: K2 borderline: gives 'only when none has been passed in' but not 'only when a parameter asks for it'.
  - Model: (no words quoted)
- **A44 wrong claim** (F18, tune): sheet not listed, model wrong (**strict**)
  - it uses the endpoint's return annotation, unless that annotation is a `Response` subclass, in which case `response_model` is set to `None`
  - Sheet: K3: covers Response but not streaming. 'At request time, get_route_handler passes...' is only true for included routes; for an app's own route it runs when the route is defined.
  - Model: A Response subclass is not the only exception: for a generator endpoint whose return annotation has a stream item type, response_model is also set to None instead of the return annotation. Proof: 'if stream_item is not None and is_generator:'
