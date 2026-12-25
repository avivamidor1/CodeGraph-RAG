"""The grounding check and the one revision it may ask for (Stage 7.6).

``grounding_check`` sends the latest draft and the chunks it was given to
``Decider.check_grounding``. A sentence is supported when its yes probability reaches
``AGENT_SUPPORTED_THRESHOLD`` (0.50, from Stage 6's dev split); Haiku's yes probability comes
from its confidence, as for sufficiency. The draft is grounded when every sentence is.

A first draft that is not grounded, or that cites lines no context chunk holds, goes back to
``generate`` once, which is told the sentences and citations to fix or drop (``revise`` in the
record, read by the ``after_grounding`` edge). The revision is checked again, and whatever that
check says, the run ends: an answer still ungrounded is returned with ``grounded: false`` and
its unsupported sentences, never silently. A refusal is not checked. A failed check (every
backend failed) leaves the draft unchecked (``grounded: None``); citations outside the context
still ask for the revision, since they are known without the decider. A partial answer's
closing sentence that begins ``NOT_FOUND`` ("Not found in the context:") states an absence,
which no chunk can support, so it is left out of the verdicts (7.8).
"""

from typing import Any, Literal

from langchain_core.documents import Document
from langgraph.graph import END

from codegraph.agent.models import GroundingRecord
from codegraph.agent.node import NodeCall, NodeOutcome
from codegraph.agent.prompts import NOT_FOUND, lookup_block
from codegraph.agent.state import AgentState
from codegraph.decider import DeciderError
from codegraph.evaluation.decider_metrics import p_yes


def make_grounding_check(decider: Any, threshold: float) -> Any:
    def grounding_check(state: AgentState, call: NodeCall) -> NodeOutcome:
        draft = state["drafts"][-1]
        pool = state.get("pool") or {}
        documents = [pool[cid] for cid in draft.chunk_ids if cid in pool]
        outside = tuple(c.text for c in draft.outside_context)
        if draft.lookup:  # R2: evidence too, or every "FastAPI has no ..." would be flagged
            documents.append(lookup_document(draft.lookup))
        try:
            result = decider.check_grounding(state["question"], draft.text, documents)
        except DeciderError as exc:
            record = GroundingRecord(
                result=None,
                threshold=threshold,
                grounded=None,
                outside_context=outside,
                revise=bool(outside) and not draft.revision and call.options.revise,
            )
            return NodeOutcome(
                update={"groundings": [record]},
                decision={
                    "checked": False,
                    "outside_context": list(outside),
                    "revise": record.revise,
                },
                chunk_ids=list(draft.chunk_ids),
                error=exc,
            )
        call.usage.add_decision(result.meta)
        verdicts = [
            (s.text, p_yes(s.supported, s.probability, s.confidence))
            for s in result.sentences
            if not s.text.lstrip().startswith(NOT_FOUND)  # an absence: nothing can support it
        ]
        unsupported = tuple(text for text, p in verdicts if p < threshold)
        grounded = not unsupported
        record = GroundingRecord(
            result=result,
            threshold=threshold,
            grounded=grounded,
            unsupported=unsupported,
            outside_context=outside,
            revise=(not grounded or bool(outside)) and not draft.revision and call.options.revise,
        )
        supported = sum(p >= threshold for _, p in verdicts)
        return NodeOutcome(
            update={"groundings": [record]},
            decision={
                "grounded": grounded,
                "sentences": [{"text": t, "p_supported": p} for t, p in verdicts],
                "unsupported": list(unsupported),
                "outside_context": list(outside),
                "threshold": threshold,
                "backend": result.meta.backend,
                "revision_checked": draft.revision,
                "revise": record.revise,
            },
            confidence=supported / len(verdicts) if verdicts else None,
            chunk_ids=list(draft.chunk_ids),
        )

    return grounding_check


def lookup_document(facts: tuple[str, ...]) -> Document:
    """What the name lookup said, as one more piece of evidence for the check."""
    meta = {"chunk_id": "name-lookup", "qualified_name": "name lookup", "location": ""}
    return Document(id="name-lookup", page_content=lookup_block(facts), metadata=meta)


def after_generate(state: AgentState) -> Literal["grounding_check", "__end__"]:
    """A refusal ends the run; any other draft is checked."""
    return END if state["drafts"][-1].status == "refused" else "grounding_check"


def after_grounding(state: AgentState) -> Literal["generate", "__end__"]:
    record = (state.get("groundings") or [None])[-1]
    return "generate" if record is not None and record.revise else END
