"""12.5: the four messages, Resend's backend against a fake server, and failures kept on the
user through the API."""

import json
import logging
import re

import httpx
import pytest

from codegraph.api.mail import (
    RESEND_URL,
    Email,
    LogMailer,
    MailError,
    ResendMailer,
    admin_request_email,
    link_email,
    make_mailer,
    rejection_email,
)
from codegraph.config import Settings
from codegraph.target import ServeConfigError
from tests.test_accounts_api import ADMIN, Demo
from tests.test_api import build_served, build_upstream
from tests.test_api_hardening import wait_until

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")

SENDER = "CodeGraph RAG <noreply@demo.example>"
LINK = "https://demo.example/auth?t=SECRET-token_1"
MESSAGE = link_email("a@x.io", LINK, "sign-in", valid_for="30 minutes", user_id=7)


@pytest.fixture(scope="module")
def upstream(tmp_path_factory: pytest.TempPathFactory):
    return build_upstream(tmp_path_factory)


@pytest.fixture(scope="module")
def served(upstream, tmp_path_factory: pytest.TempPathFactory):
    return build_served(upstream, tmp_path_factory)


class FakeResend:
    """Answers each request with the next of ``replies``: (status, body, headers) or an
    exception to raise."""

    def __init__(self, *replies) -> None:
        self.replies, self.requests, self.waits = list(replies), [], []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        status, body, *headers = reply
        return httpx.Response(status, json=body, headers=headers[0] if headers else {})

    def mailer(self) -> ResendMailer:
        return ResendMailer(
            "re_test", SENDER, transport=httpx.MockTransport(self), sleep=self.waits.append
        )


OK = (200, {"id": "49a3999c"})


def problem(status: int, name: str, message: str = "why", headers=None):
    return (status, {"statusCode": status, "name": name, "message": message}, headers or {})


def test_a_message_goes_to_resend_as_its_api_wants() -> None:
    server = FakeResend(OK)
    server.mailer().send(MESSAGE)
    (request,) = server.requests
    assert (request.method, str(request.url)) == ("POST", RESEND_URL)
    assert request.headers["authorization"] == "Bearer re_test"
    assert request.headers["user-agent"].startswith("codegraph-api")  # Resend needs one
    assert len(request.headers["idempotency-key"]) == 32
    assert json.loads(request.content) == {
        "from": SENDER,
        "to": ["a@x.io"],
        "subject": MESSAGE.subject,
        "text": MESSAGE.text,
        "html": MESSAGE.html,
    }


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError("no route"),
        httpx.ReadTimeout("slow"),  # it may have been sent: the same key stops a second one
        problem(500, "internal_server_error"),
        problem(429, "rate_limit_exceeded"),
        problem(409, "concurrent_idempotent_requests"),
    ],
)
def test_a_passing_failure_is_tried_again_with_the_same_key(failure) -> None:
    server = FakeResend(failure, failure, OK)
    server.mailer().send(MESSAGE)
    assert len({r.headers["idempotency-key"] for r in server.requests}) == 1
    assert len(server.requests) == 3 and server.waits == [1.0, 3.0]


def test_each_message_has_a_key_of_its_own() -> None:
    server = FakeResend(OK, OK)
    mailer = server.mailer()
    mailer.send(MESSAGE)
    mailer.send(MESSAGE)
    assert len({r.headers["idempotency-key"] for r in server.requests}) == 2


def test_retry_after_is_respected_up_to_a_cap() -> None:
    server = FakeResend(
        problem(429, "rate_limit_exceeded", headers={"retry-after": "2"}),
        problem(429, "rate_limit_exceeded", headers={"retry-after": "900"}),
        OK,
    )
    server.mailer().send(MESSAGE)
    assert server.waits == [2.0, 10.0]


def test_it_gives_up_after_three_tries() -> None:
    server = FakeResend(*[httpx.ConnectError("secret internals")] * 3)
    with pytest.raises(MailError, match=r"not reachable \(ConnectError\)") as raised:
        server.mailer().send(MESSAGE)
    assert len(server.requests) == 3 and "internals" not in str(raised.value)


@pytest.mark.parametrize(
    "failure",
    [
        problem(403, "validation_error", "The demo.example domain is not verified."),
        problem(401, "restricted_api_key"),
        problem(429, "daily_quota_exceeded"),
        problem(429, "monthly_quota_exceeded"),
        problem(409, "invalid_idempotent_request"),
    ],
)
def test_a_lasting_failure_is_not_tried_again(failure) -> None:
    server = FakeResend(failure)
    with pytest.raises(MailError) as raised:
        server.mailer().send(MESSAGE)
    assert len(server.requests) == 1 and server.waits == []
    assert failure[1]["name"] in str(raised.value) and failure[1]["message"] in str(raised.value)


def test_errors_are_short_and_keep_no_address_and_survive_odd_bodies() -> None:
    told = "You can only send to your own address (owner@x.io). " + "x" * 500
    with pytest.raises(MailError) as raised:
        FakeResend(problem(403, "validation_error", told)).mailer().send(MESSAGE)
    assert "owner@x.io" not in str(raised.value) and "[address]" in str(raised.value)
    assert len(str(raised.value)) <= 200
    with pytest.raises(MailError, match="Resend answered 403"):
        FakeResend((403, ["odd"])).mailer().send(MESSAGE)


# --- the messages --------------------------------------------------------------------------


def test_every_message_says_the_same_in_text_and_html() -> None:
    approval = link_email("a@x.io", LINK, "approval", valid_for="7 days")
    for email in (
        admin_request_email(ADMIN, "new@x.io", "https://demo.example"),
        approval,
        MESSAGE,
        rejection_email("a@x.io"),
    ):
        assert "\n" not in email.subject
        shown = re.sub(r"<[^>]+>", " ", email.html)
        for line in filter(None, email.text.splitlines()):
            assert line in shown, (email.kind, line)
        # nothing is loaded from elsewhere, so opening it tells nobody
        assert "<img" not in email.html and "src=" not in email.html
    assert approval.kind == "approval-link" and "7 days" in approval.text
    assert f'href="{LINK}"' in approval.html
    assert (
        "https://demo.example/admin" in admin_request_email("a", "b", "https://demo.example").text
    )


def test_a_requesters_address_cannot_add_html_to_the_admins_email() -> None:
    email = admin_request_email(ADMIN, "<script>alert(1)</script>@x.io", "https://demo.example")
    assert "<script>" not in email.html and "&lt;script&gt;" in email.html


# --- choosing the backend ------------------------------------------------------------------


def settings(**values) -> Settings:
    return Settings(_env_file=None, **values)


def test_the_backend_follows_the_settings() -> None:
    assert isinstance(make_mailer(settings()), LogMailer)
    assert isinstance(make_mailer(settings(app_user_auth="on")), LogMailer)  # a local UI
    live = {
        "app_user_auth": "on",
        "app_public_url": "https://demo.example",
        "email_backend": "resend",
        "email_from": SENDER,
        "resend_api_key": "re_test",
    }
    mailer = make_mailer(settings(**live))
    assert isinstance(mailer, ResendMailer) and mailer.sender == SENDER
    for change, said in (
        ({"email_backend": "log"}, "EMAIL_BACKEND=log"),
        ({"resend_api_key": None, "email_from": None}, "RESEND_API_KEY and EMAIL_FROM"),
        ({"resend_api_key": " "}, "needs RESEND_API_KEY$"),
        ({"app_public_url": "http://demo.example"}, "https"),
    ):
        with pytest.raises(ServeConfigError, match=said):
            make_mailer(settings(**{**live, **change}))


# --- through the API -----------------------------------------------------------------------


class Broken:
    """Fails until ``working``."""

    def __init__(self, error: Exception) -> None:
        self.error, self.working, self.tried = error, False, []

    def send(self, email: Email) -> None:
        self.tried.append(email)
        if not self.working:
            raise self.error


def test_a_failure_is_kept_on_the_user_until_an_email_goes_out(served, caplog) -> None:
    demo = Demo(served)
    try:
        mailer = demo.client.app.state.ctx.mailer = Broken(MailError("Resend answered 403 x"))
        user = demo.approved("a@x.io")
        with caplog.at_level(logging.INFO):
            response = demo.ui("/v1/auth/links", json={"email": "a@x.io"})
            assert response.status_code == 202  # the visitor sees no difference
            wait_until(lambda: demo.store.user(user).email_error == "Resend answered 403 x")
        failed = next(r.getMessage() for r in caplog.records if "sign-in-link" in r.getMessage())
        assert f"user {user}" in failed and "a@x.io" not in failed and "auth?t=" not in caplog.text
        assert (user, "system", "email-failed") in [e[:3] for e in demo.store.events(user)]
        mailer.working = True
        demo.ui("/v1/auth/links", json={"email": "a@x.io"})
        wait_until(lambda: demo.store.user(user).email_error is None)
        emails = demo.client.app.state.ctx.metrics.emails
        assert emails.labels("sign-in-link", "failed")._value.get() == 1
        assert emails.labels("sign-in-link", "sent")._value.get() == 1
    finally:
        demo.close()


def test_an_admin_notice_that_failed_shows_on_the_request(served) -> None:
    demo = Demo(served)
    try:
        demo.client.app.state.ctx.mailer = Broken(ValueError("a secret in here"))
        demo.ui("/v1/access-requests", json={"email": "new@x.io"})
        wait_until(lambda: demo.store.user_by_email("new@x.io").email_error)
        assert demo.store.user_by_email("new@x.io").email_error == "not sent (ValueError)"
        assert demo.store.user_by_email(ADMIN).email_error is None
    finally:
        demo.close()
