"""12.3: access requests, magic links and sessions through the API (SQLite, a fake agent and
a mailer that records instead of sending)."""

import re
import threading
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from codegraph.api import app as app_module
from codegraph.api.accounts import ip_bucket
from codegraph.api.app import create_app
from codegraph.api.auth import hash_key
from codegraph.api.mail import Email
from codegraph.api.store import SqliteStore
from codegraph.config.settings import ApiKeyEntry
from tests.test_api import KEY, QUESTION, FakeAgent, api_settings, build_served, build_upstream
from tests.test_api_hardening import _loader, wait_until

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")

UI_KEY = "cgk_web-ui-key"
ADMIN = "boss@example.com"
KEYS = [
    ApiKeyEntry(id="tester", sha256=hash_key(KEY), kind="client"),
    ApiKeyEntry(id="web", sha256=hash_key(UI_KEY), kind="ui"),
]
LINK = re.compile(r"https://demo\.example/auth\?t=([A-Za-z0-9_-]+)")


class RecordingMailer:
    def __init__(self) -> None:
        self.sent: list[Email] = []
        self.lock = threading.Lock()

    def send(self, email: Email) -> None:
        with self.lock:
            self.sent.append(email)

    def of(self, kind: str) -> list[Email]:
        with self.lock:
            return [e for e in self.sent if e.kind == kind]


@pytest.fixture(scope="module")
def upstream(tmp_path_factory: pytest.TempPathFactory):
    return build_upstream(tmp_path_factory)


@pytest.fixture(scope="module")
def served(upstream, tmp_path_factory: pytest.TempPathFactory):
    return build_served(upstream, tmp_path_factory)


class Demo:
    def __init__(self, served, **changes: Any) -> None:
        self.store = SqliteStore(":memory:")
        self.mailer = RecordingMailer()
        self.agent = FakeAgent()
        settings = {
            "app_api_keys": KEYS,
            "app_admin_email": ADMIN,
            "app_public_url": "https://demo.example/",
            **changes,
        }
        app = create_app(
            api_settings(served[0], **settings),
            loader=_loader(served, self.agent),
            store=self.store,
            client=served[1],
            mailer=self.mailer,
        )
        self.client = TestClient(app)
        self.client.__enter__()

    def ui(
        self, path: str, method: str = "post", *, session: str | None = None, ip="1.2.3.4", **kwargs
    ):
        headers = {"Authorization": f"Bearer {UI_KEY}", "X-Client-IP": ip}
        if session:
            headers["X-User-Session"] = session
        return getattr(self.client, method)(path, headers=headers, **kwargs)

    def approved(self, email: str) -> int:
        user = self.store.create_user(email, status="approved", budget_micros=300_000, actor="t")
        return user.id

    def sign_in(self, email: str) -> str:
        """Ask for a link, take it from the email, redeem it: the session token."""
        before = len(self.mailer.of("sign-in-link"))
        assert self.ui("/v1/auth/links", json={"email": email}).status_code == 202
        wait_until(lambda: len(self.mailer.of("sign-in-link")) > before)
        token = LINK.search(self.mailer.of("sign-in-link")[-1].text)[1]
        response = self.ui("/v1/auth/sessions", json={"token": token})
        assert response.status_code == 201, response.text
        return response.json()["session_token"]

    def close(self) -> None:
        self.client.__exit__(None, None, None)


@pytest.fixture
def demo(served):
    made = Demo(served)
    yield made
    made.close()


@pytest.fixture(autouse=True)
def answer_at_once(monkeypatch) -> None:
    monkeypatch.setattr(app_module, "PUBLIC_ANSWER_S", 0.0)


def test_known_and_unknown_addresses_take_the_same_time(demo, monkeypatch) -> None:
    monkeypatch.setattr(app_module, "PUBLIC_ANSWER_S", 0.3)
    demo.approved("known@example.com")
    slow = demo.store.issue_token

    def issue(*args: Any, **kwargs: Any) -> str:
        time.sleep(0.1)  # the writes that only a known address causes
        return slow(*args, **kwargs)

    monkeypatch.setattr(demo.store, "issue_token", issue)
    took = []
    for path, email in (
        ("/v1/auth/links", "known@example.com"),
        ("/v1/auth/links", "unknown@example.com"),
        ("/v1/access-requests", "known@example.com"),
        ("/v1/access-requests", "new@example.com"),
    ):
        started = time.perf_counter()
        assert demo.ui(path, json={"email": email}).status_code == 202
        took.append(time.perf_counter() - started)
    assert min(took) >= 0.29 and max(took) - min(took) < 0.09


def test_an_ipv6_network_shares_one_limit(served) -> None:
    demo = Demo(served, app_public_per_ip_hour=2)
    try:
        for n, expected in ((1, 202), (2, 202), (3, 429)):
            body = {"email": f"nobody{n}@example.com"}
            answer = demo.ui("/v1/auth/links", json=body, ip=f"2001:db8:1:2::{n}")
            assert answer.status_code == expected
        body = {"email": "nobody@example.com"}
        assert demo.ui("/v1/auth/links", json=body, ip="2001:db8:1:3::1").status_code == 202
    finally:
        demo.close()
    assert ip_bucket("::ffff:203.0.113.7") == ip_bucket("203.0.113.7") == "203.0.113.7"


def test_requests_in_someones_name_do_not_use_up_their_links(demo) -> None:
    demo.approved("known@example.com")
    for n in range(3):  # the day's limit for one address
        body = {"email": "known@example.com"}
        assert demo.ui("/v1/access-requests", json=body, ip=f"9.9.9.{n}").status_code == 202
    assert demo.sign_in("known@example.com")


def test_the_admin_exists_at_startup(demo) -> None:
    admin = demo.store.user_by_email(ADMIN)
    assert admin is not None and (admin.role, admin.status) == ("admin", "approved")


def test_a_request_answers_the_same_for_every_address_and_tells_the_admin_once(demo) -> None:
    demo.approved("known@example.com")
    for email in ("new@example.com", "NEW@example.com ", "known@example.com"):
        response = demo.ui("/v1/access-requests", json={"email": email})
        assert response.status_code == 202 and response.json() == {"status": "received"}
    wait_until(lambda: len(demo.mailer.of("admin-request")) == 1)
    notice = demo.mailer.of("admin-request")[0]
    assert notice.to == ADMIN and "new@example.com" in notice.subject
    assert "https://demo.example/admin" in notice.text
    assert demo.store.user_by_email("new@example.com").status == "pending"


def test_a_bot_filling_the_hidden_field_is_ignored(demo) -> None:
    response = demo.ui("/v1/access-requests", json={"email": "bot@x.io", "website": "spam"})
    assert response.status_code == 202
    assert demo.store.user_by_email("bot@x.io") is None


def test_a_bad_address_is_refused(demo) -> None:
    for bad in ("nobody", "a@b", "two@@x.io", "x" * 250 + "@x.io"):
        response = demo.ui("/v1/access-requests", json={"email": bad})
        assert response.status_code == 422, bad


def test_the_public_routes_are_limited_by_the_visitors_address(demo) -> None:
    for i in range(5):
        assert (
            demo.ui("/v1/auth/links", json={"email": f"x{i}@x.io"}, ip="9.9.9.9").status_code == 202
        )
    limited = demo.ui("/v1/auth/links", json={"email": "y@x.io"}, ip="9.9.9.9")
    assert limited.status_code == 429 and int(limited.headers["retry-after"]) >= 1
    assert demo.ui("/v1/auth/links", json={"email": "y@x.io"}, ip="8.8.8.8").status_code == 202
    assert demo.ui("/v1/auth/links", json={"email": "y@x.io"}, ip="not-an-ip").status_code == 422


def test_an_address_past_its_daily_limit_is_dropped_silently(demo) -> None:
    for i in range(4):
        response = demo.ui("/v1/access-requests", json={"email": "same@x.io"}, ip=f"10.0.0.{i}")
        assert response.status_code == 202
    demo.store.set_status(demo.store.user_by_email("same@x.io").id, "approved", actor="t")
    for i in range(5):  # links have a quota (3 a day) of their own
        response = demo.ui("/v1/auth/links", json={"email": "same@x.io"}, ip=f"10.1.0.{i}")
        assert response.status_code == 202
    wait_until(lambda: len(demo.mailer.of("sign-in-link")) >= 3)
    time.sleep(0.2)
    assert len(demo.mailer.of("sign-in-link")) == 3


def test_only_an_approved_user_gets_a_sign_in_link(demo) -> None:
    demo.store.request_access("waiting@x.io", budget_micros=1, max_pending=50)
    for email in ("waiting@x.io", "stranger@x.io"):
        response = demo.ui("/v1/auth/links", json={"email": email})
        assert response.status_code == 202 and response.json() == {"status": "sent-if-allowed"}
    demo.approved("ok@x.io")
    demo.ui("/v1/auth/links", json={"email": "ok@x.io"})
    wait_until(lambda: len(demo.mailer.of("sign-in-link")) == 1)
    message = demo.mailer.of("sign-in-link")[0]
    assert message.to == "ok@x.io" and "30 minutes" in message.text
    assert LINK.search(message.text)


def test_a_magic_link_signs_in_once_and_me_shows_the_budget(demo) -> None:
    demo.approved("a@x.io")
    demo.ui("/v1/auth/links", json={"email": "a@x.io"})
    wait_until(lambda: demo.mailer.of("sign-in-link"))
    token = LINK.search(demo.mailer.of("sign-in-link")[0].text)[1]
    first = demo.ui("/v1/auth/sessions", json={"token": token})
    assert first.status_code == 201
    body = first.json()
    assert body["me"] == {
        "email": "a@x.io",
        "role": "user",
        "status": "approved",
        "budget_usd": 0.3,
        "spent_usd": 0.0,
        "reserved_usd": 0.0,
        "remaining_usd": 0.3,
    }
    again = demo.ui("/v1/auth/sessions", json={"token": token})
    assert again.status_code == 400 and again.json()["type"].endswith("/link-invalid")
    me = demo.ui("/v1/me", "get", session=body["session_token"])
    assert me.status_code == 200 and me.json()["email"] == "a@x.io"


def test_a_wrong_or_malformed_link_is_refused(demo) -> None:
    assert demo.ui("/v1/auth/sessions", json={"token": "x" * 43}).status_code == 400
    assert demo.ui("/v1/auth/sessions", json={"token": "bad token!"}).status_code == 422


def test_me_needs_a_live_session(demo) -> None:
    missing = demo.ui("/v1/me", "get")
    assert missing.status_code == 401 and missing.json()["type"].endswith("/session-required")
    assert missing.json()["detail"] == "sign in first"
    stale = demo.ui("/v1/me", "get", session="no-such-session")
    assert stale.status_code == 401 and "expired" in stale.json()["detail"]


def test_signing_out_ends_the_session(demo) -> None:
    demo.approved("a@x.io")
    session = demo.sign_in("a@x.io")
    assert demo.ui("/v1/auth/sessions/current", "delete", session=session).status_code == 204
    assert demo.ui("/v1/me", "get", session=session).status_code == 401


def test_revoking_a_user_ends_their_session_at_once(demo) -> None:
    user_id = demo.approved("a@x.io")
    session = demo.sign_in("a@x.io")
    demo.store.set_status(user_id, "revoked", actor="admin")
    assert demo.ui("/v1/me", "get", session=session).status_code == 401


def test_a_session_of_a_user_no_longer_approved_is_refused(demo) -> None:
    user_id = demo.approved("a@x.io")
    session = demo.sign_in("a@x.io")
    with demo.store._tx() as db:  # changed by hand, the session kept
        db.execute("UPDATE users SET status = 'rejected' WHERE id = ?", (user_id,))
    refused = demo.ui("/v1/me", "get", session=session)
    assert refused.status_code == 403 and refused.json()["type"].endswith("/access-revoked")


def test_with_user_auth_on_the_ui_runs_only_for_a_signed_in_user(served) -> None:
    demo = Demo(served, app_user_auth="on")
    try:
        assert demo.ui("/v1/index", "get").status_code == 200  # the UI's banner, before sign-in
        refused = demo.ui("/v1/ask", json={"question": QUESTION})
        assert refused.status_code == 401 and refused.json()["type"].endswith("/session-required")
        assert demo.ui("/v1/conversations").status_code == 401
        demo.approved("a@x.io")
        session = demo.sign_in("a@x.io")
        assert demo.ui("/v1/ask", json={"question": QUESTION}, session=session).status_code == 200
        conversation = demo.ui("/v1/conversations", session=session).json()["id"]
        user = demo.store.user_by_email("a@x.io")
        assert demo.store.conversation(conversation, f"user:{user.id}") is not None
        # another signed-in user cannot read it
        demo.approved("b@x.io")
        other = demo.sign_in("b@x.io")
        path = f"/v1/conversations/{conversation}"
        assert demo.ui(path, "get", session=other).status_code == 404
        assert demo.ui(path, "get", session=session).status_code == 200
        # client keys are unchanged
        client = demo.client.post(
            "/v1/ask", json={"question": QUESTION}, headers={"Authorization": f"Bearer {KEY}"}
        )
        assert client.status_code == 200
    finally:
        demo.close()


def test_with_user_auth_off_the_ui_works_as_in_stage_10(demo) -> None:
    assert demo.ui("/v1/ask", json={"question": QUESTION}).status_code == 200


def test_a_client_key_cannot_name_a_visitor_or_a_session(demo) -> None:
    demo.approved("a@x.io")
    session = demo.sign_in("a@x.io")
    response = demo.client.get(
        "/v1/me",
        headers={
            "Authorization": f"Bearer {KEY}",
            "X-User-Session": session,
            "X-Client-IP": "1.1.1.1",
        },
    )
    assert response.status_code == 401  # a client key's caller is never a person
