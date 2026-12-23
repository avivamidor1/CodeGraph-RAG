"""The UI's entry point: ``uv run codegraph-ui`` (or this file, for NiceGUI's test plugin).

Three pages (12.7): ``/`` (the chat, or the landing page when the API asks for a signed-in
person and there is none), ``/auth`` (an emailed link) and ``/admin``.
"""

from nicegui import app, ui
from starlette.requests import Request

from codegraph_ui.admin import AdminPage
from codegraph_ui.api import Api, ApiError
from codegraph_ui.landing import ADMIN_SIGN_IN, build_auth, build_landing, build_unreachable
from codegraph_ui.models import IndexInfo, Me
from codegraph_ui.page import ChatPage
from codegraph_ui.people import SESSION_ENDED, WANTS_ADMIN, drop_session, problem_text, visitor_api
from codegraph_ui.settings import UiSettings
from codegraph_ui.theme import apply_theme

SETTINGS = UiSettings.from_env()


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """No framing (a hidden admin page under someone's button), no address of ours, a sign-in
    link's least of all, sent to another site, and behind HTTPS never plain HTTP again. The
    page's own scripts are inline (NiceGUI), so the policy limits what it can: plugins, the
    base address, where forms go and who may frame it (12.12)."""
    response = await call_next(request)
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = (
        "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
    )
    if SETTINGS.secure_cookie:
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    return response


async def _connected() -> bool:
    client = ui.context.client
    await client.connected()  # app.storage.tab needs the live connection
    # False for a request with no browser behind it (the health check, curl): the client was
    # deleted before connecting, so there is no tab to build for (found in 10.12).
    return client.has_socket_connection


async def _visitor(*, for_admin: bool = False) -> tuple[Api, Me | None, IndexInfo] | None:
    """The API as this visitor, who they are (None: nobody, on an API without sign-in) and what
    is served.
    None when the page is already built: the landing page, or the API is away."""
    ui.page_title(SETTINGS.title)
    apply_theme()  # high-contrast dark: every color is in codegraph_ui.theme
    api = visitor_api(SETTINGS)
    has_session = "X-User-Session" in api.client.headers
    try:
        me = await api.me() if has_session else None
        index = await api.index()
        if me is None and index.sign_in_required:
            if for_admin and SETTINGS.storage_secret:
                app.storage.user[WANTS_ADMIN] = True
            await build_landing(SETTINGS, api, ADMIN_SIGN_IN if for_admin else None, index)
            return None
    except ApiError as err:
        if has_session and err.problem.kind in SESSION_ENDED:
            drop_session()
            await build_landing(SETTINGS, visitor_api(SETTINGS), problem_text(err.problem))
            return None
        await build_landing(SETTINGS, api, problem_text(err.problem))
        return None
    except Exception:
        build_unreachable(SETTINGS)
        return None
    return api, me, index


@app.get("/status")
async def status() -> dict[str, str | None]:
    """What the site serves, for a check from outside (the nightly update's, 12.13): the same
    as the landing page says, and nothing about anyone."""
    api = Api(SETTINGS.api_url, SETTINGS.api_key, timeout_s=10)
    try:
        index = await api.index()
    except Exception:
        return {"state": "unavailable", "repo": None, "release": None, "commit": None}
    finally:
        await api.close()
    return index.model_dump(include={"state", "repo", "release", "commit"})


@ui.page("/")
async def home() -> None:
    if await _connected() and (visitor := await _visitor()):
        await ChatPage(SETTINGS, *visitor).build()


@ui.page("/auth")
def auth(t: str = "") -> None:
    build_auth(SETTINGS, t)


@ui.page("/admin")
async def admin() -> None:
    if await _connected() and (visitor := await _visitor(for_admin=True)):
        await AdminPage(SETTINGS, visitor[0], visitor[1]).build()


def run() -> None:
    ui.run(
        title=SETTINGS.title,
        host=SETTINGS.host,
        port=SETTINGS.port,
        storage_secret=SETTINGS.storage_secret or None,
        session_middleware_kwargs={
            "max_age": 30 * 86_400,  # as long as the API's sessions
            "same_site": "lax",
            "https_only": SETTINGS.secure_cookie,
        },
        reload=False,
        show=False,
        show_welcome_message=False,
        favicon="🔎",
    )


def main() -> None:
    run()


if __name__ in {"__main__", "__mp_main__"}:
    run()
