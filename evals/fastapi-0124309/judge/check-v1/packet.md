# Judge check: answers to grade (Stage 8.3)

Fill in `sheet.yaml` (its header has the rubric). Answers are in a shuffled order; two answers to the same question come from different runs. The key points are the judge's, taken from the reference answer and reviewed.

---

## A01 · explanation

**Question.** How does OAuth2PasswordBearer get the token out of a request, and what happens when there is none?

**Reference answer.** It reads the Authorization header, splits it into scheme and value, and returns the value when the scheme is "bearer", case-insensitively (fastapi/security/oauth2.py:536-544). When the header is missing or uses another scheme it raises a 401 "Not authenticated" error with a "WWW-Authenticate: Bearer" header (fastapi/security/oauth2.py:417-421), or returns None if it was created with auto_error=False (fastapi/security/oauth2.py:540-543).

**Key points.**

- K0 (essential): OAuth2PasswordBearer reads the Authorization header, splits it into scheme and value, and returns the value when the scheme is "bearer", compared case-insensitively.
- K1 (essential): When the Authorization header is missing or uses another scheme, it raises a 401 error with the detail "Not authenticated".
- K2 (supporting): The 401 error response includes a "WWW-Authenticate: Bearer" header.
- K3 (essential): When created with auto_error=False, it returns None instead of raising an error.

**Answer.**

> `OAuth2PasswordBearer.__call__` reads the `Authorization` header from the request (fastapi/security/oauth2.py:537). It passes the header to `get_authorization_scheme_param` (fastapi/security/oauth2.py:538). That helper returns empty strings if the header is missing or empty. Otherwise it splits on the first space into a scheme and a parameter, and strips the parameter (fastapi/security/utils.py:4-7). The parameter is the token, and it is returned when the scheme is `bearer`, compared case-insensitively (fastapi/security/oauth2.py:539; fastapi/security/oauth2.py:544).
>
> If the header is missing or its scheme is not `bearer`, the code branches on `self.auto_error` (fastapi/security/oauth2.py:539-543). The `auto_error` parameter defaults to `True` (fastapi/security/oauth2.py:507). With `auto_error` true, it raises the error from `make_not_authenticated_error` (fastapi/security/oauth2.py:540-541). That error is an `HTTPException` with status 401, detail "Not authenticated" and a `WWW-Authenticate: Bearer` header (fastapi/security/oauth2.py:417-421). A test confirms this for a request with no header (tests/test_security_oauth2.py:57-61).
>
> With `auto_error=False`, the dependency returns `None` instead of raising (fastapi/security/oauth2.py:542-543). The endpoint then handles the missing token itself. In the optional test app, the endpoint returns a "Create an account first" message with status 200 (tests/test_security_oauth2_password_bearer_optional.py:11-15; tests/test_security_oauth2_password_bearer_optional.py:21-24).

---

## A02 · lookup

**Question.** When a request is missing its API key and I'm using one of FastAPI's API key security classes, what status code, detail message and WWW-Authenticate header does the client get?

**Reference answer.** A 401 with the detail "Not authenticated" (fastapi/security/api_key.py:41-43) and the header "WWW-Authenticate: APIKey" (fastapi/security/api_key.py:44). The challenge is a custom value, because WWW-Authenticate is not standardized for API keys but HTTP requires a 401 to carry one (fastapi/security/api_key.py:33-39).

**Key points.**

- K0 (essential): The client receives a 401 status code when the API key is missing.
- K1 (essential): The response detail message is "Not authenticated".
- K2 (essential): The response includes the header "WWW-Authenticate: APIKey".
- K3 (supporting): The APIKey challenge value is custom because WWW-Authenticate is not standardized for API keys.
- K4 (supporting): HTTP requires a 401 response to carry a WWW-Authenticate header.

**Answer.**

> A request missing its API key gets HTTP status 401 with the detail "Not authenticated" and a `WWW-Authenticate: APIKey` header. The error is built in `make_not_authenticated_error` (fastapi/security/api_key.py:41-44), and the header is a custom `APIKey` challenge because the spec requires a `WWW-Authenticate` header on 401 responses (fastapi/security/api_key.py:33-39). The header, query, and cookie API key tests all assert this same response (tests/test_security_api_key_header.py:37-39; tests/test_security_api_key_query.py:37-39; tests/test_security_api_key_cookie.py:36-38).

**Faithfulness: grade each sentence.**

- **S0** (no citation of its own): A request missing its API key gets HTTP status 401 with the detail "Not authenticated" and a `WWW-Authenticate: APIKey` header.
- **S1** (c0, c1): The error is built in `make_not_authenticated_error` (fastapi/security/api_key.py:41-44), and the header is a custom `APIKey` challenge because the spec requires a `WWW-Authenticate` header on 401 responses (fastapi/security/api_key.py:33-39).
- **S2** (c2, c3, c4): The header, query, and cookie API key tests all assert this same response (tests/test_security_api_key_header.py:37-39; tests/test_security_api_key_query.py:37-39; tests/test_security_api_key_cookie.py:36-38).

Cited lines:

c0 <details><summary><code>fastapi/security/api_key.py:41-44</code></summary>

```
   41 |         return HTTPException(
   42 |             status_code=HTTP_401_UNAUTHORIZED,
   43 |             detail="Not authenticated",
   44 |             headers={"WWW-Authenticate": "APIKey"},
```
</details>
c1 <details><summary><code>fastapi/security/api_key.py:33-39</code></summary>

```
   33 |         The WWW-Authenticate header is not standardized for API Key authentication but
   34 |         the HTTP specification requires that an error of 401 "Unauthorized" must
   35 |         include a WWW-Authenticate header.
   36 | 
   37 |         Ref: https://datatracker.ietf.org/doc/html/rfc9110#name-401-unauthorized
   38 | 
   39 |         For this, this method sends a custom challenge `APIKey`.
```
</details>
c2 <details><summary><code>tests/test_security_api_key_header.py:37-39</code></summary>

```
   37 |     assert response.status_code == 401, response.text
   38 |     assert response.json() == {"detail": "Not authenticated"}
   39 |     assert response.headers["WWW-Authenticate"] == "APIKey"
```
</details>
c3 <details><summary><code>tests/test_security_api_key_query.py:37-39</code></summary>

```
   37 |     assert response.status_code == 401, response.text
   38 |     assert response.json() == {"detail": "Not authenticated"}
   39 |     assert response.headers["WWW-Authenticate"] == "APIKey"
```
</details>
c4 <details><summary><code>tests/test_security_api_key_cookie.py:36-38</code></summary>

```
   36 |     assert response.status_code == 401, response.text
   37 |     assert response.json() == {"detail": "Not authenticated"}
   38 |     assert response.headers["WWW-Authenticate"] == "APIKey"
```
</details>

---

## A03 · multi_hop

**Question.** After I enable FastAPI's built-in JWT authentication with app.enable_jwt(secret_key=...), which function verifies the token on each request, and where does it load the user?

**Reference answer.** FastAPI has no built-in JWT authentication and no enable_jwt method, so nothing verifies tokens or loads users for you. Its OAuth2PasswordBearer only reads the bearer token from the Authorization header. Decoding and checking the JWT, for example with PyJWT as in the docs' OAuth2 with JWT tutorial, and loading the user are done in your own dependency.

**Key points.**

- K0 (essential): FastAPI has no built-in JWT authentication and no enable_jwt method.
- K1 (essential): Nothing in FastAPI verifies tokens or loads users automatically on each request.
- K2 (supporting): OAuth2PasswordBearer only reads the bearer token from the Authorization header.
- K3 (essential): Decoding and checking the JWT, and loading the user, must be done in your own dependency.
- K4 (supporting): The docs' OAuth2 with JWT tutorial shows decoding the JWT with PyJWT.

**Answer.**

> The context shows no `app.enable_jwt(secret_key=...)` method, so FastAPI does not appear to have a built-in JWT switch like that. In the tutorial code, JWT handling is written by hand in the app's own `get_current_user` dependency.
>
> In the tutorial, `get_current_user` receives the token from the `oauth2_scheme` dependency (docs_src/security/tutorial004.py:93). It verifies the token with `jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])` (docs_src/security/tutorial004.py:100). It raises `credentials_exception` if the `sub` claim is missing or the token is invalid (docs_src/security/tutorial004.py:101-106).
>
> It loads the user by calling `get_user(fake_users_db, username=token_data.username)` and raises if no user is found (docs_src/security/tutorial004.py:107-109). `get_user` looks the name up in the `db` argument and builds a `UserInDB` (docs_src/security/tutorial005.py:81-84). In the example, that database is the in-memory `fake_users_db` dict (docs_src/security/tutorial004.py:18-26).
>
> The scopes variant does the same decode and user lookup, and also checks the token's scopes against `security_scopes` (docs_src/security/tutorial005.py:120-140).
>
> The token is extracted from the `Authorization: Bearer` header by `OAuth2PasswordBearer.__call__`, which returns the token string (fastapi/security/oauth2.py:536-544).
>
> Not found in the context: any `enable_jwt` method on `FastAPI` or any built-in JWT verification that takes a `secret_key`.

**Faithfulness: grade each sentence.**

- **S0** (no citation of its own): The context shows no `app.enable_jwt(secret_key=...)` method, so FastAPI does not appear to have a built-in JWT switch like that.
- **S1** (no citation of its own): In the tutorial code, JWT handling is written by hand in the app's own `get_current_user` dependency.
- **S2** (c0): In the tutorial, `get_current_user` receives the token from the `oauth2_scheme` dependency (docs_src/security/tutorial004.py:93).
- **S3** (c1): It verifies the token with `jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])` (docs_src/security/tutorial004.py:100).
- **S4** (c2): It raises `credentials_exception` if the `sub` claim is missing or the token is invalid (docs_src/security/tutorial004.py:101-106).
- **S5** (c3): It loads the user by calling `get_user(fake_users_db, username=token_data.username)` and raises if no user is found (docs_src/security/tutorial004.py:107-109).
- **S6** (c4): `get_user` looks the name up in the `db` argument and builds a `UserInDB` (docs_src/security/tutorial005.py:81-84).
- **S7** (c5): In the example, that database is the in-memory `fake_users_db` dict (docs_src/security/tutorial004.py:18-26).
- **S8** (c6): The scopes variant does the same decode and user lookup, and also checks the token's scopes against `security_scopes` (docs_src/security/tutorial005.py:120-140).
- **S9** (c7): The token is extracted from the `Authorization: Bearer` header by `OAuth2PasswordBearer.__call__`, which returns the token string (fastapi/security/oauth2.py:536-544).
- (not graded, states an absence) Not found in the context: any `enable_jwt` method on `FastAPI` or any built-in JWT verification that takes a `secret_key`.

Cited lines:

c0 <details><summary><code>docs_src/security/tutorial004.py:93</code></summary>

```
   93 | async def get_current_user(token: Annotated[str, Depends(oauth2_scheme)]):
```
</details>
c1 <details><summary><code>docs_src/security/tutorial004.py:100</code></summary>

```
  100 |         payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
```
</details>
c2 <details><summary><code>docs_src/security/tutorial004.py:101-106</code></summary>

```
  101 |         username = payload.get("sub")
  102 |         if username is None:
  103 |             raise credentials_exception
  104 |         token_data = TokenData(username=username)
  105 |     except InvalidTokenError:
  106 |         raise credentials_exception
```
</details>
c3 <details><summary><code>docs_src/security/tutorial004.py:107-109</code></summary>

```
  107 |     user = get_user(fake_users_db, username=token_data.username)
  108 |     if user is None:
  109 |         raise credentials_exception
```
</details>
c4 <details><summary><code>docs_src/security/tutorial005.py:81-84</code></summary>

```
   81 | def get_user(db, username: str):
   82 |     if username in db:
   83 |         user_dict = db[username]
   84 |         return UserInDB(**user_dict)
```
</details>
c5 <details><summary><code>docs_src/security/tutorial004.py:18-26</code></summary>

```
   18 | fake_users_db = {
   19 |     "johndoe": {
   20 |         "username": "johndoe",
   21 |         "full_name": "John Doe",
   22 |         "email": "johndoe@example.com",
   23 |         "hashed_password": "$argon2id$v=19$m=65536,t=3,p=4$wagCPXjifgvUFBzq4hqe3w$CYaIb8sB+wtD+Vu/P4uod1+Qof8h+1g7bbDlBID48Rc",
   24 |         "disabled": False,
   25 |     }
   26 | }
```
</details>
c6 <details><summary><code>docs_src/security/tutorial005.py:120-140</code></summary>

```
  120 |     try:
  121 |         payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
  122 |         username = payload.get("sub")
  123 |         if username is None:
  124 |             raise credentials_exception
  125 |         scope: str = payload.get("scope", "")
  126 |         token_scopes = scope.split(" ")
  127 |         token_data = TokenData(scopes=token_scopes, username=username)
  128 |     except (InvalidTokenError, ValidationError):
  129 |         raise credentials_exception
  130 |     user = get_user(fake_users_db, username=token_data.username)
  131 |     if user is None:
  132 |         raise credentials_exception
  133 |     for scope in security_scopes.scopes:
  134 |         if scope not in token_data.scopes:
  135 |             raise HTTPException(
  136 |                 status_code=status.HTTP_401_UNAUTHORIZED,
  137 |                 detail="Not enough permissions",
  138 |                 headers={"WWW-Authenticate": authenticate_value},
  139 |             )
  140 |     return user
```
</details>
c7 <details><summary><code>fastapi/security/oauth2.py:536-544</code></summary>

```
  536 |     async def __call__(self, request: HTTPConnection) -> str | None:
  537 |         authorization = request.headers.get("Authorization")
  538 |         scheme, param = get_authorization_scheme_param(authorization)
  539 |         if not authorization or scheme.lower() != "bearer":
  540 |             if self.auto_error:
  541 |                 raise self.make_not_authenticated_error()
  542 |             else:
  543 |                 return None
  544 |         return param
```
</details>

---

## A04 · multi_hop

**Question.** If I declare an endpoint parameter like `q: str | None = None` without Query(), how does FastAPI decide that it is a query parameter, and where does it read its value from the request?

**Reference answer.** analyze_param handles a parameter with no FastAPI marker by elimination: a Path if its name is in the path, a File for upload types, a Body if its type is not scalar, and otherwise a Query (fastapi/dependencies/utils.py:524-539). params.Query marks its location as ParamTypes.query (fastapi/params.py:233-234), and add_param_to_fields uses that location to put the field in the dependant's query_params (fastapi/dependencies/utils.py:612-618). On each request, solve_dependencies validates those fields against request.query_params with request_params_to_args (fastapi/dependencies/utils.py:776-779).

**Key points.**

- K0 (essential): A parameter with no FastAPI marker is classified by elimination: a path parameter if its name is in the path, a file for upload types, a body if its type is not scalar, and otherwise a query parameter.
- K1 (supporting): params.Query marks its location as ParamTypes.query.
- K2 (essential): add_param_to_fields uses that query location to put the field in the dependant's query_params.
- K3 (essential): On each request, solve_dependencies validates those fields against request.query_params with request_params_to_args.

**Answer.**

> FastAPI decides this in `analyze_param`. When a parameter has no `Annotated` FastAPI annotation, no `Depends`, and no `Query`/`Path`/`File` default, it falls through to the inference branch. A path parameter becomes `params.Path`, an uploaded file becomes `params.File`, and a parameter whose type is not scalar becomes `params.Body`. Otherwise it becomes `params.Query` (fastapi/dependencies/utils.py:525-539). For `str | None`, the scalar check at line 536 is what sends it to `params.Query`, though the context does not show how that check is implemented. The docs state the same rule: a singular type such as `str` or `int` is interpreted as a query parameter, and a Pydantic model is interpreted as a body (docs/en/docs/tutorial/body.md:150-152). The `= None` default only controls whether the parameter is required. It does not make it a query parameter (docs/en/docs/tutorial/query-params-str-validations.md:9; docs/en/docs/tutorial/query-params-str-validations.md:13). Once the inferred field is built, `analyze_param` sets its location to query when no location was given (fastapi/dependencies/utils.py:561-565). As for the value, the docs say query parameter values arrive as strings in the URL, so `?q=` sends an empty string (docs/en/docs/tutorial/query-params-str-validations.md:229).
>
> Not found in the context: the code that actually extracts the value from the request's query string at runtime, and the definition of the scalar check `field_annotation_is_scalar`.

**Faithfulness: grade each sentence.**

- **S0** (no citation of its own): FastAPI decides this in `analyze_param`.
- **S1** (no citation of its own): When a parameter has no `Annotated` FastAPI annotation, no `Depends`, and no `Query`/`Path`/`File` default, it falls through to the inference branch.
- **S2** (no citation of its own): A path parameter becomes `params.Path`, an uploaded file becomes `params.File`, and a parameter whose type is not scalar becomes `params.Body`.
- **S3** (c0): Otherwise it becomes `params.Query` (fastapi/dependencies/utils.py:525-539).
- **S4** (no citation of its own): For `str | None`, the scalar check at line 536 is what sends it to `params.Query`, though the context does not show how that check is implemented.
- **S5** (c1): The docs state the same rule: a singular type such as `str` or `int` is interpreted as a query parameter, and a Pydantic model is interpreted as a body (docs/en/docs/tutorial/body.md:150-152).
- **S6** (no citation of its own): The `= None` default only controls whether the parameter is required.
- **S7** (c2, c3): It does not make it a query parameter (docs/en/docs/tutorial/query-params-str-validations.md:9; docs/en/docs/tutorial/query-params-str-validations.md:13).
- **S8** (c4): Once the inferred field is built, `analyze_param` sets its location to query when no location was given (fastapi/dependencies/utils.py:561-565).
- **S9** (c5): As for the value, the docs say query parameter values arrive as strings in the URL, so `?q=` sends an empty string (docs/en/docs/tutorial/query-params-str-validations.md:229).
- (not graded, states an absence) Not found in the context: the code that actually extracts the value from the request's query string at runtime, and the definition of the scalar check `field_annotation_is_scalar`.

Cited lines:

c0 <details><summary><code>fastapi/dependencies/utils.py:525-539</code></summary>

```
  525 |     elif field_info is None and depends is None:
  526 |         default_value = value if value is not inspect.Signature.empty else RequiredParam
  527 |         if is_path_param:
  528 |             # We might check here that `default_value is RequiredParam`, but the fact is that the same
  529 |             # parameter might sometimes be a path parameter and sometimes not. See
  530 |             # `tests/test_infer_param_optionality.py` for an example.
  531 |             field_info = params.Path(annotation=use_annotation)
  532 |         elif is_uploadfile_or_nonable_uploadfile_annotation(
  533 |             type_annotation
  534 |         ) or is_uploadfile_sequence_annotation(type_annotation):
  535 |             field_info = params.File(annotation=use_annotation, default=default_value)
  536 |         elif not field_annotation_is_scalar(annotation=type_annotation):
  537 |             field_info = params.Body(annotation=use_annotation, default=default_value)
  538 |         else:
  539 |             field_info = params.Query(annotation=use_annotation, default=default_value)
```
</details>
c1 <details><summary><code>docs/en/docs/tutorial/body.md:150-152</code></summary>

```
  150 | * If the parameter is also declared in the **path**, it will be used as a path parameter.
  151 | * If the parameter is of a **singular type** (like `int`, `float`, `str`, `bool`, etc) it will be interpreted as a **query** parameter.
  152 | * If the parameter is declared to be of the type of a **Pydantic model**, it will be interpreted as a request **body**.
```
</details>
c2 <details><summary><code>docs/en/docs/tutorial/query-params-str-validations.md:9</code></summary>

```
    9 | The query parameter `q` is of type `str | None`, that means that it's of type `str` but could also be `None`, and indeed, the default value is `None`, so FastAPI will know it's not required.
```
</details>
c3 <details><summary><code>docs/en/docs/tutorial/query-params-str-validations.md:13</code></summary>

```
   13 | FastAPI will know that the value of `q` is not required because of the default value `= None`.
```
</details>
c4 <details><summary><code>fastapi/dependencies/utils.py:561-565</code></summary>

```
  561 |         elif (
  562 |             isinstance(field_info, params.Param)
  563 |             and getattr(field_info, "in_", None) is None
  564 |         ):
  565 |             field_info.in_ = params.ParamTypes.query
```
</details>
c5 <details><summary><code>docs/en/docs/tutorial/query-params-str-validations.md:229</code></summary>

```
  229 | Query parameter values arrive as strings and have no built-in representation of `None`. Sending `?q=None` or `?q=null` sends the strings `"None"` and `"null"`, respectively. Sending `?q=` sends an empty string, which fails the `min_length=3` validation in this example.
```
</details>

---

## A05 · lookup

**Question.** If my Server-Sent Events generator has nothing to send for a while, does FastAPI send anything to keep the connection alive, and how often?

**Reference answer.** Yes. It sends the SSE comment ": ping" whenever the generator has been idle for 15 seconds (fastapi/sse.py:236-241). The stream forwarder waits for the next item with that timeout and, when it expires, sends the keep-alive comment instead (fastapi/routing.py:653-657).

**Key points.**

- K0 (essential): Yes, FastAPI sends a keep-alive comment when the SSE generator is idle.
- K1 (essential): The keep-alive comment is ": ping".
- K2 (essential): The keep-alive is sent when the generator has been idle for 15 seconds.
- K3 (supporting): The stream forwarder waits for the next item with a 15-second timeout and sends the keep-alive comment when that timeout expires.

**Answer.**

> Yes. When the generator has nothing to send, FastAPI sends a keep-alive comment, `: ping`, to keep the connection open. The docs state it is sent every 15 seconds when there hasn't been any message (docs/en/docs/tutorial/server-sent-events.md:116). The interval is set by `_PING_INTERVAL = 15.0` (fastapi/sse.py:239-241), and the keep-alive comment is `b": ping\n\n"` (fastapi/sse.py:236-237). The loop waits on the next item with `anyio.fail_after(_PING_INTERVAL)`, and on timeout it sends `KEEPALIVE_COMMENT` (fastapi/routing.py:652-657).

---

## A06 · explanation

**Question.** I have routes /users/me and /users/{user_id}, and requests to /users/me end up in the /users/{user_id} endpoint. Why, and how do I fix it?

**Reference answer.** Path operations are evaluated in order, so if /users/{user_id} is declared first it also matches /users/me and treats "me" as the user_id (docs/en/docs/tutorial/path-params.md:119-123). Declare /users/me before /users/{user_id}. For the same reason a path operation cannot be redefined: the first one declared always wins (docs/en/docs/tutorial/path-params.md:125-129).

**Key points.**

- K0 (essential): Path operations are matched in the order they are declared, so an earlier /users/{user_id} route also matches /users/me.
- K1 (essential): The fix is to declare the /users/me path operation before /users/{user_id}.
- K2 (supporting): Because the first matching path operation always wins, a later duplicate path operation with the same path is never used.

**Answer.**

> Path operations are evaluated in order, and `/users/{user_id}` also matches `/users/me`, treating `"me"` as the value of `user_id` (docs/en/docs/tutorial/path-params.md:119; docs/en/docs/tutorial/path-params.md:123). So if the parameterized route is declared first, it handles the request.
>
> The fix is to declare `/users/me` before `/users/{user_id}` (docs/en/docs/tutorial/path-params.md:119). The tutorial example does this, with `read_user_me` on `/users/me` first and `read_user` on `/users/{user_id}` after it (docs_src/path_params/tutorial003.py:6-11). Its test shows `/users/me` returns the current-user response while `/users/alice` returns `alice` (tests/test_tutorial/test_path_params/test_tutorial003.py:13-14).
>
> The same rule applies with routers. In the bigger-applications example, `/users/me` is declared before `/users/{username}` in the same router (docs_src/bigger_applications/app/routers/users.py:11-16).
>
> The router loop picks the first route with a full match, and keeps a partial match only as a fallback (fastapi/routing.py:2921-2933). That is why declaration order decides which handler runs.
>
> Not found in the context: how Starlette's own path matching decides that `/users/{user_id}` fully matches `/users/me`, since only FastAPI's router loop and the documentation are shown.

**Faithfulness: grade each sentence.**

- **S0** (c0, c1): Path operations are evaluated in order, and `/users/{user_id}` also matches `/users/me`, treating `"me"` as the value of `user_id` (docs/en/docs/tutorial/path-params.md:119; docs/en/docs/tutorial/path-params.md:123).
- **S1** (no citation of its own): So if the parameterized route is declared first, it handles the request.
- **S2** (c0): The fix is to declare `/users/me` before `/users/{user_id}` (docs/en/docs/tutorial/path-params.md:119).
- **S3** (c2): The tutorial example does this, with `read_user_me` on `/users/me` first and `read_user` on `/users/{user_id}` after it (docs_src/path_params/tutorial003.py:6-11).
- **S4** (c3): Its test shows `/users/me` returns the current-user response while `/users/alice` returns `alice` (tests/test_tutorial/test_path_params/test_tutorial003.py:13-14).
- **S5** (no citation of its own): The same rule applies with routers.
- **S6** (c4): In the bigger-applications example, `/users/me` is declared before `/users/{username}` in the same router (docs_src/bigger_applications/app/routers/users.py:11-16).
- **S7** (c5): The router loop picks the first route with a full match, and keeps a partial match only as a fallback (fastapi/routing.py:2921-2933).
- **S8** (no citation of its own): That is why declaration order decides which handler runs.
- (not graded, states an absence) Not found in the context: how Starlette's own path matching decides that `/users/{user_id}` fully matches `/users/me`, since only FastAPI's router loop and the documentation are shown.

Cited lines:

c0 <details><summary><code>docs/en/docs/tutorial/path-params.md:119</code></summary>

```
  119 | Because *path operations* are evaluated in order, you need to make sure that the path for `/users/me` is declared before the one for `/users/{user_id}`:
```
</details>
c1 <details><summary><code>docs/en/docs/tutorial/path-params.md:123</code></summary>

```
  123 | Otherwise, the path for `/users/{user_id}` would match also for `/users/me`, "thinking" that it's receiving a parameter `user_id` with a value of `"me"`.
```
</details>
c2 <details><summary><code>docs_src/path_params/tutorial003.py:6-11</code></summary>

```
    6 | @app.get("/users/me")
    7 | async def read_user_me():
    8 |     return {"user_id": "the current user"}
    9 | 
   10 | 
   11 | @app.get("/users/{user_id}")
```
</details>
c3 <details><summary><code>tests/test_tutorial/test_path_params/test_tutorial003.py:13-14</code></summary>

```
   13 |         ("me", {"user_id": "the current user"}),
   14 |         ("alice", {"user_id": "alice"}),
```
</details>
c4 <details><summary><code>docs_src/bigger_applications/app/routers/users.py:11-16</code></summary>

```
   11 | @router.get("/users/me", tags=["users"])
   12 | async def read_user_me():
   13 |     return {"username": "fakecurrentuser"}
   14 | 
   15 | 
   16 | @router.get("/users/{username}", tags=["users"])
```
</details>
c5 <details><summary><code>fastapi/routing.py:2921-2933</code></summary>

```
 2921 |         for route in self.routes:
 2922 |             match, child_scope = route.matches(scope)
 2923 |             if match == Match.FULL:
 2924 |                 _update_scope(scope, child_scope)
 2925 |                 _route_selected(
 2926 |                     scope=scope,
 2927 |                     path=getattr(route, "path_format", None),
 2928 |                     mount=isinstance(route, routing.Mount),
 2929 |                 )
 2930 |                 await route.handle(scope, receive, send)
 2931 |                 return
 2932 |             if match == Match.PARTIAL and partial is None:
 2933 |                 partial = (route, child_scope)
```
</details>

---

## A07 · multi_hop

**Question.** If I add a route to an included router after /openapi.json has already been served once, will the schema show the new route? How does FastAPI know it has to rebuild the schema?

**Reference answer.** Yes. The /openapi.json endpoint calls app.openapi() on every request (fastapi/applications.py:1153-1155). openapi() keeps the schema it built, but builds it again with get_openapi when the router's routes version differs from the one it was built for (fastapi/applications.py:1129-1147). The routes version is the router's own counter plus, recursively, the counters of the routers included in it (fastapi/routing.py:2763-2774), and add_api_route bumps the counter of the router it adds the route to (fastapi/routing.py:3227-3228).

**Key points.**

- K0 (essential): Yes, a route added to an included router after /openapi.json was served once appears in the schema.
- K1 (essential): app.openapi() keeps the schema it built and rebuilds it with get_openapi only when the routes version differs from the version it was built for.
- K2 (essential): The routes version combines the router's own counter with the counters of the routers included in it, recursively.
- K3 (essential): add_api_route increments the counter of the router the route is added to.
- K4 (essential): The /openapi.json endpoint calls app.openapi() on every request.

**Answer.**

> Yes, the schema will show the new route. A test includes a router, fetches `/openapi.json`, then adds `/later` to that router and fetches again, and the second schema contains `/api/later` (tests/test_router_include_context.py:318-332).
>
> FastAPI knows it must rebuild because the cache is tied to a routes version. `FastAPI.openapi()` reads the router's current routes version and regenerates the schema if there is no cached schema or if the stored `_openapi_routes_version` differs (fastapi/applications.py:1129-1130). After regenerating, it stores the new version (fastapi/applications.py:1147).
>
> The version is a counter on each router, and `_mark_routes_changed` increments it (fastapi/routing.py:2760-2761). Adding a route through `add_route` calls it (fastapi/routing.py:2794-2809).
>
> `_get_routes_version` sums the router's own version with the versions of the original routers behind every `_IncludedRouter` in its routes, so a change in an included router changes the app's total (fastapi/routing.py:2763-2774). It tracks visited routers to avoid revisiting them (fastapi/routing.py:2764-2769).
>
> The context shows `add_route` calling `_mark_routes_changed` explicitly. It does not show the path operation decorators doing so, though the test above shows the decorator case working.
>
> The docs also say routes added later to a router are visible through earlier inclusions (docs/en/docs/tutorial/bigger-applications.md:536). They advise against mutating `router.routes` directly (docs/en/docs/tutorial/bigger-applications.md:540-542).

---

## A08 · multi_hop

**Question.** If I declare an endpoint parameter like `q: str | None = None` without Query(), how does FastAPI decide that it is a query parameter, and where does it read its value from the request?

**Reference answer.** analyze_param handles a parameter with no FastAPI marker by elimination: a Path if its name is in the path, a File for upload types, a Body if its type is not scalar, and otherwise a Query (fastapi/dependencies/utils.py:524-539). params.Query marks its location as ParamTypes.query (fastapi/params.py:233-234), and add_param_to_fields uses that location to put the field in the dependant's query_params (fastapi/dependencies/utils.py:612-618). On each request, solve_dependencies validates those fields against request.query_params with request_params_to_args (fastapi/dependencies/utils.py:776-779).

**Key points.**

- K0 (essential): A parameter with no FastAPI marker is classified by elimination: a path parameter if its name is in the path, a file for upload types, a body if its type is not scalar, and otherwise a query parameter.
- K1 (supporting): params.Query marks its location as ParamTypes.query.
- K2 (essential): add_param_to_fields uses that query location to put the field in the dependant's query_params.
- K3 (essential): On each request, solve_dependencies validates those fields against request.query_params with request_params_to_args.

**Answer.**

> FastAPI decides this in `analyze_param`. With no `Annotated` metadata and no `Depends` or `FieldInfo` default, `field_info` and `depends` are both `None` (fastapi/dependencies/utils.py:525). The default value `None` becomes `default_value` (fastapi/dependencies/utils.py:526). The parameter is not a path parameter unless its name appears in the path (fastapi/dependencies/utils.py:421; fastapi/dependencies/utils.py:527-531). It is not an upload type (fastapi/dependencies/utils.py:532-535). If `field_annotation_is_scalar` is true for the annotation, `params.Query` is created with that default (fastapi/dependencies/utils.py:536-539). A non-scalar type would become `params.Body` instead (fastapi/dependencies/utils.py:536-537). The docs state the same rule: singular types like `int` or `str` are interpreted as query parameters, and a default of `= None` makes the parameter not required (docs/en/docs/tutorial/body.md:150-158).
>
> The `Query` field is then given `in_ = query` if it has none (fastapi/dependencies/utils.py:561-565). A model field is built with the alias set to the parameter name (fastapi/dependencies/utils.py:586-597).
>
> At request time, `solve_dependencies` calls `request_params_to_args` on `dependant.query_params` with `request.query_params` (fastapi/dependencies/utils.py:776-779). For each field, that function finds the alias in the received params and reads the value with `_get_multidict_value` (fastapi/dependencies/utils.py:988-992). It validates the value with the error location `(field_info.in_.value, alias)` (fastapi/dependencies/utils.py:997-1000). Valid values are stored under the field name and merged into the endpoint's arguments (fastapi/dependencies/utils.py:1004; fastapi/dependencies/utils.py:789).
>
> Not found in the context: how a parameter ends up in `dependant.query_params` (the body of `add_param_to_fields`) and the internals of `_get_multidict_value` and `field_annotation_is_scalar`.

---

## A09 · lookup

**Question.** Can I make FastAPI generate an OpenAPI 3.0 schema instead of 3.1?

**Reference answer.** No. FastAPI always generates OpenAPI 3.1.0, and openapi_version, which defaults to "3.1.0", only sets the version string written into the schema (fastapi/applications.py:917-923, fastapi/applications.py:947). You can set app.openapi_version = "3.0.2" to get past tools that reject 3.1.0; this is a hack that may work only if you avoid features added in 3.1.0, which is why it is an attribute and not a FastAPI() parameter (fastapi/applications.py:924-943).

**Key points.**

- K0 (essential): FastAPI always generates OpenAPI 3.1.0, so the answer is no.
- K1 (essential): The openapi_version setting, which defaults to "3.1.0", only changes the version string written into the schema.
- K2 (supporting): Setting app.openapi_version to "3.0.2" can get past tools that reject 3.1.0.
- K3 (supporting): This workaround is a hack that may only work if the app avoids features added in OpenAPI 3.1.0.
- K4 (supporting): openapi_version is an attribute rather than a FastAPI() parameter for this reason.

**Answer.**

> Yes, but only as a label override, not a supported option. The `FastAPI` class has an `openapi_version` attribute that defaults to `"3.1.0"` (fastapi/applications.py:917-947). Its docs say FastAPI will generate 3.1.0 and output that, and that overriding it is a hack for tools that don't recognize 3.1.0 (fastapi/applications.py:917-934). The docs show the override as `app.openapi_version = "3.0.2"` after creating the app (fastapi/applications.py:936-944). The docs also say it is not a constructor parameter, so it is set on the instance (fastapi/applications.py:932-934). When the schema is built, `FastAPI.openapi` passes this attribute to `get_openapi` (fastapi/applications.py:1134), which writes it into the output's `openapi` field (fastapi/openapi/utils.py:581, 605). The docs also warn that this only works if you avoid features added in OpenAPI 3.1.0 (fastapi/applications.py:928-930).
>
> Not found in the context: whether FastAPI converts the schema body itself to 3.0 rules, or offers any built-in 3.0 generation mode, since the context only shows the version string being changed.

---

## A10 · structural

**Question.** Which of APIRouter's HTTP-method decorators simply delegate to its api_route method?

**Reference answer.** All eight do: each returns self.api_route(...) with its own HTTP method in methods. get (fastapi/routing.py:4005-4016), put (fastapi/routing.py:4413-4424), post (fastapi/routing.py:4821-4832), delete (fastapi/routing.py:5224-5235), options (fastapi/routing.py:5627-5638), head (fastapi/routing.py:6035-6046), patch (fastapi/routing.py:6443-6454) and trace (fastapi/routing.py:6851-6862).

**Key points.**

- K0 (essential): All eight HTTP-method decorators of APIRouter delegate to its api_route method.
- K1 (essential): Each of these decorators returns self.api_route(...) with its own HTTP method passed in the methods argument.
- K2 (essential): The eight decorators are get, put, post, delete, options, head, patch and trace.

**Answer.**

> All eight HTTP-method decorators shown in the context delegate to `api_route`: `get`, `put`, `post`, `delete`, `options`, `head`, `patch` and `trace`.
>
> Each one ends with `return self.api_route(...)`, passing a fixed `methods` list for its verb. The line ranges below are the delegating call sites:
>
> - `get` passes `methods=["GET"]` (fastapi/routing.py:4005-4016).
> - `put` passes `methods=["PUT"]` (fastapi/routing.py:4413-4424).
> - `post` passes `methods=["POST"]` (fastapi/routing.py:4821-4832).
> - `delete` passes `methods=["DELETE"]` (fastapi/routing.py:5224-5235).
> - `options` passes `methods=["OPTIONS"]` (fastapi/routing.py:5627-5638).
> - `head` passes `methods=["HEAD"]` (fastapi/routing.py:6035-6046).
> - `patch` passes `methods=["PATCH"]` (fastapi/routing.py:6443-6454).
> - `trace` passes `methods=["TRACE"]` (fastapi/routing.py:6851-6862).
>
> These are pure forwards. Each one hands over the same set of parameters, including `max_body_size` and `form_limits`, and adds no logic of its own (fastapi/routing.py:5224-5251).
>
> `api_route` itself returns a decorator that calls `self.add_api_route` (fastapi/routing.py:3284-3313).
>
> The test suite parametrizes over these eight methods plus `api_route` and `add_api_route`, which fits the shared forwarding (tests/test_request_body_limits.py:103-141).
>
> Not found in the context: whether `APIRouter` defines any other HTTP-method decorator beyond these eight, since the class skeleton shown only lists `get`, `put` and `post` explicitly (fastapi/routing.py:2413-4849).

**Faithfulness: grade each sentence.**

- **S0** (no citation of its own): All eight HTTP-method decorators shown in the context delegate to `api_route`: `get`, `put`, `post`, `delete`, `options`, `head`, `patch` and `trace`.
- **S1** (no citation of its own): Each one ends with `return self.api_route(...)`, passing a fixed `methods` list for its verb.
- **S2** (c0): The line ranges below are the delegating call sites: - `get` passes `methods=["GET"]` (fastapi/routing.py:4005-4016).
- **S3** (c1): - `put` passes `methods=["PUT"]` (fastapi/routing.py:4413-4424).
- **S4** (c2): - `post` passes `methods=["POST"]` (fastapi/routing.py:4821-4832).
- **S5** (c3): - `delete` passes `methods=["DELETE"]` (fastapi/routing.py:5224-5235).
- **S6** (c4): - `options` passes `methods=["OPTIONS"]` (fastapi/routing.py:5627-5638).
- **S7** (c5): - `head` passes `methods=["HEAD"]` (fastapi/routing.py:6035-6046).
- **S8** (c6): - `patch` passes `methods=["PATCH"]` (fastapi/routing.py:6443-6454).
- **S9** (c7): - `trace` passes `methods=["TRACE"]` (fastapi/routing.py:6851-6862).
- **S10** (no citation of its own): These are pure forwards.
- **S11** (c8): Each one hands over the same set of parameters, including `max_body_size` and `form_limits`, and adds no logic of its own (fastapi/routing.py:5224-5251).
- **S12** (c9): `api_route` itself returns a decorator that calls `self.add_api_route` (fastapi/routing.py:3284-3313).
- **S13** (c10): The test suite parametrizes over these eight methods plus `api_route` and `add_api_route`, which fits the shared forwarding (tests/test_request_body_limits.py:103-141).
- (not graded, states an absence) Not found in the context: whether `APIRouter` defines any other HTTP-method decorator beyond these eight, since the class skeleton shown only lists `get`, `put` and `post` explicitly (fastapi/routing.py:2413-4849).

Cited lines:

c0 <details><summary><code>fastapi/routing.py:4005-4016</code></summary>

```
 4005 |         return self.api_route(
 4006 |             path=path,
 4007 |             response_model=response_model,
 4008 |             status_code=status_code,
 4009 |             tags=tags,
 4010 |             dependencies=dependencies,
 4011 |             summary=summary,
 4012 |             description=description,
 4013 |             response_description=response_description,
 4014 |             responses=responses,
 4015 |             deprecated=deprecated,
 4016 |             methods=["GET"],
```
</details>
c1 <details><summary><code>fastapi/routing.py:4413-4424</code></summary>

```
 4413 |         return self.api_route(
 4414 |             path=path,
 4415 |             response_model=response_model,
 4416 |             status_code=status_code,
 4417 |             tags=tags,
 4418 |             dependencies=dependencies,
 4419 |             summary=summary,
 4420 |             description=description,
 4421 |             response_description=response_description,
 4422 |             responses=responses,
 4423 |             deprecated=deprecated,
 4424 |             methods=["PUT"],
```
</details>
c2 <details><summary><code>fastapi/routing.py:4821-4832</code></summary>

```
 4821 |         return self.api_route(
 4822 |             path=path,
 4823 |             response_model=response_model,
 4824 |             status_code=status_code,
 4825 |             tags=tags,
 4826 |             dependencies=dependencies,
 4827 |             summary=summary,
 4828 |             description=description,
 4829 |             response_description=response_description,
 4830 |             responses=responses,
 4831 |             deprecated=deprecated,
 4832 |             methods=["POST"],
```
</details>
c3 <details><summary><code>fastapi/routing.py:5224-5235</code></summary>

```
 5224 |         return self.api_route(
 5225 |             path=path,
 5226 |             response_model=response_model,
 5227 |             status_code=status_code,
 5228 |             tags=tags,
 5229 |             dependencies=dependencies,
 5230 |             summary=summary,
 5231 |             description=description,
 5232 |             response_description=response_description,
 5233 |             responses=responses,
 5234 |             deprecated=deprecated,
 5235 |             methods=["DELETE"],
```
</details>
c4 <details><summary><code>fastapi/routing.py:5627-5638</code></summary>

```
 5627 |         return self.api_route(
 5628 |             path=path,
 5629 |             response_model=response_model,
 5630 |             status_code=status_code,
 5631 |             tags=tags,
 5632 |             dependencies=dependencies,
 5633 |             summary=summary,
 5634 |             description=description,
 5635 |             response_description=response_description,
 5636 |             responses=responses,
 5637 |             deprecated=deprecated,
 5638 |             methods=["OPTIONS"],
```
</details>
c5 <details><summary><code>fastapi/routing.py:6035-6046</code></summary>

```
 6035 |         return self.api_route(
 6036 |             path=path,
 6037 |             response_model=response_model,
 6038 |             status_code=status_code,
 6039 |             tags=tags,
 6040 |             dependencies=dependencies,
 6041 |             summary=summary,
 6042 |             description=description,
 6043 |             response_description=response_description,
 6044 |             responses=responses,
 6045 |             deprecated=deprecated,
 6046 |             methods=["HEAD"],
```
</details>
c6 <details><summary><code>fastapi/routing.py:6443-6454</code></summary>

```
 6443 |         return self.api_route(
 6444 |             path=path,
 6445 |             response_model=response_model,
 6446 |             status_code=status_code,
 6447 |             tags=tags,
 6448 |             dependencies=dependencies,
 6449 |             summary=summary,
 6450 |             description=description,
 6451 |             response_description=response_description,
 6452 |             responses=responses,
 6453 |             deprecated=deprecated,
 6454 |             methods=["PATCH"],
```
</details>
c7 <details><summary><code>fastapi/routing.py:6851-6862</code></summary>

```
 6851 |         return self.api_route(
 6852 |             path=path,
 6853 |             response_model=response_model,
 6854 |             status_code=status_code,
 6855 |             tags=tags,
 6856 |             dependencies=dependencies,
 6857 |             summary=summary,
 6858 |             description=description,
 6859 |             response_description=response_description,
 6860 |             responses=responses,
 6861 |             deprecated=deprecated,
 6862 |             methods=["TRACE"],
```
</details>
c8 <details><summary><code>fastapi/routing.py:5224-5251</code></summary>

```
 5224 |         return self.api_route(
 5225 |             path=path,
 5226 |             response_model=response_model,
 5227 |             status_code=status_code,
 5228 |             tags=tags,
 5229 |             dependencies=dependencies,
 5230 |             summary=summary,
 5231 |             description=description,
 5232 |             response_description=response_description,
 5233 |             responses=responses,
 5234 |             deprecated=deprecated,
 5235 |             methods=["DELETE"],
 5236 |             operation_id=operation_id,
 5237 |             response_model_include=response_model_include,
 5238 |             response_model_exclude=response_model_exclude,
 5239 |             response_model_by_alias=response_model_by_alias,
 5240 |             response_model_exclude_unset=response_model_exclude_unset,
 5241 |             response_model_exclude_defaults=response_model_exclude_defaults,
 5242 |             response_model_exclude_none=response_model_exclude_none,
 5243 |             include_in_schema=include_in_schema,
 5244 |             response_class=response_class,
 5245 |             name=name,
 5246 |             callbacks=callbacks,
 5247 |             openapi_extra=openapi_extra,
 5248 |             generate_unique_id_function=generate_unique_id_function,
 5249 |             max_body_size=max_body_size,
 5250 |             form_limits=form_limits,
 5251 |         )
```
</details>
c9 <details><summary><code>fastapi/routing.py:3284-3313</code></summary>

```
 3284 |         def decorator(func: DecoratedCallable) -> DecoratedCallable:
 3285 |             self.add_api_route(
 3286 |                 path,
 3287 |                 func,
 3288 |                 response_model=response_model,
 3289 |                 status_code=status_code,
 3290 |                 tags=tags,
 3291 |                 dependencies=dependencies,
 3292 |                 summary=summary,
 3293 |                 description=description,
 3294 |                 response_description=response_description,
 3295 |                 responses=responses,
 3296 |                 deprecated=deprecated,
 3297 |                 methods=methods,
 3298 |                 operation_id=operation_id,
 3299 |                 response_model_include=response_model_include,
 3300 |                 response_model_exclude=response_model_exclude,
 3301 |                 response_model_by_alias=response_model_by_alias,
 3302 |                 response_model_exclude_unset=response_model_exclude_unset,
 3303 |                 response_model_exclude_defaults=response_model_exclude_defaults,
 3304 |                 response_model_exclude_none=response_model_exclude_none,
 3305 |                 include_in_schema=include_in_schema,
 3306 |                 response_class=response_class,
 3307 |                 name=name,
 3308 |                 callbacks=callbacks,
 3309 |                 openapi_extra=openapi_extra,
 3310 |                 generate_unique_id_function=generate_unique_id_function,
 3311 |                 max_body_size=max_body_size,
 3312 |                 form_limits=form_limits,
 3313 |             )
```
</details>
c10 <details><summary><code>tests/test_request_body_limits.py:103-141</code></summary>

```
  103 | @pytest.mark.parametrize("owner", ["app", "router"])
  104 | @pytest.mark.parametrize(
  105 |     "method",
  106 |     [
  107 |         "get",
  108 |         "put",
  109 |         "post",
  110 |         "delete",
  111 |         "options",
  112 |         "head",
  113 |         "patch",
  114 |         "trace",
  115 |         "api_route",
  116 |         "add_api_route",
  117 |     ],
  118 | )
  119 | async def test_operation_methods_forward_limits(owner, method):
  120 |     app = FastAPI(max_body_size=1)
  121 |     router = APIRouter()
  122 |     target = app if owner == "app" else router
  123 |     limits: _FormLimits = {"max_fields": 1}
  124 |     if method == "add_api_route":
  125 |         target.add_api_route(
  126 |             "/", echo, methods=["POST"], max_body_size=5, form_limits=limits
  127 |         )
  128 |     elif method == "api_route":
  129 |         target.api_route("/", methods=["POST"], max_body_size=5, form_limits=limits)(
  130 |             echo
  131 |         )
  132 |     else:
  133 |         getattr(target, method)("/", max_body_size=5, form_limits=limits)(echo)
  134 |     route = target.routes[-1]
  135 |     assert isinstance(route, APIRoute)
  136 |     assert route.form_limits == limits
  137 |     if owner == "router":
  138 |         app.include_router(router)
  139 |     http_method = "POST" if method in {"api_route", "add_api_route"} else method.upper()
  140 |     assert (await request(app, [b"12345"], method=http_method)).status_code == 200
  141 |     assert (await request(app, [b"123456"], method=http_method)).status_code == 413
```
</details>

---

## A11 · multi_hop

**Question.** After I enable FastAPI's built-in JWT authentication with app.enable_jwt(secret_key=...), which function verifies the token on each request, and where does it load the user?

**Reference answer.** FastAPI has no built-in JWT authentication and no enable_jwt method, so nothing verifies tokens or loads users for you. Its OAuth2PasswordBearer only reads the bearer token from the Authorization header. Decoding and checking the JWT, for example with PyJWT as in the docs' OAuth2 with JWT tutorial, and loading the user are done in your own dependency.

**Key points.**

- K0 (essential): FastAPI has no built-in JWT authentication and no enable_jwt method.
- K1 (essential): Nothing in FastAPI verifies tokens or loads users automatically on each request.
- K2 (supporting): OAuth2PasswordBearer only reads the bearer token from the Authorization header.
- K3 (essential): Decoding and checking the JWT, and loading the user, must be done in your own dependency.
- K4 (supporting): The docs' OAuth2 with JWT tutorial shows decoding the JWT with PyJWT.

**Answer.**

> The context does not show an `app.enable_jwt(...)` method, so it does not confirm that FastAPI provides one. The security examples instead write the token check by hand. In `docs_src/security/tutorial005.py`, `get_current_user` calls `jwt.decode` with the secret key and algorithm (docs_src/security/tutorial005.py:120-122), then reads the username from the `sub` claim (docs_src/security/tutorial005.py:122). It loads the user with `get_user(fake_users_db, username=...)` (docs_src/security/tutorial005.py:130), and that helper returns a `UserInDB` built from the fake database (docs_src/security/tutorial005.py:81-84). The tutorial004 version follows the same pattern (docs_src/security/tutorial004.py:100-107).
>
> Not found in the context: any built-in `enable_jwt` method in FastAPI, or any library code that verifies tokens and loads users automatically once it is enabled.

---

## A12 · multi_hop

**Question.** If I add a route to an included router after /openapi.json has already been served once, will the schema show the new route? How does FastAPI know it has to rebuild the schema?

**Reference answer.** Yes. The /openapi.json endpoint calls app.openapi() on every request (fastapi/applications.py:1153-1155). openapi() keeps the schema it built, but builds it again with get_openapi when the router's routes version differs from the one it was built for (fastapi/applications.py:1129-1147). The routes version is the router's own counter plus, recursively, the counters of the routers included in it (fastapi/routing.py:2763-2774), and add_api_route bumps the counter of the router it adds the route to (fastapi/routing.py:3227-3228).

**Key points.**

- K0 (essential): Yes, a route added to an included router after /openapi.json was served once appears in the schema.
- K1 (essential): app.openapi() keeps the schema it built and rebuilds it with get_openapi only when the routes version differs from the version it was built for.
- K2 (essential): The routes version combines the router's own counter with the counters of the routers included in it, recursively.
- K3 (essential): add_api_route increments the counter of the router the route is added to.
- K4 (essential): The /openapi.json endpoint calls app.openapi() on every request.

**Answer.**

> Yes. A test adds a route to an included router after `/openapi.json` has been fetched once, and the second fetch includes `/api/later` (tests/test_router_include_context.py:324-332). The docs say the same: routers included in an app see path operations added to them later (docs/en/docs/tutorial/bigger-applications.md:534-536; docs/en/docs/release-notes.md:1043).
>
> FastAPI decides whether to rebuild by comparing a version number. `FastAPI.openapi` gets `routes_version` from `self.router._get_routes_version()` and regenerates the schema only when there is no cached schema or the stored `_openapi_routes_version` differs (fastapi/applications.py:1129-1130). It then stores the new version alongside the new schema (fastapi/applications.py:1147-1148). `_get_routes_version` starts with the router's own `_routes_version` and adds the versions of every included router it finds, so a change in a nested router changes the total (fastapi/routing.py:2763-2774). `APIRouter.add_route` calls `_mark_routes_changed()` after registering the route (fastapi/routing.py:2802-2809). The same version check is used for the cached effective route list in included routers (fastapi/routing.py:1732-1755).
>
> Not found in the context: the body of `_mark_routes_changed` and how the `@router.get` decorator path increments the version, so I cannot confirm exactly how that increment works.

**Faithfulness: grade each sentence.**

- **S0** (c0): Yes. A test adds a route to an included router after `/openapi.json` has been fetched once, and the second fetch includes `/api/later` (tests/test_router_include_context.py:324-332).
- **S1** (c1, c2): The docs say the same: routers included in an app see path operations added to them later (docs/en/docs/tutorial/bigger-applications.md:534-536; docs/en/docs/release-notes.md:1043).
- **S2** (no citation of its own): FastAPI decides whether to rebuild by comparing a version number.
- **S3** (c3): `FastAPI.openapi` gets `routes_version` from `self.router._get_routes_version()` and regenerates the schema only when there is no cached schema or the stored `_openapi_routes_version` differs (fastapi/applications.py:1129-1130).
- **S4** (c4): It then stores the new version alongside the new schema (fastapi/applications.py:1147-1148).
- **S5** (c5): `_get_routes_version` starts with the router's own `_routes_version` and adds the versions of every included router it finds, so a change in a nested router changes the total (fastapi/routing.py:2763-2774).
- **S6** (c6): `APIRouter.add_route` calls `_mark_routes_changed()` after registering the route (fastapi/routing.py:2802-2809).
- **S7** (c7): The same version check is used for the cached effective route list in included routers (fastapi/routing.py:1732-1755).
- (not graded, states an absence) Not found in the context: the body of `_mark_routes_changed` and how the `@router.get` decorator path increments the version, so I cannot confirm exactly how that increment works.

Cited lines:

c0 <details><summary><code>tests/test_router_include_context.py:324-332</code></summary>

```
  324 |     first_schema = client.get("/openapi.json").json()
  325 |     assert "/api/later" not in first_schema["paths"]
  326 | 
  327 |     @router.get("/later")
  328 |     def read_later():  # pragma: no cover
  329 |         return {"later": True}
  330 | 
  331 |     second_schema = client.get("/openapi.json").json()
  332 |     assert "/api/later" in second_schema["paths"]
```
</details>
c1 <details><summary><code>docs/en/docs/tutorial/bigger-applications.md:534-536</code></summary>

```
  534 | You can do this before or after including `router` in the `FastAPI` app. FastAPI will still include the *path operations* from `other_router` in routing and OpenAPI.
  535 | 
  536 | The same applies to *path operations* added later to the routers. They will be visible through the earlier inclusion too.
```
</details>
c2 <details><summary><code>docs/en/docs/release-notes.md:1043</code></summary>

```
 1043 | * Adding routes (path operations) after a router is included now works, they are reflected as they are not copied.
```
</details>
c3 <details><summary><code>fastapi/applications.py:1129-1130</code></summary>

```
 1129 |         routes_version = self.router._get_routes_version()
 1130 |         if not self.openapi_schema or self._openapi_routes_version != routes_version:
```
</details>
c4 <details><summary><code>fastapi/applications.py:1147-1148</code></summary>

```
 1147 |             self._openapi_routes_version = routes_version
 1148 |         return self.openapi_schema
```
</details>
c5 <details><summary><code>fastapi/routing.py:2763-2774</code></summary>

```
 2763 |     def _get_routes_version(self, seen: set[int] | None = None) -> int:
 2764 |         if seen is None:
 2765 |             seen = set()
 2766 |         router_id = id(self)
 2767 |         if router_id in seen:
 2768 |             return self._routes_version
 2769 |         seen.add(router_id)
 2770 |         version = self._routes_version
 2771 |         for route in self.routes:
 2772 |             if isinstance(route, _IncludedRouter):
 2773 |                 version += route.original_router._get_routes_version(seen)
 2774 |         return version
```
</details>
c6 <details><summary><code>fastapi/routing.py:2802-2809</code></summary>

```
 2802 |         super().add_route(
 2803 |             path,
 2804 |             endpoint,
 2805 |             methods=methods,
 2806 |             name=name,
 2807 |             include_in_schema=include_in_schema,
 2808 |         )
 2809 |         self._mark_routes_changed()
```
</details>
c7 <details><summary><code>fastapi/routing.py:1732-1755</code></summary>

```
 1732 |     def effective_candidates(self) -> list["_EffectiveRouteContext | _IncludedRouter"]:
 1733 |         routes_version = self.original_router._get_routes_version()
 1734 |         if routes_version == self._effective_candidates_version:
 1735 |             return self._effective_candidates
 1736 |         with self._effective_routes_lock:
 1737 |             routes_version = self.original_router._get_routes_version()
 1738 |             if routes_version == self._effective_candidates_version:
 1739 |                 return self._effective_candidates
 1740 |             effective_candidates: list[_EffectiveRouteContext | _IncludedRouter] = []
 1741 |             for route in self.original_router.routes:
 1742 |                 if isinstance(route, _IncludedRouter):
 1743 |                     child_context = self.include_context.combine(route.include_context)
 1744 |                     child_branch = _IncludedRouter(
 1745 |                         original_router=route.original_router,
 1746 |                         include_context=child_context,
 1747 |                     )
 1748 |                     effective_candidates.append(child_branch)
 1749 |                     continue
 1750 |                 route_context = self._build_effective_context(route)
 1751 |                 if route_context is not None:
 1752 |                     effective_candidates.append(route_context)
 1753 |             self._effective_candidates = effective_candidates
 1754 |             self._effective_candidates_version = routes_version
 1755 |             return effective_candidates
```
</details>

---

## A13 · structural

**Question.** In the OAuth2 scopes tutorial example, which functions declare the scopes they require with Security, and which scopes do they ask for?

**Reference answer.** Two. get_current_active_user depends on get_current_user through Security with the scope "me" (docs_src/security/tutorial005.py:143-144). The path operation read_own_items depends on get_current_active_user through Security with the scope "items", so a request to it needs both scopes (docs_src/security/tutorial005.py:173-175).

**Key points.**

- K0 (essential): Two functions declare required scopes with Security: get_current_active_user and the path operation read_own_items.
- K1 (essential): get_current_active_user depends on get_current_user through Security with the scope "me".
- K2 (essential): read_own_items depends on get_current_active_user through Security with the scope "items".
- K3 (supporting): A request to read_own_items therefore needs both the "me" and "items" scopes.

**Answer.**

> In the tutorial example, two functions declare required scopes with `Security`.
>
> The dependency function `get_current_active_user` declares a sub-dependency on `get_current_user` and requires the scope `me` (docs/en/docs/advanced/security/oauth2-scopes.md:115-117).
>
> The path operation `read_own_items` declares `Security(get_current_active_user, scopes=["items"])`, so it asks for the scope `items` (docs_src/security/tutorial005.py:173-174; docs/en/docs/advanced/security/oauth2-scopes.md:105-113).
>
> `get_current_user` itself requires no scopes. It only receives `security_scopes` and depends on `oauth2_scheme` (docs/en/docs/advanced/security/oauth2-scopes.md:209-212). The scopes `me` and `items` are the ones declared on `oauth2_scheme` (docs_src/security/tutorial005.py:65-68).
>
> The path operations `read_users_me` and `read_system_status` use plain `Depends`. As a result, `read_users_me` ends up with only `me`, and `read_system_status` with none (docs_src/security/tutorial005.py:166-167, 180-181; docs/en/docs/advanced/security/oauth2-scopes.md:215-216).

**Faithfulness: grade each sentence.**

- **S0** (no citation of its own): In the tutorial example, two functions declare required scopes with `Security`.
- **S1** (c0): The dependency function `get_current_active_user` declares a sub-dependency on `get_current_user` and requires the scope `me` (docs/en/docs/advanced/security/oauth2-scopes.md:115-117).
- **S2** (c1, c2): The path operation `read_own_items` declares `Security(get_current_active_user, scopes=["items"])`, so it asks for the scope `items` (docs_src/security/tutorial005.py:173-174; docs/en/docs/advanced/security/oauth2-scopes.md:105-113).
- **S3** (no citation of its own): `get_current_user` itself requires no scopes.
- **S4** (c3): It only receives `security_scopes` and depends on `oauth2_scheme` (docs/en/docs/advanced/security/oauth2-scopes.md:209-212).
- **S5** (c4): The scopes `me` and `items` are the ones declared on `oauth2_scheme` (docs_src/security/tutorial005.py:65-68).
- **S6** (no citation of its own): The path operations `read_users_me` and `read_system_status` use plain `Depends`.
- **S7** (c5, c6): As a result, `read_users_me` ends up with only `me`, and `read_system_status` with none (docs_src/security/tutorial005.py:166-167, 180-181; docs/en/docs/advanced/security/oauth2-scopes.md:215-216).

Cited lines:

c0 <details><summary><code>docs/en/docs/advanced/security/oauth2-scopes.md:115-117</code></summary>

```
  115 | And the dependency function `get_current_active_user` can also declare sub-dependencies, not only with `Depends` but also with `Security`. Declaring its own sub-dependency function (`get_current_user`), and more scope requirements.
  116 | 
  117 | In this case, it requires the scope `me` (it could require more than one scope).
```
</details>
c1 <details><summary><code>docs_src/security/tutorial005.py:173-174</code></summary>

```
  173 | @app.get("/users/me/items/")
  174 | async def read_own_items(
```
</details>
c2 <details><summary><code>docs/en/docs/advanced/security/oauth2-scopes.md:105-113</code></summary>

```
  105 | Now we declare that the *path operation* for `/users/me/items/` requires the scope `items`.
  106 | 
  107 | For this, we import and use `Security` from `fastapi`.
  108 | 
  109 | You can use `Security` to declare dependencies (just like `Depends`), but `Security` also receives a parameter `scopes` with a list of scopes (strings).
  110 | 
  111 | In this case, we pass a dependency function `get_current_active_user` to `Security` (the same way we would do with `Depends`).
  112 | 
  113 | But we also pass a `list` of scopes, in this case with just one scope: `items` (it could have more).
```
</details>
c3 <details><summary><code>docs/en/docs/advanced/security/oauth2-scopes.md:209-212</code></summary>

```
  209 |                 * The dependency function `get_current_user` has:
  210 |                     * No scopes required by itself.
  211 |                     * A dependency using `oauth2_scheme`.
  212 |                     * A `security_scopes` parameter of type `SecurityScopes`:
```
</details>
c4 <details><summary><code>docs_src/security/tutorial005.py:65-68</code></summary>

```
   65 | oauth2_scheme = OAuth2PasswordBearer(
   66 |     tokenUrl="token",
   67 |     scopes={"me": "Read information about the current user.", "items": "Read items."},
   68 | )
```
</details>
c5 <details><summary><code>docs_src/security/tutorial005.py:166-167</code></summary>

```
  166 | @app.get("/users/me/")
  167 | async def read_users_me(
```
</details>
c6 <details><summary><code>docs/en/docs/advanced/security/oauth2-scopes.md:215-216</code></summary>

```
  215 |                             * `security_scopes.scopes` will contain `["me"]` for the *path operation* `read_users_me`, because it is declared in the dependency `get_current_active_user`.
  216 |                             * `security_scopes.scopes` will contain `[]` (nothing) for the *path operation* `read_system_status`, because it didn't declare any `Security` with `scopes`, and its dependency, `get_current_user`, doesn't declare any `scopes` either.
```
</details>

---

## A14 · lookup

**Question.** If my Server-Sent Events generator has nothing to send for a while, does FastAPI send anything to keep the connection alive, and how often?

**Reference answer.** Yes. It sends the SSE comment ": ping" whenever the generator has been idle for 15 seconds (fastapi/sse.py:236-241). The stream forwarder waits for the next item with that timeout and, when it expires, sends the keep-alive comment instead (fastapi/routing.py:653-657).

**Key points.**

- K0 (essential): Yes, FastAPI sends a keep-alive comment when the SSE generator is idle.
- K1 (essential): The keep-alive comment is ": ping".
- K2 (essential): The keep-alive is sent when the generator has been idle for 15 seconds.
- K3 (supporting): The stream forwarder waits for the next item with a 15-second timeout and sends the keep-alive comment when that timeout expires.

**Answer.**

> Yes. FastAPI sends a keep-alive comment, `: ping`, every 15 seconds when no message has been sent (docs/en/docs/tutorial/server-sent-events.md:116). The comment is the bytes `: ping\n\n` (fastapi/sse.py:237). The default interval is 15.0 seconds (fastapi/sse.py:241).
>
> The mechanism is a task that waits on the generator's output with a timeout of `_PING_INTERVAL`. If nothing arrives in that time, it sends the keep-alive comment to the response stream (fastapi/routing.py:646-657). The generator is read by a separate producer task, so the timer never wraps the generator's own `__anext__` (fastapi/routing.py:619-625; fastapi/routing.py:637-640). This works for sync generators running in a thread pool as well as async ones (fastapi/routing.py:623-625). Tests confirm a ping appears between slow events in both the async and sync cases (tests/test_sse.py:345-354; tests/test_sse.py:357-365).
>
> If items arrive quickly, no ping is sent (tests/test_sse.py:368-373).
>
> FastAPI also sets `Cache-Control: no-cache` and `X-Accel-Buffering: no` on the response, so proxies like Nginx don't buffer or cache the stream (fastapi/routing.py:700-702).

**Faithfulness: grade each sentence.**

- **S0** (c0): Yes. FastAPI sends a keep-alive comment, `: ping`, every 15 seconds when no message has been sent (docs/en/docs/tutorial/server-sent-events.md:116).
- **S1** (c1): The comment is the bytes `: ping\n\n` (fastapi/sse.py:237).
- **S2** (c2): The default interval is 15.0 seconds (fastapi/sse.py:241).
- **S3** (no citation of its own): The mechanism is a task that waits on the generator's output with a timeout of `_PING_INTERVAL`.
- **S4** (c3): If nothing arrives in that time, it sends the keep-alive comment to the response stream (fastapi/routing.py:646-657).
- **S5** (c4, c5): The generator is read by a separate producer task, so the timer never wraps the generator's own `__anext__` (fastapi/routing.py:619-625; fastapi/routing.py:637-640).
- **S6** (c6): This works for sync generators running in a thread pool as well as async ones (fastapi/routing.py:623-625).
- **S7** (c7, c8): Tests confirm a ping appears between slow events in both the async and sync cases (tests/test_sse.py:345-354; tests/test_sse.py:357-365).
- **S8** (c9): If items arrive quickly, no ping is sent (tests/test_sse.py:368-373).
- **S9** (c10): FastAPI also sets `Cache-Control: no-cache` and `X-Accel-Buffering: no` on the response, so proxies like Nginx don't buffer or cache the stream (fastapi/routing.py:700-702).

Cited lines:

c0 <details><summary><code>docs/en/docs/tutorial/server-sent-events.md:116</code></summary>

```
  116 | * Send a **"keep alive" `ping` comment** every 15 seconds when there hasn't been any message, to prevent some proxies from closing the connection, as suggested in the [HTML specification: Server-Sent Events](https://html.spec.whatwg.org/multipage/server-sent-events.html#authoring-notes).
```
</details>
c1 <details><summary><code>fastapi/sse.py:237</code></summary>

```
  237 | KEEPALIVE_COMMENT = b": ping\n\n"
```
</details>
c2 <details><summary><code>fastapi/sse.py:241</code></summary>

```
  241 | _PING_INTERVAL: float = 15.0
```
</details>
c3 <details><summary><code>fastapi/routing.py:646-657</code></summary>

```
  646 |                     async def _keepalive_inserter() -> None:
  647 |                         """Read from the producer and forward to the output,
  648 |                         inserting keepalive comments on timeout."""
  649 |                         async with send_keepalive, receive_stream:
  650 |                             try:
  651 |                                 while True:
  652 |                                     try:
  653 |                                         with anyio.fail_after(_PING_INTERVAL):
  654 |                                             data = await receive_stream.receive()
  655 |                                         await send_keepalive.send(data)
  656 |                                     except TimeoutError:
  657 |                                         await send_keepalive.send(KEEPALIVE_COMMENT)
```
</details>
c4 <details><summary><code>fastapi/routing.py:619-625</code></summary>

```
  619 |                     # Use a memory stream to decouple generator iteration
  620 |                     # from the keepalive timer. A producer task pulls items
  621 |                     # from the generator independently, so
  622 |                     # `anyio.fail_after` never wraps the generator's
  623 |                     # `__anext__` directly - avoiding CancelledError that
  624 |                     # would finalize the generator and also working for sync
  625 |                     # generators running in a thread pool.
```
</details>
c5 <details><summary><code>fastapi/routing.py:637-640</code></summary>

```
  637 |                     async def _producer() -> None:
  638 |                         async with send_stream:
  639 |                             async for raw_item in sse_aiter:
  640 |                                 await send_stream.send(_serialize_sse_item(raw_item))
```
</details>
c6 <details><summary><code>fastapi/routing.py:623-625</code></summary>

```
  623 |                     # `__anext__` directly - avoiding CancelledError that
  624 |                     # would finalize the generator and also working for sync
  625 |                     # generators running in a thread pool.
```
</details>
c7 <details><summary><code>tests/test_sse.py:345-354</code></summary>

```
  345 | def test_keepalive_ping_async(monkeypatch: pytest.MonkeyPatch):
  346 |     monkeypatch.setattr(fastapi.routing, "_PING_INTERVAL", 0.05)
  347 |     with TestClient(keepalive_app) as c:
  348 |         response = c.get("/slow-async")
  349 |     assert response.status_code == 200
  350 |     text = response.text
  351 |     # The keepalive comment ": ping" should appear between the two data events
  352 |     assert ": ping\n" in text
  353 |     data_lines = [line for line in text.split("\n") if line.startswith("data: ")]
  354 |     assert len(data_lines) == 2
```
</details>
c8 <details><summary><code>tests/test_sse.py:357-365</code></summary>

```
  357 | def test_keepalive_ping_sync(monkeypatch: pytest.MonkeyPatch):
  358 |     monkeypatch.setattr(fastapi.routing, "_PING_INTERVAL", 0.05)
  359 |     with TestClient(keepalive_app) as c:
  360 |         response = c.get("/slow-sync")
  361 |     assert response.status_code == 200
  362 |     text = response.text
  363 |     assert ": ping\n" in text
  364 |     data_lines = [line for line in text.split("\n") if line.startswith("data: ")]
  365 |     assert len(data_lines) == 2
```
</details>
c9 <details><summary><code>tests/test_sse.py:368-373</code></summary>

```
  368 | def test_no_keepalive_when_fast(client: TestClient):
  369 |     """No keepalive comment when items arrive quickly."""
  370 |     response = client.get("/items/stream")
  371 |     assert response.status_code == 200
  372 |     # KEEPALIVE_COMMENT is ": ping\n\n".
  373 |     assert ": ping\n" not in response.text
```
</details>
c10 <details><summary><code>fastapi/routing.py:700-702</code></summary>

```
  700 |                 response.headers["Cache-Control"] = "no-cache"
  701 |                 # For Nginx proxies to not buffer server sent events
  702 |                 response.headers["X-Accel-Buffering"] = "no"
```
</details>

---

## A15 · lookup

**Question.** When a request is missing its API key and I'm using one of FastAPI's API key security classes, what status code, detail message and WWW-Authenticate header does the client get?

**Reference answer.** A 401 with the detail "Not authenticated" (fastapi/security/api_key.py:41-43) and the header "WWW-Authenticate: APIKey" (fastapi/security/api_key.py:44). The challenge is a custom value, because WWW-Authenticate is not standardized for API keys but HTTP requires a 401 to carry one (fastapi/security/api_key.py:33-39).

**Key points.**

- K0 (essential): The client receives a 401 status code when the API key is missing.
- K1 (essential): The response detail message is "Not authenticated".
- K2 (essential): The response includes the header "WWW-Authenticate: APIKey".
- K3 (supporting): The APIKey challenge value is custom because WWW-Authenticate is not standardized for API keys.
- K4 (supporting): HTTP requires a 401 response to carry a WWW-Authenticate header.

**Answer.**

> The client gets a 401 status, the detail `"Not authenticated"`, and a `WWW-Authenticate: APIKey` header. `APIKeyBase.make_not_authenticated_error` builds this `HTTPException` with `HTTP_401_UNAUTHORIZED`, that detail, and the header `{"WWW-Authenticate": "APIKey"}` (fastapi/security/api_key.py:41-45). The header uses a custom `APIKey` challenge because the WWW-Authenticate header is not standardized for API key authentication, while HTTP requires a 401 to include one (fastapi/security/api_key.py:33-40).
>
> The tests confirm this for the header-based, query-based and cookie-based classes. The header test checks a 401 response, the JSON body `{"detail": "Not authenticated"}`, and `WWW-Authenticate == "APIKey"` (tests/test_security_api_key_header.py:35-39). The query and cookie tests check the same values (tests/test_security_api_key_query.py:35-39; tests/test_security_api_key_cookie.py:33-38).
>
> This error only happens when `auto_error` is `True`, which is the default. With `auto_error=False`, the dependency result is `None` instead of an error (fastapi/security/api_key.py:203-220).

---

## A16 · structural

**Question.** Which exception classes does FastAPI derive from ValidationException?

**Reference answer.** Three, all in fastapi/exceptions.py: RequestValidationError (fastapi/exceptions.py:212), WebSocketRequestValidationError (fastapi/exceptions.py:224) and ResponseValidationError (fastapi/exceptions.py:234).

**Key points.**

- K0 (essential): Exactly three exception classes derive from ValidationException.
- K1 (essential): The three classes are RequestValidationError, WebSocketRequestValidationError and ResponseValidationError.

**Answer.**

> FastAPI derives three exception classes from `ValidationException`: `RequestValidationError`, `WebSocketRequestValidationError` and `ResponseValidationError`.
>
> `RequestValidationError` is declared as a subclass at fastapi/exceptions.py:212. `WebSocketRequestValidationError` is declared as a subclass at fastapi/exceptions.py:224. `ResponseValidationError` is declared as a subclass at fastapi/exceptions.py:234. `ValidationException` itself derives from `Exception` (fastapi/exceptions.py:174).

---

## A17 · explanation

**Question.** Can I use a lifespan function and @app.on_event("startup") handlers in the same app?

**Reference answer.** No. If you pass a lifespan, startup and shutdown event handlers are no longer called: it is all lifespan or all events (docs/en/docs/advanced/events.md:91). on_event itself is deprecated in favour of lifespan event handlers (fastapi/applications.py:5012-5019, fastapi/applications.py:5034). Either way, these events run only for the main application, not for mounted sub-applications (docs/en/docs/advanced/events.md:165).

**Key points.**

- K0 (essential): No, a lifespan function and @app.on_event startup handlers cannot be used together in the same app.
- K1 (essential): If a lifespan is passed, the startup and shutdown event handlers are no longer called.
- K2 (supporting): The app uses either all lifespan or all event handlers, never a mix.
- K3 (supporting): The on_event decorator is deprecated in favour of lifespan event handlers.
- K4 (supporting): Startup and shutdown events run only for the main application, not for mounted sub-applications.

**Answer.**

> No, the docs say that once you pass a `lifespan` parameter, the `startup` and `shutdown` handlers are no longer called, so it is all lifespan or all events, not both (docs/en/docs/advanced/events.md:91). The code matches this. `APIRouter.__init__` uses its default lifespan, which runs the `on_startup` and `on_shutdown` handlers, only when `lifespan` is `None` (fastapi/routing.py:2704-2706). When you pass a lifespan, that value is used instead (fastapi/routing.py:2711-2712). The `on_event` methods are also deprecated and point to lifespan handlers (fastapi/applications.py:5012-5019; fastapi/routing.py:6932-6939).
>
> Not found in the context: the body of `_DefaultLifespan` and `add_event_handler`, so I cannot confirm exactly how the handlers are run or whether any edge cases exist beyond the documented rule.

**Faithfulness: grade each sentence.**

- **S0** (c0): No, the docs say that once you pass a `lifespan` parameter, the `startup` and `shutdown` handlers are no longer called, so it is all lifespan or all events, not both (docs/en/docs/advanced/events.md:91).
- **S1** (no citation of its own): The code matches this.
- **S2** (c1): `APIRouter.__init__` uses its default lifespan, which runs the `on_startup` and `on_shutdown` handlers, only when `lifespan` is `None` (fastapi/routing.py:2704-2706).
- **S3** (c2): When you pass a lifespan, that value is used instead (fastapi/routing.py:2711-2712).
- **S4** (c3, c4): The `on_event` methods are also deprecated and point to lifespan handlers (fastapi/applications.py:5012-5019; fastapi/routing.py:6932-6939).
- (not graded, states an absence) Not found in the context: the body of `_DefaultLifespan` and `add_event_handler`, so I cannot confirm exactly how the handlers are run or whether any edge cases exist beyond the documented rule.

Cited lines:

c0 <details><summary><code>docs/en/docs/advanced/events.md:91</code></summary>

```
   91 | The recommended way to handle the *startup* and *shutdown* is using the `lifespan` parameter of the `FastAPI` app as described above. If you provide a `lifespan` parameter, `startup` and `shutdown` event handlers will no longer be called. It's all `lifespan` or all events, not both.
```
</details>
c1 <details><summary><code>fastapi/routing.py:2704-2706</code></summary>

```
 2704 |         if lifespan is None:
 2705 |             # Use the default lifespan that runs on_startup/on_shutdown handlers
 2706 |             lifespan_context: Lifespan[Any] = _DefaultLifespan(self)
```
</details>
c2 <details><summary><code>fastapi/routing.py:2711-2712</code></summary>

```
 2711 |         else:
 2712 |             lifespan_context = lifespan
```
</details>
c3 <details><summary><code>fastapi/applications.py:5012-5019</code></summary>

```
 5012 |     @deprecated(
 5013 |         """
 5014 |         on_event is deprecated, use lifespan event handlers instead.
 5015 | 
 5016 |         Read more about it in the
 5017 |         [FastAPI docs for Lifespan Events](https://fastapi.tiangolo.com/advanced/events/).
 5018 |         """
 5019 |     )
```
</details>
c4 <details><summary><code>fastapi/routing.py:6932-6939</code></summary>

```
 6932 |     @deprecated(
 6933 |         """
 6934 |         on_event is deprecated, use lifespan event handlers instead.
 6935 | 
 6936 |         Read more about it in the
 6937 |         [FastAPI docs for Lifespan Events](https://fastapi.tiangolo.com/advanced/events/).
 6938 |         """
 6939 |     )
```
</details>

---

## A18 · structural

**Question.** Which exception classes does FastAPI derive from ValidationException?

**Reference answer.** Three, all in fastapi/exceptions.py: RequestValidationError (fastapi/exceptions.py:212), WebSocketRequestValidationError (fastapi/exceptions.py:224) and ResponseValidationError (fastapi/exceptions.py:234).

**Key points.**

- K0 (essential): Exactly three exception classes derive from ValidationException.
- K1 (essential): The three classes are RequestValidationError, WebSocketRequestValidationError and ResponseValidationError.

**Answer.**

> FastAPI's context shows three classes that derive from ValidationException: RequestValidationError, ResponseValidationError, and WebSocketRequestValidationError (fastapi/exceptions.py:212; fastapi/exceptions.py:234; fastapi/exceptions.py:224). Each is declared as a subclass of ValidationException in its class line (fastapi/exceptions.py:212; fastapi/exceptions.py:234; fastapi/exceptions.py:224).
>
> Not found in the context: any subclasses of RequestValidationError, ResponseValidationError, or WebSocketRequestValidationError, or any deeper subclass beyond depth 2.

**Faithfulness: grade each sentence.**

- **S0** (c0, c1, c2): FastAPI's context shows three classes that derive from ValidationException: RequestValidationError, ResponseValidationError, and WebSocketRequestValidationError (fastapi/exceptions.py:212; fastapi/exceptions.py:234; fastapi/exceptions.py:224).
- **S1** (c0, c1, c2): Each is declared as a subclass of ValidationException in its class line (fastapi/exceptions.py:212; fastapi/exceptions.py:234; fastapi/exceptions.py:224).
- (not graded, states an absence) Not found in the context: any subclasses of RequestValidationError, ResponseValidationError, or WebSocketRequestValidationError, or any deeper subclass beyond depth 2.

Cited lines:

c0 <details><summary><code>fastapi/exceptions.py:212</code></summary>

```
  212 | class RequestValidationError(ValidationException):
```
</details>
c1 <details><summary><code>fastapi/exceptions.py:234</code></summary>

```
  234 | class ResponseValidationError(ValidationException):
```
</details>
c2 <details><summary><code>fastapi/exceptions.py:224</code></summary>

```
  224 | class WebSocketRequestValidationError(ValidationException):
```
</details>

---

## A19 · explanation

**Question.** Can I use a lifespan function and @app.on_event("startup") handlers in the same app?

**Reference answer.** No. If you pass a lifespan, startup and shutdown event handlers are no longer called: it is all lifespan or all events (docs/en/docs/advanced/events.md:91). on_event itself is deprecated in favour of lifespan event handlers (fastapi/applications.py:5012-5019, fastapi/applications.py:5034). Either way, these events run only for the main application, not for mounted sub-applications (docs/en/docs/advanced/events.md:165).

**Key points.**

- K0 (essential): No, a lifespan function and @app.on_event startup handlers cannot be used together in the same app.
- K1 (essential): If a lifespan is passed, the startup and shutdown event handlers are no longer called.
- K2 (supporting): The app uses either all lifespan or all event handlers, never a mix.
- K3 (supporting): The on_event decorator is deprecated in favour of lifespan event handlers.
- K4 (supporting): Startup and shutdown events run only for the main application, not for mounted sub-applications.

**Answer.**

> No, not in a way that works: the docs say that if you provide a `lifespan` parameter, the `startup` and `shutdown` event handlers are no longer called, and that it's "all `lifespan` or all events, not both" (docs/en/docs/advanced/events.md:91).
>
> The code is consistent with this. When `lifespan` is `None`, the router uses `_DefaultLifespan`, which is the piece that runs the `on_startup`/`on_shutdown` handlers (fastapi/routing.py:2704-2706; fastapi/routing.py:268-274). When you pass your own `lifespan`, it is used as the lifespan context instead (fastapi/routing.py:2707-2713). The `on_event` decorator itself only calls `add_event_handler` to register the function (fastapi/routing.py:6960-6962).
>
> `on_event` is also deprecated in favor of lifespan handlers (fastapi/applications.py:5012-5019).
>
> Not found in the context: the body of `add_event_handler` and of `_DefaultLifespan.__aenter__`/`__aexit__`, so I could not confirm directly that a custom lifespan skips the registered startup handlers.

---

## A20 · structural

**Question.** Which of APIRouter's HTTP-method decorators simply delegate to its api_route method?

**Reference answer.** All eight do: each returns self.api_route(...) with its own HTTP method in methods. get (fastapi/routing.py:4005-4016), put (fastapi/routing.py:4413-4424), post (fastapi/routing.py:4821-4832), delete (fastapi/routing.py:5224-5235), options (fastapi/routing.py:5627-5638), head (fastapi/routing.py:6035-6046), patch (fastapi/routing.py:6443-6454) and trace (fastapi/routing.py:6851-6862).

**Key points.**

- K0 (essential): All eight HTTP-method decorators of APIRouter delegate to its api_route method.
- K1 (essential): Each of these decorators returns self.api_route(...) with its own HTTP method passed in the methods argument.
- K2 (essential): The eight decorators are get, put, post, delete, options, head, patch and trace.

**Answer.**

> Eight HTTP-method decorators on `APIRouter` return `self.api_route(...)` directly: `delete`, `get`, `head`, `options`, `patch`, `post`, `put`, and `trace` (fastapi/routing.py:5224-5235; 4005-4016; 6035-6046; 5627-5638; 6443-6454; 4821-4832; 4413-4424; 6851-6862). Each one passes its own method name in a `methods` list, such as `["GET"]` or `["POST"]` (fastapi/routing.py:4016; 4832). The `api_route` method itself is defined at fastapi/routing.py:3230-3316 and wraps a decorator that calls `add_api_route` (fastapi/routing.py:3284-3314).
>
> Not found in the context: whether any other `APIRouter` methods, such as a websocket decorator, also delegate to `api_route`, because the context only covers these eight methods.

---

## A21 · explanation

**Question.** I have routes /users/me and /users/{user_id}, and requests to /users/me end up in the /users/{user_id} endpoint. Why, and how do I fix it?

**Reference answer.** Path operations are evaluated in order, so if /users/{user_id} is declared first it also matches /users/me and treats "me" as the user_id (docs/en/docs/tutorial/path-params.md:119-123). Declare /users/me before /users/{user_id}. For the same reason a path operation cannot be redefined: the first one declared always wins (docs/en/docs/tutorial/path-params.md:125-129).

**Key points.**

- K0 (essential): Path operations are matched in the order they are declared, so an earlier /users/{user_id} route also matches /users/me.
- K1 (essential): The fix is to declare the /users/me path operation before /users/{user_id}.
- K2 (supporting): Because the first matching path operation always wins, a later duplicate path operation with the same path is never used.

**Answer.**

> The likely cause is declaration order. FastAPI evaluates path operations in the order they are declared, so `/users/{user_id}` matches `/users/me` too and treats `"me"` as the `user_id` value if it comes first (docs/en/docs/tutorial/path-params.md:119-123). The router's `app` loop checks routes in sequence and dispatches to the first full match (fastapi/routing.py:2921-2931). To fix it, declare `/users/me` before `/users/{user_id}`, as the example does (docs_src/path_params/tutorial003.py:6,11; docs/en/docs/tutorial/path-params.md:121). Redefining the same path later does not override the earlier one, since the first match always wins (docs/en/docs/tutorial/path-params.md:125-129).
>
> Not found in the context: your own route declarations, so I cannot confirm which order your app uses or whether something else, such as an included router, changes the matching.

---

## A22 · explanation

**Question.** How does OAuth2PasswordBearer get the token out of a request, and what happens when there is none?

**Reference answer.** It reads the Authorization header, splits it into scheme and value, and returns the value when the scheme is "bearer", case-insensitively (fastapi/security/oauth2.py:536-544). When the header is missing or uses another scheme it raises a 401 "Not authenticated" error with a "WWW-Authenticate: Bearer" header (fastapi/security/oauth2.py:417-421), or returns None if it was created with auto_error=False (fastapi/security/oauth2.py:540-543).

**Key points.**

- K0 (essential): OAuth2PasswordBearer reads the Authorization header, splits it into scheme and value, and returns the value when the scheme is "bearer", compared case-insensitively.
- K1 (essential): When the Authorization header is missing or uses another scheme, it raises a 401 error with the detail "Not authenticated".
- K2 (supporting): The 401 error response includes a "WWW-Authenticate: Bearer" header.
- K3 (essential): When created with auto_error=False, it returns None instead of raising an error.

**Answer.**

> `OAuth2PasswordBearer.__call__` reads the `Authorization` header from the request and splits it into a scheme and a parameter (fastapi/security/oauth2.py:537-538). If the header is missing or the scheme is not `bearer` (compared case-insensitively), it either raises an error or returns `None` (fastapi/security/oauth2.py:539-543). Otherwise it returns the parameter, which is the token (fastapi/security/oauth2.py:544).
>
> The `auto_error` parameter is declared with the value `True` (fastapi/security/oauth2.py:507). When `auto_error` is true in that check, the dependency raises `make_not_authenticated_error()` (fastapi/security/oauth2.py:540-541). The docstring says that when `auto_error` is `False`, the dependency result is `None` instead, which is useful for optional authentication (fastapi/security/oauth2.py:496-500).
>
> The tests confirm both behaviours. With default settings, a request without the header gets a 401 with detail `"Not authenticated"` and a `WWW-Authenticate: Bearer` header (tests/test_security_oauth2.py:57-61). With `auto_error=False`, the same kind of request reaches the endpoint, which returns a message asking the user to create an account first (tests/test_security_oauth2_password_bearer_optional.py:11-15; tests/test_security_oauth2_password_bearer_optional.py:21-24).
>
> Not found in the context: the body of `make_not_authenticated_error`, so how the 401 response and its `WWW-Authenticate` header are actually built is not shown.

**Faithfulness: grade each sentence.**

- **S0** (c0): `OAuth2PasswordBearer.__call__` reads the `Authorization` header from the request and splits it into a scheme and a parameter (fastapi/security/oauth2.py:537-538).
- **S1** (c1): If the header is missing or the scheme is not `bearer` (compared case-insensitively), it either raises an error or returns `None` (fastapi/security/oauth2.py:539-543).
- **S2** (c2): Otherwise it returns the parameter, which is the token (fastapi/security/oauth2.py:544).
- **S3** (c3): The `auto_error` parameter is declared with the value `True` (fastapi/security/oauth2.py:507).
- **S4** (c4): When `auto_error` is true in that check, the dependency raises `make_not_authenticated_error()` (fastapi/security/oauth2.py:540-541).
- **S5** (c5): The docstring says that when `auto_error` is `False`, the dependency result is `None` instead, which is useful for optional authentication (fastapi/security/oauth2.py:496-500).
- **S6** (no citation of its own): The tests confirm both behaviours.
- **S7** (c6): With default settings, a request without the header gets a 401 with detail `"Not authenticated"` and a `WWW-Authenticate: Bearer` header (tests/test_security_oauth2.py:57-61).
- **S8** (c7, c8): With `auto_error=False`, the same kind of request reaches the endpoint, which returns a message asking the user to create an account first (tests/test_security_oauth2_password_bearer_optional.py:11-15; tests/test_security_oauth2_password_bearer_optional.py:21-24).
- (not graded, states an absence) Not found in the context: the body of `make_not_authenticated_error`, so how the 401 response and its `WWW-Authenticate` header are actually built is not shown.

Cited lines:

c0 <details><summary><code>fastapi/security/oauth2.py:537-538</code></summary>

```
  537 |         authorization = request.headers.get("Authorization")
  538 |         scheme, param = get_authorization_scheme_param(authorization)
```
</details>
c1 <details><summary><code>fastapi/security/oauth2.py:539-543</code></summary>

```
  539 |         if not authorization or scheme.lower() != "bearer":
  540 |             if self.auto_error:
  541 |                 raise self.make_not_authenticated_error()
  542 |             else:
  543 |                 return None
```
</details>
c2 <details><summary><code>fastapi/security/oauth2.py:544</code></summary>

```
  544 |         return param
```
</details>
c3 <details><summary><code>fastapi/security/oauth2.py:507</code></summary>

```
  507 |         ] = True,
```
</details>
c4 <details><summary><code>fastapi/security/oauth2.py:540-541</code></summary>

```
  540 |             if self.auto_error:
  541 |                 raise self.make_not_authenticated_error()
```
</details>
c5 <details><summary><code>fastapi/security/oauth2.py:496-500</code></summary>

```
  496 |                 If `auto_error` is set to `False`, when the HTTP Authorization header
  497 |                 is not available, instead of erroring out, the dependency result will
  498 |                 be `None`.
  499 | 
  500 |                 This is useful when you want to have optional authentication.
```
</details>
c6 <details><summary><code>tests/test_security_oauth2.py:57-61</code></summary>

```
   57 | def test_security_oauth2_password_bearer_no_header():
   58 |     response = client.get("/users/me")
   59 |     assert response.status_code == 401, response.text
   60 |     assert response.json() == {"detail": "Not authenticated"}
   61 |     assert response.headers["WWW-Authenticate"] == "Bearer"
```
</details>
c7 <details><summary><code>tests/test_security_oauth2_password_bearer_optional.py:11-15</code></summary>

```
   11 | @app.get("/items/")
   12 | async def read_items(token: str | None = Security(oauth2_scheme)):
   13 |     if token is None:
   14 |         return {"msg": "Create an account first"}
   15 |     return {"token": token}
```
</details>
c8 <details><summary><code>tests/test_security_oauth2_password_bearer_optional.py:21-24</code></summary>

```
   21 | def test_no_token():
   22 |     response = client.get("/items")
   23 |     assert response.status_code == 200, response.text
   24 |     assert response.json() == {"msg": "Create an account first"}
```
</details>

---

## A23 · lookup

**Question.** Can I make FastAPI generate an OpenAPI 3.0 schema instead of 3.1?

**Reference answer.** No. FastAPI always generates OpenAPI 3.1.0, and openapi_version, which defaults to "3.1.0", only sets the version string written into the schema (fastapi/applications.py:917-923, fastapi/applications.py:947). You can set app.openapi_version = "3.0.2" to get past tools that reject 3.1.0; this is a hack that may work only if you avoid features added in 3.1.0, which is why it is an attribute and not a FastAPI() parameter (fastapi/applications.py:924-943).

**Key points.**

- K0 (essential): FastAPI always generates OpenAPI 3.1.0, so the answer is no.
- K1 (essential): The openapi_version setting, which defaults to "3.1.0", only changes the version string written into the schema.
- K2 (supporting): Setting app.openapi_version to "3.0.2" can get past tools that reject 3.1.0.
- K3 (supporting): This workaround is a hack that may only work if the app avoids features added in OpenAPI 3.1.0.
- K4 (supporting): openapi_version is an attribute rather than a FastAPI() parameter for this reason.

**Answer.**

> Not really: FastAPI only generates OpenAPI 3.1.0, but you can change the version string it reports. The `openapi_version` attribute defaults to "3.1.0" and its docs say FastAPI will generate 3.1.0 and output that as the version (fastapi/applications.py:917-947). The docs describe overriding it as a hack that tricks tools into accepting the schema, and say it might work if you avoid features added in 3.1.0 (fastapi/applications.py:927-930). It is deliberately not an `__init__` parameter, to avoid suggesting FastAPI would generate a different schema, and is only an attribute (fastapi/applications.py:932-934). The example sets `app.openapi_version = "3.0.2"` (fastapi/applications.py:943).
>
> `FastAPI.openapi()` passes `self.openapi_version` to `get_openapi`, which writes it into the output's `openapi` field (fastapi/applications.py:1131-1134; fastapi/openapi/utils.py:605). So only the version label changes, not the schema content.
>
> Not found in the context: whether the generated schema content stays valid for 3.0 consumers, since nothing shows any conversion of 3.1-specific constructs to 3.0.

**Faithfulness: grade each sentence.**

- **S0** (no citation of its own): Not really: FastAPI only generates OpenAPI 3.1.0, but you can change the version string it reports.
- **S1** (c0): The `openapi_version` attribute defaults to "3.1.0" and its docs say FastAPI will generate 3.1.0 and output that as the version (fastapi/applications.py:917-947).
- **S2** (c1): The docs describe overriding it as a hack that tricks tools into accepting the schema, and say it might work if you avoid features added in 3.1.0 (fastapi/applications.py:927-930).
- **S3** (c2): It is deliberately not an `__init__` parameter, to avoid suggesting FastAPI would generate a different schema, and is only an attribute (fastapi/applications.py:932-934).
- **S4** (c3): The example sets `app.openapi_version = "3.0.2"` (fastapi/applications.py:943).
- **S5** (c4, c5): `FastAPI.openapi()` passes `self.openapi_version` to `get_openapi`, which writes it into the output's `openapi` field (fastapi/applications.py:1131-1134; fastapi/openapi/utils.py:605).
- **S6** (no citation of its own): So only the version label changes, not the schema content.
- (not graded, states an absence) Not found in the context: whether the generated schema content stays valid for 3.0 consumers, since nothing shows any conversion of 3.1-specific constructs to 3.0.

Cited lines:

c0 <details><summary><code>fastapi/applications.py:917-947</code></summary>

```
  917 |         self.openapi_version: Annotated[
  918 |             str,
  919 |             Doc(
  920 |                 """
  921 |                 The version string of OpenAPI.
  922 | 
  923 |                 FastAPI will generate OpenAPI version 3.1.0, and will output that as
  924 |                 the OpenAPI version. But some tools, even though they might be
  925 |                 compatible with OpenAPI 3.1.0, might not recognize it as a valid.
  926 | 
  927 |                 So you could override this value to trick those tools into using
  928 |                 the generated OpenAPI. Have in mind that this is a hack. But if you
  929 |                 avoid using features added in OpenAPI 3.1.0, it might work for your
  930 |                 use case.
  931 | 
  932 |                 This is not passed as a parameter to the `FastAPI` class to avoid
  933 |                 giving the false idea that FastAPI would generate a different OpenAPI
  934 |                 schema. It is only available as an attribute.
  935 | 
  936 |                 **Example**
  937 | 
  938 |                 ```python
  939 |                 from fastapi import FastAPI
  940 | 
  941 |                 app = FastAPI()
  942 | 
  943 |                 app.openapi_version = "3.0.2"
  944 |                 ```
  945 |                 """
  946 |             ),
  947 |         ] = "3.1.0"
```
</details>
c1 <details><summary><code>fastapi/applications.py:927-930</code></summary>

```
  927 |                 So you could override this value to trick those tools into using
  928 |                 the generated OpenAPI. Have in mind that this is a hack. But if you
  929 |                 avoid using features added in OpenAPI 3.1.0, it might work for your
  930 |                 use case.
```
</details>
c2 <details><summary><code>fastapi/applications.py:932-934</code></summary>

```
  932 |                 This is not passed as a parameter to the `FastAPI` class to avoid
  933 |                 giving the false idea that FastAPI would generate a different OpenAPI
  934 |                 schema. It is only available as an attribute.
```
</details>
c3 <details><summary><code>fastapi/applications.py:943</code></summary>

```
  943 |                 app.openapi_version = "3.0.2"
```
</details>
c4 <details><summary><code>fastapi/applications.py:1131-1134</code></summary>

```
 1131 |             self.openapi_schema = get_openapi(
 1132 |                 title=self.title,
 1133 |                 version=self.version,
 1134 |                 openapi_version=self.openapi_version,
```
</details>
c5 <details><summary><code>fastapi/openapi/utils.py:605</code></summary>

```
  605 |     output: dict[str, Any] = {"openapi": openapi_version, "info": info}
```
</details>

---

## A24 · structural

**Question.** In the OAuth2 scopes tutorial example, which functions declare the scopes they require with Security, and which scopes do they ask for?

**Reference answer.** Two. get_current_active_user depends on get_current_user through Security with the scope "me" (docs_src/security/tutorial005.py:143-144). The path operation read_own_items depends on get_current_active_user through Security with the scope "items", so a request to it needs both scopes (docs_src/security/tutorial005.py:173-175).

**Key points.**

- K0 (essential): Two functions declare required scopes with Security: get_current_active_user and the path operation read_own_items.
- K1 (essential): get_current_active_user depends on get_current_user through Security with the scope "me".
- K2 (essential): read_own_items depends on get_current_active_user through Security with the scope "items".
- K3 (supporting): A request to read_own_items therefore needs both the "me" and "items" scopes.

**Answer.**

> Two functions in the tutorial declare scopes with `Security`. `read_own_items` asks for `items` through `Security(get_current_active_user, scopes=["items"])` (docs_src/security/tutorial005.py:173). `get_current_active_user` asks for `me`, which the tutorial text says it declares on its dependency `get_current_user` (docs/en/docs/advanced/security/oauth2-scopes.md:115-117; docs/en/docs/advanced/security/oauth2-scopes.md:205-207). The `me` declaration itself is not on a numbered line in the context, so I rely on that prose for it.
>
> The other path operations and dependencies declare no scopes of their own. `get_current_user` takes `SecurityScopes` but requires none by itself (docs/en/docs/advanced/security/oauth2-scopes.md:209-210). `read_users_me` uses plain `Depends` on `get_current_active_user` (docs_src/security/tutorial005.py:166), and `read_system_status` uses `Depends(get_current_user)` (docs_src/security/tutorial005.py:180). Because scopes accumulate down the dependency tree, `read_own_items` checks `["me", "items"]` and `read_users_me` checks `["me"]` (docs/en/docs/advanced/security/oauth2-scopes.md:213-215).
