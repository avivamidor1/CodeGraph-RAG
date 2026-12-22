"""12.6: the admin's routes and ``codegraph users``, over the same rules."""

import pytest

from codegraph.api.store import SqliteStore
from codegraph.cli import main
from codegraph.config import Settings
from tests.test_accounts_api import ADMIN, LINK, Demo
from tests.test_api import KEY, QUESTION, build_served, build_upstream, is_problem
from tests.test_api_hardening import wait_until

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")


@pytest.fixture(scope="module")
def upstream(tmp_path_factory: pytest.TempPathFactory):
    return build_upstream(tmp_path_factory)


@pytest.fixture(scope="module")
def served(upstream, tmp_path_factory: pytest.TempPathFactory):
    return build_served(upstream, tmp_path_factory)


class AdminDemo(Demo):
    def __init__(self, served, **changes) -> None:
        super().__init__(
            served, **{"app_user_auth": "on", "app_public_per_ip_hour": 1000, **changes}
        )
        self.boss = self.sign_in(ADMIN)
        self.boss_id = self.store.user_by_email(ADMIN).id

    def admin(self, path: str, method: str = "post", **kwargs):
        return self.ui(f"/v1/admin{path}", method, session=self.boss, **kwargs)

    def request(self, email: str) -> int:
        self.ui("/v1/access-requests", json={"email": email})
        return self.store.user_by_email(email).id

    def last_link(self, kind: str, count: int = 1) -> str:
        wait_until(lambda: len(self.mailer.of(kind)) >= count)
        return LINK.search(self.mailer.of(kind)[-1].text)[1]

    def redeem(self, token: str):
        return self.ui("/v1/auth/sessions", json={"token": token})


@pytest.fixture
def demo(served):
    made = AdminDemo(served)
    yield made
    made.close()


ROUTES = [
    ("get", "/users", None),
    ("post", "/users/1/approve", None),
    ("post", "/users/1/reject", None),
    ("post", "/users/1/revoke", None),
    ("post", "/users/1/restore", None),
    ("post", "/users/1/links", None),
    ("post", "/users/1/budget", {"op": "add", "usd": 1}),
    ("get", "/users/1/ledger", None),
    ("delete", "/users/1", None),
    ("post", "/invites", {"email": "x@x.io"}),
]


def test_every_admin_route_is_for_the_admin_only(demo) -> None:
    # The list above is all of them: a new route must be added to it.
    paths = demo.client.app.openapi()["paths"]
    found = {(m, p) for p, ops in paths.items() if p.startswith("/v1/admin") for m in ops}
    listed = {(m, "/v1/admin" + p.replace("/1", "/{user_id}")) for m, p, _ in ROUTES}
    assert found == listed
    demo.approved("a@x.io")
    session = demo.sign_in("a@x.io")
    before = [(u.email, u.status, u.budget_micros) for u in demo.store.users()]
    for method, path, body in ROUTES:
        kwargs = {"json": body} if body else {}
        url = "/v1/admin" + path
        is_problem(demo.ui(url, method, session=session, **kwargs), 403, "forbidden")
        is_problem(demo.ui(url, method, **kwargs), 401, "session-required")
        key = {"Authorization": f"Bearer {KEY}", "X-User-Session": demo.boss}  # a client key
        response = getattr(demo.client, method)(url, headers=key, **kwargs)
        is_problem(response, 401, "session-required")
    assert [(u.email, u.status, u.budget_micros) for u in demo.store.users()] == before


def test_the_index_tells_a_ui_that_people_sign_in(demo) -> None:
    assert demo.ui("/v1/index", "get").json()["sign_in_required"] is True


def test_from_request_to_a_question_answered(demo) -> None:
    user = demo.request("a@x.io")
    listed = demo.admin("/users?status=pending", "get").json()
    assert [u["email"] for u in listed["users"]] == ["a@x.io"]
    assert (listed["places_taken"], listed["places"]) == (0, 10)
    approved = demo.admin(f"/users/{user}/approve")
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
    assert demo.admin(f"/users/{user}/approve").status_code == 200  # a double click
    session = demo.redeem(demo.last_link("approval-link")).json()["session_token"]
    assert len(demo.mailer.of("approval-link")) == 1
    assert demo.ui("/v1/ask", json={"question": QUESTION}, session=session).status_code == 200
    (row,) = (u for u in demo.admin("/users", "get").json()["users"] if u["id"] == user)
    assert row["spent_usd"] == 0.003 and row["remaining_usd"] == pytest.approx(0.297)
    assert row["last_seen_at"] and row["email_error"] is None
    (entry,) = demo.admin(f"/users/{user}/ledger", "get").json()
    assert (entry["kind"], entry["usd"], entry["actor"]) == ("run", 0.003, "system")
    metrics = demo.client.app.state.ctx.metrics.requests.collect()[0].samples
    routes = {s.labels["route"] for s in metrics}  # patterns: one label a route, not a user
    assert "/v1/admin/users/{user_id}/approve" in routes
    assert (user, f"user:{demo.boss_id}", "approved") in [e[:3] for e in demo.store.events(user)]


def test_a_rejected_request_gets_a_short_answer(demo) -> None:
    user = demo.request("a@x.io")
    assert demo.admin(f"/users/{user}/reject").json()["status"] == "rejected"
    wait_until(lambda: [e.to for e in demo.mailer.of("rejection")] == ["a@x.io"])
    is_problem(demo.admin(f"/users/{user}/reject"), 409, "wrong-state")
    assert demo.admin(f"/users/{user}/approve").status_code == 200  # a change of mind


def test_revoke_ends_access_and_restore_gives_it_back(demo) -> None:
    user = demo.approved("a@x.io")
    session = demo.sign_in("a@x.io")
    is_problem(demo.admin(f"/users/{user}/restore"), 409, "wrong-state")
    assert demo.admin(f"/users/{user}/revoke").json()["status"] == "revoked"
    refused = demo.ui("/v1/ask", json={"question": QUESTION}, session=session)
    assert refused.status_code == 401
    is_problem(demo.admin(f"/users/{user}/links"), 409, "wrong-state")
    assert demo.admin(f"/users/{user}/restore").json()["status"] == "approved"
    demo.sign_in("a@x.io")


def test_the_places_are_limited(served) -> None:
    demo = AdminDemo(served, app_max_users=1)
    try:
        first, second = demo.request("a@x.io"), demo.request("b@x.io")
        demo.admin(f"/users/{first}/approve")
        body = is_problem(demo.admin(f"/users/{second}/approve"), 409, "capacity-full")
        assert "taken (1)" in body["detail"]
        is_problem(demo.admin("/invites", json={"email": "c@x.io"}), 409, "capacity-full")
        assert demo.store.user_by_email("c@x.io") is None
        demo.admin(f"/users/{first}/revoke")
        assert demo.admin(f"/users/{second}/approve").status_code == 200
        is_problem(demo.admin(f"/users/{first}/restore"), 409, "capacity-full")
    finally:
        demo.close()


def test_an_invitation_needs_no_request(demo) -> None:
    made = demo.admin("/invites", json={"email": " New@X.io ", "budget_usd": 1.5}).json()
    assert (made["email"], made["status"], made["budget_usd"]) == ("new@x.io", "approved", 1.5)
    first = demo.last_link("approval-link")
    again = demo.admin("/invites", json={"email": "new@x.io"}).json()  # a new link, same user
    assert (again["id"], again["budget_usd"]) == (made["id"], 1.5)
    second = demo.last_link("approval-link", 2)
    assert demo.redeem(first).status_code == 400 and demo.redeem(second).status_code == 201
    demo.admin(f"/users/{made['id']}/links")  # signed in once: a short-lived link from now on
    wait_until(lambda: any(e.to == "new@x.io" for e in demo.mailer.of("sign-in-link")))
    waiting = demo.request("w@x.io")
    invited = demo.admin("/invites", json={"email": "w@x.io", "budget_usd": 0.5}).json()
    assert (invited["id"], invited["budget_usd"]) == (waiting, 0.5)
    is_problem(demo.admin("/invites", json={"email": "nobody"}), 422, "invalid-request")


def test_budgets_change_within_reason(demo) -> None:
    user = demo.approved("a@x.io")
    path = f"/users/{user}/budget"
    assert demo.admin(path, json={"op": "add", "usd": 0.2}).json()["budget_usd"] == 0.5
    assert demo.admin(path, json={"op": "set", "usd": 0.01}).json()["budget_usd"] == 0.01
    session = demo.sign_in("a@x.io")
    refused = demo.ui("/v1/ask", json={"question": QUESTION}, session=session)
    is_problem(refused, 403, "user-budget-exhausted")  # the go-live drill's $0.01 budget
    assert demo.admin(path, json={"op": "reset-spent"}).json()["spent_usd"] == 0
    for bad in (
        {"op": "add"},
        {"op": "set", "usd": -1},
        {"op": "set", "usd": 101},
        {"op": "reset-spent", "usd": 1},
        {"op": "double", "usd": 1},
    ):
        is_problem(demo.admin(path, json=bad), 422, "invalid-request")
    is_problem(demo.admin("/users/999/budget", json={"op": "add", "usd": 1}), 404, "not-found")


def test_deleting_a_user_and_what_cannot_be_done_to_the_admin(demo) -> None:
    user = demo.approved("a@x.io")
    demo.store.reserve("r", user, 30_000)
    is_problem(demo.admin(f"/users/{user}", "delete"), 409, "wrong-state")
    demo.store.release("r")
    assert demo.admin(f"/users/{user}", "delete").status_code == 204
    is_problem(demo.admin(f"/users/{user}", "delete"), 404, "not-found")
    for method, action in (("post", "/reject"), ("post", "/revoke"), ("delete", "")):
        response = demo.admin(f"/users/{demo.boss_id}{action}", method)
        is_problem(response, 409, "wrong-state")
    assert demo.admin("/users", "get").status_code == 200


# --- codegraph users -----------------------------------------------------------------------


@pytest.fixture
def cli(tmp_path, monkeypatch, capsys):
    """Runs the command on a store in ``tmp_path``: (exit code, stdout, stderr)."""
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        app_admin_email=ADMIN,
        app_max_users=2,
        app_public_url="https://demo.example",
    )
    monkeypatch.setattr("codegraph.cli.get_settings", lambda: settings)

    def run(*args: str) -> tuple[int, str, str]:
        code = main(["users", *args])
        out = capsys.readouterr()
        return code, out.out, out.err

    run.settings = settings
    run.path = settings.cache_dir / "app.sqlite"
    return run


def test_the_command_does_what_the_routes_do(cli) -> None:
    SqliteStore(cli.path).close()
    code, out, _ = cli("invite", "a@x.io", "--budget", "0.5")
    assert code == 0 and "$0.500 left of $0.50" in out
    assert LINK.search(out) and "EMAIL_BACKEND=log" in out  # printed, since nothing is sent
    store = SqliteStore(cli.path)
    store.request_access("b@x.io", budget_micros=300_000, max_pending=9)
    store.request_access("c@x.io", budget_micros=300_000, max_pending=9)
    assert cli("approve", "B@x.io")[0] == 0
    code, _, err = cli("approve", "c@x.io")
    assert code == 1 and "taken (2)" in err
    assert cli("reject", "c@x.io")[0] == 0
    assert "$0.70" in cli("budget", "a@x.io", "--add", "0.2")[1]
    assert cli("budget", "a@x.io", "--set", "-1")[0] == 1
    assert cli("budget", "a@x.io", "--reset-spent")[0] == 0
    assert "grant   +0.2000  cli" in cli("ledger", "a@x.io")[1]
    assert cli("revoke", "a@x.io")[0] == 0 and cli("restore", "a@x.io")[0] == 0
    assert LINK.search(cli("resend", "a@x.io")[1])
    out = cli("list")[1]
    assert "2 of 2 places taken, 0 waiting" in out and "rejected" in out
    assert "a@x.io" not in cli("list", "--status", "rejected")[1]
    assert "works" in cli("test-email")[1]
    code, _, err = cli("approve", "nobody@x.io")
    assert code == 1 and "no user" in err
    store.close()


def test_the_command_asks_before_deleting(cli, monkeypatch) -> None:
    store = SqliteStore(cli.path)
    cli("invite", "a@x.io")
    monkeypatch.setattr("builtins.input", lambda _: "no")
    assert cli("delete", "a@x.io")[0] == 1 and store.user_by_email("a@x.io")
    monkeypatch.setattr("builtins.input", lambda _: "delete")
    assert cli("delete", "a@x.io")[0] == 0 and store.user_by_email("a@x.io") is None
    store.close()


def test_the_command_checks_before_it_changes_anything(cli, monkeypatch) -> None:
    code, _, err = cli("list")
    assert code == 1 and "start the API once" in err  # it never migrates the database
    store = SqliteStore(cli.path)
    broken = cli.settings.model_copy(update={"email_backend": "resend"})
    monkeypatch.setattr("codegraph.cli.get_settings", lambda: broken)
    code, _, err = cli("invite", "a@x.io")
    assert code == 1 and "RESEND_API_KEY" in err
    assert store.user_by_email("a@x.io") is None
    store.close()
