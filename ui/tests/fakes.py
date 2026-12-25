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
    "evaluated": {"repo": "fastapi", "release": "0.165.2", "commit": COMMIT},
    "state": "ready",
    "detail": None,
    "sign_in_required": False,
}
ME = {
    "email": "a@x.io",
    "role": "user",
    "status": "approved",
    "budget_usd": 0.3,
    "spent_usd": 0.0031,
    "reserved_usd": 0.0,
    "remaining_usd": 0.2969,
}
BOSS = {**ME, "email": "boss@x.io", "role": "admin"}


def admin_user(number: int, email: str, status: str, **changes: Any) -> dict[str, Any]:
    return {
        **ME,
        "id": number,
        "email": email,
        "status": status,
        "created_at": "2026-12-22T10:00:00+00:00",
        "decided_at": None,
        "last_seen_at": None,
        "email_error": None,
        **changes,
    }


LEDGER = [
    {"kind": "run", "usd": 0.0031, "at": "2026-12-22T11:00:00+00:00", "actor": "system"},
    {"kind": "set", "usd": -0.1, "at": "2026-12-22T12:00:00+00:00", "actor": "user:1"},
]
SESSION_OUT = {
    "session_token": "session-of-a",
    "expires_at": "2027-01-21T10:00:00+00:00",
    "me": ME,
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


def example(case: str, question: str, about: str) -> dict[str, Any]:
    recorded = answer(question)
    return {
        "case": case,
        "about": about,
        "answer": {
            **recorded,
            "id": case,
            "trace": {"id": None, "url": None},
            "usage": {"elapsed_ms": 4200.0, "cost_usd": None},
        },
        "sources": [SOURCE],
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


EXAMPLES = {
    "recorded_at": "2026-12-25T00:00:00+00:00",
    "questions": 102,
    "runs": 1,
    "fully_correct": 0.663,
    "headline": {
        "questions": 90,
        "answer_score": 91.7,
        "no_wrong_claim": 0.967,
        "missing_features": 12,
        "invented": 0,
        "answered_by": "Claude Haiku 5.5",
        "judged_by": "Claude Sonnet 5.6",
        "measured_on": "0.165.2",
    },
    "examples": [
        example("structural-002", "Which classes build on HTTPBase?", "From the code graph"),
        example("lookup-001", "What happens when validation fails?", "A fact"),
    ],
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
        self.index: dict = {}  # what /v1/index says besides INDEX
        self.requests: list[httpx.Request] = []
        self.conversations = 0
        self.turn_problem: dict | None = None
        self.down = False
        self.rewrite: str | None = None
        self.sign_in = False  # APP_USER_AUTH=on
        self.sessions = {"session-of-a": ME, "session-of-boss": BOSS}
        self.links = {"link-a": "session-of-a", "link-boss": "session-of-boss"}
        self.refuse: dict[str, dict] = {}  # path ending -> the problem it answers
        self.users = [
            admin_user(1, "boss@x.io", "approved", role="admin"),
            admin_user(2, "new@x.io", "pending"),
            admin_user(3, "a@x.io", "approved", email_error="422 invalid to"),
            admin_user(4, "old@x.io", "revoked"),
        ]

    def people(self, request: httpx.Request) -> httpx.Response | None:
        """The routes for people and the admin; None for any other."""
        path, method = request.url.path, request.method
        me = self.sessions.get(request.headers.get("x-user-session", ""))
        body = json.loads(request.content) if request.content else {}
        for ending, refusal in self.refuse.items():
            if path.endswith(ending):
                return httpx.Response(refusal["status"], json=refusal)
        if path == "/v1/access-requests":
            return httpx.Response(202, json={"status": "received"})
        if path == "/v1/auth/links":
            return httpx.Response(202, json={"status": "sent-if-allowed"})
        if path == "/v1/auth/sessions":
            session = self.links.pop(body["token"], None)
            if session is None:
                return httpx.Response(400, json=problem("link-invalid", 400))
            out = {**SESSION_OUT, "session_token": session, "me": self.sessions[session]}
            return httpx.Response(201, json=out)
        if path == "/v1/examples":
            return httpx.Response(200, json=EXAMPLES)
        if path == "/v1/index":
            return httpx.Response(
                200, json={**INDEX, "sign_in_required": self.sign_in, **self.index}
            )
        if self.sign_in and me is None:
            return httpx.Response(401, json=problem("session-required", 401))
        if path == "/v1/me":
            return httpx.Response(200, json=me)
        if path == "/v1/auth/sessions/current":
            del self.sessions[request.headers["x-user-session"]]
            return httpx.Response(204)
        if not path.startswith("/v1/admin"):
            return None
        if me["role"] != "admin":
            return httpx.Response(403, json=problem("forbidden", 403))
        if path == "/v1/admin/users":
            taken = sum(u["status"] == "approved" and u["role"] == "user" for u in self.users)
            return httpx.Response(
                200, json={"users": self.users, "places_taken": taken, "places": 10}
            )
        if path == "/v1/admin/invites":
            self.users.append(admin_user(9, body["email"], "approved"))
            return httpx.Response(200, json=self.users[-1])
        number, _, action = path.removeprefix("/v1/admin/users/").partition("/")
        user = next(u for u in self.users if u["id"] == int(number))
        if method == "DELETE":
            self.users.remove(user)
            return httpx.Response(204)
        if action == "ledger":
            return httpx.Response(200, json=[{**r, "trace_id": None} for r in LEDGER])
        states = {"approve": "approved", "restore": "approved", "reject": "rejected"}
        user["status"] = {**states, "revoke": "revoked"}.get(action, user["status"])
        return httpx.Response(200, json=user)

    def bodies(self, path_part: str) -> list[dict]:
        return [
            json.loads(r.content) for r in self.requests if path_part in r.url.path and r.content
        ]

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        self.requests.append(request)
        path = request.url.path
        if (answered := self.people(request)) is not None:
            return answered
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
