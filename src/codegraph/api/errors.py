"""Problem responses (RFC 9457) and request ids.

Every error the API returns is ``application/problem+json`` with the request id, never a
stack trace. Every response carries ``X-Request-ID``: the caller's when it is 1 to 64 characters
of ``[A-Za-z0-9._-]``, otherwise a new one.
"""

import contextvars
import logging
import re
import uuid
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from codegraph.api.schemas import Problem

logger = logging.getLogger("codegraph.api")

PROBLEM_BASE = "https://codegraph.local/problems/"
PROBLEM_MEDIA_TYPE = "application/problem+json"
REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")

TITLES = {
    "invalid-request": "The request is not valid",
    "unauthorized": "A valid API key is needed",
    "session-required": "Sign in to continue",
    "access-revoked": "Access was withdrawn",
    "link-invalid": "This link is not valid",
    "user-budget-exhausted": "Your budget is used up",
    "run-in-progress": "Your last question is still being answered",
    "capacity-full": "Every place is taken",
    "wrong-state": "That is not possible for this user now",
    "forbidden": "This key may not do that",
    "not-found": "Not found",
    "conversation-full": "The conversation has reached its turn limit",
    "body-too-large": "The request body is too large",
    "rate-limited": "Too many requests",
    "budget-exhausted": "Today's spending limit is reached",
    "overloaded": "The service is busy",
    "index-updating": "The index is being updated",
    "index-unavailable": "The index is not available",
    "run-timeout": "The answer took too long",
    "internal": "The run failed",
}
STATUS = {
    "invalid-request": 422,
    "unauthorized": 401,
    "session-required": 401,
    "access-revoked": 403,
    "link-invalid": 400,
    "user-budget-exhausted": 403,  # not 429: waiting does not help
    "run-in-progress": 409,
    "capacity-full": 409,
    "wrong-state": 409,
    "forbidden": 403,
    "not-found": 404,
    "conversation-full": 409,
    "body-too-large": 413,
    "rate-limited": 429,
    "budget-exhausted": 429,
    "overloaded": 503,
    "index-updating": 503,
    "index-unavailable": 503,
    "run-timeout": 504,
    "internal": 500,
}


class ProblemError(Exception):
    def __init__(
        self,
        kind: str,
        detail: str | None = None,
        *,
        retry_after: int | None = None,
        remaining_usd: float | None = None,
    ):
        super().__init__(detail or TITLES[kind])
        self.kind, self.detail, self.retry_after = kind, detail, retry_after
        self.remaining_usd = remaining_usd

    @property
    def status(self) -> int:
        return STATUS[self.kind]

    def problem(self) -> Problem:
        return Problem(
            type=PROBLEM_BASE + self.kind,
            title=TITLES[self.kind],
            status=self.status,
            detail=self.detail,
            request_id=request_id_var.get(),
            retry_after=self.retry_after,
            remaining_usd=self.remaining_usd,
        )


def problem_response(error: ProblemError) -> JSONResponse:
    headers = {"Retry-After": str(error.retry_after)} if error.retry_after is not None else {}
    if error.kind == "unauthorized":
        headers["WWW-Authenticate"] = 'Bearer realm="codegraph"'
    return JSONResponse(
        error.problem().model_dump(exclude_none=True),
        status_code=error.status,
        media_type=PROBLEM_MEDIA_TYPE,
        headers=headers,
    )


def _validation_detail(exc: RequestValidationError) -> str:
    parts = []
    for error in exc.errors()[:5]:
        where = ".".join(str(p) for p in error.get("loc", ()) if p != "body")
        parts.append(f"{where}: {error.get('msg')}" if where else str(error.get("msg")))
    return "; ".join(parts)


def install_problem_handlers(app: FastAPI) -> None:
    # Each handler leaves the problem's kind on the request for the access log and metrics.
    async def on_problem(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, ProblemError)
        request.state.problem = exc.kind
        return problem_response(exc)

    async def on_validation(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, RequestValidationError)
        request.state.problem = "invalid-request"
        return problem_response(ProblemError("invalid-request", _validation_detail(exc)))

    async def on_http(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, StarletteHTTPException)
        kind = {401: "unauthorized", 403: "forbidden", 404: "not-found"}.get(exc.status_code)
        request.state.problem = kind or "invalid-request"
        if kind is None:
            error = ProblemError("invalid-request", str(exc.detail))
            response = problem_response(error)
            response.status_code = exc.status_code
            return response
        return problem_response(ProblemError(kind, str(exc.detail)))

    async def on_crash(request: Request, exc: Exception) -> JSONResponse:
        request.state.problem = "internal"
        logger.exception("unhandled error (request %s)", request_id_var.get())
        return problem_response(ProblemError("internal", f"request {request_id_var.get()}"))

    app.add_exception_handler(ProblemError, on_problem)
    app.add_exception_handler(RequestValidationError, on_validation)
    app.add_exception_handler(StarletteHTTPException, on_http)
    app.add_exception_handler(Exception, on_crash)


class RequestIdMiddleware:
    """Pure ASGI (it does not buffer streamed responses): sets ``request_id_var`` and returns
    ``X-Request-ID`` on every response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        given = None
        for name, value in scope.get("headers", []):
            if name.lower() == b"x-request-id":
                given = value.decode("latin-1")
                break
        request_id = given if given and _REQUEST_ID.match(given) else uuid.uuid4().hex
        token = request_id_var.set(request_id)
        scope.setdefault("state", {})["request_id"] = request_id

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers: list[Any] = list(message.get("headers", []))
                headers.append((b"x-request-id", request_id.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            request_id_var.reset(token)


def problem_responses(*kinds: str) -> dict[int | str, dict[str, Any]]:
    """OpenAPI ``responses`` entries for these problems (grouped by status)."""
    out: dict[int | str, dict[str, Any]] = {}
    for kind in kinds:
        status = STATUS[kind]
        entry = out.setdefault(
            status,
            {
                "description": "",
                "content": {
                    PROBLEM_MEDIA_TYPE: {"schema": {"$ref": "#/components/schemas/Problem"}}
                },
            },
        )
        titles = [t for t in entry["description"].split("; ") if t]
        entry["description"] = "; ".join([*titles, f"{kind}: {TITLES[kind]}"])
    return out
