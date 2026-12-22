"""Who is visiting (12.7): their session, what the API's refusals mean, and what they have left.

The session token lives in ``app.storage.user``, on this server, keyed by NiceGUI's signed
cookie: the browser never sees it. The UI only passes it on. Whether it is still good, and
what its owner may do, is the API's answer to every call.
"""

import contextlib
import hashlib
import ipaddress
import uuid

from nicegui import app, ui

from codegraph_ui.api import Api
from codegraph_ui.models import Me, Problem
from codegraph_ui.settings import UiSettings

SESSION = "session"
WANTS_ADMIN = "wants-admin"  # came for /admin signed out: taken there after signing in
SESSION_ENDED = ("session-required", "access-revoked")
UNREACHABLE = "The API is not reachable."
MESSAGES = {
    "rate-limited": "Too many requests for now.",
    "budget-exhausted": "Today's spending limit is reached.",
    "overloaded": "The service is busy.",
    "index-updating": "The index is being updated.",
    "index-unavailable": "The index is not available.",
    "run-timeout": "The answer took too long.",
    "conversation-full": "This conversation is full: start a new one.",
    "unauthorized": "The UI's API key was not accepted.",
    "forbidden": "You may not do that.",
    "session-required": "Your session has ended. Sign in again.",
    "access-revoked": "Your access to this demo was withdrawn.",
    "link-invalid": "This link no longer works: it was used already, it expired, or a newer link "
    "replaced it. Open the newest email.",
    "user-budget-exhausted": "Your budget for this demo is used up.",
    "run-in-progress": "Another question of yours is still being answered.",
    "internal": "Something went wrong while answering.",
}
WAIT = ("rate-limited", "overloaded", "index-updating", "run-in-progress")


def problem_text(problem: Problem) -> str:
    text = MESSAGES.get(problem.kind, problem.title)
    if problem.kind == "user-budget-exhausted" and problem.remaining_usd:
        text += f" What is left (${problem.remaining_usd:.3f}) does not cover a question."
    if problem.retry_after and problem.kind in WAIT:
        wait = problem.retry_after
        text += f" Try again in {f'{wait} s' if wait < 120 else f'{-(-wait // 60)} minutes'}."
    return text


def budget_text(me: Me) -> str:
    return f"${me.remaining_usd:.2f} of ${me.budget_usd:.2f} left"


def end_user_id(storage_secret: str) -> str:
    """An opaque id per visitor (per browser with a storage secret, else per tab), so the
    API's rate limit counts visitors apart. Never the visitor's own data."""
    if storage_secret:
        raw = str(app.storage.browser.get("id", ""))
    else:
        raw = app.storage.tab.setdefault("visitor", uuid.uuid4().hex)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def client_ip(settings: UiSettings) -> str | None:
    """The visitor's address as the proxy reports it, when it is one."""
    request = ui.context.client.request
    if not settings.client_ip_header or request is None:
        return None
    try:
        given = request.headers.get(settings.client_ip_header, "")
        return str(ipaddress.ip_address(given.strip()))
    except ValueError:
        return None


def visitor_api(settings: UiSettings, *, signed_in: bool = True) -> Api:
    """The API as this visitor (or as nobody yet), closed with their page."""
    session = app.storage.user.get(SESSION) if signed_in and settings.storage_secret else None
    api = Api(
        settings.api_url,
        settings.api_key,
        end_user=end_user_id(settings.storage_secret),
        session=session,
        client_ip=client_ip(settings),
    )
    ui.context.client.on_delete(api.close)
    return api


def drop_session() -> None:
    with contextlib.suppress(RuntimeError):  # no storage secret: there was no session
        app.storage.user.pop(SESSION, None)
    app.storage.tab.pop("conversation", None)


def has_session(settings: UiSettings) -> bool:
    return bool(settings.storage_secret and app.storage.user.get(SESSION))


async def end_session(api: Api) -> None:
    with contextlib.suppress(Exception):  # gone from here even if the API cannot be told
        await api.sign_out()
    drop_session()


async def sign_out(api: Api) -> None:
    await end_session(api)
    ui.navigate.to("/")
