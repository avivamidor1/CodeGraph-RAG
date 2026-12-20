"""A fake API for the UI's tests: contract-shaped payloads (``test_contract.py`` validates
every one against ``contracts/openapi-v1.json``) behind an ``httpx.MockTransport``."""

import json
from typing import Any

import httpx

COMMIT = "0124309edd2a59c8413716739e267c4f4e6e2d14"
TRACE = "ab" * 16
INDEX = {
    "repo": "fastapi",
    "release": "0.165.2",
    "commit": COMMIT,
    "chunks": 10160,
    "built_at": "2026-12-19T17:42:17+00:00",
    "state": "ready",
    "detail": None,
}
CONVERSATION = {
    "id": "conv_abc",
    "created_at": "2026-12-20T10:00:00+00:00",
    "expires_at": "2026-12-21T10:00:00+00:00",
    "turns": [],
}
GRAPH = {
    "nodes": [
        {
            "id": "fastapi.dependencies.utils.get_dependant",
            "kind": "function",
            "file_path": "fastapi/dependencies/utils.py",
            "start_line": 265,
            "end_line": 340,
            "role": "cited",
        },
        {
            "id": "fastapi.routing.APIRoute.__init__",
            "kind": "method",
            "file_path": "fastapi/routing.py",
            "start_line": 500,
            "end_line": 560,
            "role": "tool",
        },
    ],
    "edges": [
        {
            "source": "fastapi.routing.APIRoute.__init__",
            "target": "fastapi.dependencies.utils.get_dependant",
            "type": "CALLS",
            "confidence": "high",
        }
    ],
    "truncated": False,
}


def answer(question: str, interpreted_as: str | None = None) -> dict[str, Any]:
    return {
        "id": TRACE,
        "question": interpreted_as or question,
        "interpreted_as": interpreted_as or question,
        "answer": "`APIRoute.__init__` calls it (fastapi/routing.py:540-541).",
        "status": "answered",
        "grounded": True,
        "unsupported": [],
        "route": {
            "route": "structural",
            "reason": "decided",
            "confidence": 0.9,
            "rewrites": 0,
            "queries": [],
        },
        "citations": [
            {
                "text": "fastapi/routing.py:540-541",
                "file_path": "fastapi/routing.py",
                "start_line": 540,
                "end_line": 541,
                "chunk_id": "fastapi.routing.APIRoute.__init__",
                "qualified_name": "fastapi.routing.APIRoute.__init__",
                "in_context": True,
                "source_url": "/v1/source?path=fastapi%2Frouting.py&start=540&end=541",
                "permalink": f"https://github.com/fastapi/fastapi/blob/{COMMIT}/fastapi/routing.py#L540-L541",
            }
        ],
        "tool_calls": [
            {"tool": "get_callers", "arguments": {"name": "get_dependant"}, "error": None}
        ],
        "graph": GRAPH,
        "index": {"repo": "fastapi", "release": "0.165.2", "commit": COMMIT},
        "trace": {"id": TRACE, "url": f"http://localhost:3000/project/p/traces/{TRACE}"},
        "usage": {"elapsed_ms": 4200.0, "cost_usd": 0.0031},
        "debug": None,
    }


PROGRESS = [
    {
        "node": "route",
        "round": 0,
        "elapsed_ms": 900.0,
        "summary": {"route": "structural", "reason": "decided", "confidence": 0.9},
    },
    {
        "node": "graph_search",
        "round": 0,
        "elapsed_ms": 1500.0,
        "summary": {
            "tool_calls": [
                {"tool": "get_callers", "arguments": {"name": "get_dependant"}, "error": None}
            ],
            "pool": 4,
        },
    },
    {
        "node": "generate",
        "round": 0,
        "elapsed_ms": 1800.0,
        "summary": {"status": "answered", "revision": False, "citations": 1},
    },
]
SOURCE = {
    "file_path": "fastapi/routing.py",
    "commit": COMMIT,
    "start_line": 535,
    "end_line": 546,
    "highlight": [540, 541],
    "lines": [{"number": n, "text": f"line {n} <tag>"} for n in range(535, 547)],
    "permalink": f"https://github.com/fastapi/fastapi/blob/{COMMIT}/fastapi/routing.py#L540-L541",
}


def problem(kind: str, status: int, *, retry_after: int | None = None, detail: str = "") -> dict:
    body: dict[str, Any] = {
        "type": f"https://codegraph.local/problems/{kind}",
        "title": kind.replace("-", " "),
        "status": status,
        "detail": detail,
        "request_id": "req1",
    }
    if retry_after is not None:
        body["retry_after"] = retry_after
    return body


def sse(events: list[tuple[str, dict]]) -> bytes:
    lines = [": ping", ""]
    for number, (event, data) in enumerate(events, 1):
        lines += [f"event: {event}", f"id: {number}", f"data: {json.dumps(data)}", ""]
    return ("\n".join(lines) + "\n").encode()


class FakeApi:
    """Answers like the API; ``turn_problem`` or ``fail`` make it refuse or go away."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.conversations = 0
        self.turn_problem: dict | None = None
        self.down = False
        self.rewrite: str | None = None

    def bodies(self, path_part: str) -> list[dict]:
        return [
            json.loads(r.content) for r in self.requests if path_part in r.url.path and r.content
        ]

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        self.requests.append(request)
        path = request.url.path
        if path == "/v1/index":
            return httpx.Response(200, json=INDEX)
        if path == "/v1/conversations" and request.method == "POST":
            self.conversations += 1
            return httpx.Response(201, json={**CONVERSATION, "id": f"conv_{self.conversations}"})
        if path.endswith("/turns/stream"):
            if self.turn_problem is not None:
                return httpx.Response(
                    self.turn_problem["status"],
                    json=self.turn_problem,
                    headers={"content-type": "application/problem+json"},
                )
            body = json.loads(request.content)
            rewritten = None if body.get("standalone") else self.rewrite
            events = [
                (
                    "condensed",
                    {
                        "interpreted_as": rewritten or body["question"],
                        "standalone": rewritten is None,
                    },
                )
            ]
            events += [("progress", p) for p in PROGRESS]
            events.append(("answer", answer(body["question"], rewritten)))
            return httpx.Response(
                200, content=sse(events), headers={"content-type": "text/event-stream"}
            )
        if path == "/v1/source":
            return httpx.Response(200, json=SOURCE)
        if path == "/v1/feedback":
            return httpx.Response(202)
        return httpx.Response(404, json=problem("not-found", 404))
