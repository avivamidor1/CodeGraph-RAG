# Cases for retrieval-v2

Written by `scripts/retrieval_v2_cases.py` from the three baseline runs of release-v2 (24 December 2026). Nothing here is fixed or explained; it is where to start looking.

**These are release cases. Do not tune on them.** Use them to see what kinds of failure there are, then work on dev questions that fail in the same way. A case that has guided a change no longer tests that change: for the final word, the fresh held-out questions are needed.

**How to read it.** *Evidence* is the share of the essential code that reached the answer model, per run, checked by code: a low number points at the search, 100 at the answer step. A dash means the question has no evidence, because the feature does not exist. *Yes* is fully correct, *wrong* means a wrong claim, as Haiku 5.5 judged it.

**Also known:** the code graph has no edge for a function passed as an argument, so nothing links `FastAPI.__init__` to `request_validation_exception_handler`, which it gives to `setdefault` ([Eval 2](stages/eval-02-honest-scoring.md)).

## Never fully correct (21)

- **structural-012** (multi_hop; wrong, no, wrong; evidence 67 / 83 / 50): Which APIRouter methods bump the router's routes version, the counter FastAPI checks to know that its cached OpenAPI schema is out of date?
  - contradicted and missing in 3 of 3: The APIRouter methods that bump the routes version after changing the routes are add_route, add_websocket_route, frontend, add_api_route, add_api_websocket_route and include_router.
- **structural-015** (multi_hop; wrong, wrong, unscored; evidence 75 / 75 / 75): Which test modules in FastAPI's test suite exercise the HTTPDigest security scheme?
  - contradicted and missing in 2 of 2: tests/test_security_websockets.py includes HTTPDigest among the schemes its WebSocket test is parametrized over.
- **multi_hop-006** (multi_hop; no, no, no; evidence 33 / 33 / 67): My endpoint returns data that does not match its response_model. Which exception does FastAPI raise and where, and does it have a default handler like the one for request validation errors?
  - missing in 3 of 3: FastAPI has no default handler for ResponseValidationError.
- **multi_hop-007** (multi_hop; no, no, no; evidence 50 / 75 / 50): When I set app.dependency_overrides[get_db] = override_get_db in a test, how does that dict reach the code that resolves dependencies for each request?
  - missing in 3 of 3: The router gives the dependency_overrides_provider to every route it creates.
- **multi_hop-010** (multi_hop; no, no, no; evidence 33 / 33 / 33): When an endpoint receives files through a multipart form, what closes the uploaded files, and when?
  - missing in 3 of 3: AsyncExitStackMiddleware opens that exit stack around the rest of the request and closes it once the inner app has finished.
- **multi_hop-013** (multi_hop; no, wrong, no; evidence 67 / 67 / 67): If I write my endpoint and its dependencies as plain def functions instead of async def, where does FastAPI run them, and where is that decided?
  - contradicted and missing in 3 of 3: The decision is made when the route handler is built, where get_request_handler checks once whether the endpoint is a coroutine function.
- **F04** (multi_hop; wrong, wrong, wrong; evidence 100 / 100 / 100): How does the parsed request body reach request_body_to_args?
- **F08** (multi_hop; no, wrong, no; evidence 100 / 100 / 100): How does FastAPI infer whether an endpoint parameter is a path, query, body, or dependency parameter?
  - missing in 3 of 3: get_dependant inspects the typed endpoint signature
- **F11** (multi_hop; no, no, wrong; evidence 100 / 100 / 100): How does FastAPI resolve and execute nested dependencies for a request?
  - missing in 2 of 3: generator dependencies use _solve_generator and an exit stack
- **F15** (multi_hop; no, no, no; evidence 50 / 50 / 50): How are path, query, header, and cookie parameters extracted and validated?
  - missing in 3 of 3: values are validated through _validate_value_with_model_field
  - missing in 1 of 3: successful values and errors are collected separately
- **F17** (lookup; no, no, no; evidence 33 / 33 / 33): What happens when dependency or request-parameter validation fails?
  - missing in 3 of 3: solve_dependencies returns errors in SolvedDependency
  - missing in 3 of 3: normal endpoint execution is guarded by an empty-errors check
- **conv-005** (conversation; wrong, wrong, wrong; evidence 100 / 100 / 100): Can I make it generate 3.0 instead? *(target: Can I make FastAPI generate an OpenAPI 3.0 schema instead of 3.1?)*
  - contradicted in 3 of 3: FastAPI always generates OpenAPI 3.1.0, so the answer is no.
- **conv-021** (conversation; no, no, no; evidence - / - / -): Is there one for caching a GET route's response, like cache_ttl=60? *(target: What is the parameter for caching a GET route's response, like @app.get("/items", cache_ttl=60)?)*
  - missing in 3 of 3: FastAPI has no cache_ttl parameter or any other response-caching parameter on its route decorators.
- **conv-022** (conversation; no, no, no; evidence - / - / -): If I enable FastAPI's built-in JWT authentication with app.enable_jwt(secret_key=...) instead, which function verifies the token on each request, and where does it load the user? *(target: After I enable FastAPI's built-in JWT authentication with app.enable_jwt(secret_key=...), which function verifies the token on each request, and where does it load the user?)*
  - missing in 3 of 3: FastAPI has no built-in JWT authentication and no enable_jwt method.
- **lookup-023** (false_premise; no, no, no; evidence - / - / -): How do I delay a background task by 60 seconds with background_tasks.add_task(send_email, address, delay=60)?
  - missing in 3 of 3: Extra arguments such as delay are passed to the task function.
- **lookup-024** (false_premise; no, no, no; evidence - / - / -): Which argument of EventSourceResponse sets how often the keep-alive ping is sent, so I can use 5 seconds instead of 15?
  - missing in 3 of 3: FastAPI has no setting for the keep-alive ping interval.
- **explanation-028** (false_premise; no, no, no; evidence - / - / -): With @app.websocket("/ws", response_model=Event), how does FastAPI validate each message that I send?
  - missing in 3 of 3: FastAPI does not validate WebSocket messages.
- **explanation-031** (false_premise; no, no, no; evidence - / - / -): If I create APIRouter(version="2"), how does FastAPI choose between two versions of the same path?
  - missing in 3 of 3: FastAPI has no built-in API versioning.
- **conv-102** (conversation; wrong, no, wrong; evidence 100 / 100 / 100): If a dependency does that too, whose value does the client get, and does it beat the one in the decorator? *(target: If a dependency and my endpoint both set response.status_code, which one does the client get, and does it beat the status_code in the decorator?)*
  - contradicted and missing in 3 of 3: The endpoint's value wins, because the last one set wins.
- **conv-103** (conversation; wrong, wrong, no; evidence 100 / 100 / 100): What if my endpoint returns its own JSONResponse, does the client still get it, and why? *(target: A dependency sets a cookie on its Response parameter, but my endpoint returns its own JSONResponse. Does the client get the cookie, and why?)*
  - contradicted and missing in 3 of 3: No, the client does not get the cookie.
  - contradicted in 2 of 3: A Response returned by the endpoint is used as it is, without the headers of the injected response.
- **conv-106** (conversation; no, no, no; evidence 100 / 100 / 100): If two routes each write their own Depends(get_session, ...) with that limit set to 5, how many sessions can be open at once in one process? *(target: If two routes each write Depends(get_session, max_concurrency=5), how many sessions can be open at once in one process?)*
  - missing in 3 of 3: Reusing the same Depends() object shares one limit.

## Changed between runs (32)

| Case | Category | Run 1 | Run 2 | Run 3 | Evidence | Question |
|---|---|---|---|---|---|---|
| lookup-001 | lookup | wrong | yes | yes | 100 / 100 / 100 | What status code and body does FastAPI send by default when a request fails validation? |
| lookup-002 | lookup | yes | yes | no | 100 / 100 / 100 | If I raise an HTTPException with status 304, does the default handler send a JSON body? |
| explanation-003 | lookup | yes | no | no | 100 / 100 / 100 | I need to send a small email after a response and also run some heavy number crunching after requests. When is BackgroundTasks enough, and when should I use something like Celery? |
| explanation-011 | lookup | wrong | yes | yes | 67 / 67 / 67 | I set max_body_size on the app, on a router and on one path operation. Which limit applies to a request, and what happens when a body is too big? |
| explanation-014 | lookup | yes | yes | no | 50 / 50 / 50 | Why does OAuth2PasswordBearer show up as a security scheme in the OpenAPI docs while OAuth2PasswordRequestForm does not? |
| structural-006 | multi_hop | wrong | yes | no | 100 / 100 / 75 | Which functions in FastAPI call get_dependant to analyze a callable's parameters? |
| multi_hop-002 | multi_hop | no | yes | no | 33 / 100 / 33 | Which test shows that, with a streaming response, a yield dependency declared with scope="function" is already closed while a scope="request" one is still open, and what in FastAPI makes the two scopes behave differently? |
| multi_hop-004 | multi_hop | yes | yes | no | 100 / 100 / 100 | If I pass swagger_ui_parameters={"deepLinking": False} to FastAPI, how does that setting reach the /docs page, and what happens to the Swagger UI defaults I did not override? |
| multi_hop-005 | multi_hop | yes | no | yes | 100 / 50 / 75 | If both a dependency and my endpoint declare a BackgroundTasks parameter, do they get the same object, and how do the tasks end up attached to the response? |
| multi_hop-015 | multi_hop | no | yes | no | 75 / 75 / 100 | If I create my app with default_response_class=HTMLResponse, how does that class end up being used for the responses of routes that don't set response_class? |
| F01 | multi_hop | no | yes | yes | 75 / 75 / 75 | How is an incoming JSON request body parsed and validated before the endpoint runs? |
| F02 | lookup | no | yes | no | 100 / 100 / 100 | When does FastAPI parse a request body as JSON, and what happens if Content-Type is missing? |
| F06 | lookup | no | no | yes | 0 / 0 / 50 | How does FastAPI handle a missing required body field versus an optional field with a default? |
| F12 | lookup | yes | yes | no | 100 / 100 / 100 | How do dependency overrides change which dependency FastAPI executes? |
| F14 | multi_hop | no | yes | no | 33 / 67 / 33 | How does FastAPI manage cleanup for dependencies that use yield? |
| F18 | multi_hop | yes | no | yes | 100 / 100 / 100 | How does FastAPI create the response field for a response_model? |
| F19 | multi_hop | yes | yes | wrong | 20 / 40 / 20 | How does FastAPI validate and serialize an endpoint's return value? |
| F20 | multi_hop | yes | yes | no | 100 / 100 / 100 | How does an APIRoute turn an endpoint function into a request handler? |
| conv-001 | conversation | no | yes | no | 100 / 100 / 75 | And how does that scheme end up in the OpenAPI document, both under components.securitySchemes and in each operation's security list? *(target: When a route depends on an OAuth2PasswordBearer scheme, how does that scheme end up in the OpenAPI document, both under components.securitySchemes and in the operation's security list?)* |
| conv-020 | conversation | yes | no | no | - / - / - | Can I turn on built-in rate limiting for routes that use them? *(target: How do I turn on FastAPI's built-in rate limiting for a route?)* |
| conv-023 | conversation | yes | no | yes | 100 / 75 / 100 | Going back to the password bearer scheme: how does it end up in the OpenAPI document, under components.securitySchemes and in the operation's security list? *(target: When a route depends on an OAuth2PasswordBearer scheme, how does that scheme end up in the OpenAPI document, both under components.securitySchemes and in the operation's security list?)* |
| conv-026 | conversation | no | yes | yes | 100 / 100 / 100 | If my Server-Sent Events generator has nothing to send for a while, does FastAPI send anything to keep the connection alive, and how often? *(target: If my Server-Sent Events generator has nothing to send for a while, does FastAPI send anything to keep the connection alive, and how often?)* |
| conv-031 | conversation | no | no | yes | 100 / 100 / 100 | When a route depends on an OAuth2PasswordBearer scheme, how does that scheme end up in the OpenAPI document, both under components.securitySchemes and in the operation's security list? *(target: When a route depends on an OAuth2PasswordBearer scheme, how does that scheme end up in the OpenAPI document, both under components.securitySchemes and in the operation's security list?)* |
| lookup-025 | false_premise | yes | no | yes | - / - / - | What status code does the client get when a route goes over the limit in @app.get("/report", timeout=30)? |
| lookup-026 | false_premise | yes | no | no | - / - / - | Which units can I use in FastAPI(max_body_size="10MB"), only MB or also KB and GB? |
| lookup-027 | false_premise | no | yes | yes | - / - / - | Which key in form_limits caps the size of each uploaded file? |
| lookup-028 | false_premise | no | no | yes | - / - / - | How do I pass the list of accepted keys to APIKeyHeader so that FastAPI rejects unknown ones? |
| lookup-030 | false_premise | yes | yes | no | - / - / - | What does FastAPI(telemetry={"sample_rate": 0.1}) do to my traces? |
| explanation-029 | false_premise | yes | yes | no | - / - / - | How does app.frontend("/", directory="dist", ssr=True) render my React pages on the server? |
| explanation-030 | false_premise | yes | yes | no | - / - / - | How does Security(get_current_user, roles=["admin"]) compare the roles with the current user? |
| conv-105 | conversation | yes | yes | no | 100 / 100 / 100 | If I declare one named "new-subscription" that way, can a client send a POST request to it on my app? *(target: If I declare @app.webhooks.post("new-subscription"), can a client send a POST request to /new-subscription on my app?)* |
| conv-108 | conversation | yes | yes | no | 100 / 100 / 100 | Does my lifespan function run when a test calls TestClient(app).get("/") directly? *(target: Does my lifespan function run when a test calls TestClient(app).get("/") directly?)* |

## Wrong claims Sonnet 5.6 found in run 1 (22)

As Sonnet gave them. Code checked that each quote is in the answer and each proof in the reference or the code, not that the reasoning is right.

- **lookup-001** (lookup)
  - "Each error entry includes `type`, `loc`, `msg`, `input`, and `ctx` fields"
    - Not every error entry has a ctx field; this int_parsing error has none.
    - Proof: `"type": "int_parsing", "loc": ["body", "size"], "msg": "Input should be a valid integer, unable to parse string as an integer", "input": "XL", }`
- **explanation-011** (lookup)
  - "the value passed to `include_router()` applies, and that overrides the router's own limit"
    - It is the reverse: a router's own max_body_size takes precedence over the default passed to include_router().
    - Proof: `The included router uses that default unless it declares its own limit.`
- **structural-006** (multi_hop)
  - "Three FastAPI library functions call `get_dependant` directly."
    - There are four library callers, since get_dependant itself is also one, as the answer goes on to say.
    - Proof: `Four. get_parameterless_sub_dependant builds the dependant for a parameter-less Depends()`
- **structural-011** (multi_hop; Haiku found none here)
  - "they are private and their declaration lines are unnumbered"
    - The code graph results in the context give line numbers for all three private classes (1717, 2201, 2257).
    - Proof: `fastapi.routing._FrontendRoute fastapi/routing.py:2201 subclass [high, scope]: class _FrontendRoute(BaseRoute):`
- **structural-012** (multi_hop)
  - "Four `APIRouter` methods bump the counter by calling `_mark_routes_changed`"
    - Six methods call it: frontend and include_router do too, so the total of four is too low.
    - Proof: `six methods call after changing the routes`
- **structural-015** (multi_hop)
  - "Three test modules exercise HTTPDigest"
    - There are four test modules; the WebSocket security test also exercises HTTPDigest.
    - Proof: `tests/test_security_websockets.py includes HTTPDigest among the security schemes its WebSocket test is parametrized over`
- **multi_hop-014** (multi_hop; Haiku found none here)
  - "the `security_scopes.scopes` seen by `get_current_user` is `["me", "items"]`"
    - Parent scopes come first: "items" is declared higher in the chain and is a parent scope of get_current_user, while "me" is its own scope, so the list is ["items", "me"]. The answer repeats the order given in the docs, which the code contradicts.
    - Proof: `current_scopes = (parent_oauth_scopes or []) + (own_oauth_scopes or [])`
- **F04** (multi_hop)
  - "they are parsed as JSON only when the content type is JSON; if not, the raw bytes are kept"
    - With no content-type header and strict content type disabled, the body is also parsed as JSON.
    - Proof: `if not content_type_value: 477 | if not actual_strict_content_type: 478 | json_body = await request.json()`
  - "For other input that is not bytes, each field is looked up by its alias with `.get`"
    - A single non-embedded body field returns early and validates the whole body, with no alias lookup.
    - Proof: `if single_not_embedded_field:`
  - "A missing or non-object body produces a missing-field error instead"
    - For a single non-embedded field, a non-object body such as a list is validated directly against the field and can be valid, not reported as a missing field.
    - Proof: `v_, errors_ = _validate_value_with_model_field( 1237 | field=first_field, 1238 | value=body_to_process,`
- **F06** (lookup; Haiku found none here)
  - "For a required or defaulted non-null body, sending `null` as the whole body yields a 422 `missing` error at `["body", "value"]`"
    - A required non-null bare body sent null gives int_type at ["body"]. The cited test covers embedded fields, several of them nullable, not non-null bodies in general.
    - Proof: `@pytest.mark.parametrize("content,error_type", [("", "missing"), ("null", "int_type")])`
- **F08** (multi_hop; Haiku found none here)
  - "Request-like types such as `Request` and `WebSocket` are excluded from this and handled as special injections"
    - A Request-like parameter with an explicit Depends is still treated as a dependency; the special injection applies only when there is no Depends.
    - Proof: `Only apply special handling when there's no explicit Depends - if there's a Depends,`
- **F11** (multi_hop; Haiku found none here)
  - "FastAPI builds the dependency tree once, when the route is set up."
    - When dependency overrides are present, solve_dependencies rebuilds sub-dependants with get_dependant during each request.
    - Proof: `use_sub_dependant = get_dependant( path=use_path, call=call,`
  - "Non-dependency parameters become path, query, header, cookie, or body fields on the same object"
    - Non-field parameters such as Request, Response, BackgroundTasks or SecurityScopes are not turned into any of these fields.
    - Proof: `if add_non_field_param_to_dependency( param_name=param_name, type_annotation=param_details.type_annotation, dependant=dependant, ):`
  - "`_FrontendRouteGroup._solve_dependencies` sets up those stacks"
    - That method is used only by _FrontendRouteGroup.handle for frontend routes. It does not set up the stacks that the ordinary route handler reads from the request scope.
    - Proof: `async with self._solve_dependencies(`
- **F18** (multi_hop; Haiku found none here)
  - "For streaming generator endpoints, the return type may be replaced by the stream item type instead"
    - In the streaming case response_model is set to None, not to the stream item type. The item type goes into the separate route.stream_item_type, which gets its own stream_item_field.
    - Proof: `route.stream_item_type = stream_item 1190 | response_model = None`
- **F19** (multi_hop; Haiku found none here)
  - "With a custom JSON `response_class`, the data is converted with `jsonable_encoder` and serialized by the response class, not by Pydantic"
    - With a response field and a custom response class, dump_json is False, so the data is converted by field.serialize (Pydantic dump_python in JSON mode). jsonable_encoder is only used when there is no field.
    - Proof: `serializer = field.serialize_json if dump_json else field.serialize`
- **F20** (multi_hop; Haiku found none here)
  - "The handler takes the SSE branch when `is_sse_stream` is set (fastapi/routing.py:573)"
    - The handler does not use the route's `is_sse_stream`, which also requires a generator. It computes its own flag from the response class alone, and `get_route_handler` does not pass the route's flag in.
    - Proof: `is_sse_stream = lenient_issubclass(actual_response_class, EventSourceResponse)`
- **conv-001** (conversation; Haiku found none here)
  - "how the password flow model is built from `tokenUrl` inside `OAuth2`'s constructor"
    - The password flow is built from tokenUrl in OAuth2PasswordBearer.__init__, not inside OAuth2's constructor, which only receives the ready flows.
    - Proof: `flows = OAuthFlowsModel(`
- **conv-005** (conversation)
  - "Yes, the version is a parameter."
    - Contradicts the fact: FastAPI always generates OpenAPI 3.1.0, so the answer is no.
- **conv-103** (conversation)
  - "merges headers from the dependency-injected response"
    - Contradicts the fact: No, the client does not get the cookie.
  - "The handler does still add the background tasks if the response has none and merges headers from the dependency-injected response"
    - Contradicts the fact: A Response returned by the endpoint is used as it is, without the headers of the injected response.
  - "It also clears the body for status codes that do not allow one (fastapi/routing.py:806-807)."
    - The body clearing at lines 806-807 is inside the else branch, which runs only when the return value is not a Response, so a directly returned response is not altered this way.
    - Proof: `if isinstance(raw_response, Response):`
