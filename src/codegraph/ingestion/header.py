"""The context header: a few lines that say where a chunk comes from.

The header is put in front of a chunk's source when it is embedded, so a chunk
like the third part of ``APIRouter.post`` still says what it belongs to. It is
stored apart from the source (``Chunk.header``), so Stage 3 can compare
retrieval with and without it by flipping ``with_header``.

A code chunk's header is Python comments::

    # fastapi/routing.py:4588-4721 (part 2 of 3)
    # method APIRouter.post in module fastapi.routing
    # def post(self, path, *, response_model, ...) -> Callable[..., Any]
    # decorators: @deprecated
    # summary: Add a *path operation* using an HTTP POST operation.

A doc chunk's header is plain lines (``#`` would read as a Markdown heading)::

    Doc: docs/en/docs/tutorial/body.md:11-24
    Section: Request Body > Create your data model
"""

from codegraph.ingestion.chunk import Chunk

MAX_SIGNATURE_CHARS = 300
MAX_SUMMARY_CHARS = 160
MAX_DECORATOR_CHARS = 120


def render_header(chunk: Chunk) -> str:
    """The context header for a chunk, without a trailing newline."""
    if chunk.kind == "doc_section":
        return _doc_header(chunk)
    return _code_header(chunk)


def embedding_text(chunk: Chunk, with_header: bool = True) -> str:
    """The text to embed: the header, a newline and the source; or the source alone."""
    if with_header and chunk.header:
        return f"{chunk.header}\n{chunk.source}"
    return chunk.source


def _code_header(chunk: Chunk) -> str:
    lines = [f"{chunk.location}{_part(chunk)}"]
    if chunk.kind == "module":
        lines.append(f"module {chunk.module}")
    else:
        name = chunk.qualified_name.removeprefix(f"{chunk.module}.")
        lines.append(f"{chunk.kind} {name} in module {chunk.module}")
        signature = chunk.short_signature or chunk.signature
        if signature:
            lines.append(_truncate(signature, MAX_SIGNATURE_CHARS))
    if chunk.decorators:
        shown = (_truncate(d, MAX_DECORATOR_CHARS) for d in chunk.decorators)
        lines.append("decorators: " + " ".join(shown))
    if chunk.docstring:
        lines.append("summary: " + _truncate(_first_paragraph(chunk.docstring), MAX_SUMMARY_CHARS))
    if chunk.is_test:
        lines.append("test code")
    return "\n".join(f"# {line}" for line in lines)


def _doc_header(chunk: Chunk) -> str:
    lines = [f"Doc: {chunk.location}{_part(chunk)}"]
    if chunk.heading_path:
        lines.append("Section: " + " > ".join(chunk.heading_path))
    return "\n".join(lines)


def _part(chunk: Chunk) -> str:
    return f" (part {chunk.part} of {chunk.part_count})" if chunk.part else ""


def _first_paragraph(text: str) -> str:
    """The docstring's first paragraph, joined into one line."""
    paragraph: list[str] = []
    for line in text.strip().splitlines():
        if not line.strip():
            break
        paragraph.append(line.strip())
    return " ".join(paragraph)


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
