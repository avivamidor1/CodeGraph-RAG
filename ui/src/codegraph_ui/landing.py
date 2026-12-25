"""What a visitor sees before signing in (12.7): what this is, a form to ask for access or for a
sign-in link, recorded answers to look at meanwhile (12.8), and the page an emailed link opens.

``/auth`` only shows a button. Redeeming is the button's POST, so a mail scanner that opens the
link does not use it up. The same press first signs out whoever was signed in in this browser:
a link that is refused must not lead on into someone else's session. The token
leaves the address bar at once, and the page loads nothing from another site.
"""

from datetime import datetime

from nicegui import app, ui

from codegraph_ui.answer import SourcePanel, render_body, render_verdict
from codegraph_ui.api import Api, ApiError
from codegraph_ui.models import Example, Examples, Headline, IndexInfo
from codegraph_ui.people import (
    SESSION,
    UNREACHABLE,
    WANTS_ADMIN,
    end_session,
    has_session,
    problem_text,
    visitor_api,
)
from codegraph_ui.settings import UiSettings
from codegraph_ui.theme import apply_theme

FACTS = [
    ("Every claim is cited", "Answers name the file and lines they rest on. Open any of them."),
    ("Search plus a code graph", "Who calls this, what inherits that: followed, not guessed."),
    ("Checked before you read it", "Each sentence is compared with the lines it cites."),
]
REQUESTED = "Request received. If it is approved, a personal link arrives by email."
LINK_SENT = "If this address has access, a sign-in link is on its way. It works once."
ADMIN_SIGN_IN = (
    "The admin page needs you to sign in. Enter the admin's email address below and choose "
    "“Email me a sign-in link”. The link brings you back here."
)
SWITCHING = (
    "This browser is already signed in. Continuing signs that account out first. To stay signed "
    "in there, open this link in a private window or another browser."
)
NOT_AN_ADDRESS = "That does not look like an email address."
PRIVACY = (
    "Your email address is used only to run this demo. Your questions go to the AI services "
    "that answer them and are kept for up to 30 days. Ask at any time to have your account deleted."
)


async def build_landing(
    settings: UiSettings,
    api: Api,
    notice: str | None = None,
    index: IndexInfo | None = None,
) -> None:
    try:
        recorded = await api.examples()
    except Exception:  # the page is for getting in; the examples are an extra
        recorded = None
    panel = SourcePanel()
    with ui.column().classes("w-full max-w-3xl mx-auto gap-8 py-10 px-2"):
        ui.label(settings.title).classes("cg-mono cg-muted text-sm")
        with ui.column().classes("gap-4"):
            ui.label("Ask how FastAPI works. Get the lines that prove it.").classes("cg-hero")
            ui.label(
                "CodeGraph RAG answers questions about the FastAPI codebase with an agent that "
                "searches the code and follows its call graph."
            ).classes("cg-lead")
            if index is not None and index.state == "ready":
                note = index.not_measured()
                ui.label(
                    f"It answers from {index.served()}." + (f" Its {note}." if note else "")
                ).classes("cg-muted text-sm")
        if recorded and recorded.headline:
            _headline(recorded.headline, settings.results_url)
        if notice:
            ui.label(notice).classes("cg-error")
        with ui.card().classes("cg-card w-full p-6 gap-4"):
            ui.label("Get access").classes("text-lg font-semibold")
            if not settings.storage_secret:
                ui.label("Sign-in is not set up here: UI_STORAGE_SECRET is empty.").classes(
                    "cg-error"
                )
            else:
                _form(api)
        if recorded and recorded.examples:
            _examples(recorded, panel)
        with ui.row().classes("w-full gap-x-8 gap-y-5"):
            for title, text in FACTS:
                with ui.column().classes("gap-1 flex-1 min-w-[12rem]"):
                    ui.label(title).classes("font-medium")
                    ui.label(text).classes("cg-muted text-sm")


def _headline(h: Headline, results_url: str) -> None:
    """The project's one headline: a run of common developer questions, and how it was scored."""
    facts = (
        (f"{h.answer_score:.0f} / 100", "average answer score"),
        (f"{h.no_wrong_claim:.0%}", "of the answers had no wrong claim found"),
        (
            f"{h.invented}",
            f"invented features in the {h.missing_features} questions about things "
            "FastAPI does not have",
        ),
    )
    with ui.column().classes("w-full gap-3"):
        with ui.row().classes("w-full gap-x-8 gap-y-5"):
            for number, meaning in facts:
                with ui.column().classes("gap-1 flex-1 min-w-[12rem]"):
                    ui.label(number).classes("cg-number")
                    ui.label(meaning).classes("text-sm")
        ui.label(
            f"{h.questions} common developer questions, answered by {h.answered_by} and judged by "
            f"{h.judged_by}, on fastapi {h.measured_on}; the score is the share of the needed "
            "facts an answer states, halved if it has a wrong claim, and 0 if it invents a feature."
        ).classes("cg-muted text-sm")
        if results_url:
            ui.link("Full results and their limits", results_url, new_tab=True).classes("text-sm")


def _examples(recorded: Examples, panel: SourcePanel) -> None:
    index = recorded.examples[0].answer.index
    month = f"{datetime.fromisoformat(recorded.recorded_at):%B %Y}"
    with ui.column().classes("w-full gap-3"):
        ui.label("Selected examples").classes("text-lg font-semibold")
        ui.label(
            f"Unedited answers from the project's evaluation of {month}, "
            f"on {index.repo} {index.release or ''} at {index.commit[:7]}. They are chosen from "
            "the best answers, not typical ones."
        ).classes("cg-muted text-sm")
        with ui.card().classes("cg-card w-full p-2 gap-0"):
            for example in recorded.examples:
                _example(example, panel)


def _example(example: Example, panel: SourcePanel) -> None:
    sources = {
        (c.file_path, c.start_line, c.end_line): piece
        for c, piece in zip(example.answer.citations, example.sources, strict=False)
    }

    def open_source(path: str, start: int, end: int) -> None:
        piece = sources.get((path, start, end))
        if piece is None:  # a graph node that no citation covers: only the live demo has it
            ui.notify("The live demo opens any file. Recorded answers only have the cited lines.")
            return
        panel.open(path, start, end)
        panel.show(piece)

    def draw() -> None:
        """The answer, built when first opened: the graph needs its real width to lay out."""
        if box.default_slot.children:
            return
        with box:
            with ui.row().classes("items-center gap-2"):
                render_verdict(example.answer)
                ui.label("selected example").classes("cg-muted text-xs")
            render_body(example.answer, open_source)

    with (
        ui.expansion(example.answer.question, caption=example.about)
        .classes("w-full cg-recorded")
        .on_value_change(lambda e: draw() if e.value else None)
    ):
        box = ui.column().classes("w-full gap-3")


def _form(api: Api) -> None:
    email = (
        ui.input("Email address")
        .props('outlined dark type=email autocomplete=email maxlength=254 aria-label="Email"')
        .classes("cg-input w-full")
    )
    # people never see this field; bots fill it, and the API then stores nothing
    trap = (
        ui.input("Website")
        .props('tabindex=-1 autocomplete=off aria-hidden="true"')
        .classes("cg-trap")
    )
    result = ui.label("").classes("text-sm")
    result.set_visibility(False)
    buttons: list[ui.button] = []

    def say(text: str, *, ok: bool) -> None:
        result.set_text(text)
        result.classes(add="cg-ok" if ok else "cg-error", remove="cg-error" if ok else "cg-ok")
        result.set_visibility(True)

    async def send(what: str) -> None:
        address = (email.value or "").strip()
        if not address:
            say("Enter your email address first.", ok=False)
            return
        for button in buttons:
            button.disable()
        try:
            if what == "request":
                await api.request_access(address, trap.value or "")
                say(REQUESTED, ok=True)
            else:
                await api.send_link(address)
                say(LINK_SENT, ok=True)
        except ApiError as err:
            bad = err.problem.kind == "invalid-request"
            say(NOT_AN_ADDRESS if bad else problem_text(err.problem), ok=False)
        except Exception:
            say(UNREACHABLE, ok=False)
        finally:
            for button in buttons:
                button.enable()

    with ui.row().classes("gap-3"):
        buttons.append(
            ui.button("Request access", on_click=lambda: send("request")).props(
                "unelevated text-color=dark"
            )
        )
        buttons.append(
            ui.button("Email me a sign-in link", on_click=lambda: send("link")).props("outline")
        )
    ui.label(PRIVACY).classes("cg-muted text-xs")


def build_unreachable(settings: UiSettings) -> None:
    """The API is away (a redeploy takes a minute): say so, and look again."""
    with ui.column().classes("w-full max-w-3xl mx-auto gap-3 py-16 px-2"):
        ui.label(settings.title).classes("cg-mono cg-muted text-sm")
        ui.label(UNREACHABLE).classes("text-xl font-semibold")
        ui.label("It may be restarting. This page tries again every few seconds.").classes(
            "cg-muted"
        )
    ui.timer(10.0, ui.navigate.reload, immediate=False)


def build_auth(settings: UiSettings, token: str) -> None:
    ui.page_title(settings.title)
    apply_theme(web_fonts=False)
    ui.add_head_html('<script>history.replaceState(null, "", "/auth")</script>')
    with (
        ui.column().classes("w-full max-w-md mx-auto py-16 px-2"),
        ui.card().classes("cg-card w-full p-6 gap-4"),
    ):
        ui.label("Sign in").classes("text-xl font-semibold")
        message = ui.label("Your link is ready. It works once, in this browser.")
        switching = ui.label(SWITCHING).classes("cg-muted text-sm")
        switching.set_visibility(has_session(settings))

        def refuse(text: str) -> None:
            message.set_text(text)
            message.classes(add="cg-error")
            again.set_visibility(True)

        async def redeem() -> None:
            go.disable()
            if has_session(settings):
                await end_session(visitor_api(settings))
            switching.set_visibility(False)
            try:
                signed_in = await visitor_api(settings, signed_in=False).redeem(token)
            except ApiError as err:
                go.set_visibility(False)
                bad = err.problem.kind == "invalid-request"
                refuse(problem_text(err.problem) if not bad else "This link is not complete.")
            except Exception:
                go.enable()
                message.set_text(f"{UNREACHABLE} Your link still works: try again in a minute.")
            else:
                app.storage.user[SESSION] = signed_in.session_token
                wants_admin = app.storage.user.pop(WANTS_ADMIN, False)
                ui.navigate.to("/admin" if wants_admin and signed_in.me.role == "admin" else "/")

        go = ui.button(f"Continue to {settings.title}", on_click=redeem).props(
            "unelevated text-color=dark"
        )
        again = ui.button("Get a new link", on_click=lambda: ui.navigate.to("/")).props("outline")
        again.set_visibility(False)
        if not token or not settings.storage_secret:
            go.set_visibility(False)
            switching.set_visibility(False)
            refuse(
                "Open the link from your email again."
                if settings.storage_secret
                else "Sign-in is not set up here: UI_STORAGE_SECRET is empty."
            )
