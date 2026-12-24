"""The answer model's list of what its context lacks (R1, docs/stages/retrieval-v2.md).

After a ``partial`` answer the model writes ``<gaps>[...]</gaps>``: the code or documentation
that is missing, the names to look for, and whether the question asks for it. The block is cut
from the answer before anything else reads it, so no user, check or judge sees it. A list that
cannot be read is dropped (None), never shown.
"""

import json

from pydantic import ValidationError

from codegraph.agent.models import Gap

OPEN, CLOSE = "<gaps>", "</gaps>"


def split_gaps(reply: str) -> tuple[str, tuple[Gap, ...] | None]:
    """The answer without its gap list, and the list: None when missing or unreadable."""
    text, opened, rest = reply.partition(OPEN)
    text = text.strip()
    if not opened:
        return text, None
    try:
        entries = json.loads(rest.partition(CLOSE)[0])
    except json.JSONDecodeError:
        return text, None
    if not isinstance(entries, list):
        return text, None
    gaps = []
    for entry in entries:
        try:
            gaps.append(Gap.model_validate(entry))
        except ValidationError:
            continue
    return text, tuple(gaps)
