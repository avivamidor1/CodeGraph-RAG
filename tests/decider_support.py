"""Test helpers for the decision layer: a recording Langfuse, a scripted backend, and
recorded service responses."""

import hashlib
import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import httpx2
import pytest
from langchain_core.documents import Document

from codegraph.decider import (
    CallLog,
    ChunkGrade,
    ContextState,
    DeciderError,
    GradeAnswer,
    GroundingAnswer,
    PlanAnswer,
    RouteDecision,
    SentenceVerdict,
    SufficiencyDecision,
    TestsDecision,
)


class RecordingLangfuse:
    """Records every observation opened, with its fields and updates, and its parent."""

    def __init__(self) -> None:
        self.observations: list[dict[str, Any]] = []
        # The open observations, per context like OpenTelemetry's current span: parallel
        # LangGraph branches run in copied contexts, so each sees only its own parents.
        self._stack: ContextVar[tuple[dict[str, Any], ...]] = ContextVar(
            f"recording-langfuse-{id(self)}", default=()
        )

    @contextmanager
    def start_as_current_observation(
        self, *, as_type: str, name: str, **fields: Any
    ) -> Iterator[Any]:
        stack = self._stack.get()
        record = {
            "as_type": as_type,
            "name": name,
            "parent": stack[-1]["name"] if stack else None,
            **fields,
        }
        self.observations.append(record)
        token = self._stack.set((*stack, record))

        class Span:
            def update(self, **kwargs: Any) -> "Span":
                record.update(kwargs)
                return self

        try:
            yield Span()
        finally:
            self._stack.reset(token)

    def get_current_trace_id(self) -> str:
        return "trace-1"

    def get_trace_url(self, *, trace_id: str) -> str:
        return f"http://langfuse.test/traces/{trace_id}"

    def flush(self) -> None:
        pass

    def named(self, name: str) -> list[dict[str, Any]]:
        return [o for o in self.observations if o["name"] == name]

    def of_type(self, as_type: str) -> list[dict[str, Any]]:
        return [o for o in self.observations if o["as_type"] == as_type]


class ScriptedBackend:
    """A deterministic backend: decisions from simple rules, one traced call per decision.

    ``fail`` makes every call raise ``DeciderError``; ``malformed`` makes the grader and the
    grounding check answer for the wrong items, which the frame must refuse.
    """

    def __init__(
        self,
        name: str = "scripted",
        *,
        model: str = "scripted-1",
        reported_model: str = "scripted-1.0.0",
        fail: bool = False,
        malformed: bool = False,
    ) -> None:
        self.name = name
        self.model = model
        self.reported_model = reported_model
        self.fail = fail
        self.malformed = malformed
        self.requests: list[tuple[str, Any]] = []
        self.states: list[ContextState] = []

    @property
    def cache_identity(self) -> str:
        return f"{self.model}|fail={self.fail}|malformed={self.malformed}"

    def _call(self, calls: CallLog, method: str, payload: Any, output: Any) -> None:
        self.requests.append((method, payload))
        with calls.generation(f"{self.name}.{method}", model=self.model, input=payload) as gen:
            if self.fail:
                raise DeciderError("scripted failure", backend=self.name)
            gen.record(
                model=self.reported_model,
                usage={"input": 100, "output": 10},
                output=output,
                request_id=f"req-{len(self.requests)}",
            )

    def plan(self, question: str, calls: CallLog) -> PlanAnswer:
        lowered = question.lower()
        if "which" in lowered and ("call" in lowered or "inherit" in lowered):
            route = "structural"
        elif " and where" in lowered or "how does" in lowered:
            route = "both"
        else:
            route = "lookup"
        tests = "only" if "test" in lowered else "include"
        answer = PlanAnswer(
            route=RouteDecision(label=route, confidence=0.8, probabilities={route: 0.85}),
            tests=TestsDecision(label=tests, confidence=0.6),
        )
        self._call(calls, "plan", {"question": question}, answer.model_dump())
        return answer

    def grade_context(self, question: str, state: ContextState, calls: CallLog) -> GradeAnswer:
        self.states.append(state)
        words = {w.strip("?,.").lower() for w in question.split() if len(w) > 3}
        grades = []
        for chunk in state.chunks:
            hits = sum(w in chunk.text.lower() for w in words)
            label = "relevant" if hits >= 2 else "partial" if hits == 1 else "irrelevant"
            grades.append(ChunkGrade(chunk_id=chunk.chunk_id, label=label, confidence=0.7))
        if self.malformed:
            grades = list(reversed(grades))
        sufficient = any(g.label == "relevant" for g in grades)
        answer = GradeAnswer(
            chunks=tuple(grades),
            sufficient=SufficiencyDecision(
                sufficient=sufficient, confidence=0.5, probability=0.75 if sufficient else 0.25
            ),
        )
        self._call(calls, "grade_context", state.payload(), answer.model_dump())
        return answer

    def check_grounding(
        self, question: str, sentences: Sequence[str], state: ContextState, calls: CallLog
    ) -> GroundingAnswer:
        self.states.append(state)
        text = " ".join(c.text for c in state.chunks).lower()
        verdicts = []
        for index, sentence in enumerate(sentences):
            numbers = [w for w in sentence.replace(",", " ").split() if w.isdigit()]
            supported = all(n in text for n in numbers)
            verdicts.append(
                SentenceVerdict(index=index, text=sentence, supported=supported, confidence=0.9)
            )
        if self.malformed:
            verdicts = verdicts[:-1]
        answer = GroundingAnswer(sentences=tuple(verdicts))
        self._call(calls, "check_grounding", {"sentences": list(sentences)}, answer.model_dump())
        return answer


def document(chunk_id: str, text: str, location: str = "x.py:1-2") -> Document:
    return Document(
        page_content=text,
        metadata={"chunk_id": chunk_id, "qualified_name": chunk_id, "location": location},
    )


QUESTION = "What status code does the validation error handler return?"
DOCUMENTS = (
    document(
        "fastapi.exception_handlers.request_validation_exception_handler",
        "async def request_validation_exception_handler(request, exc):\n"
        "    return JSONResponse(status_code=422, content={'detail': exc.errors()})",
        "fastapi/exception_handlers.py:20-26",
    ),
    document("fastapi.utils.is_body_allowed_for_status_code", "def is_body_allowed(...): ..."),
    document("docs/en/docs/features.md#speed", "FastAPI is very fast."),
)
ANSWER = (
    "No. The validation error handler returns status 422 with the errors as detail "
    "(fastapi/exception_handlers.py:20-26). It is registered with setdefault in "
    "FastAPI.__init__ (fastapi/applications.py:1026-1032)."
)


# --- Recorded service responses ----------------------------------------------------------------


def request_key(request: httpx2.Request) -> str:
    """The request's path and its JSON body, canonical: what a recording is looked up by."""
    body = json.loads(request.content or b"{}")
    text = request.url.path + "\n" + json.dumps(body, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Recordings:
    """Real responses keyed by request, served by an ``httpx2.MockTransport`` handler.

    In record mode, a request without a recording goes to the real service and is saved
    (``save``); otherwise it fails and says how to record, so a changed request is never
    answered with a stale response. Only missing recordings are ever fetched.
    """

    def __init__(self, path: Path, *, record: bool, how: str, id_header: str = "") -> None:
        self.path = path
        self.how = how
        self.id_header = id_header
        self.entries: dict[str, Any] = (
            json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        )
        self.real = httpx2.HTTPTransport() if record else None
        self.changed = False

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        key = request_key(request)
        if self.real is not None and key not in self.entries:
            response = self.real.handle_request(request)
            response.read()
            self.entries[key] = {
                "status": response.status_code,
                "request_id": response.headers.get(self.id_header) if self.id_header else None,
                "body": json.loads(response.content),
            }
            self.changed = True
        entry = self.entries.get(key)
        if entry is None:
            pytest.fail(f"no recorded response for this request: {self.how}")
        headers = {"content-type": "application/json"}
        if entry["request_id"]:
            headers[self.id_header] = entry["request_id"]
        return httpx2.Response(entry["status"], json=entry["body"], headers=headers)

    def save(self) -> None:
        """Merge into the file, so test modules recording into one file keep each other's."""
        if self.changed:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            on_disk = (
                json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
            )
            merged = {**on_disk, **self.entries}
            self.path.write_text(
                json.dumps(merged, indent=1, sort_keys=True, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
