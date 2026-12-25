"""Stage 7.5: citations, the answer's context and status, and the generate node."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.documents import Document
from langchain_core.messages import AIMessage, HumanMessage

from codegraph.agent.answer import (
    AnswerError,
    SourceLines,
    answer_status,
    make_answer_model,
    make_generate,
    make_planner_model,
    render_context,
)
from codegraph.agent.citations import check_citations, parse_citations
from codegraph.agent.models import (
    AgentAnswer,
    AgentOptions,
    GradeRecord,
    GroundingRecord,
    ToolCallRecord,
)
from codegraph.agent.node import NodeCall
from codegraph.agent.state import PoolUpdate, initial_state, merge_pool
from codegraph.agent.usage import NodeUsage
from codegraph.config.settings import Settings
from codegraph.decider import Prices
from codegraph.decider.models import (
    ChunkGrade,
    ContextGrade,
    DecisionMeta,
    SufficiencyDecision,
)

PRICES = Prices(Settings(_env_file=None).llm_prices_per_mtok)
COMMIT = "0124309edd2a59c8413716739e267c4f4e6e2d14"


def doc(cid: str, path: str, start: int, end: int, kind: str = "function") -> Document:
    return Document(
        id=cid,
        page_content=f"header\nsource of {cid}",
        metadata={
            "chunk_id": cid,
            "file_path": path,
            "start_line": start,
            "end_line": end,
            "kind": kind,
            "qualified_name": cid,
            "source_kind": "library",
        },
    )


def chunk(source: str, kind: str = "function") -> Any:
    return SimpleNamespace(source=source, kind=kind)


class Store:
    def __init__(self, chunks: dict[str, Any], repo_root: Path | None = None) -> None:
        self.chunks, self.repo_root = chunks, repo_root

    def get(self, cid: str) -> Any:
        return self.chunks.get(cid)


def node_call() -> NodeCall:
    return NodeCall("generate", 0, AgentOptions(), NodeUsage(PRICES))


# --- citations --------------------------------------------------------------------------------


def test_parse_citation_formats() -> None:
    text = (
        "It returns 422 (fastapi/exception_handlers.py:20-26). The docs agree "
        "(docs/en/docs/tutorial/handling-errors.md:12; fastapi/routing.py:7\u20139). "
        "Again (fastapi/exception_handlers.py:20-26), and a reversed one fastapi/a.py:9-3. "
        "Not a URL http://example.com/x.py:80 nor a ratio 3:4."
    )
    cites = parse_citations(text)
    assert [(c.file_path, c.start_line, c.end_line) for c in cites] == [
        ("fastapi/exception_handlers.py", 20, 26),
        ("docs/en/docs/tutorial/handling-errors.md", 12, 12),
        ("fastapi/routing.py", 7, 9),
        ("fastapi/a.py", 3, 9),
    ]
    assert cites[0].text == "fastapi/exception_handlers.py:20-26"


def test_check_matches_the_smallest_chunk_that_holds_the_lines() -> None:
    docs = [
        doc("cls", "fastapi/r.py", 1, 100, "class"),
        doc("m", "fastapi/r.py", 40, 60),
        doc("d", "docs/x.md", 1, 10),
    ]
    cites = check_citations(
        parse_citations(
            "a (fastapi/r.py:45-50) b (fastapi/r.py:10) c (fastapi/r.py:55-70) "
            "d (docs/x.md:3-12) e (fastapi/other.py:1)"
        ),
        docs,
    )
    assert [c.chunk_id for c in cites] == ["m", "cls", "cls", None, None]


# --- the context ------------------------------------------------------------------------------


def test_functions_and_doc_sections_are_numbered_from_their_start() -> None:
    lines = SourceLines(Store({"f": chunk("def f():\n    return 1")}))
    assert lines.numbered(doc("f", "fastapi/a.py", 10, 11)) == [
        (10, "def f():"),
        (11, "    return 1"),
    ]


def test_skeleton_lines_are_matched_to_the_file(tmp_path: Path) -> None:
    (tmp_path / "fastapi").mkdir()
    (tmp_path / "fastapi" / "b.py").write_text(
        "import x\n\nclass B(A):\n    '''Doc.'''\n\n    def m(self):\n        return 1\n\n"
        "    name = 'b'\n",
        encoding="utf-8",
    )
    skeleton = "class B(A):\n    '''Doc.'''\n\n    def m(self): ...\n\n    name = 'b'"
    lines = SourceLines(Store({"B": chunk(skeleton, "class")}, tmp_path))
    numbered = lines.numbered(doc("B", "fastapi/b.py", 3, 9, "class"))
    assert numbered == [
        (3, "class B(A):"),
        (4, "    '''Doc.'''"),
        (None, ""),
        (None, "    def m(self): ..."),
        (None, ""),
        (9, "    name = 'b'"),
    ]
    # Without the repo, nothing is numbered rather than numbered wrongly.
    bare = SourceLines(Store({"B": chunk(skeleton, "class")}))
    assert all(n is None for n, _ in bare.numbered(doc("B", "fastapi/b.py", 3, 9, "class")))


def test_render_context_lists_chunks_and_graph_outlines() -> None:
    docs = [doc("f", "fastapi/a.py", 10, 11)]
    calls = [
        ToolCallRecord(
            round=0,
            tool="get_callers",
            arguments={"name": "f"},
            outline="f is called by g (fastapi/b.py:3)",
        ),
        ToolCallRecord(round=0, tool="get_bases", arguments={"nam": "f"}, error="validation"),
    ]
    text = render_context(docs, SourceLines(Store({"f": chunk("def f():\n    pass")})), calls)
    assert "## [1] fastapi/a.py:10-11 · function f (library)" in text
    assert "   10 | def f():" in text
    assert "## get_callers(name='f')\nf is called by g (fastapi/b.py:3)" in text
    assert "get_bases" not in text


# --- the status -------------------------------------------------------------------------------


def grade_record(labels: dict[str, str], sufficient: bool, failed: bool = False) -> GradeRecord:
    if failed:
        return GradeRecord(round=0, grade=None)
    grade = ContextGrade(
        chunks=tuple(
            ChunkGrade(chunk_id=c, label=lab, confidence=0.9) for c, lab in labels.items()
        ),
        sufficient=SufficiencyDecision(sufficient=sufficient, confidence=0.9, probability=0.95),
        meta=DecisionMeta(backend="jev", model="jev-1.14.0"),
    )
    return GradeRecord(round=0, grade=grade, threshold=0.9, sufficient=sufficient)


def pool_of(*ids: str) -> dict[str, Document]:
    return merge_pool({}, PoolUpdate(add=[doc(i, "fastapi/a.py", 1, 5) for i in ids]))


@pytest.mark.parametrize(
    ("pool", "grade", "expected"),
    [
        ((), None, "refused"),
        (("a",), grade_record({"a": "partial"}, True), "answered"),
        (("a", "b"), grade_record({"a": "relevant", "b": "partial"}, False), "partial"),
        (("a",), grade_record({"a": "partial"}, False), "refused"),
        (("a",), grade_record({}, False, failed=True), "partial"),
    ],
)
def test_answer_status(pool, grade, expected) -> None:
    state = {**initial_state("Q"), "pool": pool_of(*pool), "grades": [grade] if grade else []}
    assert answer_status(state) == expected


# --- the node ---------------------------------------------------------------------------------


class ScriptedModel:
    def __init__(self, text: str, stop: str = "end_turn", model: str = "claude-sonnet-5-5"):
        self.reply = AIMessage(
            content=text,
            usage_metadata={"input_tokens": 3000, "output_tokens": 200, "total_tokens": 3200},
            response_metadata={"model_name": model, "stop_reason": stop},
        )
        self.seen: list[list[Any]] = []

    def invoke(self, messages: list[Any], config: Any = None) -> AIMessage:
        self.seen.append(messages)
        return self.reply


def answer_state(labels: dict[str, str], sufficient: bool) -> dict[str, Any]:
    pool = merge_pool(
        {},
        PoolUpdate(
            add=[doc("h", "fastapi/exception_handlers.py", 20, 26), doc("x", "fastapi/x.py", 1, 3)]
        ),
    )
    return {
        **initial_state("What status code?"),
        "pool": pool,
        "grades": [grade_record(labels, sufficient)],
    }


LINES = SourceLines(Store({"h": chunk("\n".join(f"line {i}" for i in range(20, 27)))}))


def test_generate_answers_with_checked_citations() -> None:
    model = ScriptedModel(
        "It sends 422 (fastapi/exception_handlers.py:20-26). "
        "It also logs it (fastapi/logging.py:4)."
    )
    call = node_call()
    outcome = make_generate(model, LINES, commit=COMMIT, configured_model="claude-sonnet-5-5")(
        answer_state({"h": "relevant"}, True), call
    )
    (draft,) = outcome.update["drafts"]
    assert draft.status == "answered" and draft.chunk_ids == ("h", "x")
    assert draft.context_tokens == outcome.decision["context_tokens"] > 0
    assert [c.chunk_id for c in draft.citations] == ["h", None]
    assert outcome.decision["outside_context"] == ["fastapi/logging.py:4"]
    assert outcome.decision["fallback"] is False and outcome.confidence == 0.5
    assert call.usage.cost_usd == pytest.approx(3000 * 2e-6 + 200 * 10e-6)
    system, human = model.seen[0]
    assert "Cite every claim" in system.content
    assert "   20 | line 20" in human.content and human.content.endswith(
        "Answer the question from the context."
    )


def test_partial_answer_says_what_is_missing() -> None:
    model = ScriptedModel("It sends 422 (fastapi/exception_handlers.py:20-26).")
    outcome = make_generate(model, LINES, commit=COMMIT)(
        answer_state({"h": "relevant", "x": "partial"}, False), node_call()
    )
    assert outcome.update["drafts"][0].status == "partial"
    assert (
        "one sentence that begins exactly 'Not found in the context:'" in model.seen[0][1].content
    )


# --- R1 (retrieval-v2): "not found" only for a real gap, and the gaps as a hidden list ---------

PARTIAL = {"h": "relevant", "x": "partial"}
SAID = "It sends 422 (fastapi/exception_handlers.py:20-26)."
LISTED = (
    '<gaps>[{"missing": "the body of `helper`", "names": ["helper"], "asked": false}, '
    '{"missing": "who registers it", "names": ["app.setup"], "asked": true}]</gaps>'
)


def test_a_partial_context_does_not_force_the_not_found_sentence() -> None:
    """169 of the baseline's 176 unneeded remarks came from a task that always asked for it."""
    model = ScriptedModel(SAID)
    make_generate(model, LINES, commit=COMMIT)(answer_state(PARTIAL, False), node_call())
    task = model.seen[0][1].content.split("# Task\n")[1]
    assert "Only if a part of the question is still unanswered" in task
    assert "Then end with one sentence" not in task


def test_the_gap_list_is_recorded_and_never_shown() -> None:
    outcome = make_generate(ScriptedModel(f"{SAID}\n\n{LISTED}"), LINES, commit=COMMIT)(
        answer_state(PARTIAL, False), node_call()
    )
    (draft,) = outcome.update["drafts"]
    assert draft.text == SAID
    assert [(g.missing, g.names, g.asked) for g in draft.gaps] == [
        ("the body of `helper`", ("helper",), False),
        ("who registers it", ("app.setup",), True),
    ]
    assert outcome.decision["gaps"] == [g.model_dump(mode="json") for g in draft.gaps]


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        ("<gaps>[]</gaps>", ()),
        ("", None),  # no list given
        ("<gaps>[{not json</gaps>", None),
        ('<gaps>[{"missing": "cut off', None),
        ('<gaps>{"missing": "not a list"}</gaps>', None),
        ('<gaps>[{"names": ["no text"]}, {"missing": "kept"}]</gaps>', ("kept",)),
    ],
)
def test_an_unreadable_gap_list_is_dropped_and_still_never_shown(block, expected) -> None:
    outcome = make_generate(ScriptedModel(f"{SAID}\n{block}"), LINES, commit=COMMIT)(
        answer_state(PARTIAL, False), node_call()
    )
    (draft,) = outcome.update["drafts"]
    assert draft.text == SAID
    assert (None if draft.gaps is None else tuple(g.missing for g in draft.gaps)) == expected


def test_a_reply_with_only_a_gap_list_is_no_answer() -> None:
    with pytest.raises(AnswerError, match="no text"):
        make_generate(ScriptedModel(LISTED), LINES, commit=COMMIT)(
            answer_state(PARTIAL, False), node_call()
        )


@pytest.mark.parametrize(("again", "kept"), [("", 2), ("<gaps>[]</gaps>", 0)])
def test_a_revision_keeps_the_first_gap_list_unless_it_gives_its_own(again: str, kept: int) -> None:
    state = answer_state(PARTIAL, False)
    first = make_generate(ScriptedModel(SAID + LISTED), LINES, commit=COMMIT)(state, node_call())
    state["drafts"] = first.update["drafts"]
    state["groundings"] = [
        GroundingRecord(
            result=None, threshold=0.5, grounded=False, unsupported=(SAID,), revise=True
        )
    ]
    model = ScriptedModel(f"It sends 422 (fastapi/exception_handlers.py:21).{again}")
    (draft,) = make_generate(model, LINES, commit=COMMIT)(state, node_call()).update["drafts"]
    assert draft.revision and len(draft.gaps) == kept
    assert "<gaps>" not in draft.text and "<gaps>" not in model.seen[0][2].content


def test_the_api_answer_has_no_gap_list() -> None:
    from codegraph.api.schemas import Answer

    assert "gaps" not in Answer.model_fields and "gaps" in AgentAnswer.model_fields


def test_refusal_needs_no_model_call() -> None:
    model = ScriptedModel("unused")
    outcome = make_generate(model, LINES, commit=COMMIT)(
        answer_state({"h": "partial", "x": "partial"}, False), node_call()
    )
    (draft,) = outcome.update["drafts"]
    assert draft.status == "refused" and draft.citations == ()
    assert draft.text.startswith("FastAPI (at commit 0124309) does not appear to provide this")
    assert model.seen == [] and outcome.decision["model_call"] is False


@pytest.mark.parametrize("stop", ["max_tokens", "refusal"])
def test_unusable_stop_fails_the_run(stop: str) -> None:
    with pytest.raises(AnswerError, match=stop):
        make_generate(ScriptedModel("cut", stop=stop), LINES, commit=COMMIT)(
            answer_state({"h": "relevant"}, True), node_call()
        )


def test_fallback_model_is_reported_and_priced() -> None:
    model = ScriptedModel("Fine (fastapi/x.py:1).", model="claude-sonnet-5")
    call = node_call()
    outcome = make_generate(model, LINES, commit=COMMIT, configured_model="claude-sonnet-5-5")(
        answer_state({"h": "relevant"}, True), call
    )
    assert outcome.decision["fallback"] is True and call.usage.cost_usd is not None


# --- the chat models --------------------------------------------------------------------------


def test_answer_model_request_carries_effort_thinking_and_fallbacks() -> None:
    settings = Settings(  # the high-faithfulness option (the default is Haiku since 8.12)
        _env_file=None,
        anthropic_api_key="test-key",
        answer_llm_model="claude-sonnet-5-5",
        answer_llm_fallbacks="default",
    )
    payload = make_answer_model(settings)._get_request_payload([HumanMessage("Q")])
    assert payload["model"] == "claude-sonnet-5-5" and payload["max_tokens"] == 16_000
    assert payload["thinking"] == {"type": "adaptive"}
    assert payload["output_config"]["effort"] == "medium"
    assert payload["fallbacks"] == "default"
    assert payload["betas"] == ["server-side-fallback-2026-07-01"]
    off = Settings(_env_file=None, anthropic_api_key="test-key", answer_llm_fallbacks="none")
    assert "fallbacks" not in make_answer_model(off)._get_request_payload([HumanMessage("Q")])


def test_planner_model_request() -> None:
    settings = Settings(_env_file=None, anthropic_api_key="test-key")
    payload = make_planner_model(settings)._get_request_payload([HumanMessage("Q")])
    assert payload["model"] == "claude-haiku-5-5" and payload["max_tokens"] == 4096
    assert payload["output_config"]["effort"] == "low"


# --- 8.12: the context trim in the agent ------------------------------------------------------


def test_generate_trims_long_test_chunks_and_outlines_when_configured() -> None:
    from codegraph.agent.context import ContextTrim

    body = [
        "def test_status():",
        *[f"    filler {i}" for i in range(30)],
        "    assert status == 422",
    ]
    store = Store(
        {"h": SimpleNamespace(source="\n".join(body), kind="function", source_kind="test")}
    )
    lines = SourceLines(store)
    state = answer_state({"h": "relevant"}, True)
    state["pool"]["h"].metadata.update(source_kind="test", end_line=20 + len(body) - 1)
    outline = "\n".join(
        [
            "get_callers('f')",
            "  depth 1; 3 callers.",
            "  m.a  m.py:1",
            "  m.b  m.py:2",
            "  m.c  m.py:3",
        ]
    )
    state["tool_calls"] = [ToolCallRecord(round=0, tool="get_callers", outline=outline)]
    plain, trimmed = ScriptedModel("It is 422 (fastapi/exception_handlers.py:20-21)."), None
    trimmed = ScriptedModel("It is 422 (fastapi/exception_handlers.py:20-21).")
    make_generate(plain, lines, commit=COMMIT)(state, node_call())
    trim = ContextTrim(test_max_lines=10, test_window=1, outline_max_entries=2)
    outcome = make_generate(trimmed, lines, commit=COMMIT, trim=trim)(state, node_call())
    full, cut = plain.seen[0][1].content, trimmed.seen[0][1].content
    assert "filler 15" in full and "filler 15" not in cut  # the middle of the test is cut
    assert "assert status == 422" in cut and "def test_status" in cut  # its hit and its name
    assert "   51 | " in cut  # the kept lines keep their file numbers
    assert "m.c  m.py:3" in full and "... 1 more: m.c" in cut
    assert len(cut) < len(full)
    assert outcome.update["drafts"][0].chunk_ids == ("h", "x")  # the same chunks, trimmed
    assert "line_windows" not in state["pool"]["h"].metadata  # the pool itself is unchanged


# --- R2 (retrieval-v2): the question's names, looked up ----------------------------------------


class Names:
    """Findings as (name, verdict, text[, dependency[, mention[, defined_by]]])."""

    def __init__(self, *found: tuple[str | None, ...]) -> None:
        self.found = []
        for f in found:
            name, verdict, text, dependency, mention, defined_by = (*f, *[None] * 3)[:6]
            self.found.append(
                SimpleNamespace(
                    name=name,
                    role="parameter",
                    verdict=verdict,
                    text=text,
                    dependency=dependency,
                    mention=mention,
                    defined_by=defined_by,
                )
            )

    def check(self, question: str) -> list[Any]:
        return self.found


def test_names_that_were_not_found_reach_the_model_and_the_record() -> None:
    names = Names(("ttl", "absent", "`ttl` is not a parameter of `get`."), ("path", "found", ""))
    model = ScriptedModel(SAID)
    outcome = make_generate(model, LINES, commit=COMMIT, names=names)(
        answer_state({"h": "relevant"}, True), node_call()
    )
    system, human = model.seen[0]
    lookup = human.content.split("# Name lookup\n")[1]
    assert "- `ttl` is not a parameter of `get`." in lookup and "`path`" not in lookup
    assert lookup.index("ttl") < lookup.index("# Task")
    assert "never say that it does not exist" in system.content
    (draft,) = outcome.update["drafts"]
    assert draft.lookup == ("`ttl` is not a parameter of `get`.",)
    assert outcome.decision["lookup"] == [
        {"name": "ttl", "role": "parameter", "verdict": "absent"},
        {"name": "path", "role": "parameter", "verdict": "found"},
    ]


def test_what_the_real_thing_does_is_asked_for_in_one_sentence() -> None:
    """Left open, it invited side details, and one was wrong (conv-020, 2026-12-25)."""
    model = ScriptedModel(SAID)
    make_generate(model, LINES, commit=COMMIT)(answer_state({"h": "relevant"}, True), node_call())
    assert "then, in one sentence, what the real thing does instead" in model.seen[0][0].content


def test_a_question_whose_names_all_exist_gets_no_lookup_block() -> None:
    model = ScriptedModel(SAID)
    make_generate(model, LINES, commit=COMMIT, names=Names(("path", "found", "")))(
        answer_state({"h": "relevant"}, True), node_call()
    )
    assert "Name lookup" not in model.seen[0][1].content


def test_a_refusal_does_not_deny_what_a_dependency_may_define() -> None:
    """websocket.send_denial_response is real (Starlette's) and got "FastAPI does not appear to
    provide this" (2026-12-25)."""
    state = answer_state({"h": "partial"}, False)
    names = Names(("send_x", "outside", "`send_x` ...", "outside.sockets.Socket"))
    outcome = make_generate(ScriptedModel("unused"), LINES, commit=COMMIT, names=names)(
        state, node_call()
    )
    (draft,) = outcome.update["drafts"]
    assert draft.status == "refused" and outcome.decision["model_call"] is False
    assert "does not appear to provide" not in draft.text
    assert "itself (at commit 0124309) does not define `send_x`" in draft.text
    assert "may come from `outside.sockets.Socket`" in draft.text
    # an absent name, or none at all, keeps the plain refusal
    for other in (Names(("ttl", "absent", "...")), Names(), None):
        plain = make_generate(ScriptedModel("unused"), LINES, commit=COMMIT, names=other)(
            state, node_call()
        )
        assert "does not appear to provide this" in plain.update["drafts"][0].text


def test_a_refusal_says_only_what_the_lookup_knows_about_a_name_the_docs_mention() -> None:
    """iter_json is in FastAPI's docs, so "its own documentation holds nothing" was false; and
    nobody looked inside Starlette, so "is defined by" would be a guess (2026-12-25)."""
    where = "documentation (docs/ws.md:43)"
    names = Names(
        ("iter_x", "found", "", "outside.sockets.Socket", where),
        ("ttl_x", "outside", "...", "outside.sockets.Socket"),
    )
    outcome = make_generate(ScriptedModel("unused"), LINES, commit=COMMIT, names=names)(
        answer_state({"h": "partial"}, False), node_call()
    )
    mentioned, _, other = outcome.update["drafts"][0].text.partition("\n\n")
    assert "documentation (docs/ws.md:43) names `iter_x`" in mentioned
    assert "`iter_x` appears to come from `outside.sockets.Socket`" in mentioned
    for guess in ("does not define", "is defined by", "hold nothing", "does not exist"):
        assert guess not in mentioned
    assert "does not define `ttl_x`" in other and "iter_x" not in other


def test_a_refusal_confirms_what_the_dependencys_own_names_confirm() -> None:
    where = "outside.sockets.Socket"
    names = Names(
        ("Socket", "found", "", where, None, "Outside 2.1.0"),
        ("iter_x", "found", "", where, "documentation (docs/ws.md:43)", "Outside 2.1.0"),
        ("ttl", "absent", "`ttl` is not a parameter of it."),
    )
    outcome = make_generate(ScriptedModel("unused"), LINES, commit=COMMIT, names=names)(
        answer_state({"h": "partial"}, False), node_call()
    )
    text = outcome.update["drafts"][0].text
    assert "`Socket` and `iter_x` are defined by Outside 2.1.0" in text
    assert text.endswith("`ttl` is not a parameter of it.")
    for wrong in ("appears", "may come", "does not appear to provide"):
        assert wrong not in text


def test_a_name_that_a_dependency_defines_is_told_to_the_model() -> None:
    fact = "`iter_x` exists: `outside.Socket` (Outside 2.1.0) defines it."
    model = ScriptedModel(SAID)
    names = Names(("iter_x", "found", fact, "outside.Socket", None, "Outside 2.1.0"))
    make_generate(model, LINES, commit=COMMIT, names=names)(
        answer_state({"h": "relevant"}, True), node_call()
    )
    assert f"- {fact}" in model.seen[0][1].content
    assert "it exists: say so" in model.seen[0][0].content
