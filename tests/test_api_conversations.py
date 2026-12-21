"""Stage 10.7: conversations through the API, with a fake condenser and a fake agent."""

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from codegraph.api.app import create_app
from codegraph.api.auth import hash_key
from codegraph.api.store import SqliteStore
from codegraph.config.settings import ApiKeyEntry
from codegraph.conversation.condenser import Condensation
from tests.test_api import (
    KEY,
    QUESTION,
    FakeAgent,
    api_settings,
    build_served,
    build_upstream,
    is_problem,
    sse_events,
)
from tests.test_api_hardening import SlowAgent, _loader, wait_until

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")

OTHER_KEY = "cgk_other"
UI_KEY = "cgk_web"
KEYS = [
    ApiKeyEntry(id="tester", sha256=hash_key(KEY), kind="client"),
    ApiKeyEntry(id="other", sha256=hash_key(OTHER_KEY), kind="client"),
    ApiKeyEntry(id="web", sha256=hash_key(UI_KEY), kind="ui"),
]
REWRITTEN = "Which functions call pkg.a.f?"


class FakeCondenser:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail = fail

    def condense(self, question, history, *, session_id=None, as_written=False) -> Condensation:
        self.calls.append(
            {"question": question, "history": list(history), "session_id": session_id}
        )
        if as_written or not history:
            return Condensation(question=question, standalone=True)
        if self.fail:
            return Condensation(question=question, standalone=True, called=True, error="boom")
        return Condensation(
            question=REWRITTEN,
            standalone=False,
            called=True,
            cost_usd=0.0002,
            trace_id="cd" * 16,
            source="model",
        )


@pytest.fixture(scope="module")
def upstream(tmp_path_factory: pytest.TempPathFactory):
    return build_upstream(tmp_path_factory)


@pytest.fixture(scope="module")
def served(upstream, tmp_path_factory: pytest.TempPathFactory):
    return build_served(upstream, tmp_path_factory)


def make(served, *, agent=None, condenser=None, store=None, **changes: Any):
    agent = agent or FakeAgent()
    condenser = condenser or FakeCondenser()
    store = store or SqliteStore(":memory:")
    app = create_app(
        api_settings(served[0], app_api_keys=KEYS, **changes),
        loader=_loader(served, agent),
        store=store,
        client=served[1],
        condenser=condenser,
    )
    client = TestClient(app, headers={"Authorization": f"Bearer {KEY}"})
    return client, agent, condenser, store


def new_conversation(client: TestClient) -> str:
    response = client.post("/v1/conversations")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["turns"] == [] and body["id"].startswith("conv_")
    return body["id"]


def test_a_follow_up_is_made_standalone_and_answered(served) -> None:
    client, agent, condenser, store = make(served)
    with client:
        conversation = new_conversation(client)
        first = client.post(f"/v1/conversations/{conversation}/turns", json={"question": QUESTION})
        assert first.status_code == 200, first.text
        assert first.json()["interpreted_as"] == QUESTION
        second = client.post(
            f"/v1/conversations/{conversation}/turns", json={"question": "Who calls it?"}
        )
        assert second.status_code == 200
        body = second.json()
        assert body["interpreted_as"] == REWRITTEN
        assert body["usage"]["cost_usd"] == pytest.approx(0.003 + 0.0002)
        listed = client.get(f"/v1/conversations/{conversation}").json()
        wait_until(lambda: store.spent_today() >= 0.0062 - 1e-9)
    # The agent answered the user's first question as written and the rewrite of the second.
    assert [c["question"] for c in agent.calls] == [QUESTION, REWRITTEN]
    first_attrs, second_attrs = (c["trace_attributes"] for c in agent.calls)
    assert first_attrs["session_id"] == conversation and "conversation" in first_attrs["tags"]
    assert second_attrs["metadata"]["condense_trace_id"] == "cd" * 16
    # The condenser saw the first turn: its question, answer and the names it cited.
    (history,) = condenser.calls[1]["history"]
    assert history.question == QUESTION and history.cited == ("pkg.a.f",)
    assert history.answer.startswith("`test_f` calls it")
    assert condenser.calls[1]["session_id"] == conversation
    assert [t["question"] for t in listed["turns"]] == [QUESTION, "Who calls it?"]
    assert listed["turns"][1]["interpreted_as"] == REWRITTEN
    assert listed["turns"][1]["answer"]["citations"][0]["qualified_name"] == "pkg.a.f"
    assert store.spent_today() == pytest.approx(0.003 * 2 + 0.0002)


def test_standalone_skips_the_condenser(served) -> None:
    client, agent, _, _ = make(served)
    with client:
        conversation = new_conversation(client)
        client.post(f"/v1/conversations/{conversation}/turns", json={"question": QUESTION})
        kept = client.post(
            f"/v1/conversations/{conversation}/turns",
            json={"question": "Who calls it?", "standalone": True},
        ).json()
    assert (
        kept["interpreted_as"] == "Who calls it?" and agent.calls[1]["question"] == "Who calls it?"
    )


def test_a_failed_condenser_still_answers_the_question_as_written(served) -> None:
    client, _, _, _ = make(served, condenser=FakeCondenser(fail=True))
    with client:
        conversation = new_conversation(client)
        client.post(f"/v1/conversations/{conversation}/turns", json={"question": QUESTION})
        answer = client.post(
            f"/v1/conversations/{conversation}/turns", json={"question": "Who calls it?"}
        )
        metrics = client.app.state.ctx.metrics.condensations
        assert metrics.labels("error")._value.get() == 1
        assert metrics.labels("skipped")._value.get() == 1
    assert answer.status_code == 200 and answer.json()["interpreted_as"] == "Who calls it?"


def test_the_turn_stream_sends_condensed_first(served) -> None:
    client, _, _, _ = make(served)
    with client:
        conversation = new_conversation(client)
        client.post(f"/v1/conversations/{conversation}/turns", json={"question": QUESTION})
        response = client.post(
            f"/v1/conversations/{conversation}/turns/stream",
            json={"question": "Who calls it?", "debug": True},
        )
    events = sse_events(response.text)
    assert [e["event"] for e in events] == ["condensed", "progress", "progress", "answer"]
    assert events[0]["data"] == {"interpreted_as": REWRITTEN, "standalone": False}
    answer = events[-1]["data"]
    assert answer["interpreted_as"] == REWRITTEN
    assert answer["debug"]["condense"]["source"] == "model"


def test_conversations_belong_to_their_key_expire_and_fill_up(served) -> None:
    client, _, _, store = make(served, app_conversation_max_turns=1)
    other = {"Authorization": f"Bearer {OTHER_KEY}"}
    with client:
        conversation = new_conversation(client)
        for method, path in (
            ("get", f"/v1/conversations/{conversation}"),
            ("delete", f"/v1/conversations/{conversation}"),
            ("post", f"/v1/conversations/{conversation}/turns"),
        ):
            kwargs = {"json": {"question": QUESTION}} if method == "post" else {}
            is_problem(getattr(client, method)(path, headers=other, **kwargs), 404, "not-found")
        assert (
            client.post(
                f"/v1/conversations/{conversation}/turns", json={"question": QUESTION}
            ).status_code
            == 200
        )
        full = client.post(f"/v1/conversations/{conversation}/turns", json={"question": QUESTION})
        is_problem(full, 409, "conversation-full")
        assert client.delete(f"/v1/conversations/{conversation}").status_code == 204
        is_problem(client.get(f"/v1/conversations/{conversation}"), 404, "not-found")
        is_problem(client.get("/v1/conversations/conv_nope"), 404, "not-found")

    expired = store.create_conversation("tester", ttl_s=60, now=time.time() - 120)
    assert store.conversation(expired.id, "tester") is None  # and it is deleted
    assert store.turn_count(expired.id) == 0


def test_turns_count_toward_the_rate_limit(served) -> None:
    client, _, _, _ = make(served, app_rate_limit_per_minute=2)
    with client:
        conversation = new_conversation(client)
        for _ in range(2):
            assert (
                client.post(
                    f"/v1/conversations/{conversation}/turns", json={"question": QUESTION}
                ).status_code
                == 200
            )
        limited = client.post(
            f"/v1/conversations/{conversation}/turns", json={"question": QUESTION}
        )
        is_problem(limited, 429, "rate-limited")
        is_problem(client.post("/v1/ask", json={"question": QUESTION}), 429, "rate-limited")


def test_a_turn_past_its_deadline_is_still_saved(served, tmp_path) -> None:
    agent = SlowAgent(sleep_s=0.6)
    client, _, _, store = make(
        served, agent=agent, store=SqliteStore(tmp_path / "app.sqlite"), app_run_timeout_s=0.2
    )
    with client:
        conversation = new_conversation(client)
        late = client.post(f"/v1/conversations/{conversation}/turns", json={"question": QUESTION})
        is_problem(late, 504, "run-timeout")
        wait_until(lambda: store.turn_count(conversation) == 1)
        wait_until(lambda: client.app.state.ctx.slots.running == 0)
        turns = client.get(f"/v1/conversations/{conversation}").json()["turns"]
    assert turns[0]["answer"]["status"] == "answered"


def test_the_window_limits_what_the_condenser_sees(served) -> None:
    client, _, condenser, _ = make(served, app_conversation_window=2)
    with client:
        conversation = new_conversation(client)
        for i in range(4):
            client.post(
                f"/v1/conversations/{conversation}/turns", json={"question": f"q{i} {QUESTION}"}
            )
    assert [len(c["history"]) for c in condenser.calls] == [0, 1, 2, 2]
    assert condenser.calls[-1]["history"][0].question.startswith("q1")


def test_one_visitor_of_the_ui_cannot_reach_anothers_conversation(served) -> None:
    """10.14: every visitor of the UI shares its key, so a conversation belongs to the key's
    end user, not the key alone."""
    client, _, _, _ = make(served)
    alice = {"Authorization": f"Bearer {UI_KEY}", "X-End-User": "alice"}
    bob = {"Authorization": f"Bearer {UI_KEY}", "X-End-User": "bob"}
    with client:
        created = client.post("/v1/conversations", headers=alice)
        assert created.status_code == 201
        conversation = created.json()["id"]
        assert client.get(f"/v1/conversations/{conversation}", headers=alice).status_code == 200
        for headers in (bob, {"Authorization": f"Bearer {UI_KEY}"}):
            response = client.get(f"/v1/conversations/{conversation}", headers=headers)
            is_problem(response, 404, "not-found")
