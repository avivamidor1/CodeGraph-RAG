"""How an answer looks: its verdicts, text, citations, the code graph it used and its route, and
the panel its citations open. The chat shows live answers with it, the landing page recorded
ones (12.8).
"""

import html
from collections.abc import Callable
from typing import Any

from nicegui import ui

from codegraph_ui.graph import graph_options
from codegraph_ui.models import Answer, SourceSlice

OpenSource = Callable[[str, int, int], Any]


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


def render_verdict(answer: Answer) -> None:
    ui.badge(answer.status, color=None).classes(f"cg-badge cg-status-{answer.status}")
    if answer.grounded is True:
        ui.badge("citations checked", color=None).classes("cg-badge cg-grounded")
    elif answer.grounded is False:
        ui.badge("some claims unsupported", color=None).classes("cg-badge cg-ungrounded")


def render_body(answer: Answer, open_source: OpenSource) -> None:
    """The text, its citations, and the tabs under it."""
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
                    on_click=lambda c=c: open_source(c.file_path, c.start_line, c.end_line),
                ).props("dense").classes("cg-cite" + ("" if c.in_context else " cg-outside"))
    with ui.tabs().classes("w-full") as tabs:
        graph_tab = ui.tab("Graph used")
        route_tab = ui.tab("Route")
        # only for whom the API sends a link (the demo's admin)
        url = answer.trace.url or ""
        trace_tab = ui.tab("Trace") if url.startswith(("http://", "https://")) else None
    with ui.tab_panels(tabs, value=graph_tab).classes("w-full"):
        with ui.tab_panel(graph_tab):
            render_graph(answer, open_source)
        with ui.tab_panel(route_tab):
            render_route(answer)
        if trace_tab:
            with ui.tab_panel(trace_tab):
                ui.link("Open the trace in Langfuse", url, new_tab=True)


def render_graph(answer: Answer, open_source: OpenSource) -> None:
    graph = answer.graph
    if not graph.nodes:
        ui.label("This answer used no code graph nodes.").classes("cg-muted")
        return
    nodes = {n.id: n for n in graph.nodes}

    def clicked(e: Any) -> Any:
        node = nodes.get(getattr(e, "name", None))
        if node and node.file_path and node.start_line and node.end_line:
            # returned, so that NiceGUI awaits the chat's (a coroutine)
            return open_source(node.file_path, node.start_line, node.end_line)
        return None

    ui.echart(graph_options(graph), on_point_click=clicked).classes("w-full h-[28rem]")
    if graph.truncated:
        ui.label("Showing the first 40 nodes.").classes("cg-muted text-xs")
    if answer.tool_calls:
        for call in answer.tool_calls:
            args = ", ".join(f"{k}={v}" for k, v in call.arguments.items())
            ui.label(f"{call.tool}({args})" + (f" — {call.error}" if call.error else "")).classes(
                "cg-mono cg-muted text-xs"
            )


def render_route(answer: Answer) -> None:
    r = answer.route
    confidence = f" ({r.confidence:.2f})" if r.confidence is not None else ""
    ui.label(f"Route: {r.route}{confidence}, {r.reason}").classes("text-sm")
    ui.label(f"Rewrites: {r.rewrites}").classes("text-sm")
    for query in r.queries:
        ui.label(f"Search: {query}").classes("cg-mono text-sm")


class SourcePanel:
    """The drawer on the right that shows cited lines. Build it at the page's top level."""

    def __init__(self) -> None:
        with (
            ui.right_drawer(value=False)
            .props("width=640 bordered overlay elevated")
            .classes("cg-drawer p-4") as drawer
        ):
            self.drawer = drawer
            self.box = ui.column().classes("w-full gap-2")

    def open(self, path: str, start: int, end: int) -> None:
        self.box.clear()
        self.drawer.show()
        with self.box, ui.row().classes("w-full items-center justify-between no-wrap"):
            lines = f"{start}-{end}" if end != start else f"{start}"
            ui.label(f"{path}:{lines}").classes("cg-mono text-sm font-medium")
            ui.button(icon="close", on_click=self.drawer.hide).props("flat round dense")

    def refuse(self, text: str) -> None:
        with self.box:
            ui.label(text).classes("cg-error")

    def show(self, piece: SourceSlice) -> None:
        with self.box:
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
