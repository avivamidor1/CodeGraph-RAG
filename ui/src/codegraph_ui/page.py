"""The chat page (Stage 10.9).

One browser tab is one conversation (``app.storage.tab``); its first question creates it on
the API. Each turn streams: the question the agent answers (``condensed``), a step list as
the agent's nodes finish (``progress``), then the answer with its status, grounding verdict,
citation chips, the code graph it used, its route and its trace link. Citations and graph
nodes open the source panel on the right, read from ``/v1/source`` at the served commit.
"""

import hashlib
import html
import uuid
from typing import Any

from nicegui import app, ui

from codegraph_ui.api import Api, ApiError
from codegraph_ui.graph import graph_options
from codegraph_ui.models import Answer, Condensed, IndexInfo, Problem, Progress
from codegraph_ui.settings import UiSettings
from codegraph_ui.theme import apply_theme

EXAMPLES = [
    "How does OAuth2PasswordBearer get the token out of a request?",
    "Which functions call get_dependant?",
    "What happens when a request fails validation?",
]
STEPS = {
    "route": "Choosing a route",
    "hybrid_search": "Searching the code",
    "graph_search": "Querying the code graph",
    "merge": "Merging what was found",
    "grade_context": "Grading the context",
    "rewrite_query": "Rewriting the search",
    "generate": "Writing the answer",
    "grounding_check": "Checking the citations",
}
MESSAGES = {
    "rate-limited": "Too many questions for now.",
    "budget-exhausted": "Today's spending limit is reached.",
    "overloaded": "The service is busy.",
    "index-updating": "The index is being updated.",
    "index-unavailable": "The index is not available.",
    "run-timeout": "The answer took too long.",
    "conversation-full": "This conversation is full: start a new one.",
    "unauthorized": "The UI's API key was not accepted.",
    "forbidden": "The UI's API key may not ask questions.",
    "internal": "Something went wrong while answering.",
}


def step_text(event: Progress) -> str:
    s, label = event.summary, STEPS.get(event.node, event.node)
    if event.node == "route" and s.get("route"):
        return f"{label}: {s['route']}"
    if event.node == "graph_search" and s.get("tool_calls"):
        return f"{label}: " + ", ".join(c["tool"] for c in s["tool_calls"])
    if event.node == "grade_context" and s.get("p_sufficient") is not None:
        verdict = "enough" if s.get("sufficient") else "not enough"
        return f"{label}: {verdict} ({s['p_sufficient']:.2f})"
    if event.node == "rewrite_query" and s.get("query"):
        return f"{label}: {s['query']}"
    return label


def scroll_to_end() -> None:
    """Bring the newest message into view (a fixed script, no user data in it)."""
    ui.run_javascript("window.scrollTo({top: document.body.scrollHeight, behavior: 'smooth'})")


def with_code_citations(text: str, answer: Answer) -> str:
    """Cited ``path:start-end`` spans as ``<code class="cg-cited">``: markdown does not read a
    path's underscores as emphasis (``test_parameter_extraction.py`` came out italic in 10.9),
    and the theme can color citations apart from other inline code (markdown2 reads emphasis
    even inside raw HTML, so ``_`` and ``*`` become entities). The span is HTML-escaped;
    the markdown is sanitized when rendered."""
    for citation in sorted({c.text for c in answer.citations}, key=len, reverse=True):
        # markdown2 still reads _ and * inside raw inline HTML: encode them as entities
        safe = html.escape(citation).replace("_", "&#95;").replace("*", "&#42;")
        code = f'<code class="cg-cited">{safe}</code>'
        text = text.replace(f"`{citation}`", citation).replace(citation, code)
    return text


def problem_text(problem: Problem) -> str:
    text = MESSAGES.get(problem.kind, problem.title)
    if problem.retry_after and problem.kind in ("rate-limited", "overloaded", "index-updating"):
        text += f" Try again in {problem.retry_after} s."
    return text


def end_user_id(storage_secret: str) -> str:
    """An opaque id per visitor (per browser with a storage secret, else per tab), so the
    API's rate limit counts visitors apart. Never the visitor's own data."""
    if storage_secret:
        raw = str(app.storage.browser.get("id", ""))
    else:
        raw = app.storage.tab.setdefault("visitor", uuid.uuid4().hex)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


class ChatPage:
    def __init__(self, settings: UiSettings) -> None:
        self.settings = settings
        self.api = Api(
            settings.api_url,
            settings.api_key,
            end_user=end_user_id(settings.storage_secret),
        )
        self.tab = app.storage.tab

    # --- layout ---------------------------------------------------------------------------

    async def build(self) -> None:
        ui.page_title(self.settings.title)
        apply_theme()  # high-contrast dark: every color is in codegraph_ui.theme
        with (
            ui.right_drawer(value=False)
            .props("width=640 bordered overlay elevated")
            .classes("cg-drawer p-4") as drawer
        ):
            self.drawer = drawer
            self.source_box = ui.column().classes("w-full gap-2")
        with ui.header().classes("cg-header items-center justify-between"):
            ui.label(self.settings.title).classes("text-lg font-semibold tracking-tight")
            self.banner = ui.label("").classes("cg-muted cg-mono text-xs")
            ui.button("New conversation", icon="add", on_click=self.new_conversation).props(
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
        await self.refresh_index()
        ui.timer(30.0, self.refresh_index, immediate=False)
        ui.context.client.on_delete(self.api.close)

    async def refresh_index(self) -> None:
        try:
            info: IndexInfo = await self.api.index()
        except ApiError as err:
            self.banner.set_text(problem_text(err.problem))
            return
        except Exception:
            self.banner.set_text("The API is not reachable.")
            return
        if info.state == "ready":
            commit = (info.commit or "")[:7]
            self.banner.set_text(f"{info.repo} {info.release or ''} @ {commit}".strip())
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
            steps = ui.column().classes("gap-0")
            with steps:
                spinner = ui.spinner(size="sm")
        try:
            for attempt in range(2):
                try:
                    conversation = await self.conversation_id(fresh=attempt > 0)
                    async for item in self.api.turn(conversation, question, standalone=standalone):
                        if isinstance(item, Condensed) and not item.standalone:
                            with steps:
                                ui.label(f"Answering: {item.interpreted_as}").classes(
                                    "cg-rewrite text-sm"
                                )
                        elif isinstance(item, Progress):
                            with steps:
                                ui.label(step_text(item)).classes("cg-step cg-step-done")
                        elif isinstance(item, Answer):
                            spinner.delete()
                            self.render_answer(card, question, item)
                            scroll_to_end()
                    break
                except ApiError as err:
                    if err.problem.status == 404 and attempt == 0:  # expired: start anew
                        continue
                    raise
        except ApiError as err:
            spinner.delete()
            with card:
                ui.label(problem_text(err.problem)).classes("cg-error")
                if err.problem.kind == "conversation-full":
                    ui.button("New conversation", on_click=self.new_conversation).props("flat")
        except Exception:
            spinner.delete()
            with card:
                ui.label("The API is not reachable.").classes("cg-error")
        finally:
            self.send_button.enable()

    # --- the answer -----------------------------------------------------------------------

    def render_answer(self, card: ui.card, question: str, answer: Answer) -> None:
        with card:
            with ui.row().classes("items-center gap-2"):
                ui.badge(answer.status, color=None).classes(f"cg-badge cg-status-{answer.status}")
                if answer.grounded is True:
                    ui.badge("citations checked", color=None).classes("cg-badge cg-grounded")
                elif answer.grounded is False:
                    ui.badge("some claims unsupported", color=None).classes(
                        "cg-badge cg-ungrounded"
                    )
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
            # sanitized by NiceGUI (DOMPurify); cited paths are <code class="cg-cited">
            ui.markdown(with_code_citations(answer.answer, answer)).classes("cg-answer")
            if answer.unsupported:
                with ui.expansion("Sentences the check could not support").classes("text-sm"):
                    for sentence in answer.unsupported:
                        ui.label(sentence).classes("cg-error")
            if answer.citations:
                with ui.row().classes("gap-1"):
                    for c in answer.citations:
                        ui.chip(
                            c.text,
                            color=None,
                            icon="code",
                            on_click=lambda c=c: self.open_source(
                                c.file_path, c.start_line, c.end_line
                            ),
                        ).props("dense").classes(
                            "cg-cite" + ("" if c.in_context else " cg-outside")
                        )
            with ui.tabs().classes("w-full") as tabs:
                graph_tab = ui.tab("Graph used")
                route_tab = ui.tab("Route")
                trace_tab = ui.tab("Trace")
            with ui.tab_panels(tabs, value=graph_tab).classes("w-full"):
                with ui.tab_panel(graph_tab):
                    self.render_graph(answer)
                with ui.tab_panel(route_tab):
                    self.render_route(answer)
                with ui.tab_panel(trace_tab):
                    if answer.trace.url and answer.trace.url.startswith(("http://", "https://")):
                        ui.link("Open the trace in Langfuse", answer.trace.url, new_tab=True)
                    else:
                        ui.label("No trace link.").classes("cg-muted")
            if answer.trace.id:
                self.render_feedback(answer.trace.id)

    def render_graph(self, answer: Answer) -> None:
        graph = answer.graph
        if not graph.nodes:
            ui.label("This answer used no code graph nodes.").classes("cg-muted")
            return
        nodes = {n.id: n for n in graph.nodes}

        def clicked(e: Any) -> None:
            node = nodes.get(getattr(e, "name", None))
            if node and node.file_path and node.start_line and node.end_line:
                self.open_source(node.file_path, node.start_line, node.end_line)

        ui.echart(graph_options(graph), on_point_click=clicked).classes("w-full h-[28rem]")
        if graph.truncated:
            ui.label("Showing the first 40 nodes.").classes("cg-muted text-xs")
        if answer.tool_calls:
            for call in answer.tool_calls:
                args = ", ".join(f"{k}={v}" for k, v in call.arguments.items())
                ui.label(
                    f"{call.tool}({args})" + (f" — {call.error}" if call.error else "")
                ).classes("cg-mono cg-muted text-xs")

    def render_route(self, answer: Answer) -> None:
        r = answer.route
        confidence = f" ({r.confidence:.2f})" if r.confidence is not None else ""
        ui.label(f"Route: {r.route}{confidence}, {r.reason}").classes("text-sm")
        ui.label(f"Rewrites: {r.rewrites}").classes("text-sm")
        for query in r.queries:
            ui.label(f"Search: {query}").classes("cg-mono text-sm")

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

    # --- the source panel -----------------------------------------------------------------

    async def open_source(self, path: str, start: int, end: int) -> None:
        self.source_box.clear()
        self.drawer.show()
        with self.source_box, ui.row().classes("w-full items-center justify-between no-wrap"):
            ui.label(f"{path}:{start}-{end}").classes("cg-mono text-sm font-medium")
            ui.button(icon="close", on_click=self.drawer.hide).props("flat round dense")
        try:
            piece = await self.api.source(path, start, end)
        except ApiError as err:
            with self.source_box:
                ui.label(problem_text(err.problem)).classes("cg-error")
            return
        with self.source_box:
            if piece.permalink and piece.permalink.startswith("https://github.com/"):
                ui.link("Open on GitHub at this commit", piece.permalink, new_tab=True)
            low, high = piece.highlight
            rows = []
            for line in piece.lines:
                cls = "cg-line cg-hl" if low <= line.number <= high else "cg-line"
                rows.append(
                    f'<div class="{cls}"><span class="cg-ln">{line.number}</span>'
                    f"{html.escape(line.text)}</div>"
                )
            ui.html('<div class="cg-src">' + "".join(rows) + "</div>").classes(
                "w-full overflow-x-auto"
            )
