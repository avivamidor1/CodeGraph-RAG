"""The API client: HTTP and Server-Sent Events, nothing else (D13).

Every call carries the UI's own key (``Authorization: Bearer``) and the visitor's opaque id
(``X-End-User``), which the API counts the rate limit by; the visitor never sees the key.
A refusal comes back as ``ApiError`` holding the contract's ``Problem``.
"""

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from codegraph_ui.models import (
    Answer,
    Condensed,
    Conversation,
    IndexInfo,
    Problem,
    Progress,
    SourceSlice,
)

# Tests set this to an ``httpx.MockTransport`` answering for the API.
TRANSPORT: httpx.AsyncBaseTransport | None = None


class ApiError(Exception):
    def __init__(self, problem: Problem) -> None:
        super().__init__(f"{problem.status} {problem.title}: {problem.detail or ''}")
        self.problem = problem


def _problem(response: httpx.Response, body: bytes | None = None) -> Problem:
    try:
        data = json.loads(body if body is not None else response.content)
        return Problem.model_validate(data)
    except (ValueError, TypeError):
        return Problem(status=response.status_code, title=response.reason_phrase or "Error")


async def sse_events(response: httpx.Response) -> AsyncIterator[tuple[str, Any]]:
    """``(event, data)`` from a ``text/event-stream`` body; comments (``: ping``) are
    skipped and ``data`` is parsed as JSON."""
    event, data = "message", []
    async for line in response.aiter_lines():
        if not line:
            if data:
                yield event, json.loads("\n".join(data))
            event, data = "message", []
        elif line.startswith(":"):
            continue
        else:
            field, _, value = line.partition(":")
            value = value[1:] if value.startswith(" ") else value
            if field == "event":
                event = value
            elif field == "data":
                data.append(value)
    if data:
        yield event, json.loads("\n".join(data))


class Api:
    def __init__(
        self,
        base_url: str,
        key: str,
        *,
        end_user: str | None = None,
        timeout_s: float = 180.0,
    ) -> None:
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        if end_user:
            headers["X-End-User"] = end_user
        self.client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=headers,
            timeout=httpx.Timeout(timeout_s, connect=10.0),
            transport=TRANSPORT,
        )

    async def close(self) -> None:
        await self.client.aclose()

    async def _get(self, url: str, **params: Any) -> Any:
        response = await self.client.get(url, params=params or None)
        if response.status_code >= 400:
            raise ApiError(_problem(response))
        return response.json()

    async def index(self) -> IndexInfo:
        return IndexInfo.model_validate(await self._get("/v1/index"))

    async def create_conversation(self) -> Conversation:
        response = await self.client.post("/v1/conversations")
        if response.status_code >= 400:
            raise ApiError(_problem(response))
        return Conversation.model_validate(response.json())

    async def source(self, path: str, start: int, end: int, context: int = 5) -> SourceSlice:
        data = await self._get("/v1/source", path=path, start=start, end=end, context=context)
        return SourceSlice.model_validate(data)

    async def feedback(self, trace_id: str, value: int, comment: str | None = None) -> None:
        body: dict[str, Any] = {"trace_id": trace_id, "value": value}
        if comment:
            body["comment"] = comment
        response = await self.client.post("/v1/feedback", json=body)
        if response.status_code >= 400:
            raise ApiError(_problem(response))

    async def turn(
        self, conversation_id: str, question: str, *, standalone: bool = False
    ) -> AsyncIterator[Condensed | Progress | Answer]:
        """A conversation turn as it happens: ``Condensed``, each ``Progress``, the ``Answer``.
        Raises ``ApiError`` for a refusal before the stream or an ``error`` event in it."""
        path = f"/v1/conversations/{conversation_id}/turns/stream"
        body = {"question": question, "standalone": standalone}
        async with self.client.stream("POST", path, json=body) as response:
            if response.status_code >= 400:
                raise ApiError(_problem(response, await response.aread()))
            async for event, data in sse_events(response):
                if event == "condensed":
                    yield Condensed.model_validate(data)
                elif event == "progress":
                    yield Progress.model_validate(data)
                elif event == "answer":
                    yield Answer.model_validate(data)
                elif event == "error":
                    raise ApiError(Problem.model_validate(data))
