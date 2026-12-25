"""Signing in, the budget and the admin's page (12.7), in NiceGUI's simulated browser."""

from dataclasses import replace

import httpx
import pytest
from nicegui import ElementFilter, ui
from nicegui.testing import User

from codegraph_ui.models import Problem
from codegraph_ui.people import problem_text
from tests.fakes import BOSS, problem
from tests.test_page import ask, until

pytestmark = pytest.mark.signed_visits


@pytest.fixture(autouse=True)
def sign_in_on(fake_api):
    fake_api.sign_in = True


async def sign_in(user: User, link: str = "link-a") -> None:
    await user.open(f"/auth?t={link}")
    user.find("Continue to CodeGraph RAG").click()
    await user.should_see("Sign out", retries=50)


def sent(fake_api, path: str) -> list[httpx.Request]:
    return [r for r in fake_api.requests if r.url.path == path]


async def test_a_visitor_sees_the_landing_page_and_asks_for_access(user: User, fake_api) -> None:
    await user.open("/")
    await user.should_see("Request access", retries=50)
    await user.should_not_see("New conversation")
    user.find("Request access").click()
    await user.should_see("Enter your email address first.")
    user.find("Email address").type("new@x.io")
    user.find("Request access").click()
    await user.should_see("Request received.", retries=50)
    assert fake_api.bodies("/v1/access-requests") == [{"email": "new@x.io"}]
    user.find("Email me a sign-in link").click()
    await user.should_see("If this address has access", retries=50)
    assert fake_api.bodies("/v1/auth/links") == [{"email": "new@x.io"}]


async def test_a_visitor_reads_a_recorded_answer(user: User, fake_api) -> None:
    await user.open("/")
    await user.should_see("Which classes build on HTTPBase?", retries=50)
    await user.should_see("Selected examples")
    await user.should_see("the project's evaluation of December 2026, on")
    await user.should_see("They are chosen from the best answers, not typical ones.")
    await user.should_not_see("66%")
    await user.should_not_see("citations checked")  # built only when opened
    with user:
        first = next(iter(ElementFilter(kind=ui.expansion)))
    first.open()
    await user.should_see("citations checked", retries=50)
    await user.should_see("selected example")
    await user.should_not_see("Was this useful?")
    await user.should_not_see(kind=ui.tab, content="Trace")
    user.find(kind=ui.chip, content="fastapi/routing.py:540-541").click()
    await user.should_see("Open on GitHub at this commit", retries=50)
    assert sent(fake_api, "/v1/source") == []  # the lines came with the answer


async def test_the_landing_page_shows_the_one_headline(user: User, fake_api) -> None:
    await user.open("/")
    await user.should_see("92 / 100", retries=50)
    await user.should_see("97%")
    await user.should_see("invented features in the 12 questions about things")
    await user.should_see(
        "90 common developer questions, answered by Claude Haiku 5.5 and judged by Claude Sonnet "
        "5.6, on fastapi 0.165.2"
    )
    with user:
        (link,) = [e for e in ElementFilter(kind=ui.link) if "results.md" in e.props["href"]]
    assert link.text == "Full results and their limits"


async def test_the_landing_page_names_the_served_release(user: User, fake_api) -> None:
    fake_api.index = {"release": "0.168.4", "commit": "2d6a884" + "0" * 33}
    await user.open("/")
    await user.should_see("It answers from fastapi 0.168.4 @ 2d6a884.", retries=50)
    await user.should_see("Its answer quality was measured on 0.165.2.")


async def test_the_landing_page_does_without_the_examples(user: User, fake_api) -> None:
    fake_api.refuse["/v1/examples"] = problem("internal", 500)
    await user.open("/")
    await user.should_see("Request access", retries=50)
    await user.should_not_see("Selected examples")


async def test_refusals_on_the_landing_page_are_plain(user: User, fake_api) -> None:
    await user.open("/")
    await user.should_see("Request access", retries=50)
    user.find("Email address").type("nobody")
    fake_api.refuse["/access-requests"] = problem("invalid-request", 422)
    user.find("Request access").click()
    await user.should_see("That does not look like an email address.", retries=50)
    fake_api.refuse["/access-requests"] = problem("rate-limited", 429, retry_after=3000)
    user.find("Request access").click()
    await user.should_see("Too many requests for now. Try again in 50 minutes.", retries=50)


async def test_opening_a_link_does_not_use_it_only_the_button_does(user: User, fake_api) -> None:
    await user.open("/auth?t=link-a")  # what a mail scanner does
    await user.should_see("It works once")
    assert fake_api.requests == []
    user.find("Continue to CodeGraph RAG").click()
    await user.should_see("$0.30 of $0.30 left", retries=50)
    await user.should_not_see("Admin")
    assert "session-of-a" in {r.headers.get("x-user-session") for r in sent(fake_api, "/v1/me")}
    await user.open("/auth?t=link-a")
    user.find("Continue to CodeGraph RAG").click()
    await user.should_see("This link no longer works", retries=50)
    await user.should_see("Get a new link")
    await user.open("/auth")
    await user.should_see("Open the link from your email again.")


async def test_a_refused_link_does_not_lead_into_the_session_that_was_there(
    user: User, fake_api
) -> None:
    await sign_in(user, "link-boss")
    await user.open("/auth?t=replaced-by-a-newer-link")
    await user.should_see("This browser is already signed in.")
    user.find("Continue to CodeGraph RAG").click()
    await user.should_see("This link no longer works", retries=50)
    assert "session-of-boss" not in fake_api.sessions  # also ended in the other tabs
    user.find("Get a new link").click()
    await user.should_see("Request access", retries=50)
    await user.should_not_see(kind=ui.button, content="Admin")


async def test_a_link_replaces_the_session_that_was_there(user: User, fake_api) -> None:
    await sign_in(user, "link-boss")
    await user.should_see("boss@x.io")
    await sign_in(user)
    await user.should_see("a@x.io", retries=50)
    await user.should_not_see("boss@x.io")
    await user.should_not_see(kind=ui.button, content="Admin")
    assert "session-of-boss" not in fake_api.sessions
    await user.open("/admin")
    await user.should_see("You may not do that.", retries=50)


async def test_the_link_page_loads_nothing_from_another_site(user: User) -> None:
    response = await user.http_client.get("/auth?t=link-a")
    assert "fonts.googleapis.com" not in response.text
    assert 'history.replaceState(null, "", "/auth")' in response.text.replace("\\", "")
    assert response.headers["referrer-policy"] == "same-origin"
    assert response.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert "strict-transport-security" not in response.headers  # plain HTTP here


async def test_behind_https_the_browser_is_told_to_stay_there(user: User, monkeypatch) -> None:
    from codegraph_ui import main

    monkeypatch.setattr(main, "SETTINGS", replace(main.SETTINGS, secure_cookie=True))
    response = await user.http_client.get("/auth")
    assert response.headers["strict-transport-security"] == "max-age=31536000"


async def test_the_budget_follows_each_question(user: User, fake_api) -> None:
    await sign_in(user)
    fake_api.sessions["session-of-a"] = {**BOSS, "role": "user", "remaining_usd": 0.12}
    await ask(user, "Who calls get_dependant?")
    await user.should_see("$0.12 of $0.30 left", retries=50)
    fake_api.turn_problem = {**problem("user-budget-exhausted", 403), "remaining_usd": 0.012}
    user.find(ui.input).type("And now?").trigger("keydown.enter")
    await user.should_see("Your budget for this demo is used up.", retries=50)


async def test_a_session_that_ended_leads_back_to_signing_in(user: User, fake_api) -> None:
    await sign_in(user)
    fake_api.sessions.clear()  # revoked while the page is open
    user.find(ui.input).type("Who?").trigger("keydown.enter")
    await user.should_see("Your session has ended. Sign in again.", retries=50)
    user.find(kind=ui.button, content="Sign in").click()
    await user.should_see("Request access", retries=50)


async def test_a_returning_visitor_whose_session_ended_is_told(user: User, fake_api) -> None:
    await sign_in(user)
    fake_api.refuse["/v1/me"] = problem("access-revoked", 403)
    await user.open("/")
    await user.should_see("Your access to this demo was withdrawn.", retries=50)
    before = len(fake_api.requests)
    await user.open("/")  # the session was dropped: a visitor like any other
    await user.should_see("Request access", retries=50)
    assert all("x-user-session" not in r.headers for r in fake_api.requests[before:])


async def test_signing_out_ends_the_session_on_the_api(user: User, fake_api) -> None:
    await sign_in(user)
    user.find("Sign out").click()
    await user.should_see("Request access", retries=50)
    assert "session-of-a" not in fake_api.sessions


async def test_the_trace_tab_is_only_for_whom_the_api_sends_a_link(
    user: User, fake_api, monkeypatch
) -> None:
    from tests import fakes

    await sign_in(user)
    await ask(user, "Who calls get_dependant?")
    await user.should_see("Trace")
    full = fakes.answer
    monkeypatch.setattr(
        fakes, "answer", lambda *a: {**full(*a), "trace": {"id": fakes.TRACE, "url": None}}
    )
    await user.open("/")
    await user.should_see("New conversation", retries=50)
    await ask(user, "Who calls get_dependant?")
    await user.should_not_see(kind=ui.tab, content="Trace")


# --- the admin's page ---------------------------------------------------------------------


async def open_admin(user: User) -> None:
    await sign_in(user, "link-boss")
    user.find(kind=ui.button, content="Admin").click()
    await user.should_see("1 of 10 places taken", retries=50)


async def test_the_admin_page_is_the_admins(user: User, fake_api) -> None:
    await user.open("/admin")
    await user.should_see("Request access", retries=50)
    await sign_in(user)
    await user.open("/admin")
    await user.should_see("You may not do that.", retries=50)
    await user.should_not_see("new@x.io")


async def test_the_admin_page_asks_to_sign_in_and_is_there_after(user: User, fake_api) -> None:
    await user.open("/admin")  # from the emailed "access requested" button, signed out
    await user.should_see("The admin page needs you to sign in.", retries=50)
    await user.open("/auth?t=link-boss")
    user.find("Continue to CodeGraph RAG").click()
    await user.should_see("Waiting for an answer (1)", retries=50)


async def test_only_the_admin_is_taken_to_the_admin_page(user: User, fake_api) -> None:
    await user.open("/admin")
    await user.should_see("The admin page needs you to sign in.", retries=50)
    await sign_in(user)
    await user.should_see("New conversation", retries=50)
    await user.should_not_see("You may not do that.")


async def test_the_admin_approves_a_request(user: User, fake_api) -> None:
    await open_admin(user)
    await user.should_see("Waiting for an answer (1)")
    await user.should_see("The last email failed: 422 invalid to")
    user.find("Approve").click()
    await user.should_see("2 of 10 places taken", retries=50)
    await user.should_see("Nobody is waiting.")
    assert len(sent(fake_api, "/v1/admin/users/2/approve")) == 1


async def test_a_refused_operation_shows_the_apis_reason(user: User, fake_api) -> None:
    await open_admin(user)
    fake_api.refuse["/approve"] = problem("capacity-full", 409, detail="every place is taken (10)")
    user.find("Approve").click()
    await user.should_see("every place is taken (10)", retries=50)


async def test_the_admin_changes_a_budget_and_invites(user: User, fake_api) -> None:
    fake_api.users = [fake_api.users[2]]  # one user, one row of buttons
    await open_admin(user)
    user.find(kind=ui.button, content="Budget").click()
    await user.should_see("Budget of a@x.io")
    user.find(kind=ui.button, content="Add").click()
    with user:
        (dialog,) = ElementFilter(kind=ui.dialog)
        fake_api.users.append({**fake_api.users[0], "id": 5, "email": "b@x.io"})
    await until(lambda: not dialog.value)  # closed, and not deleted by the list's redraw
    await user.should_see("b@x.io", retries=50)
    user.find("Invite someone").click()
    user.find("Email address").type("friend@x.io")
    user.find("Send invitation").click()
    await user.should_see("3 of 10 places taken", retries=50)
    assert fake_api.bodies("/budget") == [{"op": "add", "usd": 0.3}]
    assert fake_api.bodies("/invites") == [{"email": "friend@x.io"}]


async def test_history_and_deleting_which_asks_first(user: User, fake_api) -> None:
    fake_api.users = [fake_api.users[2]]
    await open_admin(user)
    user.find(kind=ui.button, content="History").click()
    await user.should_see("-$0.1000", retries=50)
    user.find(kind=ui.button, content="Close").click()
    user.find(kind=ui.button, content="Delete").click()
    await user.should_see("Delete a@x.io?")
    assert fake_api.users
    user.find("Delete them and their data").click()
    await user.should_see("0 of 10 places taken", retries=50)
    assert fake_api.users == []


# --- the visitor's address ----------------------------------------------------------------


def test_only_the_configured_header_gives_the_address(monkeypatch) -> None:
    from types import SimpleNamespace

    from codegraph_ui import people
    from codegraph_ui.settings import UiSettings

    def seen(header: str, value: str) -> str | None:
        request = SimpleNamespace(headers=httpx.Headers({"X-Real-IP": value}))
        page = SimpleNamespace(client=SimpleNamespace(request=request))
        monkeypatch.setattr(people, "ui", SimpleNamespace(context=page))
        settings = UiSettings("", "", "", "", 0, "", client_ip_header=header)
        return people.client_ip(settings)

    assert seen("X-Real-IP", "203.0.113.7") == "203.0.113.7"
    assert seen("X-Real-IP", "not an address") is None
    assert seen("", "203.0.113.7") is None  # no proxy: a visitor could have written it


def test_a_long_wait_is_said_in_minutes() -> None:
    wait = Problem.model_validate(problem("run-in-progress", 409, retry_after=5))
    assert problem_text(wait).endswith("Try again in 5 s.")
