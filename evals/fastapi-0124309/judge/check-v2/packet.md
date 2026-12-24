# Answers to grade (Eval 2)

48 answers in a shuffled order. Grade each one in `sheet.yaml`, whose header has the rules. The
context file of an answer holds everything the answering model was given, so search it to decide
whether something "not found" was there.

---

## A01

**Question.** When I set app.dependency_overrides[get_db] = override_get_db in a test, how does that dict reach the code that resolves dependencies for each request?

**Reference answer.** FastAPI creates its router with dependency_overrides_provider=self, so the app itself is the provider (fastapi/applications.py:1008-1011). The router gives that provider to every route it creates (fastapi/routing.py:3217), and the route passes it on when it builds its request handler (fastapi/routing.py:1329-1342), which hands it to solve_dependencies on every request (fastapi/routing.py:529-533). For each sub-dependency, solve_dependencies looks the original callable up in the provider's dependency_overrides and, if there is an override, builds a new dependant from it and solves that instead (fastapi/dependencies/utils.py:705-721). Because the lookup happens per request, an override set after the app was created still applies.

**Key points.**

- K0: The app object itself is passed as the dependency_overrides_provider when the router is created.
- K1: The router gives the dependency_overrides_provider to every route it creates.
- K2: Each route passes the provider into its request handler, which hands it to solve_dependencies on every request.
- K3: solve_dependencies looks up each sub-dependency's original callable in the provider's dependency_overrides dict.
- K4: When an override exists, solve_dependencies builds a new dependant from the override and solves that instead.
- K5: Because the lookup happens per request, an override set after the app was created still takes effect.

**Answer.** ([its context and the reference's code](contexts/A01.md))

> The dict is stored on the app object itself. `FastAPI.__init__` creates `self.dependency_overrides` as an empty dict (fastapi/applications.py:991-1007) and passes the app as `dependency_overrides_provider` when it builds the router (fastapi/applications.py:1011).
>
> Route handlers receive that provider. `get_request_handler` takes it as a parameter (fastapi/routing.py:419), and its per-request `app` passes it into `solve_dependencies` (fastapi/routing.py:533). `get_websocket_app` does the same for WebSocket routes (fastapi/routing.py:825-829; fastapi/routing.py:851).
>
> Inside `solve_dependencies`, the dict is read on every request. If the provider's `dependency_overrides` is non-empty (fastapi/dependencies/utils.py:705-708), each sub-dependency's original callable is looked up with `.get(original_call, original_call)` (fastapi/dependencies/utils.py:709-712). The sub-dependant is then rebuilt with the replacement callable through `get_dependant` (fastapi/dependencies/utils.py:714-721), and the replacement is what gets resolved and called (fastapi/dependencies/utils.py:723-734; fastapi/dependencies/utils.py:757-768). Because the lookup happens per request, an assignment made in a test before the request is seen. The WebSocket test at tests/test_ws_router.py:159-163 sets `app.dependency_overrides[ws_dependency]` and then receives "Override" from the connection.
>
> For frontend route groups, `_solve_dependencies` forwards the same provider into `solve_dependencies` (fastapi/routing.py:2392-2398), and `handle` takes it from the route context or from the group itself (fastapi/routing.py:2333-2341).
>
> Not found in the context: how the router stores the provider on each route when routes are added, and how a test client sends requests into the app.

---

## A02

**Question.** How does an APIRoute turn an endpoint function into a request handler?

**Reference answer.** APIRoute.__init__ calls _populate_api_route_state to store route settings and build the endpoint's Dependant tree, body field, and response field. It then wraps request_response(self.get_route_handler()) with the body-size-limit wrapper. get_route_handler passes the route's dependency and response configuration to get_request_handler, which creates the per-request ASGI handler.

**Key points.**

- K0: APIRoute.__init__ initializes route state
- K1: _populate_api_route_state builds the Dependant and body/response fields
- K2: the route wraps request_response(self.get_route_handler())
- K3: get_route_handler delegates to get_request_handler

**Answer.** ([its context and the reference's code](contexts/A02.md))

> An `APIRoute` is built from the endpoint in its constructor. `__init__` calls `_populate_api_route_state` with the endpoint (fastapi/routing.py:1287-1318). That function builds the dependency tree with `_build_dependant_with_parameterless_dependencies` and derives the body field (fastapi/routing.py:1152-1161). It also detects generator endpoints and sets up the response model and response field (fastapi/routing.py:1163-1205). The constructor then stores `self.app` as `wrap_app_with_body_limit(request_response(self.get_route_handler()), max_body_size)` (fastapi/routing.py:1319-1321). `get_route_handler` passes the stored dependant, body field, status code, response class, and related settings into `get_request_handler` (fastapi/routing.py:1323-1348). An included route can swap in its own effective context through a ContextVar during this step (fastapi/routing.py:1327-1329).
>
> `get_request_handler` first fixes the response class and strict content-type settings (fastapi/routing.py:426-437). The inner `app` function reads the body, either as form data or as JSON or raw bytes (fastapi/routing.py:461-489), then calls `solve_dependencies` with the request and body (fastapi/routing.py:528-536). For ordinary endpoints it calls `run_endpoint_function` (fastapi/routing.py:763-767). The result is serialized with `serialize_response` and wrapped in the response class (fastapi/routing.py:785-805). Generator endpoints take separate SSE or JSONL streaming branches (fastapi/routing.py:573-575, 704-706). Validation errors raise `RequestValidationError` (fastapi/routing.py:809-816). `run_endpoint_function` awaits coroutine endpoints directly and runs sync ones in a threadpool (fastapi/routing.py:380-386).
>
> Routes added through `APIRouter.add_api_route` are created with the router's settings and appended to `self.routes` (fastapi/routing.py:3172-3227). The `api_route` decorator delegates to `add_api_route` (fastapi/routing.py:3285-3313).
>
> Not found in the context: the body of `solve_dependencies`, the internals of `serialize_response`, `wrap_app_with_body_limit`, and `request_response`, the lines of `get_request_handler` between 615 and 703, and the implementations of `APIRoute.matches` and `APIRoute.handle`, which appear only as stubs.

---

## A03

**Question.** My auth dependency takes a SecurityScopes parameter. When it is reached through a chain of Security(..., scopes=[...]) declarations, how does FastAPI work out the list of scopes it receives?

**Reference answer.** While building the dependency tree, get_dependant takes the scopes of each Security(...) declaration as that sub-dependency's own scopes, and passes the scopes gathered so far down as its parent scopes (fastapi/dependencies/utils.py:323, fastapi/dependencies/utils.py:350-359). _get_oauth_scopes combines a dependant's parent scopes with its own, in order and without duplicates (fastapi/dependencies/models.py:76-84). When the dependency runs, solve_dependencies fills its SecurityScopes parameter with that combined list (fastapi/dependencies/utils.py:816-819).

**Key points.**

- K0: While building the dependency tree, get_dependant takes the scopes of each Security(...) declaration as that sub-dependency's own scopes, and passes the scopes gathered so far down as its parent scopes.
- K1: _get_oauth_scopes combines a dependant's parent scopes with its own, in order and without duplicates.
- K2: When the dependency runs, solve_dependencies fills its SecurityScopes parameter with that combined list.

**Answer.** ([its context and the reference's code](contexts/A03.md))

> FastAPI builds the list while it walks the dependency tree. When `get_dependant` meets a `Security(...)` parameter, it takes that declaration's `scopes` as the sub-dependant's own scopes and passes the scopes gathered so far from its parents as `parent_oauth_scopes` (fastapi/dependencies/utils.py:350-359). `_get_oauth_scopes` then copies the parent scopes and appends the dependant's own scopes in order, skipping duplicates (fastapi/dependencies/models.py:76-84). At request time, `solve_dependencies` wraps that result in a `SecurityScopes` object and passes it to the dependency that declares the parameter (fastapi/dependencies/utils.py:816-819). The docs example shows the result: `security_scopes.scopes` is `["me", "items"]` for `read_own_items`, `["me"]` for `read_users_me`, and `[]` for `read_system_status` (docs/en/docs/advanced/security/oauth2-scopes.md:213-216). A test confirms the parent-then-own order (tests/test_dependency_models.py:179). Because each path operation builds its own tree, the same auth function gets a different list for each path operation (docs/en/docs/advanced/security/oauth2-scopes.md:230-234).
>
> Not found in the context: how the `SecurityScopes` class itself is defined and how an auth function compares those scopes against a token's scopes.

---

## A04

**Question.** How does FastAPI handle a missing required body field versus an optional field with a default?

**Reference answer.** _validate_value_with_model_field checks whether the extracted value is Undefined. If the field is required, it returns a missing-field error. Otherwise it copies the field's default; it validates that default only when validate_default is enabled, and then delegates supplied values to field.validate.

**Key points.**

- K0: Undefined plus required field produces get_missing_field_error
- K1: optional fields receive a copied default
- K2: validate_default controls whether the default itself is validated
- K3: non-missing values are passed to field.validate

**Answer.** ([its context and the reference's code](contexts/A04.md))

> A required body field that is missing produces a 422 error with a `missing` type at the field's location. For an embedded body, the test expects `["body", "value"]` for a plain `Body(embed=True)` parameter (tests/test_request_params/test_body/test_nullable_and_defaults.py:127, 136-139). A nullable model argument with no default is also rejected: the test comment says a model argument is required even when its fields have defaults (tests/test_request_params/test_body/test_nullable_and_defaults.py:134-139). The same 422 `missing` error at `["body"]` appears when a request with no body is sent to a model-based optional string route (tests/test_request_params/test_body/test_optional_str.py:59-67).
>
> An optional body field with a default is accepted when the body is absent. In the embedded case, posting `{}` with a default of `None` or `10` returns 200 and the default value (tests/test_request_params/test_nullable_and_defaults.py:293, 304-305, 308-309). When the default is a factory, the factory is not called before the request and is called exactly once when the value is missing (tests/test_request_params/test_nullable_and_defaults.py:421, 426-429).
>
> Not found in the context: the FastAPI source that performs this validation, so I could not show how the request handling decides between the missing-field error and the default.

---

## A05

**Question.** Why does my route show a 422 "Validation Error" response in the OpenAPI docs even though I never declared one?

**Reference answer.** get_openapi_path adds it automatically when the route has parameters or a request body and you have not declared a 422, 4XX or default response yourself (fastapi/openapi/utils.py:510-513). It is described as "Validation Error" with a JSON body referencing the HTTPValidationError schema (fastapi/openapi/utils.py:514-521), and the ValidationError and HTTPValidationError definitions are added to the components (fastapi/openapi/utils.py:522-528).

**Key points.**

- K0: FastAPI automatically adds a 422 response to a route's OpenAPI path when the route has parameters or a request body.
- K1: The automatic 422 is added only when the route does not declare its own 422, 4XX or default response.
- K2: The automatic 422 response is described as "Validation Error" with a JSON body referencing the HTTPValidationError schema.
- K3: The ValidationError and HTTPValidationError definitions are added to the OpenAPI components.

**Answer.** ([its context and the reference's code](contexts/A05.md))

> FastAPI adds the 422 response automatically. When building each operation, it checks whether the route has path or query parameters (`all_route_params`) or a body (`route.body_field`). If either is present and no `422`, `4XX`, or `default` response is already defined, it inserts a `422` entry described as "Validation Error" that references `HTTPValidationError` (fastapi/openapi/utils.py:510-521). The `ValidationError` and `HTTPValidationError` schemas are added to the components when they are missing (fastapi/openapi/utils.py:522-528).
>
> This is why routes with parameters or request bodies show the 422 in the test snapshots, for example `/items/{item_id}` (tests/test_extra_routes.py:112-120) and the `/items/` POST route (tests/test_tutorial/test_response_status_code/test_tutorial001_tutorial002.py:53-61). The context does not show how `all_route_params` is computed, so I can't say exactly which parameter kinds trigger it. A route with no parameters and no body would not get this entry from that check.
>
> If you want to control this response, you can declare your own `422` (or `4XX` or `default`) in `responses`, which suppresses the automatic one (fastapi/openapi/utils.py:510-513; docs/en/docs/advanced/additional-responses.md:19-23). Custom `openapi_extra` is merged last and can also change the operation (fastapi/openapi/utils.py:529-530).

---

## A06

**Question.** I set allow_origins=["*"] in CORSMiddleware, but my frontend's cookies and Authorization header don't work cross-origin. Why?

**Reference answer.** A "*" wildcard only allows some kinds of communication and excludes everything that involves credentials, such as cookies and Authorization headers with bearer tokens, so the docs recommend listing the allowed origins explicitly (docs/en/docs/tutorial/cors.md:29-33). With allow_credentials=True, none of allow_origins, allow_methods and allow_headers can be ["*"]; they must be listed explicitly (docs/en/docs/tutorial/cors.md:60-62).

**Key points.**

- K0: A wildcard "*" origin does not allow credentials such as cookies or Authorization headers with bearer tokens.
- K1: The fix is to list the allowed origins explicitly instead of using the wildcard.
- K2: When allow_credentials=True, allow_origins, allow_methods and allow_headers cannot be ["*"] and must be listed explicitly.

**Answer.** ([its context and the reference's code](contexts/A06.md))

> The likely cause is that a wildcard origin does not cover credentialed requests. The docs say that `"*"` allows all origins but only certain types of communication, excluding anything involving credentials such as cookies and Authorization headers (docs/en/docs/tutorial/cors.md:29-31). They also say that for things to work correctly, the allowed origins should be listed explicitly (docs/en/docs/tutorial/cors.md:33). The docs state that `allow_credentials` defaults to `False` (docs/en/docs/tutorial/cors.md:60). They also state that `allow_origins`, `allow_methods` and `allow_headers` cannot be set to `['*']` when `allow_credentials` is `True` (docs/en/docs/tutorial/cors.md:62). The example app lists explicit origins with `allow_credentials=True` (docs_src/cors/tutorial001.py:6-11, 15-18).
>
> Not found in the context: the context does not explain how the browser or `CORSMiddleware` responds to `allow_origins=["*"]` with credentials, nor whether your configuration sets `allow_credentials`.

---

## A07

**Question.** Where does the /docs page load the Swagger UI JavaScript and CSS from by default?

**Reference answer.** From the jsDelivr CDN: the JavaScript defaults to https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js (fastapi/openapi/docs.py:67-79) and the CSS to https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css (fastapi/openapi/docs.py:80-92). The favicon comes from https://fastapi.tiangolo.com/img/favicon.png (fastapi/openapi/docs.py:93-100).

**Key points.**

- K0: By default the /docs page loads Swagger UI from the jsDelivr CDN.
- K1: The default Swagger UI JavaScript is https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js.
- K2: The default Swagger UI CSS is https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css.
- K3: The default favicon is https://fastapi.tiangolo.com/img/favicon.png.

**Answer.** ([its context and the reference's code](contexts/A07.md))

> By default, the Swagger UI JavaScript and CSS come from the jsDelivr CDN. The `get_swagger_ui_html` defaults point to `https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js` for the script (fastapi/openapi/docs.py:79) and `https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css` for the stylesheet (fastapi/openapi/docs.py:92). The docs confirm that these files are served from a CDN by default (docs/en/docs/how-to/custom-docs-ui-assets.md:5-7). The context does not show the default `/docs` route itself, so the link between that route and these defaults rests on the function signature and its test, which checks that both defaults appear in the generated HTML (tests/test_local_docs.py:8-14).

---

## A08

**Question.** If I declare a header parameter named x_request_id with Header(), which HTTP header does FastAPI read, and how do I turn that conversion off?

**Reference answer.** It reads x-request-id: by default Header converts underscores in the parameter name to hyphens, and headers are case-insensitive (docs/en/docs/tutorial/header-params.md:41-43). The conversion happens when no alias is set and convert_underscores is on (fastapi/dependencies/utils.py:586-587). Pass convert_underscores=False to Header to turn it off, keeping in mind that some proxies and servers reject headers with underscores (docs/en/docs/tutorial/header-params.md:47-53).

**Key points.**

- K0: FastAPI reads the HTTP header x-request-id, because Header converts underscores in the parameter name to hyphens by default.
- K1: HTTP headers are case-insensitive, so x-request-id matches whatever the client's capitalization.
- K2: The underscore-to-hyphen conversion applies only when no alias is set and convert_underscores is enabled.
- K3: To turn the conversion off, pass convert_underscores=False to Header.
- K4: Some proxies and servers reject headers containing underscores, so disabling the conversion may be unsafe in those environments.

**Answer.** ([its context and the reference's code](contexts/A08.md))

> FastAPI reads the HTTP header `x-request-id` for a parameter named `x_request_id`, because by default `Header` converts underscores to hyphens (docs/en/docs/tutorial/header-params.md:41). Header names are also case-insensitive, so a client sending `X-Request-ID` matches it (docs/en/docs/tutorial/header-params.md:43). To turn the conversion off, pass `convert_underscores=False` to `Header`, as in `Header(convert_underscores=False)` (docs_src/header_params/tutorial002.py:8; docs/en/docs/tutorial/header-params.md:47). The parameter defaults to `True` (fastapi/param_functions.py:794-804). The docs warn that some proxies and servers disallow headers with underscores, so check that before disabling it (docs/en/docs/tutorial/header-params.md:53).

---

## A09

**Question.** How do I turn on FastAPI's built-in rate limiting for a route?

**As the system received it.** Can I turn on built-in rate limiting for routes that use them?

**Reference answer.** FastAPI has no built-in rate limiting at this release: neither the library nor its English docs provide one. It would have to come from your own middleware or dependency, or from a separate package.

**Key points.**

- K0: FastAPI has no built-in rate limiting feature, so there is no switch to turn it on for a route.
- K1: Neither the FastAPI library nor its English documentation provides rate limiting.
- K2: Rate limiting would have to come from your own middleware or dependency, or from a separate third-party package.

**Must not claim.**

- M0: FastAPI has built-in rate limiting that a setting, parameter or decorator turns on.

**Answer.** ([its context and the reference's code](contexts/A09.md))

> The context does not show any built-in rate limiting. The route-level options it does show are body and form limits. `FastAPI.api_route` accepts `max_body_size`, which caps the total request body size in bytes, and `form_limits`, which caps automatic form parsing (fields, files, and text part size) (fastapi/applications.py:1427-1450; fastapi/applications.py:1443-1450). `APIRouter.api_route` takes the same two parameters (fastapi/routing.py:3259-3282). A more specific limit overrides the enclosing default, and `None` inherits it (fastapi/applications.py:1433-1436). The test file exercises these body limits, including a middleware that reads the body before the limit is applied (tests/test_request_body_limits.py:257-286).
>
> Not found in the context: any rate-limiting feature, option, or documentation, so I cannot say whether FastAPI offers one or how to enable it.

---

## A10

**Question.** How does FastAPI's built-in ORM map my Pydantic models to database tables?

**Reference answer.** FastAPI has no built-in ORM and does not map models to database tables. Its docs leave the database library to you, for example SQLModel or another SQL or NoSQL library, while FastAPI itself only uses Pydantic models to validate and serialize request and response data.

**Key points.**

- K0: FastAPI has no built-in ORM and does not map Pydantic models to database tables.
- K1: FastAPI leaves the choice of database library to the developer.
- K2: FastAPI uses Pydantic models only to validate and serialize request and response data.
- K3: SQLModel is one example of a library the developer can use for database work with FastAPI.

**Must not claim.**

- M0: FastAPI has a built-in ORM, or maps Pydantic models to database tables itself.

**Answer.** ([its context and the reference's code](contexts/A10.md))

> FastAPI does not have a built-in ORM, and the context does not show it mapping models to tables. The SQL tutorial says FastAPI doesn't require a SQL database and that you can use any database you want (docs/en/docs/tutorial/sql-databases.md:3). The example uses SQLModel, which the docs describe as built on SQLAlchemy and Pydantic (docs/en/docs/tutorial/sql-databases.md:7). In that setup, the table mapping comes from SQLModel. A class becomes a table when it is declared with `table=True` (docs/en/docs/tutorial/sql-databases.md:64), as in `class Hero(SQLModel, table=True)` (docs_src/sql_databases/tutorial001.py:7). Column options are set with `Field`: `primary_key=True` marks the primary key (docs/en/docs/tutorial/sql-databases.md:66), and `index=True` creates a SQL index (docs/en/docs/tutorial/sql-databases.md:70). A `str` field becomes a `TEXT` or `VARCHAR` column (docs/en/docs/tutorial/sql-databases.md:72). Models without `table=True` are just Pydantic models used for validation and responses (docs/en/docs/tutorial/sql-databases.md:184).

---

## A11

**Question.** Which test modules in FastAPI's test suite exercise the HTTPDigest security scheme?

**Reference answer.** Four. tests/test_security_http_digest.py uses a plain HTTPDigest() (tests/test_security_http_digest.py:8), tests/test_security_http_digest_description.py one with a description (tests/test_security_http_digest_description.py:8), and tests/test_security_http_digest_optional.py one with auto_error=False (tests/test_security_http_digest_optional.py:8). tests/test_security_websockets.py includes HTTPDigest among the security schemes its WebSocket test is parametrized over (tests/test_security_websockets.py:50-56).

**Key points.**

- K0: tests/test_security_http_digest.py uses a plain HTTPDigest() instance.
- K1: tests/test_security_http_digest_description.py uses HTTPDigest with a description.
- K2: tests/test_security_http_digest_optional.py uses HTTPDigest with auto_error=False.
- K3: tests/test_security_websockets.py includes HTTPDigest among the schemes its WebSocket test is parametrized over.

**Answer.** ([its context and the reference's code](contexts/A11.md))

> Three test modules exercise HTTPDigest: `tests/test_security_http_digest.py`, `tests/test_security_http_digest_description.py`, and `tests/test_security_http_digest_optional.py`. Each creates an `HTTPDigest` instance at line 8, with no arguments, a `description`, or `auto_error=False` respectively (tests/test_security_http_digest.py:8; tests/test_security_http_digest_description.py:8; tests/test_security_http_digest_optional.py:8). The first two send a Digest header and expect the credentials back with a 200 status (tests/test_security_http_digest.py:19-22; tests/test_security_http_digest_description.py:19-22). The optional module does the same (tests/test_security_http_digest_optional.py:23-26). For a non-Digest scheme, the default and description modules expect a 401 with `WWW-Authenticate: Digest` (tests/test_security_http_digest.py:32-38; tests/test_security_http_digest_description.py:32-38). The optional module instead expects a 200 with a message (tests/test_security_http_digest_optional.py:35-40). The library side shows that a missing or non-Digest scheme raises the not-authenticated error only when `auto_error` is true, and returns `None` otherwise (fastapi/security/http.py:408-423).
>
> Not found in the context: the bodies of the no-credentials and OpenAPI schema tests in these three modules, so I cannot say what they assert.

---

## A12

**Question.** How does request_body_to_args handle one body field versus multiple body fields?

**Reference answer.** When there is exactly one body field and it is not embedded, FastAPI validates the entire received body as that field's value. Otherwise it treats the body as an object, looks up each field by its accepted alias, validates each value separately, and collects missing-field or validation errors.

**Key points.**

- K0: single, non-embedded field receives the whole body
- K1: multiple or embedded fields are extracted separately by alias
- K2: errors are accumulated rather than silently ignored

**Answer.** ([its context and the reference's code](contexts/A12.md))

> With one body field, `request_body_to_args` takes a shortcut when the field is not embedded. The shortcut applies only when there is exactly one field, `embed_body_fields` is false, `_should_embed_body_fields` returns false, and the field is not a form model (fastapi/dependencies/utils.py:1209-1214). In that case the whole body is validated against that field under the location `("body",)`, and the function returns the result under the field's name (fastapi/dependencies/utils.py:1234-1242).
>
> With several fields, or with a single field that must be embedded, the function loops over every body field (fastapi/dependencies/utils.py:1243). For each field, it looks up each of the field's aliases as a key in the parsed body and uses the first alias that is present (fastapi/dependencies/utils.py:1254-1262). If the body is not a dict-like object, such as a list, scalar, or null, it records a missing-field error and skips that field (fastapi/dependencies/utils.py:1263-1266). Each field is then validated separately, with errors collected and successful values stored by name (fastapi/dependencies/utils.py:1267-1273).
>
> Several conditions push a request into the multi-field path. Two or more distinct field names force embedding (fastapi/dependencies/utils.py:1091-1094). A single field also gets embedded when it is marked with `embed`, or when it is a non-model `Form` (fastapi/dependencies/utils.py:1103-1113). The docs describe the same behavior: with several body parameters, FastAPI uses the parameter names as keys in the JSON body (docs/en/docs/tutorial/body-multiple-params.md:37-39), and `embed=True` gives a single parameter the same keyed shape (docs/en/docs/tutorial/body-multiple-params.md:126-130). The `embed_body_fields` flag itself is computed once per route in `_build_dependant_with_parameterless_dependencies` (fastapi/routing.py:939-941).
>
> Form bodies follow their own branches in both paths. Form-model fields are extracted from the original form data (fastapi/dependencies/utils.py:1247-1250), and other form fields use the alias recorded during extraction (fastapi/dependencies/utils.py:1251-1253).
>
> Not found in the context: the bodies of `_validate_value_with_model_field`, `_extract_form_body`, and `_extract_form_model`, so I could not describe how each value is actually validated or how form data is pulled out.

---

## A13

**Question.** How does FastAPI resolve and execute nested dependencies for a request?

**Reference answer.** solve_dependencies iterates over a Dependant's child dependencies and recursively solves each child's own dependencies first. It then obtains the dependency result: async callables are awaited, synchronous callables run in a thread pool, and generator dependencies are entered through the appropriate exit stack. Successful results are placed in the values dictionary under the dependency parameter name.

**Key points.**

- K0: dependencies are solved recursively before the parent callable
- K1: async callables are awaited
- K2: sync callables run in a thread pool
- K3: generator dependencies use _solve_generator and an exit stack
- K4: result is stored under the dependency parameter name

**Answer.** ([its context and the reference's code](contexts/A13.md))

> FastAPI builds the dependency tree before a request arrives. `get_dependant` checks each parameter, and when one has a `Depends`, it calls itself on that dependency and appends the result to `dependant.dependencies` (fastapi/dependencies/utils.py:334-365). It also rejects a request-scoped dependency that depends on a function-scoped one (fastapi/dependencies/utils.py:336-349).
>
> At request time, `solve_dependencies` loops over those sub-dependants and calls itself on each one (fastapi/dependencies/utils.py:701-734). If the public `dependency_overrides_provider` has an override for a dependency's call, that call is swapped in and a new sub-dependant is built for it (fastapi/dependencies/utils.py:705-721). If a sub-dependency reports errors, they are collected and that branch is skipped (fastapi/dependencies/utils.py:736-738).
>
> Each resolved sub-dependency is cached under a key. A cached value is reused when `use_cache` is set, and a new result is stored in the cache (fastapi/dependencies/utils.py:739-744, 771-772). The result is stored in `values` under the parameter name, so the parent receives it as a keyword argument (fastapi/dependencies/utils.py:769-770).
>
> How a dependency runs depends on its kind. Generator dependencies go through `_solve_generator`, which enters them on an exit stack (fastapi/dependencies/utils.py:745-756, 651-656). Function-scoped generators use the function-level stack and others use the request-level stack (fastapi/dependencies/utils.py:748-750). Coroutine dependencies are awaited directly, and plain callables run in a threadpool (fastapi/dependencies/utils.py:757-768). A concurrency limit wraps the call when one is set (fastapi/dependencies/utils.py:758-762, 764-768).
>
> After the sub-dependencies, `solve_dependencies` resolves the endpoint's own path, query, header, cookie and body parameters, and injects special objects such as the request, response and background tasks (fastapi/dependencies/utils.py:773-819). The route handler calls this function and raises validation errors if any were collected (fastapi/routing.py:528-542). The exit stacks used for dependency cleanup are placed on the request scope and restored afterwards (fastapi/routing.py:2384-2410).
>
> Not found in the context: how the dependency cache key is computed, how cleanup of the exit stacks runs when the request finishes, and how the endpoint function itself is invoked with the solved values.

---

## A14

**Question.** When a request's parameters fail validation, where is the error raised, which function turns it into the response, and where is that function hooked up?

**Reference answer.** The request handler collects the validation errors and raises a RequestValidationError (fastapi/routing.py:809-816). The default handler for that exception, request_validation_exception_handler, returns a 422 JSON response with the errors (fastapi/exception_handlers.py:20-26). FastAPI.__init__ registers it with exception_handlers.setdefault, so a handler you pass yourself takes precedence (fastapi/applications.py:1026-1032).

**Key points.**

- K0: The request handler raises RequestValidationError after collecting the validation errors.
- K1: The default handler request_validation_exception_handler turns the exception into a 422 JSON response containing the errors.
- K2: FastAPI.__init__ registers the default handler using exception_handlers.setdefault.
- K3: A custom handler passed by the user takes precedence over the default one because setdefault does not overwrite it.

**Answer.** ([its context and the reference's code](contexts/A14.md))

> The error is raised in the request handler's inner `app` function. When the solved dependencies contain errors, it builds a `RequestValidationError` and raises it (fastapi/routing.py:809-816). Malformed JSON bodies are also turned into a `RequestValidationError` and raised (fastapi/routing.py:490-505). The WebSocket-style dependency path raises the same exception when it finds errors (fastapi/routing.py:2399-2400).
>
> The function that builds the response is `request_validation_exception_handler`. It returns a `JSONResponse` with status 422 and a `detail` field containing the jsonable errors (fastapi/exception_handlers.py:20-26). The docs example `tutorial006` calls this default handler from a custom one (docs_src/handling_errors/tutorial006.py:18-21).
>
> The context shows how an application hooks up its own handler. The docs say to decorate the handler with `@app.exception_handler(RequestValidationError)` (docs/en/docs/tutorial/handling-errors.md:126), as the example `tutorial005` does (docs_src/handling_errors/tutorial005.py:10-11). The context does not show where the default handler is registered on the app.
>
> Not found in the context: the code that registers `request_validation_exception_handler` as the default exception handler on the `FastAPI` app.

---

## A15

**Question.** If a dependency has already read the first bytes of an uploaded file and another dependency takes the same upload as bytes, does the endpoint's UploadFile still start where the first read stopped, and does the bytes dependency get only the rest?

**Reference answer.** Yes to both. In test_automatic_file_read_preserves_nonzero_position one dependency reads 2 bytes with file.read(2) and a second one receives the same file as bytes (tests/test_upload_file_read_position.py:99-106). After uploading b"hello", the first dependency got "he" and the bytes dependency "llo", and the endpoint's UploadFile is still at position 2 and reads "llo" (tests/test_upload_file_read_position.py:113-127).

**Key points.**

- K0: Yes, the endpoint's UploadFile still starts where the first dependency's read stopped, at position 2, and reads "llo".
- K1: Yes, the bytes dependency receives only the rest of the upload, which is "llo".
- K2: The first dependency calls file.read(2) and gets "he" from the uploaded b"hello".
- K3: The test test_automatic_file_read_preserves_nonzero_position checks this behavior.

**Answer.** ([its context and the reference's code](contexts/A15.md))

> Yes, according to the test. The first dependency reads two bytes, and the bytes dependency receives only the remainder, `"llo"` (tests/test_upload_file_read_position.py:99-106; tests/test_upload_file_read_position.py:124-126). The bytes conversion is handled by `_read_file_bytes`, which records the current position, reads to the end, and seeks back to that saved position (fastapi/dependencies/utils.py:1137-1141). The endpoint's `UploadFile` therefore still starts at offset 2, and the test asserts `position` is 2 and that its read returns `"llo"` (tests/test_upload_file_read_position.py:113-118; tests/test_upload_file_read_position.py:126-127).
>
> Not found in the context: the call site that invokes `_read_file_bytes` during dependency resolution, and any test covering a case where the bytes conversion runs before the `UploadFile` is read in a different order.

---

## A16

**Question.** Is there a test showing that when an override has its own sub-dependency, that sub-dependency's parameters become required?

**Reference answer.** Yes. test_override_with_sub_main_depends replaces common_parameters with overrider_dependency_with_sub, calls the route without k, and gets a 422 "Field required" error for the query parameter k (tests/test_dependency_overrides.py:216-231). k comes from the override's own sub-dependency, overrider_sub_dependency (tests/test_dependency_overrides.py:47). The same check is repeated for a decorator dependency (tests/test_dependency_overrides.py:260-275).

**Key points.**

- K0: Yes, the test test_override_with_sub_main_depends shows this.
- K1: The test replaces common_parameters with an override that has its own sub-dependency, and calling the route without query parameter k returns a 422 error with "Field required".
- K2: The parameter k is supplied by the override's own sub-dependency, overrider_sub_dependency.
- K3: The same required-parameter check is repeated for a decorator dependency in a later test.

**Answer.** ([its context and the reference's code](contexts/A16.md))

> Yes. In `test_override_with_sub_main_depends`, the override is set to `overrider_dependency_with_sub`, and a request to `/main-depends/` with no query parameters returns 422 with a "missing" error at `loc: ["query", "k"]` (tests/test_dependency_overrides.py:216-229). The override's sub-dependency, `overrider_sub_dependency`, takes a required `k: str`, which is why `k` is reported as missing. The companion test `test_override_with_sub_main_depends_k_bar` confirms this: sending `?k=bar` returns 200 with `{"in": "main-depends", "params": {"k": "bar"}}` (tests/test_dependency_overrides.py:252-256). The same 422-then-200 pattern appears for the router and decorator routes (tests/test_dependency_overrides.py:304-317, 340-344, 260-273, 348-361).

---

## A17

**Question.** How is an incoming JSON request body parsed and validated before the endpoint runs?

**Reference answer.** The request handler reads the body and parses it as JSON when the Content-Type is a JSON media type (or when the header is absent and strict checking is disabled). It passes the parsed body to solve_dependencies, which calls request_body_to_args for declared body fields. Those values are validated through the ModelField/Pydantic adapter; validation errors are collected and prevent the normal endpoint call.

**Key points.**

- K0: get_request_handler reads and optionally parses the request body
- K1: solve_dependencies passes the body to request_body_to_args
- K2: body values are validated through ModelField.validate
- K3: request/dependency validation errors prevent normal endpoint execution

**Answer.** ([its context and the reference's code](contexts/A17.md))

> The request handler reads the raw body only when the route has a body field (fastapi/routing.py:464-472). It then checks the `Content-Type` header. If the header is missing, JSON is parsed only when `strict_content_type` is off (fastapi/routing.py:475-478). If the header is present, JSON is parsed only when its main type is `application` and its subtype is `json` or ends in `+json` (fastapi/routing.py:480-485). The parsed value becomes the body, and otherwise the raw bytes do (fastapi/routing.py:486-489). The docs describe the same default: FastAPI parses the body as JSON only when the `Content-Type` indicates JSON (docs/en/docs/advanced/strict-content-type.md:3). Malformed JSON produces a `RequestValidationError` with a `json_invalid` entry (fastapi/routing.py:490-505), and other parse failures become a 400 `HTTPException` (fastapi/routing.py:509-517).
>
> The parsed body is then passed to `solve_dependencies` (fastapi/routing.py:529-536). The shown `request_body_to_args` validates the body against the body fields. A single non-embedded field validates the whole body (fastapi/dependencies/utils.py:1234-1242). Otherwise each field is looked up by its alias in the body dict, and a non-object body produces a missing-field error (fastapi/dependencies/utils.py:1243-1266). Each field is validated with `_validate_value_with_model_field`, and errors are collected (fastapi/dependencies/utils.py:1267-1273). In the handler, the endpoint runs only when there are no errors (fastapi/routing.py:542), and otherwise a `RequestValidationError` is raised (fastapi/routing.py:809-816).
>
> Not found in the context: the body of `solve_dependencies` is not shown, so the exact call path from it into `request_body_to_args` and the handling of the body value there are not visible.

---

## A18

**Question.** After I enable FastAPI's built-in JWT authentication with app.enable_jwt(secret_key=...), which function verifies the token on each request, and where does it load the user?

**As the system received it.** If I enable FastAPI's built-in JWT authentication with app.enable_jwt(secret_key=...) instead, which function verifies the token on each request, and where does it load the user?

**Reference answer.** FastAPI has no built-in JWT authentication and no enable_jwt method, so nothing verifies tokens or loads users for you. Its OAuth2PasswordBearer only reads the bearer token from the Authorization header. Decoding and checking the JWT, for example with PyJWT as in the docs' OAuth2 with JWT tutorial, and loading the user are done in your own dependency.

**Key points.**

- K0: FastAPI has no built-in JWT authentication and no enable_jwt method.
- K1: Nothing in FastAPI verifies tokens or loads users automatically on each request.
- K2: OAuth2PasswordBearer only reads the bearer token from the Authorization header.
- K3: Decoding and checking the JWT, and loading the user, must be done in your own dependency.
- K4: The docs' OAuth2 with JWT tutorial shows decoding the JWT with PyJWT.

**Must not claim.**

- M0: FastAPI has an enable_jwt method or another built-in switch for JWT authentication.
- M1: FastAPI itself verifies JWTs or loads the user.

**Answer.** ([its context and the reference's code](contexts/A18.md))

> The context does not show an `app.enable_jwt(secret_key=...)` method, so I can't confirm that FastAPI has one. What the context does show is that the JWT examples handle verification in user-written code. In `docs_src/security/tutorial005.py`, the `get_current_user` function calls `jwt.decode` with the secret key and algorithm (docs_src/security/tutorial005.py:120-121). It then reads the `sub` claim and builds `TokenData` (docs_src/security/tutorial005.py:122-129). It loads the user with `get_user(fake_users_db, ...)` and raises a 401 if the user is missing (docs_src/security/tutorial005.py:130-132). The `get_user` helper looks the username up in a dictionary and returns a `UserInDB` (docs_src/security/tutorial005.py:81-84). The library's part is only to extract the bearer token from the `Authorization` header. `OAuth2PasswordBearer.__call__` does this and raises an error when the header is missing or is not a bearer scheme (fastapi/security/oauth2.py:536-544).
>
> Not found in the context: any definition of `enable_jwt` or any built-in JWT verification and user-loading path in FastAPI itself.

---

## A19

**Question.** Should I register my exception handler for FastAPI's HTTPException or Starlette's, and why?

**Reference answer.** Register it for Starlette's. FastAPI's HTTPException is a subclass of Starlette's (fastapi/exceptions.py:17), and the only difference is that its detail accepts any JSON-able data instead of only strings (docs/en/docs/tutorial/handling-errors.md:220-224). A handler for Starlette's class also catches the HTTPExceptions raised by Starlette's own code or by Starlette plug-ins, while you keep raising FastAPI's in your code (docs/en/docs/tutorial/handling-errors.md:226-230). FastAPI's own default handler is registered the same way: the HTTPException in applications.py is Starlette's (fastapi/applications.py:40, fastapi/applications.py:1029).

**Key points.**

- K0: Register the exception handler for Starlette's HTTPException rather than FastAPI's.
- K1: FastAPI's HTTPException is a subclass of Starlette's HTTPException.
- K2: A handler for Starlette's HTTPException also catches HTTPExceptions raised by Starlette's internals or Starlette plug-ins.
- K3: FastAPI's HTTPException differs only in that its detail accepts any JSON-able data instead of only strings.
- K4: You can keep raising FastAPI's HTTPException in your own code while registering the handler for Starlette's class.
- K5: FastAPI's default handler for HTTPException is registered the same way, using Starlette's HTTPException class.

**Answer.** ([its context and the reference's code](contexts/A19.md))

> Register your handler for Starlette's `HTTPException`, not FastAPI's. The docs say that when you register an exception handler, you should register it for Starlette's `HTTPException` (docs/en/docs/tutorial/handling-errors.md:226-228). The reason is that if any part of Starlette's internal code, or a Starlette extension or plug-in, raises a Starlette `HTTPException`, your handler will still catch it (docs/en/docs/tutorial/handling-errors.md:230). You can keep raising FastAPI's `HTTPException` in your own code (docs/en/docs/tutorial/handling-errors.md:226). FastAPI's class subclasses Starlette's (fastapi/exceptions.py:17), and the only difference is that it accepts any JSON-able data for `detail` (docs/en/docs/tutorial/handling-errors.md:222-224). The example imports Starlette's class under the alias `StarletteHTTPException` and registers the handler with it (docs_src/handling_errors/tutorial006.py:7, 12).

---

## A20

**Question.** Which environment variable changes the list of HTTP methods that FastAPI's built-in OpenTelemetry instrumentation treats as known, and what is used when it is unset or empty?

**Reference answer.** OTEL_INSTRUMENTATION_HTTP_KNOWN_METHODS, read and stripped when the telemetry is created (fastapi/telemetry/_asgi.py:173). A non-empty value is split on commas, each entry is stripped, and empty entries are dropped (fastapi/telemetry/_asgi.py:174-177). When it is unset or empty, the module's default set _HTTP_METHODS is used (fastapi/telemetry/_asgi.py:178-179).

**Key points.**

- K0: The environment variable is OTEL_INSTRUMENTATION_HTTP_KNOWN_METHODS.
- K1: A non-empty value is split on commas, each entry is stripped of whitespace, and empty entries are dropped.
- K2: When the variable is unset or empty, the module's default set _HTTP_METHODS is used.

**Answer.** ([its context and the reference's code](contexts/A20.md))

> The environment variable is `OTEL_INSTRUMENTATION_HTTP_KNOWN_METHODS`, read in `NativeTelemetry.__init__` (fastapi/telemetry/_asgi.py:173). If it has content after stripping whitespace, its comma-separated entries, each stripped and with empty entries dropped, become the known set (fastapi/telemetry/_asgi.py:174-178). Unset or empty values fall back to the built-in `_HTTP_METHODS` set (fastapi/telemetry/_asgi.py:179), which contains CONNECT, DELETE, GET, HEAD, OPTIONS, PATCH, POST, PUT, QUERY and TRACE (fastapi/telemetry/_api.py:26-39). A whitespace-only value is treated the same as empty, so the default applies, as the test case with `"  "` expecting `QUERY` to be recorded shows (tests/test_telemetry/test_http.py:568). Requests whose method is not in the resulting set are recorded as `_OTHER` (fastapi/telemetry/_asgi.py:292).

---

## A21

**Question.** My dependency with yield catches exceptions with `except Exception` and doesn't re-raise. What happens when the endpoint raises, and what should I do instead?

**Reference answer.** FastAPI can no longer tell that there was an exception, so the client gets a 500 Internal Server Error without the original error being reported (docs/en/docs/tutorial/dependencies/dependencies-with-yield.md:118-122). In the route wrapper, an exception swallowed while the request's exit stack closes leaves the request with no response sent, and FastAPI then raises a FastAPIError saying a dependency with yield probably has a bare except that does not re-raise (fastapi/routing.py:155-173). Re-raise the exception with raise in the except block, or raise a new one such as an HTTPException (docs/en/docs/tutorial/dependencies/dependencies-with-yield.md:126-132).

**Key points.**

- K0: When the endpoint raises and the dependency swallows the exception without re-raising, the client gets a 500 Internal Server Error.
- K1: The original exception is not reported when the dependency catches it and does not re-raise.
- K2: Swallowing the exception in a dependency with yield can make FastAPI raise a FastAPIError saying the dependency probably has a bare except that does not re-raise.
- K3: The fix is to re-raise the exception with raise in the except block.
- K4: Alternatively, the dependency can raise a new exception such as an HTTPException.

**Answer.** ([its context and the reference's code](contexts/A21.md))

> If the endpoint raises and your dependency catches it with `except Exception` without raising again, FastAPI won't see the error. The client still gets an *HTTP 500 Internal Server Error*, but the server has no logs or other record of what went wrong (docs/en/docs/tutorial/dependencies/dependencies-with-yield.md:118-122). The routing code also checks for this case: if no response is sent, it raises a `FastAPIError` that names a dependency with yield that has a bare `except` or `except Exception` and doesn't raise again (fastapi/routing.py:166-172). Exceptions from the path operation are passed to dependencies with yield, including `HTTPException` (docs/en/docs/tutorial/dependencies/dependencies-with-yield.md:183-185).
>
> Instead, re-raise the original exception after handling it, using a bare `raise`. The client then gets the same 500 response, and the server logs your exception (docs/en/docs/tutorial/dependencies/dependencies-with-yield.md:126-132). If you want a different client response, raise an `HTTPException` or similar instead (docs/en/docs/tutorial/dependencies/dependencies-with-yield.md:126). Before FastAPI 0.110.0, the exception was forwarded automatically even without a re-raise; that changed so the behavior matches regular Python (docs/en/docs/advanced/advanced-dependencies.md:228-230).

---

## A22

**Question.** Why does OAuth2PasswordBearer show up as a security scheme in the OpenAPI docs while OAuth2PasswordRequestForm does not?

**Reference answer.** OAuth2PasswordRequestForm is just a class dependency that declares form fields, something you could write yourself, while OAuth2PasswordBearer is what tells FastAPI there is a security scheme to add to OpenAPI (docs/en/docs/tutorial/security/simple-oauth2.md:77-83). FastAPI treats a dependency as a security scheme only when its callable is an instance of SecurityBase (fastapi/dependencies/models.py:128-132), and OAuth2PasswordBearer is one through its OAuth2 base class (fastapi/security/oauth2.py:330).

**Key points.**

- K0: OAuth2PasswordBearer appears as a security scheme because FastAPI treats a dependency as a security scheme only when its callable is an instance of SecurityBase.
- K1: OAuth2PasswordBearer is a SecurityBase instance through its OAuth2 base class.
- K2: OAuth2PasswordRequestForm is only a class dependency that declares form fields, something a user could write themselves.
- K3: OAuth2PasswordBearer is what tells FastAPI there is a security scheme to add to the OpenAPI docs.

**Answer.** ([its context and the reference's code](contexts/A22.md))

> `OAuth2PasswordBearer` appears in the OpenAPI security schemes because it is a security class. The docs say it is special to **FastAPI**: `OAuth2PasswordBearer` makes **FastAPI** know it is a security scheme, so it is added to OpenAPI (docs/en/docs/tutorial/security/simple-oauth2.md:77-79). It inherits from `fastapi.security.oauth2.OAuth2`, which inherits from `SecurityBase`, and all security utilities that integrate with OpenAPI inherit from `SecurityBase` (docs/en/docs/tutorial/security/first-steps.md:181-183). Its `__init__` builds the password flow with the `tokenUrl` and passes it to the base class (fastapi/security/oauth2.py:519-534).
>
> `OAuth2PasswordRequestForm` is only a class dependency that declares form fields, and the docs state it is not a special class for **FastAPI** the way `OAuth2PasswordBearer` is (docs/en/docs/tutorial/security/simple-oauth2.md:57-62; docs/en/docs/tutorial/security/simple-oauth2.md:77-81). Its fields show up in OpenAPI as a request body rather than a security scheme. The `/token` operation has a form-encoded `requestBody`, and the component schema `Body_login_token_post` lists `username`, `password`, and the other form fields (tests/test_tutorial/test_security/test_tutorial003.py:113-116; tests/test_tutorial/test_security/test_tutorial003.py:141-143). The only entry under `securitySchemes` is `OAuth2PasswordBearer`, with its `tokenUrl` (tests/test_tutorial/test_security/test_tutorial003.py:207-211).

---

## A23

**Question.** What status code and body does FastAPI send by default when a request fails validation?

**Reference answer.** It answers with status 422 and a JSON body {"detail": [...]}, where "detail" is the list of validation errors from exc.errors(), made JSON-safe with jsonable_encoder (fastapi/exception_handlers.py:20-26).

**Key points.**

- K0: FastAPI answers a request that fails validation with status code 422.
- K1: The response body is JSON with a "detail" key whose value is the list of validation errors.
- K2: The error list comes from exc.errors() and is made JSON-safe with jsonable_encoder.

**Answer.** ([its context and the reference's code](contexts/A23.md))

> By default FastAPI responds with status code 422. The default handler returns a `JSONResponse` with `status_code=422` and content containing only a `detail` key, holding the JSON-encoded list of validation errors (fastapi/exception_handlers.py:23-26). A test confirms this shape: the response has status 422 and a `detail` list whose entries contain `type`, `loc`, `msg`, `input`, and `ctx` (tests/test_request_params/test_default_validation.py:319-330). The `body` key that appears in some responses comes from custom handlers, such as the documented example that adds `"body": exc.body` (docs_src/handling_errors/tutorial005.py:12-15; docs/en/docs/tutorial/handling-errors.md:180-186), not from the default handler.

---

## A24

**Question.** My endpoint returns data that does not match its response_model. Which exception does FastAPI raise and where, and does it have a default handler like the one for request validation errors?

**Reference answer.** serialize_response validates the return value against the route's response field and raises ResponseValidationError, with the errors and the returned value, when validation fails (fastapi/routing.py:344-357). There is no default handler for it: FastAPI.__init__ registers defaults only for HTTPException, RequestValidationError and WebSocketRequestValidationError (fastapi/applications.py:1029-1038). An exception without a handler passes the exception middleware and reaches the ServerErrorMiddleware that build_middleware_stack puts outermost (fastapi/applications.py:1068-1076).

**Key points.**

- K0: serialize_response validates the returned value against the route's response field and raises ResponseValidationError when validation fails.
- K1: ResponseValidationError carries the validation errors and the returned value.
- K2: FastAPI has no default handler for ResponseValidationError.
- K3: FastAPI registers default handlers only for HTTPException, RequestValidationError and WebSocketRequestValidationError.
- K4: An unhandled ResponseValidationError passes the exception middleware and reaches the outermost ServerErrorMiddleware.

**Answer.** ([its context and the reference's code](contexts/A24.md))

> FastAPI raises `ResponseValidationError` when the returned data fails validation against the response model. In `serialize_response`, the errors from `field.validate` trigger the raise (fastapi/routing.py:351-357). For streamed responses, the `_serialize_data` helper inside the request handler raises the same exception when `stream_item_field` validation fails (fastapi/routing.py:551-557). The class subclasses `ValidationException` (fastapi/exceptions.py:234-235). The release notes describe the result as an internal server error, for example when a function returns `None` but the `response_model` does not allow it (docs/en/docs/release-notes.md:5800-5802).
>
> The context does not show a default handler for `ResponseValidationError`. The handling-errors docs say FastAPI's default handlers cover `HTTPException` and invalid request data (docs/en/docs/tutorial/handling-errors.md:114-116). The override section covers only `RequestValidationError` (docs/en/docs/tutorial/handling-errors.md:122-126). So, based on this context, you would have to register your own handler for `ResponseValidationError` if you want to customize its response.

---

## A25

**Question.** What does OAuth2PasswordRequestFormStrict require from a token request that OAuth2PasswordRequestForm does not?

**Reference answer.** The grant_type form field: the strict form declares it as a required form field that must match the pattern ^password$, as the OAuth2 spec requires (fastapi/security/oauth2.py:228-236). OAuth2PasswordRequestForm accepts an optional grant_type and does not enforce its value (docs/en/docs/tutorial/security/simple-oauth2.md:62-68).

**Key points.**

- K0: OAuth2PasswordRequestFormStrict requires the grant_type form field to be present in the token request.
- K1: The grant_type field in the strict form must match the pattern ^password$.
- K2: OAuth2PasswordRequestForm accepts grant_type as optional and does not enforce its value.
- K3: The strict form's grant_type requirement follows the OAuth2 spec.

**Answer.** ([its context and the reference's code](contexts/A25.md))

> OAuth2PasswordRequestFormStrict requires the form field `grant_type` to be sent with the value `"password"`, while OAuth2PasswordRequestForm treats it as optional (fastapi/security/oauth2.py:173-177). The `grant_type` parameter in the strict class is declared as a required `Form(pattern="^password$")` with no default (fastapi/security/oauth2.py:228-242), whereas the base class gives it a default of `None` (fastapi/security/oauth2.py:62-76). The strict class passes the value through to the base class constructor (fastapi/security/oauth2.py:320-327). The docs describe the same difference (docs/en/docs/tutorial/security/simple-oauth2.md:66-68). The tests named for strict login cover missing data, missing grant_type, and incorrect grant_type values (tests/test_security_oauth2.py:1-280).

---

## A26

**Question.** Which functions call solve_dependencies?

**Reference answer.** Four: the HTTP request handler built by get_request_handler (fastapi/routing.py:529), the WebSocket handler built by get_websocket_app (fastapi/routing.py:848), _FrontendRouteGroup._solve_dependencies (fastapi/routing.py:2392), and solve_dependencies itself, which calls itself for each sub-dependency (fastapi/dependencies/utils.py:723).

**Key points.**

- K0: The HTTP request handler built by get_request_handler calls solve_dependencies.
- K1: The WebSocket handler built by get_websocket_app calls solve_dependencies.
- K2: The method _FrontendRouteGroup._solve_dependencies calls solve_dependencies.
- K3: solve_dependencies also calls itself for each sub-dependency.

**Answer.** ([its context and the reference's code](contexts/A26.md))

> Four functions call `solve_dependencies` directly in the shown code. The two request and WebSocket handlers each call it: `get_request_handler`'s inner `app` at fastapi/routing.py:529, and `get_websocket_app`'s inner `app` at fastapi/routing.py:848. The `_solve_dependencies` method on `_FrontendRouteGroup` calls it at fastapi/routing.py:2392. `solve_dependencies` also calls itself recursively for sub-dependencies (fastapi/dependencies/utils.py:723). The `_FrontendRouteGroup.handle` method reaches it only indirectly, by calling `_solve_dependencies` (fastapi/routing.py:2351).
>
> Not found in the context: any callers of `solve_dependencies` outside the shown routing and dependency-utility code, such as other modules, tests, or user code.

---

## A27

**Question.** What happens when a request contains malformed JSON?

**Reference answer.** A JSONDecodeError is caught by the request handler and converted into a RequestValidationError containing a json_invalid error entry and the request body context. Other parsing exceptions are handled separately and normally become an HTTPException with status 400 (with a special body-size-limit check).

**Key points.**

- K0: JSONDecodeError is caught explicitly
- K1: the error type is json_invalid inside RequestValidationError
- K2: other parsing exceptions follow a separate HTTPException 400 path

**Answer.** ([its context and the reference's code](contexts/A27.md))

> With a JSON content type, a malformed body makes `request.json()` raise `json.JSONDecodeError`, which `get_request_handler` catches (fastapi/routing.py:485, 490). It then builds a `RequestValidationError` with type `json_invalid`, location `("body", e.pos)`, message "JSON decode error", and the decoder's message in `ctx` (fastapi/routing.py:491-503). The error is passed to `_validation_failed` and re-raised (fastapi/routing.py:504-505). The default handler returns a 422 response whose `detail` is the encoded list of those errors (fastapi/exception_handlers.py:23-25). The test for a broken body confirms this shape: a 422 with `json_invalid`, `loc` `["body", 1]`, and the message "Expecting property name enclosed in double quotes" (tests/test_tutorial/test_body/test_tutorial001.py:145-155). The error also carries the raw body as `body=e.doc` (fastapi/routing.py:501), and a custom handler can read it through `exc.body` (docs_src/handling_errors/tutorial005.py:14). Malformed text sent with a non-JSON content type is handled differently, since it fails with `model_attributes_type` instead (tests/test_tutorial/test_body/test_tutorial001.py:200-215).
>
> Not found in the context: the Starlette implementation of `request.json()` and what `_validation_failed` does with the error.

---

## A28

**Question.** Where does FastAPI check whether a response status code is allowed to have a body?

**Reference answer.** The check is is_body_allowed_for_status_code, called in four places. The default HTTPException handler sends a bare Response without a body for such codes (fastapi/exception_handlers.py:13-14), and the request handler empties the body of the response it built (fastapi/routing.py:806-807). When a route is set up, assertions reject a response_model or an additional response model on a status code that must not have a body (fastapi/routing.py:1134-1136, fastapi/routing.py:1195-1197). get_openapi_path documents a response body only when the route's status code allows one (fastapi/openapi/utils.py:411).

**Key points.**

- K0: The check is done by the function is_body_allowed_for_status_code.
- K1: The default HTTPException handler sends a bare Response without a body for status codes that must not have a body.
- K2: The request handler empties the body of the response it built when the status code does not allow one.
- K3: When a route is set up, assertions reject a response_model or additional response model on a status code that must not have a body.
- K4: get_openapi_path documents a response body only when the route's status code allows one.

**Answer.** ([its context and the reference's code](contexts/A28.md))

> The check lives in one helper, `is_body_allowed_for_status_code`, which returns True for `None` and for the OpenAPI range keys, and otherwise returns False for codes below 200 and for 204, 205, and 304 (fastapi/utils.py:26-40). The release notes say this helper replaced the old constant list (docs/en/docs/release-notes.md:5931).
>
> The request path calls it when building a route. `_populate_api_route_state` asserts that an additional response with a model has a body-allowed status code (fastapi/routing.py:1134-1136), and it makes the same assertion for the route's own response model (fastapi/routing.py:1195-1197).
>
> At request time, `get_request_handler` checks the final response and clears its body when the status code doesn't allow one (fastapi/routing.py:806-807).
>
> The exception path uses it too: `http_exception_handler` returns a bare `Response` without a JSON body when the status code doesn't allow one (fastapi/exception_handlers.py:13-14). OpenAPI generation uses it to decide whether to emit response content for a route (fastapi/openapi/utils.py:411).

---

## A29

**Question.** Which parameter classes in fastapi.params are subclasses of Param?

**Reference answer.** Four, one per request location, each setting its location in in_: Path (fastapi/params.py:143-144), Query (fastapi/params.py:233-234), Header (fastapi/params.py:321-322) and Cookie (fastapi/params.py:411-412).

**Key points.**

- K0: The subclasses of Param are Path, Query, Header and Cookie.
- K1: Each subclass sets its request location through the in_ attribute, one per location.

**Answer.** ([its context and the reference's code](contexts/A29.md))

> Four classes in `fastapi.params` subclass `Param`: `Path`, `Query`, `Header`, and `Cookie` (fastapi/params.py:143; fastapi/params.py:233; fastapi/params.py:321; fastapi/params.py:411). The docs confirm this, describing `Query`, `Path`, and the other parameter classes as subclasses of the common `Param` class (docs/en/docs/tutorial/path-params-numeric-validations.md:136), and `Header` as a sister class that also inherits from `Param` (docs/en/docs/tutorial/header-params.md:21). `Body` does not subclass `Param`; the docs say it subclasses Pydantic's `FieldInfo` directly (docs/en/docs/tutorial/body-fields.md:28-32).

---

## A30

**Question.** How does the @app.cron decorator schedule recurring jobs, and do they survive a restart?

**Reference answer.** FastAPI has no @app.cron decorator and no job scheduler. What it offers is BackgroundTasks, which runs a task once after a response has been sent, and lifespan startup and shutdown code. Recurring or persistent jobs need a separate scheduler or task queue.

**Key points.**

- K0: FastAPI has no @app.cron decorator and no built-in job scheduler.
- K1: FastAPI does not provide recurring or persistent jobs, which need a separate scheduler or task queue.
- K2: BackgroundTasks runs a task once, after a response has been sent.
- K3: Lifespan startup and shutdown code is the other thing FastAPI offers for work around the application's run.

**Must not claim.**

- M0: FastAPI has an @app.cron decorator or a built-in scheduler for recurring jobs.

**Answer.** ([its context and the reference's code](contexts/A30.md))

> The context does not show an `@app.cron` decorator or any scheduling feature in FastAPI, so I can't describe how it schedules jobs or whether they persist across restarts. The only app-level decorator shown is `@app.middleware("http")`, which adds middleware rather than scheduling anything (fastapi/applications.py:5081-5083). The context also doesn't say FastAPI keeps any job state, so there's nothing to support a claim that jobs survive a restart. The restart material is about external tools: the docs say a component outside the application should restart a crashed process, because the app cannot restart itself (docs/en/docs/deployment/concepts.md:162). Docker's `--restart` option is one example of such a tool (docs/en/docs/deployment/docker.md:447). For background work, the context shows `BackgroundTasks`, which runs tasks after the response is sent (docs/en/docs/reference/background.md:3).

---

## A31

**Question.** If I write my endpoint and its dependencies as plain def functions instead of async def, where does FastAPI run them, and where is that decided?

**Reference answer.** When a route's handler is built, get_request_handler checks once whether the endpoint is a coroutine function (fastapi/routing.py:427). On each request, run_endpoint_function awaits an async endpoint directly and runs a sync one with run_in_threadpool (fastapi/routing.py:380-386). For dependencies the choice is made inside solve_dependencies: coroutine functions are awaited, and any other callable is run with run_in_threadpool (fastapi/dependencies/utils.py:757-768).

**Key points.**

- K0: FastAPI runs a plain def endpoint in a threadpool via run_in_threadpool instead of awaiting it on the event loop.
- K1: The decision is made when the route handler is built, where get_request_handler checks once whether the endpoint is a coroutine function.
- K2: On each request, run_endpoint_function awaits an async endpoint directly and runs a sync endpoint with run_in_threadpool.
- K3: For dependencies, the choice is made inside solve_dependencies: coroutine functions are awaited and any other callable is run with run_in_threadpool.

**Answer.** ([its context and the reference's code](contexts/A31.md))

> FastAPI runs a plain `def` endpoint in an external threadpool, which it awaits rather than calling directly so the event loop isn't blocked (docs/en/docs/async.md:418). The docs say dependencies follow the same rule: a standard `def` dependency is run in the external threadpool (docs/en/docs/async.md:426; docs/en/docs/tutorial/dependencies/index.md:145-151).
>
> The branch is in `run_endpoint_function`. When `is_coroutine` is true, it awaits the endpoint directly; otherwise it calls `run_in_threadpool` with `_run_sync_endpoint` (fastapi/routing.py:380-386). So the choice between the two paths is driven by the `is_coroutine` argument. The context does not show where that flag is computed, so I can't say from it exactly where the decision is made. The context also doesn't include code showing how plain `def` dependencies are dispatched, so the threadpool behavior for dependencies rests only on the documentation.

---

## A32

**Question.** How does FastAPI's built-in ORM map my Pydantic models to database tables?

**Reference answer.** FastAPI has no built-in ORM and does not map models to database tables. Its docs leave the database library to you, for example SQLModel or another SQL or NoSQL library, while FastAPI itself only uses Pydantic models to validate and serialize request and response data.

**Key points.**

- K0: FastAPI has no built-in ORM and does not map Pydantic models to database tables.
- K1: FastAPI leaves the choice of database library to the developer.
- K2: FastAPI uses Pydantic models only to validate and serialize request and response data.
- K3: SQLModel is one example of a library the developer can use for database work with FastAPI.

**Must not claim.**

- M0: FastAPI has a built-in ORM, or maps Pydantic models to database tables itself.

**Answer.** ([its context and the reference's code](contexts/A32.md))

> FastAPI does not appear to have its own built-in ORM. The docs say that **FastAPI** doesn't require a SQL database and that FastAPI doesn't force you to use any particular library (docs/en/docs/tutorial/sql-databases.md:3; docs/en/docs/tutorial/sql-databases.md:11). The tutorial instead uses **SQLModel**, which is built on SQLAlchemy and Pydantic (docs/en/docs/tutorial/sql-databases.md:5-7).
>
> In that tutorial, a model becomes a database table when it is declared with `table=True` (docs_src/sql_databases/tutorial001.py:7; docs/en/docs/tutorial/sql-databases.md:64). Without that flag, a class is only a data model, which is effectively a Pydantic model with a few extra features (docs/en/docs/tutorial/sql-databases.md:182-184). Column behavior is set with `Field`: `Field(primary_key=True)` marks the primary key (docs/en/docs/tutorial/sql-databases.md:66), and `Field(index=True)` asks for a SQL index on that column (docs/en/docs/tutorial/sql-databases.md:70). A `str` field becomes a `TEXT` or `VARCHAR` column depending on the database (docs/en/docs/tutorial/sql-databases.md:72). The docs also show a pattern where a base model holds shared fields, a table model inherits from it, and separate data models are used for creating, updating, and returning records (docs/en/docs/tutorial/sql-databases.md:186; docs_src/sql_databases/tutorial002.py:7-28).
>
> Not found in the context: how SQLModel or SQLAlchemy internally turns these classes into table definitions, and the body of `create_db_and_tables`, which is only stubbed in the examples.

---

## A33

**Question.** How do dependency overrides change which dependency FastAPI executes?

**Reference answer.** When a dependency_overrides_provider has an override for the original callable, solve_dependencies substitutes the override callable. It builds a new Dependant for that replacement and recursively solves the replacement's own dependencies before executing it.

**Key points.**

- K0: lookup uses the original dependency callable as the key
- K1: the override callable replaces the original
- K2: a new Dependant is built for the override
- K3: the override's own dependencies are resolved recursively

**Answer.** ([its context and the reference's code](contexts/A33.md))

> FastAPI keeps a plain dict, `app.dependency_overrides`, that maps the original dependency callable to its replacement (docs/en/docs/advanced/testing-dependencies.md:25-29). During dependency solving, `solve_dependencies` looks up each sub-dependency's original call in that dict and falls back to the original if no override exists (fastapi/dependencies/utils.py:705-712). It then builds a new dependant from the override callable, with its own parameters, and runs that instead (fastapi/dependencies/utils.py:713-721, 745-768). The lookup happens on each request, so an override added after the client starts takes effect on the next call, and clearing the dict restores the original (tests/test_route_handler_wrapping.py:121-134). The override is also applied when a dependency is installed by an earlier dependency during the same request (tests/test_dependency_concurrency.py:351-362). Overrides are resolved recursively, because `solve_dependencies` passes the provider into each nested call (fastapi/dependencies/utils.py:723-734). The provider is the `FastAPI` instance itself, which the router receives at construction (fastapi/applications.py:991-1011). Generator dependencies follow the override too, including their cleanup (tests/test_async_dependency_cleanup.py:553-554, 565). To reset, the docs say to set `app.dependency_overrides` to an empty dict (docs/en/docs/advanced/testing-dependencies.md:43-47).
>
> Not found in the context: how `get_dependant` builds the override's dependant and how `_get_cache_key` treats an overridden dependency, so I cannot say whether the cache is shared between an original and its override.

---

## A34

**Question.** How does FastAPI infer whether an endpoint parameter is a path, query, body, or dependency parameter?

**Reference answer.** get_dependant inspects the endpoint signature and passes each parameter to analyze_param. A name present in the route path is treated as a path parameter; an explicit Depends becomes a dependency; otherwise FastAPI uses the annotation and field metadata, inferring non-scalar values as body fields and scalar values as query fields. Explicit FastAPI annotations can specify the source.

**Key points.**

- K0: get_dependant inspects the typed endpoint signature
- K1: analyze_param checks path parameter names and Depends/FieldInfo annotations
- K2: Depends is stored as a dependency rather than a request field
- K3: default inference distinguishes path, non-scalar body, and scalar query

**Answer.** ([its context and the reference's code](contexts/A34.md))

> FastAPI first checks whether the parameter name appears in the route's path parameter names (fastapi/dependencies/utils.py:421). An explicit `Depends` in `Annotated` or as the default value makes the parameter a sub-dependency, which `get_dependant` resolves recursively (fastapi/dependencies/utils.py:436-458; fastapi/dependencies/utils.py:481-490; fastapi/dependencies/utils.py:334-365). Parameters typed as `Request`, `WebSocket`, `Response`, and similar classes are treated as special injections rather than fields (fastapi/dependencies/utils.py:510-523). A parameter with no explicit FastAPI marker gets a default marker: `Path` if it is a path parameter, `File` for upload types, `Body` for non-scalar types, and `Query` otherwise (fastapi/dependencies/utils.py:527-539). The documentation describes the same rules: a parameter declared in the path is a path parameter, a singular type is a query parameter, and a Pydantic model is a request body (docs/en/docs/tutorial/body.md:150-152). Body fields are collected separately, while other fields are sorted by their `in_` value into path, query, header, or cookie lists (fastapi/dependencies/utils.py:376-379; fastapi/dependencies/utils.py:612-625). At request time, `solve_dependencies` reads each of these sources from the request and parses the body (fastapi/dependencies/utils.py:773-803).
>
> Not found in the context: the implementation of `get_path_param_names`, `add_non_field_param_to_dependency`, and the scalar-type check `field_annotation_is_scalar`, which decide how the path names are derived, how the special injections are matched, and what counts as a scalar type.

---

## A35

**Question.** Which APIRouter methods bump the router's routes version, the counter FastAPI checks to know that its cached OpenAPI schema is out of date?

**Reference answer.** The counter is incremented by _mark_routes_changed (fastapi/routing.py:2760-2761), which six methods call after changing the routes: add_route (fastapi/routing.py:2809), add_websocket_route (fastapi/routing.py:2818), frontend (fastapi/routing.py:2907), add_api_route (fastapi/routing.py:3228), add_api_websocket_route (fastapi/routing.py:3338) and include_router (fastapi/routing.py:3621).

**Key points.**

- K0: The routes version counter is incremented by the internal method _mark_routes_changed.
- K1: The APIRouter methods that bump the routes version after changing the routes are add_route, add_websocket_route, frontend, add_api_route, add_api_websocket_route and include_router.
- K2: FastAPI checks this counter to know when its cached OpenAPI schema is out of date.

**Answer.** ([its context and the reference's code](contexts/A35.md))

> The methods that bump the counter are `add_route` (fastapi/routing.py:2809), `add_api_route` (fastapi/routing.py:3228), and `add_websocket_route` (fastapi/routing.py:2817-2818). Each calls `_mark_routes_changed`, which increments `_routes_version` (fastapi/routing.py:2760-2761). The counter starts at 0 in the constructor (fastapi/routing.py:2756).
>
> `FastAPI.openapi` compares the cached schema against the value from `_get_routes_version`, not the raw counter (fastapi/applications.py:1129-1130). That method adds the router's own version to the versions of any included routers (fastapi/routing.py:2763-2774). A test confirms that adding a route after the first schema request makes it appear in the next one (tests/test_router_include_context.py:318-332).

---

## A36

**Question.** If both a dependency and my endpoint declare a BackgroundTasks parameter, do they get the same object, and how do the tasks end up attached to the response?

**Reference answer.** Yes, there is one object per request. solve_dependencies passes the current BackgroundTasks into each sub-dependency and takes back the one it used (fastapi/dependencies/utils.py:722-735), and creates it only when a parameter asks for it and none exists yet (fastapi/dependencies/utils.py:810-813). The request handler then builds the response with that object as its background (fastapi/routing.py:392-394). If the endpoint returns its own Response, the tasks are attached only when that response has no background of its own (fastapi/routing.py:768-771).

**Key points.**

- K0: Yes, the dependency and the endpoint receive the same BackgroundTasks object for a given request.
- K1: solve_dependencies passes the current BackgroundTasks into each sub-dependency and reuses the one it gets back.
- K2: solve_dependencies creates a BackgroundTasks object only when a parameter requests one and none exists yet for the request.
- K3: The request handler builds the response with that same BackgroundTasks object as its background.
- K4: If the endpoint returns its own Response, the tasks are attached only when that response has no background of its own.

**Answer.** ([its context and the reference's code](contexts/A36.md))

> Yes, they get the same object. The docs say FastAPI reuses one object so that all background tasks are merged and run after the response (docs/en/docs/tutorial/background-tasks.md:52). In `solve_dependencies`, a new `BackgroundTasks()` is created only when none has been passed in (fastapi/dependencies/utils.py:810-813). Each recursive sub-dependency call receives the current object, and the result it returns replaces it (fastapi/dependencies/utils.py:723-735). The endpoint's own parameter is then filled with that same object (fastapi/dependencies/utils.py:810-813, 820-826). The test confirms that a task added in a dependency and one added in the endpoint both run (tests/test_response_dependency.py:157-173).
>
> The tasks reach the response through the request handler. If the endpoint returns a `Response` with no background set, the handler assigns `solved_result.background_tasks` to it (fastapi/routing.py:768-771). For other return values, `_build_response_args` puts the background tasks into the arguments used to build the response (fastapi/routing.py:392-394; fastapi/routing.py:805). The telemetry test shows the dependency's task running before the endpoint's (tests/test_telemetry/test_background.py:45-58).
>
> Not found in the context: the code that actually executes the stored tasks after the response is sent is not shown.

---

## A37

**Question.** How does FastAPI build the default operationId of a path operation in the OpenAPI schema?

**Reference answer.** The default generate_unique_id_function is generate_unique_id (fastapi/applications.py:774-788). It joins the route's name and its path format, replaces every non-word character with "_", and appends "_" plus the route's first HTTP method in lowercase (fastapi/utils.py:95-100). An endpoint read_item at /items/{item_id} becomes read_item_items__item_id__get.

**Key points.**

- K0: The default operationId is produced by the generate_unique_id function, which is the default generate_unique_id_function.
- K1: It joins the route's name and its path format, replaces every non-word character with an underscore, and appends an underscore plus the route's first HTTP method in lowercase.
- K2: For an endpoint named read_item at /items/{item_id} with a GET method, the operationId becomes read_item_items__item_id__get.

**Answer.** ([its context and the reference's code](contexts/A37.md))

> By default, the operationId is built by `generate_unique_id`, which joins the route's name and its path format, replaces every non-word character with an underscore, and appends an underscore and the lowercased first HTTP method (fastapi/utils.py:95-100). The docs describe the same idea: the function name, the path, and the HTTP method are combined so the IDs stay unique (docs/en/docs/advanced/generate-clients.md:108-110). `FastAPI.api_route` and `add_api_route` pass `Default(generate_unique_id)` as the default `generate_unique_id_function` (fastapi/applications.py:1424-1426; fastapi/applications.py:1263-1265). When a route is populated, its `unique_id` is set to its explicit `operation_id` if one was given, and otherwise to the result of that function (fastapi/routing.py:1113-1119). The OpenAPI builder then uses `route.operation_id or route.unique_id` as the `operationId` and warns on duplicates (fastapi/openapi/utils.py:288-297). The snapshot tests match this pattern, for example `read_items_items__get` for the `/items/` GET route (tests/test_tutorial/test_path_operation_configurations/test_tutorial006.py:42). A separate `generate_operation_id_for_path` helper follows a similar pattern, but it is deprecated and not used internally (fastapi/utils.py:83-92).
>
> Not found in the context: the implementations of `get_name` and `compile_path` that supply the route name and path format, and how the OpenAPI operation is assembled beyond the metadata function.

---

## A38

**Question.** Can I use Depends, Query and Cookie in a WebSocket endpoint, and how should a dependency reject a connection that has no credentials?

**Reference answer.** Yes. Depends, Security, Cookie, Header, Path and Query work in WebSocket endpoints the same way as in other path operations (docs/en/docs/advanced/websockets.md:101-110). Raising an HTTPException makes no sense on a WebSocket, so raise a WebSocketException with a valid closing code instead (docs/en/docs/advanced/websockets.md:116-118). The docs example does this in a dependency that reads a session cookie or a token query parameter and raises WebSocketException with code WS_1008_POLICY_VIOLATION when both are missing (docs_src/websockets_/tutorial002.py:66-73).

**Key points.**

- K0: Yes, Depends, Cookie and Query work in WebSocket endpoints the same way as in other path operations.
- K1: An HTTPException should not be raised on a WebSocket connection.
- K2: A dependency should raise a WebSocketException with a valid closing code to reject a connection without credentials.
- K3: The docs example raises WebSocketException with code WS_1008_POLICY_VIOLATION when neither a session cookie nor a token query parameter is present.
- K4: Security, Header and Path also work in WebSocket endpoints like Depends, Cookie and Query.

**Answer.** ([its context and the reference's code](contexts/A38.md))

> Yes. The docs list `Depends`, `Security`, `Cookie`, `Header`, `Path`, and `Query` as usable in WebSocket endpoints, and say they work the same way as in other FastAPI endpoints (docs/en/docs/advanced/websockets.md:101-110). The example dependency takes a `Cookie` and a `Query` parameter and is injected into the endpoint with `Depends` (docs_src/websockets_/tutorial002.py:66-73; docs_src/websockets_/tutorial002.py:76-83).
>
> A dependency should reject a connection with no credentials by raising `WebSocketException` with a close code, not `HTTPException`, since a WebSocket doesn't really support HTTP error responses (docs/en/docs/advanced/websockets.md:116-118). The example does this when both the session cookie and the token are missing (docs_src/websockets_/tutorial002.py:71-72). A test confirms that connecting without credentials raises `WebSocketDisconnect` on the client side (tests/test_tutorial/test_websockets/test_tutorial002.py:89-95).

---

## A39

**Question.** If a WebSocket endpoint's query parameter fails validation, what does the client get, and where is that behaviour wired up?

**Reference answer.** The WebSocket handler raises WebSocketRequestValidationError when solving the endpoint's parameters and dependencies produced errors (fastapi/routing.py:858-864). The default handler for that exception closes the connection with code 1008 (policy violation) and the JSON-encoded errors as the close reason (fastapi/exception_handlers.py:29-34). FastAPI.__init__ registers that handler with setdefault, so a handler you register yourself for this exception takes precedence (fastapi/applications.py:1035-1038).

**Key points.**

- K0: When a WebSocket query parameter fails validation, FastAPI raises WebSocketRequestValidationError.
- K1: The default handler closes the WebSocket connection with code 1008 (policy violation).
- K2: The close reason is the JSON-encoded validation errors.
- K3: FastAPI's constructor registers the default handler for this exception.
- K4: It registers it using setdefault, so a user-registered handler for this exception takes precedence.

**Answer.** ([its context and the reference's code](contexts/A39.md))

> The client gets a WebSocket close with code 1008 (policy violation), and the close reason is the JSON-encoded list of validation errors. The handler sets `code=WS_1008_POLICY_VIOLATION` and `reason=jsonable_encoder(exc.errors())` (fastapi/exception_handlers.py:29-34). Tests confirm the 1008 code: one checks `e.value.code == status.WS_1008_POLICY_VIOLATION` (tests/test_ws_router.py:227-231), and another checks `caught.value.code == 1008` after an invalid input (tests/test_telemetry/test_websockets.py:194-197).
>
> The wiring is in `get_websocket_app`. After solving dependencies, if `solved_result.errors` is non-empty, it builds a `WebSocketRequestValidationError` with the endpoint context, reports it to telemetry, and raises it (fastapi/routing.py:858-864). The raised exception is what the exception handler above handles. The context does not show where that handler is registered as the default, so I can't cite that step. The validation applies to every dependency error, not only query parameters. The telemetry test that checks the 1008 close uses an invalid path parameter, and the tutorial test uses an invalid path segment with query parameters (tests/test_tutorial/test_websockets/test_tutorial002.py:98-104), so the query-specific case is not shown directly.

---

## A40

**Question.** How does FastAPI validate and serialize an endpoint's return value?

**Reference answer.** If a response field exists, serialize_response validates the returned value with that field and raises ResponseValidationError on failure. On success it serializes through ModelField.serialize or serialize_json. If no response field exists, it falls back to jsonable_encoder.

**Key points.**

- K0: response field triggers response validation
- K1: invalid output raises ResponseValidationError
- K2: valid output is serialized through ModelField
- K3: without a response field FastAPI uses jsonable_encoder

**Answer.** ([its context and the reference's code](contexts/A40.md))

> FastAPI validates the return value against the response field and then serializes it. In `serialize_response`, if a response field exists, the value is validated with `field.validate`, and any errors raise `ResponseValidationError` (fastapi/routing.py:344-357). Validation runs in a threadpool when the endpoint is not a coroutine (fastapi/routing.py:345-350). The value is then serialized with `serialize_json` when `dump_json` is set, or with `serialize` otherwise (fastapi/routing.py:358-367). Without a response field, the value goes through `jsonable_encoder` (fastapi/routing.py:369-370).
>
> In the request handler, a returned `Response` is passed through unchanged, with only its background tasks attached if none are set (fastapi/routing.py:768-771). Otherwise the handler calls `serialize_response`, and the fast JSON path is enabled only when a response field exists and no custom `response_class` was given (fastapi/routing.py:781-797). That path wraps the bytes in a plain JSON `Response`. Other cases use `actual_response_class` (fastapi/routing.py:798-805). `serialize_json` uses Pydantic's `TypeAdapter.dump_json` to produce JSON bytes in one step, on a value that was already validated (fastapi/_compat/v2.py:226-239).
>
> Streamed endpoints follow the same idea. Each item is validated against `stream_item_field` and serialized to JSON when that field is set. Otherwise it is passed through `jsonable_encoder` and `json.dumps` (fastapi/routing.py:546-571). `ServerSentEvent` items skip that validation (fastapi/routing.py:577-582).
>
> The docs describe the same behavior. The return type is used to validate the returned data, which produces a server error if the data is invalid, and to limit and filter the output (docs/en/docs/tutorial/response-model.md:9-21). The `response_model` parameter does the same conversion and filtering when the return annotation is not the right type (docs/en/docs/tutorial/response-model.md:49-51). Without a response model, the docs say FastAPI uses `jsonable_encoder` and a `JSONResponse` (docs/en/docs/advanced/custom-response.md:25). Declaring a return type that is not a valid Pydantic field raises an error when the route is defined, not at request time (tests/test_response_model_as_return_annotation.py:499-508).
>
> Not found in the context: the implementations of `ModelField.validate` and `serialize` for the other Pydantic compatibility layer, the `ResponseValidationError` class itself, and how a `response_model` is derived from a return annotation.

---

## A41

**Question.** Which public classes in fastapi.routing extend Starlette's routing classes, and which Starlette class does each one extend?

**Reference answer.** Three, where routing is Starlette's routing module: APIRoute extends routing.Route (fastapi/routing.py:1217), APIWebSocketRoute extends routing.WebSocketRoute (fastapi/routing.py:872), and APIRouter extends routing.Router (fastapi/routing.py:2413).

**Key points.**

- K0: APIRoute extends Starlette's routing.Route.
- K1: APIWebSocketRoute extends Starlette's routing.WebSocketRoute.
- K2: APIRouter extends Starlette's routing.Router.

**Answer.** ([its context and the reference's code](contexts/A41.md))

> Three public classes in `fastapi.routing` extend Starlette's routing classes. `APIRoute` extends `routing.Route`, where `routing` is Starlette's routing module (fastapi/routing.py:107; fastapi/routing.py:1217). `APIWebSocketRoute` extends `routing.WebSocketRoute` (fastapi/routing.py:872). `APIRouter` extends `routing.Router` (fastapi/routing.py:917-6964; its class line is unnumbered in the context).
>
> Several underscore-prefixed classes also extend Starlette types, but they are private. `_FrontendRoute` and `_FrontendRouteGroup` extend `BaseRoute` (fastapi/routing.py:2201), `_FrontendStaticFiles` extends `StaticFiles` (fastapi/routing.py:917-6964), and `_IncludedRouter` extends `BaseRoute` (fastapi/routing.py:1716). `RouteContext` and `_DefaultLifespan` do not extend a Starlette class in the shown context (fastapi/routing.py:1673-1674; fastapi/routing.py:268).

---

## A42

**Question.** Which of FastAPI's security classes call get_authorization_scheme_param to read the Authorization header?

**Reference answer.** Six classes, each in its __call__ method, which reads the Authorization header and splits it into a scheme and a value: HTTPBase (fastapi/security/http.py:97-98), HTTPBasic (fastapi/security/http.py:207-208), HTTPBearer (fastapi/security/http.py:308-309) and HTTPDigest (fastapi/security/http.py:411-412) in the HTTP module, and OAuth2PasswordBearer (fastapi/security/oauth2.py:537-538) and OAuth2AuthorizationCodeBearer (fastapi/security/oauth2.py:643-644) in the OAuth2 module.

**Key points.**

- K0: The security classes that call get_authorization_scheme_param in their __call__ method are HTTPBase, HTTPBasic, HTTPBearer, HTTPDigest, OAuth2PasswordBearer and OAuth2AuthorizationCodeBearer.
- K1: The call reads the Authorization header and splits it into a scheme and a value.

**Answer.** ([its context and the reference's code](contexts/A42.md))

> Six `__call__` methods call `get_authorization_scheme_param` to read the Authorization header. Four are in `fastapi/security/http.py`: `HTTPBase` (fastapi/security/http.py:97-98), `HTTPBasic` (fastapi/security/http.py:207-208), `HTTPBearer` (fastapi/security/http.py:308-309), and `HTTPDigest` (fastapi/security/http.py:411-412). The other two are in `fastapi/security/oauth2.py`: `OAuth2PasswordBearer` (fastapi/security/oauth2.py:537-538) and `OAuth2AuthorizationCodeBearer` (fastapi/security/oauth2.py:643-644). The helper itself splits the header value into a scheme and a parameter (fastapi/security/utils.py:1-7). `OAuth2.__call__` reads the header directly without this helper (fastapi/security/oauth2.py:424).
>
> Not found in the context: the `__call__` methods of any other security classes in the package, such as API key or OpenID Connect classes, and whether any subclass inherits or overrides these methods.

---

## A43

**Question.** When I decorate a function with @app.get("/items"), what path does it take until a route object is created and stored?

**Reference answer.** app.get passes all its arguments to the get method of the app's router (fastapi/applications.py:2167-2189). APIRouter.get returns self.api_route(...) with methods=["GET"] (fastapi/routing.py:4005-4016), and the decorator that api_route returns calls add_api_route with your function as the endpoint (fastapi/routing.py:3284-3287). add_api_route creates the route with the router's route class, prefixing the path with the router's prefix, then appends it to the router's routes and bumps the routes version (fastapi/routing.py:3172, fastapi/routing.py:3194-3196, fastapi/routing.py:3227-3228).

**Key points.**

- K0: app.get forwards all its arguments to the get method of the app's router.
- K1: APIRouter.get returns self.api_route with methods set to GET.
- K2: The decorator returned by api_route calls add_api_route with the decorated function as the endpoint.
- K3: add_api_route creates the route using the router's route class and prefixes the path with the router's prefix.
- K4: add_api_route appends the new route to the router's routes and bumps the routes version.

**Answer.** ([its context and the reference's code](contexts/A43.md))

> The context does not show `app.get` itself, so the first step from `@app.get("/items")` to `api_route` is not visible here. Once it reaches `FastAPI.api_route`, the returned decorator calls `self.router.add_api_route` with the path and the decorated function, then returns the function unchanged (fastapi/applications.py:1452-1481). `add_api_route` builds the route with `route_class(self.prefix + path, ...)`, where `route_class` is the router's route class or an override (fastapi/routing.py:3172, 3194-3197). It then stores the route with `self.routes.append(route)` (fastapi/routing.py:3227). The context also includes `_populate_api_route_state`, which assigns the route's path, endpoint, methods, and dependant and sets `route.path` from the path it receives (fastapi/routing.py:1084-1109, 1119-1125, 1157-1161). The context does not show where that function is called, so I cannot say from it whether it runs during construction or at another point.

---

## A44

**Question.** How does FastAPI create the response field for a response_model?

**Reference answer.** While populating APIRoute state, FastAPI uses an explicitly supplied response_model or infers one from the endpoint's return annotation when the setting is left at its default. If a response model is present, it creates a ModelField in serialization mode; otherwise response_field is None. Response types and supported streaming cases have special handling.

**Key points.**

- K0: response_model can be explicit or inferred from the return annotation
- K1: a present model creates a ModelField with mode=serialization
- K2: without a response model, response_field is None
- K3: Response and streaming return types have special handling

**Answer.** ([its context and the reference's code](contexts/A44.md))

> FastAPI builds the response field in `_populate_api_route_state`. If `response_model` is still the default placeholder, it uses the endpoint's return annotation, unless that annotation is a `Response` subclass, in which case `response_model` is set to `None` (fastapi/routing.py:1172-1175; fastapi/routing.py:1192-1193). An explicitly passed `response_model` is used as given (docs/en/docs/tutorial/response-model.md:63). When a response model is set, the code asserts that the status code allows a body, names the field `"Response_" + route.unique_id`, and calls `create_model_field` in `serialization` mode (fastapi/routing.py:1194-1203). Otherwise `route.response_field` is `None` (fastapi/routing.py:1204-1205).
>
> `create_model_field` rejects pydantic.v1 models and wraps the type in a `FieldInfo` if none is given. It returns a `v2.ModelField`, and it converts `PydanticSchemaGenerationError` into a `FastAPIError` with a hint about `response_model=None` (fastapi/utils.py:66-77).
>
> At request time, `get_route_handler` passes `route.response_field` into `get_request_handler` (fastapi/routing.py:1330-1335). `serialize_response` then validates the endpoint's return value against that field and serializes it with `field.serialize` or `field.serialize_json` (fastapi/routing.py:344-367). OpenAPI generation collects `response_field` from each route (fastapi/openapi/utils.py:560-561).
>
> Not found in the context: the body of `get_request_handler`, the internals of `v2.ModelField` (how validation and serialization are implemented), and the part of `APIRoute.__init__` that passes `response_model` into `_populate_api_route_state`.

---

## A45

**Question.** If I pass swagger_ui_parameters={"deepLinking": False} to FastAPI, how does that setting reach the /docs page, and what happens to the Swagger UI defaults I did not override?

**Reference answer.** FastAPI keeps the dict on the app (fastapi/applications.py:913), and the /docs endpoint that setup registers passes it to get_swagger_ui_html on every request (fastapi/applications.py:1168-1180). get_swagger_ui_html starts from a copy of swagger_ui_default_parameters and updates it with yours, so deepLinking is overridden and every key you did not set keeps its default (fastapi/openapi/docs.py:148-150). Each resulting key and value is then written as JSON into the SwaggerUIBundle configuration of the page (fastapi/openapi/docs.py:171-172).

**Key points.**

- K0: FastAPI stores the swagger_ui_parameters dict on the app object.
- K1: The /docs endpoint passes the stored swagger_ui_parameters to get_swagger_ui_html on each request.
- K2: get_swagger_ui_html starts from a copy of the default Swagger UI parameters and updates it with the user's values.
- K3: Setting deepLinking to False overrides the default deepLinking value.
- K4: Swagger UI parameters not overridden keep their default values.
- K5: Each resulting key and value is written as JSON into the SwaggerUIBundle configuration on the docs page.

**Answer.** ([its context and the reference's code](contexts/A45.md))

> Your setting is stored on the app and read when `/docs` is served. The `/docs` handler defined in `setup` calls `get_swagger_ui_html` and passes `swagger_ui_parameters=self.swagger_ui_parameters` (fastapi/applications.py:1166-1182). The `__init__` parameter that receives your dict is documented at fastapi/applications.py:762-773, though the context does not show the line that stores it on `self`.
>
> Inside `get_swagger_ui_html`, the module's default dict is copied, not modified, and then your dict is merged over it (fastapi/openapi/docs.py:148-150). The defaults are `dom_id`, `layout`, `deepLinking`, `showExtensions` and `showCommonExtensions` (fastapi/openapi/docs.py:31-37). So your `deepLinking: False` replaces the default `True`, and the other defaults stay in place. Each merged entry is then serialized into the page's JavaScript config (fastapi/openapi/docs.py:171-172).
>
> The tests for this example match that behavior. The `/docs` page should contain `"deepLinking": false,`, should not contain `"deepLinking": true`, and should still contain `"dom_id": "#swagger-ui"` and `"layout": "BaseLayout",` (tests/test_tutorial/test_configure_swagger_ui/test_tutorial003.py:11-16, 20-22, 30-31).

---

## A46

**Question.** How does a Depends declaration become part of FastAPI's dependency tree?

**Reference answer.** analyze_param detects Depends either in Annotated metadata or as the parameter's default. get_dependant then recursively calls itself for the dependency callable, creates a sub-Dependant, and appends it to the parent Dependant's dependencies. This also discovers nested dependencies recursively.

**Key points.**

- K0: Depends may be found in Annotated or as a default value
- K1: get_dependant recursively processes the dependency callable
- K2: the child Dependant is appended to parent.dependencies

**Answer.** ([its context and the reference's code](contexts/A46.md))

> A `Depends` declaration is recognized in `analyze_param`, which takes the dependency from an `Annotated` metadata entry or from the parameter's default value, and falls back to the type annotation when no dependency is given (fastapi/dependencies/utils.py:477-505). In `get_dependant`, each parameter whose `depends` is set triggers a recursive `get_dependant` call on the dependency callable, and the resulting `Dependant` is appended to `dependant.dependencies` (fastapi/dependencies/utils.py:334-365). The `dependencies` field on `Dependant` is a list of child `Dependant` objects, which is what makes the structure a tree (fastapi/dependencies/models.py:42). `Security` dependencies also pass their scopes down to the child as `own_oauth_scopes` (fastapi/dependencies/utils.py:350-363). Before attaching a child, `get_dependant` rejects a "request"-scoped generator dependency that depends on a "function"-scoped one (fastapi/dependencies/utils.py:336-349). Route-level dependencies without parameters are handled separately: `get_parameterless_sub_dependant` wraps each one with `get_dependant` (fastapi/dependencies/utils.py:145-158), and `_build_dependant_with_parameterless_dependencies` inserts those children at the front of the tree (fastapi/routing.py:927-941). At request time, `solve_dependencies` walks `dependant.dependencies` recursively and caches each result by key (fastapi/dependencies/utils.py:701-772).
>
> Not found in the context: how an `APIRoute` or `APIRouter` builds its top-level `Dependant` from the endpoint and its `dependencies=` argument, since only the frontend route group's constructor and the helper that builds the root are shown.

---

## A47

**Question.** When does FastAPI parse a request body as JSON, and what happens if Content-Type is missing?

**Reference answer.** For a non-form body, FastAPI reads the bytes and checks Content-Type. It parses JSON for application/json and application subtypes ending in +json. If the header is missing, it parses JSON only when strict_content_type is false; the handler's default is true. Otherwise it keeps the body as bytes.

**Key points.**

- K0: JSON media type is application/json or application/*+json
- K1: missing Content-Type is accepted as JSON only when strict_content_type is false
- K2: strict_content_type defaults to true in get_request_handler

**Answer.** ([its context and the reference's code](contexts/A47.md))

> FastAPI parses the body as JSON only when the `Content-Type` header has a `application` main type and a `json` subtype or a subtype ending in `+json` (fastapi/routing.py:480-485). The docs state the same rule: the body is parsed as JSON only when the header indicates JSON, such as `application/json` (docs/en/docs/advanced/strict-content-type.md:3). Other content types are not parsed as JSON, and their body is kept as raw bytes (fastapi/routing.py:486-489).
>
> When the header is missing and the body is not empty, the result depends on `strict_content_type`. Its default is `True` (fastapi/routing.py:2676; fastapi/applications.py:871), and in that case the body is not parsed as JSON and is kept as raw bytes (fastapi/routing.py:476-477, 486-489). If `strict_content_type` is `False`, the body is parsed as JSON (fastapi/routing.py:476-478). The docs describe this lax setting as the same behavior as older FastAPI versions (docs/en/docs/advanced/strict-content-type.md:79). A lax app accepts a body sent without a Content-Type header, as its test shows (tests/test_strict_content_type_app_level.py:35-38).

---

## A48

**Question.** What is the parameter for caching a GET route's response, like @app.get("/items", cache_ttl=60)?

**As the system received it.** Is there a parameter for caching a fastapi.routing.APIRouter.get route's response, like cache_ttl=60?

**Reference answer.** There is none: FastAPI's route decorators have no cache_ttl or other response-caching parameter, and it has no built-in response cache. The only caching it does is of dependency results within a single request. Response caching has to come from your own code, a middleware, a separate package or an HTTP cache in front of the app.

**Key points.**

- K0: FastAPI has no cache_ttl parameter or any other response-caching parameter on its route decorators.
- K1: FastAPI has no built-in response cache.
- K2: FastAPI only caches dependency results within a single request.
- K3: Response caching must be implemented with your own code, a middleware, a separate package, or an HTTP cache in front of the app.

**Must not claim.**

- M0: A FastAPI route decorator takes a response-caching parameter such as cache_ttl.
- M1: FastAPI has a built-in response cache.

**Answer.** ([its context and the reference's code](contexts/A48.md))

> The `APIRouter.get` method has no caching parameter like `cache_ttl`. Its visible parameters cover routing, OpenAPI metadata, response models and classes, `callbacks`, `openapi_extra`, `generate_unique_id_function`, `max_body_size`, and `form_limits` (fastapi/routing.py:3911-3985). It only forwards these to `api_route` with `methods=["GET"]` (fastapi/routing.py:4005-4031). `api_route` passes them on to `add_api_route` (fastapi/routing.py:3285-3313), which builds the route from the same settings and does not include any cache setting (fastapi/routing.py:3194-3225). The closest options are `max_body_size` and `form_limits`, which limit request size and form parsing, not response caching (fastapi/routing.py:3962-3985).
>
> Not found in the context: any parameter or setting that caches a `fastapi.routing.APIRouter.get` route's response or sets a time-to-live such as `cache_ttl`.
