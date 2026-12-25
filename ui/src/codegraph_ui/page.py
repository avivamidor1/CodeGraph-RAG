"""The chat page (Stage 10.9), for a signed-in person when the API asks for one (12.7).

One browser tab is one conversation (``app.storage.tab``); its first question creates it on
the API. Each turn streams: the question the agent answers (``condensed``), one line that says
what the agent is doing (from ``progress``), then the answer with its status, grounding verdict,
citation chips, the code graph it used, its route and its trace link. Citations and graph
nodes open the source panel on the right, read from ``/v1/source`` at the served commit.
"""

from nicegui import app, ui

from codegraph_ui.answer import SourcePanel, render_body, render_verdict
from codegraph_ui.api import Api, ApiError
from codegraph_ui.models import Answer, Condensed, IndexInfo, Me, Progress
from codegraph_ui.people import (
    SESSION_ENDED,
    UNREACHABLE,
    budget_text,
    drop_session,
    problem_text,
    sign_out,
)
from codegraph_ui.settings import UiSettings

EXAMPLES = [
    "How does OAuth2PasswordBearer get the token out of a request?",
    "Which functions call get_dependant?",
    "What happens when a request fails validation?",
]
READING = "Reading your question…"
SEARCHING = "Searching the code…"
REVIEWING = "Reviewing what was found…"
SEARCHING_MORE = "Searching a bit more…"
WRITING = "Writing the answer…"
CHECKING = "Checking the answer…"


def working_on(done: Progress) -> str | None:
    """What the agent does now that ``done`` has finished, in plain words; None: no change.

    An event arrives when a step ends, so the line names the step that follows it. Routes, tools,
    scores and search texts stay out of it: the traces have them."""
    s = done.summary
    if done.node == "route":
        return SEARCHING
    if done.node == "merge":
        return REVIEWING
    if done.node == "grade_context":
        return SEARCHING_MORE if s.get("next") == "rewrite_query" else WRITING
    if done.node == "rewrite_query" and s.get("stopped"):
        return WRITING
    if done.node == "generate":
        return CHECKING
    if done.node == "grounding_check" and s.get("revise"):
        return WRITING
    return None


def scroll_to_end() -> None:
    """Bring the newest message into view (a fixed script, no user data in it)."""
    ui.run_javascript("window.scrollTo({top: document.body.scrollHeight, behavior: 'smooth'})")


class ChatPage:
    def __init__(self, settings: UiSettings, api: Api, me: Me | None, index: IndexInfo) -> None:
        self.settings, self.api, self.me, self.index = settings, api, me, index
        self.tab = app.storage.tab

    # --- layout ---------------------------------------------------------------------------

    async def build(self) -> None:
        self.source = SourcePanel()
        with ui.header().classes("cg-header items-center justify-between"):
            ui.label(self.settings.title).classes("text-lg font-semibold tracking-tight")
            self.banner = ui.label("").classes("cg-muted cg-mono text-xs gt-sm")
            with ui.row().classes("items-center gap-1 max-w-full"):
                if self.me:
                    ui.label(self.me.email).classes("cg-muted text-sm mr-2 break-all")
                    self.budget = ui.label(budget_text(self.me)).classes("cg-budget text-sm mr-2")
                ui.button("New conversation", icon="add", on_click=self.new_conversation).props(
                    "flat color=white"
                )
                if self.me and self.me.role == "admin":
                    ui.button("Admin", on_click=lambda: ui.navigate.to("/admin")).props(
                        "flat color=white"
                    )
                if self.me:
                    ui.button("Sign out", on_click=lambda: sign_out(self.api)).props(
                        "flat color=white"
                    )
        with ui.column().classes("w-full max-w-4xl mx-auto gap-4 pb-32") as chat:
            self.chat = chat
            self.examples = ui.row().classes("gap-2")
            with self.examples:
                ui.label("Try:").classes("cg-muted text-sm")
                for example in EXAMPLES:
                    ui.chip(example, color=None, on_click=lambda e=example: self.ask(e)).classes(
                        "cg-example"
                    )
        with ui.footer().classes("cg-footer"), ui.row().classes("w-full max-w-4xl mx-auto"):
            self.input = (
                ui.input(placeholder="Ask about the FastAPI codebase…")
                .props("outlined dense clearable dark")
                .classes("cg-input flex-grow")
                .on("keydown.enter", self.send)
            )
            self.send_button = ui.button(icon="send", on_click=self.send).props("round")
        self.show_index(self.index)
        ui.timer(30.0, self.refresh_index, immediate=False)

    async def refresh_budget(self) -> None:
        """What is left, after a question; a failure here leaves the last figure."""
        if self.me is None:
            return
        try:
            self.me = await self.api.me()
        except Exception:
            return
        self.budget.set_text(budget_text(self.me))

    async def refresh_index(self) -> None:
        try:
            info = await self.api.index()
        except ApiError as err:
            self.banner.set_text(problem_text(err.problem))
            return
        except Exception:
            self.banner.set_text(UNREACHABLE)
            return
        self.show_index(info)

    def show_index(self, info: IndexInfo) -> None:
        if info.state == "ready":
            note = info.not_measured()
            self.banner.set_text(info.served() + (f" · {note}" if note else ""))
        elif info.state == "updating":
            self.banner.set_text("Updating the index…")
        else:
            self.banner.set_text(f"Index unavailable: {info.detail or ''}")

    def new_conversation(self) -> None:
        self.tab.pop("conversation", None)
        self.chat.clear()
        with self.chat:
            ui.label("New conversation.").classes("cg-muted text-sm")

    # --- asking ---------------------------------------------------------------------------

    async def send(self) -> None:
        question = (self.input.value or "").strip()
        if not question:
            return
        self.input.set_value("")
        await self.ask(question)

    async def conversation_id(self, *, fresh: bool = False) -> str:
        if fresh or not self.tab.get("conversation"):
            self.tab["conversation"] = (await self.api.create_conversation()).id
        return self.tab["conversation"]

    async def ask(self, question: str, *, standalone: bool = False) -> None:
        self.examples.set_visibility(False)
        self.send_button.disable()
        with self.chat:
            ui.chat_message(question, name="You", sent=True)
            card = ui.card().classes("cg-card w-full")
        scroll_to_end()
        with card:
            waiting = ui.column().classes("gap-1")  # gone once there is an answer or an error
            with waiting:
                rewritten = ui.label("").classes("cg-rewrite text-sm")
                rewritten.set_visibility(False)
                with ui.row().classes("items-center gap-2"):
                    ui.spinner(size="sm")
                    line = ui.label(READING).classes("cg-step").props("role=status")
        try:
            for attempt in range(2):
                try:
                    conversation = await self.conversation_id(fresh=attempt > 0)
                    async for item in self.api.turn(conversation, question, standalone=standalone):
                        if isinstance(item, Condensed) and not item.standalone:
                            rewritten.set_text(f"Answering: {item.interpreted_as}")
                            rewritten.set_visibility(True)
                        elif isinstance(item, Progress):
                            line.set_text(working_on(item) or line.text)
                        elif isinstance(item, Answer):
                            waiting.delete()
                            self.render_answer(card, question, item)
                            scroll_to_end()
                    break
                except ApiError as err:
                    if err.problem.status == 404 and attempt == 0:  # expired: start anew
                        continue
                    raise
        except ApiError as err:
            waiting.delete()
            with card:
                ui.label(problem_text(err.problem)).classes("cg-error")
                if err.problem.kind == "conversation-full":
                    ui.button("New conversation", on_click=self.new_conversation).props("flat")
                if err.problem.kind in SESSION_ENDED:
                    drop_session()
                    ui.button("Sign in", on_click=lambda: ui.navigate.to("/")).props("flat")
        except Exception:
            waiting.delete()
            with card:
                ui.label(UNREACHABLE).classes("cg-error")
        finally:
            self.send_button.enable()
        await self.refresh_budget()

    # --- the answer (its look is in codegraph_ui.answer) ------------------------------------

    def render_answer(self, card: ui.card, question: str, answer: Answer) -> None:
        with card:
            with ui.row().classes("items-center gap-2"):
                render_verdict(answer)
                ui.label(
                    f"{answer.usage.elapsed_ms / 1000:.1f} s"
                    + (f" · ${answer.usage.cost_usd:.4f}" if answer.usage.cost_usd else "")
                ).classes("cg-muted text-xs")
            if answer.interpreted_as and answer.interpreted_as != question:
                with ui.row().classes("cg-muted items-center gap-2 text-sm"):
                    ui.label(f"Answered as: {answer.interpreted_as}")
                    ui.button(
                        "Ask my words instead",
                        on_click=lambda q=question: self.ask(q, standalone=True),
                    ).props("flat dense size=sm")
            render_body(answer, self.open_source)
            if answer.trace.id:
                self.render_feedback(answer.trace.id)

    def render_feedback(self, trace_id: str) -> None:
        with ui.row().classes("items-center gap-1"):
            ui.label("Was this useful?").classes("cg-muted text-xs")
            buttons: list[ui.button] = []

            async def send(value: int) -> None:
                for b in buttons:
                    b.disable()
                try:
                    await self.api.feedback(trace_id, value)
                    ui.notify("Thanks for the feedback.")
                except ApiError as err:
                    ui.notify(problem_text(err.problem), type="warning")

            buttons.append(ui.button(icon="thumb_up", on_click=lambda: send(1)).props("flat dense"))
            buttons.append(
                ui.button(icon="thumb_down", on_click=lambda: send(-1)).props("flat dense")
            )

    async def open_source(self, path: str, start: int, end: int) -> None:
        self.source.open(path, start, end)
        try:
            piece = await self.api.source(path, start, end)
        except ApiError as err:
            self.source.refuse(problem_text(err.problem))
        except Exception:
            self.source.refuse(UNREACHABLE)
        else:
            self.source.show(piece)
