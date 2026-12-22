"""12.4: a signed-in user's budget through the API (SQLite, a fake agent and condenser)."""

import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient

from codegraph.agent.models import StepRecord
from codegraph.api.app import create_app
from codegraph.api.budget import check_prices
from codegraph.api.store import SqliteStore
from codegraph.config import Settings
from codegraph.target import ServeConfigError
from tests.test_accounts_api import KEYS, UI_KEY, RecordingMailer
from tests.test_api import (
    KEY,
    QUESTION,
    TRACE,
    FakeAgent,
    api_settings,
    build_served,
    build_upstream,
    is_problem,
    sse_events,
)
from tests.test_api_conversations import FakeCondenser
from tests.test_api_hardening import SlowAgent, _loader, wait_until

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")


@pytest.fixture(scope="module")
def upstream(tmp_path_factory: pytest.TempPathFactory):
    return build_upstream(tmp_path_factory)


@pytest.fixture(scope="module")
def served(upstream, tmp_path_factory: pytest.TempPathFactory):
    return build_served(upstream, tmp_path_factory)


class UnpricedAgent(FakeAgent):
    def stream(self, *args: Any, **kwargs: Any):
        for item in super().stream(*args, **kwargs):
            if hasattr(item, "answer"):
                call = {"source": "decider", "model": "jev-9.0.0", "cost_usd": None}
                step = StepRecord(node="route", cost_usd=None, calls=(call,))
                item = item.model_copy(update={"cost_usd": None, "steps": (step,)})
            yield item


class Budgeted:
    """The app with user auth on and one signed-in user."""

    def __init__(self, served, *, agent=None, condenser=None, store=None, budget=0.30, **changes):
        self.store = store or SqliteStore(":memory:")
        self.agent = agent or FakeAgent()
        self.mailer = RecordingMailer()
        self.app = create_app(
            api_settings(
                served[0],
                **{
                    "app_api_keys": KEYS,
                    "app_user_auth": "on",
                    "app_rate_limit_per_minute": 1000,
                    **changes,
                },
            ),
            loader=_loader(served, self.agent),
            store=self.store,
            client=served[1],
            condenser=condenser or FakeCondenser(),
            mailer=self.mailer,
        )
        self.id, self.session = self.person("a@x.io", budget)
        self.client = TestClient(self.app)

    def person(self, email: str, budget: float) -> tuple[int, str]:
        micros = round(budget * 1_000_000)
        user = self.store.create_user(email, status="approved", budget_micros=micros, actor="t")
        token = self.store.issue_token(user.id, "sign-in", 60)
        return user.id, self.store.redeem_token(token, 3600).session_token

    def __enter__(self) -> "Budgeted":
        self.client.__enter__()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.client.__exit__(None, None, None)

    def post(self, path: str = "/v1/ask", *, session: str | None = None, **body: Any):
        return self.client.post(
            path,
            json={"question": QUESTION, **body},
            headers={
                "Authorization": f"Bearer {UI_KEY}",
                "X-User-Session": session or self.session,
            },
        )

    def me(self) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {UI_KEY}", "X-User-Session": self.session}
        return self.client.get("/v1/me", headers=headers).json()

    @property
    def user(self):
        return self.store.user(self.id)

    @property
    def kinds(self) -> list[tuple[str, int]]:
        return [(r.kind, r.micros) for r in self.store.ledger(self.id)]


def test_an_answer_is_charged_before_it_is_returned(served) -> None:
    with Budgeted(served) as demo:
        assert demo.post().status_code == 200
        me = demo.me()  # no waiting: the answer comes after the money has moved
        assert me["spent_usd"] == 0.003 and me["reserved_usd"] == 0.0
        assert me["remaining_usd"] == pytest.approx(0.297)
        events = sse_events(demo.post("/v1/ask/stream").text)
        assert events[-1]["event"] == "answer"
        assert demo.me()["spent_usd"] == 0.006
        for _ in range(5):  # one question right after another is never "in progress"
            assert demo.post().status_code == 200
    (first, *_) = demo.store.ledger(demo.id)
    assert (first.kind, first.micros, first.trace_id) == ("run", 3_000, TRACE)
    assert demo.store.spent_today() == pytest.approx(0.021)  # counted once in the day's spend


def test_a_used_up_budget_refuses_with_what_is_left(served) -> None:
    with Budgeted(served, budget=0.032) as demo:
        assert demo.post().status_code == 200
        body = is_problem(demo.post(), 403, "user-budget-exhausted")
        assert body["remaining_usd"] == pytest.approx(0.029) and "retry_after" not in body
        is_problem(demo.post("/v1/ask/stream"), 403, "user-budget-exhausted")
        assert len(demo.agent.calls) == 1
        assert demo.user.reserved_micros == 0
        # another user and a client key are not affected
        _, other = demo.person("b@x.io", 0.30)
        assert demo.post(session=other).status_code == 200
        key = {"Authorization": f"Bearer {KEY}"}
        assert demo.client.post("/v1/ask", json={"question": QUESTION}, headers=key).is_success


def test_parallel_questions_run_one_at_a_time_and_never_overspend(served) -> None:
    agent = SlowAgent()
    with Budgeted(served, agent=agent, budget=0.05) as demo:
        first: list[Any] = []
        thread = threading.Thread(target=lambda: first.append(demo.post()))
        thread.start()
        assert agent.started.wait(5)
        assert demo.me()["reserved_usd"] == 0.03
        refused = []
        others = [threading.Thread(target=lambda: refused.append(demo.post())) for _ in range(6)]
        for t in others:
            t.start()
        for t in others:
            t.join(5)
        assert len(refused) == 6
        for response in refused:
            is_problem(response, 409, "run-in-progress")
            assert response.headers["retry-after"] == "5"
        agent.release.set()
        thread.join(5)
        assert first[0].status_code == 200
        assert demo.kinds == [("run", 3_000)]


def test_a_run_past_its_deadline_still_settles(served) -> None:
    with Budgeted(served, agent=SlowAgent(sleep_s=0.6), app_run_timeout_s=0.2) as demo:
        is_problem(demo.post(), 504, "run-timeout")
        assert demo.user.reserved_micros == 30_000  # its thread is still running
        is_problem(demo.post(), 409, "run-in-progress")
        wait_until(lambda: demo.kinds == [("run", 3_000)])
        assert demo.user.reserved_micros == 0


def test_a_failed_run_and_an_unpriced_one_cost_the_reserve(served) -> None:
    with Budgeted(served, agent=FakeAgent(fail_after=1)) as demo:
        is_problem(demo.post(), 500, "internal")
        wait_until(lambda: demo.kinds == [("run", 30_000)])
    with Budgeted(served, agent=UnpricedAgent()) as demo:
        assert demo.post().status_code == 200
        assert demo.kinds == [("run", 30_000)]
        assert demo.store.spent_today() == pytest.approx(0.03)  # the day's cap counts it too


def test_the_admin_is_told_once_a_day_of_a_model_without_a_price(served, monkeypatch) -> None:
    from codegraph.api import app as app_module

    with Budgeted(served, agent=UnpricedAgent(), app_admin_email="boss@x.io") as demo:
        assert demo.post().status_code == 200
        assert demo.post().status_code == 200
        wait_until(lambda: len(demo.mailer.of("unknown-cost")) == 1)
        (alert,) = demo.mailer.of("unknown-cost")
        assert alert.to == "boss@x.io" and "jev-9.0.0" in alert.text
        assert QUESTION not in alert.text
        monkeypatch.setattr(app_module, "ALERT_EVERY_S", 0.0)  # a day later
        assert demo.post().status_code == 200
        wait_until(lambda: len(demo.mailer.of("unknown-cost")) == 2)
    with Budgeted(served, app_admin_email="boss@x.io") as demo:  # a priced run: no alert
        assert demo.post().status_code == 200
    assert demo.mailer.of("unknown-cost") == []


def test_only_the_admin_gets_trace_links(served) -> None:
    with Budgeted(served, app_admin_email="boss@x.io") as demo:
        boss = demo.store.user_by_email("boss@x.io")
        token = demo.store.issue_token(boss.id, "sign-in", 60)
        admin = demo.store.redeem_token(token, 3600).session_token
        for session, linked in ((demo.session, False), (admin, True)):
            headers = {"Authorization": f"Bearer {UI_KEY}", "X-User-Session": session}
            made = demo.client.post("/v1/conversations", headers=headers).json()["id"]
            turns = f"/v1/conversations/{made}/turns"
            answers = [
                demo.post(session=session).json(),
                demo.post(turns, session=session).json(),
                sse_events(demo.post("/v1/ask/stream", session=session).text)[-1]["data"],
                sse_events(demo.post(f"{turns}/stream", session=session).text)[-1]["data"],
                demo.client.get(f"/v1/conversations/{made}", headers=headers).json()["turns"][0][
                    "answer"
                ],
            ]
            for answer in answers:
                assert answer["trace"]["id"] == TRACE  # feedback needs it
                assert bool(answer["trace"]["url"]) is linked


def test_no_free_slot_gives_the_money_back(served) -> None:
    agent = SlowAgent()
    with Budgeted(served, agent=agent, app_max_concurrent_runs=1, app_max_queued_runs=0) as demo:
        thread = threading.Thread(target=demo.post)
        thread.start()
        assert agent.started.wait(5)
        other, session = demo.person("b@x.io", 0.30)
        is_problem(demo.post(session=session), 503, "overloaded")
        wait_until(lambda: demo.store.user(other).reserved_micros == 0)
        assert demo.store.ledger(other) == []
        agent.release.set()
        thread.join(5)


def test_a_turn_is_one_charge_with_the_condenser_in_it(served) -> None:
    with Budgeted(served) as demo:
        path = f"/v1/conversations/{demo.post('/v1/conversations').json()['id']}/turns"
        assert demo.post(path).status_code == 200  # a first turn: no condenser call
        assert demo.post(path + "/stream").status_code == 200
        assert demo.kinds == [("turn", 3_000), ("turn", 3_200)]
        assert demo.store.spent_today() == pytest.approx(0.0062)


class CrashingCondenser(FakeCondenser):
    def condense(self, *args: Any, **kwargs: Any):
        raise RuntimeError("boom")


def test_a_condenser_that_fails_is_charged_at_the_reserve(served) -> None:
    # An API error after the call: the question goes as written, but the call's cost is unknown.
    with Budgeted(served, condenser=FakeCondenser(fail=True)) as demo:
        path = f"/v1/conversations/{demo.post('/v1/conversations').json()['id']}/turns"
        demo.post(path)
        assert demo.post(path).status_code == 200
        assert demo.kinds == [("turn", 3_000), ("turn", 30_000)]
    with Budgeted(served, condenser=CrashingCondenser()) as demo:
        path = f"/v1/conversations/{demo.post('/v1/conversations').json()['id']}/turns"
        is_problem(demo.post(path), 500, "internal")
        wait_until(lambda: demo.kinds == [("turn", 30_000)])
        assert demo.app.state.ctx.slots.running == 0 and demo.agent.calls == []


def test_an_agent_that_cannot_start_costs_nothing(served, monkeypatch) -> None:
    with Budgeted(served) as demo:

        def broken(*args: Any, **kwargs: Any):
            raise RuntimeError("no threads")

        monkeypatch.setattr(demo.app.state.ctx.executor, "start", broken)
        with pytest.raises(RuntimeError):
            demo.post()
        wait_until(lambda: demo.user.reserved_micros == 0)
        assert demo.kinds == [] and demo.app.state.ctx.slots.running == 0


def test_a_run_lost_in_a_crash_is_charged_at_startup(served) -> None:
    store = SqliteStore(":memory:")
    demo = Budgeted(served, store=store)
    store.reserve("lost", demo.id, 30_000, now=1_000.0)  # the process died here
    with demo:
        assert demo.kinds == [("expired", 30_000)]
        assert demo.post().status_code == 200


def test_a_lost_reservation_does_not_lock_its_user_out_until_a_restart(served) -> None:
    with Budgeted(served) as demo:
        demo.store.reserve("lost", demo.id, 30_000, now=1_000.0)
        assert demo.post().status_code == 200
        assert demo.kinds == [("expired", 30_000), ("run", 3_000)]


def test_a_settle_that_fails_is_tried_again(served, monkeypatch) -> None:
    monkeypatch.setattr("codegraph.api.budget.SETTLE_DELAYS_S", (0.01, 0.01))
    with Budgeted(served) as demo:
        settle, tries = demo.store.settle, []

        def flaky(*args: Any, **kwargs: Any):
            tries.append(1)
            if len(tries) < 3:
                raise ConnectionError("the database went away")
            return settle(*args, **kwargs)

        monkeypatch.setattr(demo.store, "settle", flaky)
        assert demo.post().status_code == 200
        assert len(tries) == 3 and demo.kinds == [("run", 3_000)]


def test_an_overshot_budget_is_shown_as_zero(served) -> None:
    with Budgeted(served, budget=0.03) as demo:
        demo.store.reserve("r", demo.id, 30_000)
        demo.store.settle("r", micros=40_000, kind="run")
        assert demo.me()["remaining_usd"] == 0.0 and demo.me()["spent_usd"] == 0.04
        assert is_problem(demo.post(), 403, "user-budget-exhausted")["remaining_usd"] == 0.0


def test_startup_refuses_models_without_prices(served) -> None:
    base = Settings(_env_file=None)
    check_prices(base)  # the defaults all have one
    for change, name in (
        ({"answer_llm_model": "claude-new"}, "claude-new"),
        ({"condense_llm_model": "claude-tiny"}, "claude-tiny"),
        ({"llm_prices_per_mtok": {"claude-haiku-5-5": {}}}, "jev-latest"),
        ({"embedding_model": "voyage-new"}, "voyage-new"),
        ({"reranker_model": "rerank-9"}, "rerank-9"),
    ):
        with pytest.raises(ServeConfigError, match=name):
            check_prices(base.model_copy(update=change))
    local = {"embedding_provider": "local", "reranker_provider": "local"}
    check_prices(base.model_copy(update={**local, "voyage_prices_per_mtok": {}}))
    with pytest.raises(ServeConfigError, match="claude-new"):
        Budgeted(served, answer_llm_model="claude-new").__enter__()


def test_the_demo_takes_ten_users_by_default() -> None:
    assert Settings(_env_file=None).app_max_users == 10
