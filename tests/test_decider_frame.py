import json
from pathlib import Path

import pytest
from langchain_core.documents import Document

from codegraph.config import Settings
from codegraph.decider import (
    CallLog,
    Decider,
    DeciderConfigError,
    DeciderError,
    Prices,
    StateError,
    build_state,
    make_decider,
    prompts,
    split_sentences,
)
from codegraph.decider.factory import backend_names
from codegraph.decider.models import DecisionMeta, ModelCall
from codegraph.decider.state import CUT_MARKER
from codegraph.evaluation import decider_sets as ds
from codegraph.evaluation.build import DatasetPaths
from codegraph.evaluation.dataset import read_items
from codegraph.retrieval.cache import BytesCache
from tests.decider_contract import DeciderContract
from tests.decider_support import (
    ANSWER,
    DOCUMENTS,
    QUESTION,
    RecordingLangfuse,
    ScriptedBackend,
    document,
)

ROOT = Path(__file__).resolve().parents[1]


class TestScriptedBackendContract(DeciderContract):
    """The contract on the scripted backend, so the suite itself is checked."""

    @pytest.fixture
    def make_backend(self):  # type: ignore[no-untyped-def]
        return lambda: ScriptedBackend()

    @pytest.fixture
    def make_failing_backend(self):  # type: ignore[no-untyped-def]
        return lambda: ScriptedBackend("broken", fail=True)


# --- Fallback, errors and the cache ----------------------------------------------------------


def test_every_backend_failing_is_an_error_not_a_default() -> None:
    langfuse = RecordingLangfuse()
    decider = Decider(
        [ScriptedBackend("a", fail=True), ScriptedBackend("b", fail=True)], langfuse=langfuse
    )
    with pytest.raises(DeciderError, match="every backend failed: a: scripted failure; b:"):
        decider.plan(QUESTION)
    (span,) = langfuse.named("decide.plan")
    assert span["level"] == "ERROR" and len(span["output"]["errors"]) == 2
    failed = [g for g in langfuse.of_type("generation") if g.get("level") == "ERROR"]
    assert len(failed) == 2


def test_an_answer_for_the_wrong_items_falls_back() -> None:
    bad, good = ScriptedBackend("bad", malformed=True), ScriptedBackend("good")
    decider = Decider([bad, good])
    grade = decider.grade_context(QUESTION, DOCUMENTS)
    assert grade.meta.backend == "good" and grade.meta.fallback_from == ("bad",)
    result = decider.check_grounding(QUESTION, ANSWER, DOCUMENTS)
    assert result.meta.backend == "good" and len(result.sentences) == 2
    with pytest.raises(DeciderError, match="one per chunk"):
        Decider([bad]).grade_context(QUESTION, DOCUMENTS)


def test_a_cached_fallback_answer_still_says_it_fell_back(tmp_path: Path) -> None:
    cache = BytesCache(tmp_path / "c.sqlite")
    good = ScriptedBackend("good")
    Decider([good], cache=cache).plan(QUESTION)
    plan = Decider([ScriptedBackend("bad", fail=True), good], cache=cache).plan(QUESTION)
    assert plan.meta.cached and plan.meta.fallback_from == ("bad",)


def test_the_cache_key_holds_the_backend_its_configuration_and_the_prompts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = BytesCache(tmp_path / "c.sqlite")
    Decider([ScriptedBackend()], cache=cache).plan(QUESTION)
    assert Decider([ScriptedBackend()], cache=cache).plan(QUESTION).meta.cached
    assert not Decider([ScriptedBackend(model="other")], cache=cache).plan(QUESTION).meta.cached
    assert not Decider([ScriptedBackend("renamed")], cache=cache).plan(QUESTION).meta.cached
    monkeypatch.setattr("codegraph.decider.frame.PROMPT_VERSION", "v-next")
    assert not Decider([ScriptedBackend()], cache=cache).plan(QUESTION).meta.cached
    assert not Decider([ScriptedBackend()], cache=cache).plan(QUESTION + "?").meta.cached
    assert len(cache) == 5


def test_a_cut_state_is_part_of_the_cache_key(tmp_path: Path) -> None:
    cache = BytesCache(tmp_path / "c.sqlite")
    big = [document("big", "y = 2\n" * 3_000)]
    Decider([ScriptedBackend()], cache=cache, state_budget_tokens=10_000).grade_context("q", big)
    again = Decider([ScriptedBackend()], cache=cache, state_budget_tokens=1_000)
    assert not again.grade_context("q", big).meta.cached


def test_a_backend_that_records_no_response_is_an_error() -> None:
    log = CallLog("x")
    with (
        pytest.raises(DeciderError, match="without recording"),
        log.generation("x.plan", model="m", input={}),
    ):
        pass


# --- Cost --------------------------------------------------------------------------------------


def test_prices_per_bucket_and_unknown_models() -> None:
    prices = Prices({"m": {"input": 1.0, "output": 2.0}})
    assert prices.cost("m", {"input": 1_000_000, "output": 500_000}) == pytest.approx(2.0)
    assert prices.details("m", {"input": 10})["total"] == pytest.approx(10 / 1_000_000)
    assert prices.cost("unknown", {"input": 1}) is None
    assert prices.cost("m", {"input": 1, "cache_read_input_tokens": 5}) is None  # unpriced bucket


def test_cost_and_usage_add_up_over_calls_and_unknown_is_none() -> None:
    priced = ModelCall(backend="b", model="m", usage={"input": 3}, cost_usd=0.5)
    unknown = ModelCall(backend="b", model="m", usage={"input": 2, "output": 1}, cost_usd=None)
    assert DecisionMeta(backend="b", model="m", calls=(priced, priced)).cost_usd == 1.0
    meta = DecisionMeta(backend="b", model="m", calls=(priced, unknown))
    assert meta.cost_usd is None and meta.usage == {"input": 5, "output": 1}


def test_a_generation_carries_the_reported_model_usage_and_cost() -> None:
    langfuse = RecordingLangfuse()
    decider = Decider(
        [ScriptedBackend()],
        langfuse=langfuse,
        prices=Prices({"scripted-1.0.0": {"input": 1.0, "output": 1.0}}),
    )
    plan = decider.plan(QUESTION)
    (generation,) = langfuse.of_type("generation")
    assert generation["model"] == "scripted-1.0.0" == plan.meta.model
    assert generation["usage_details"] == {"input": 100, "output": 10}
    assert generation["cost_details"]["total"] == pytest.approx(110 / 1_000_000)
    assert plan.meta.cost_usd == pytest.approx(110 / 1_000_000)
    assert plan.meta.calls[0].request_id == "req-1"


# --- State -------------------------------------------------------------------------------------


def test_state_keeps_ids_locations_and_text_in_order() -> None:
    state = build_state(QUESTION, DOCUMENTS, 24_000)
    payload = state.payload()
    assert payload["question"] == QUESTION
    assert payload["chunks"][0] == {
        "id": "fastapi.exception_handlers.request_validation_exception_handler",
        "qualified_name": "fastapi.exception_handlers.request_validation_exception_handler",
        "location": "fastapi/exception_handlers.py:20-26",
        "source": DOCUMENTS[0].page_content,
    }
    assert state.cut_ids == ()


def test_state_falls_back_to_the_document_id_and_refuses_none() -> None:
    state = build_state("q", [Document(id="by-id", page_content="text")], 1_000)
    assert state.ids == ("by-id",)
    with pytest.raises(StateError, match="no chunk_id"):
        build_state("q", [Document(page_content="text")], 1_000)
    with pytest.raises(StateError, match="no documents"):
        build_state("q", [], 1_000)


def test_over_budget_the_longest_texts_are_cut_to_a_common_length() -> None:
    docs = [
        document("short", "s" * 400),
        document("long", "l" * 40_000),
        document("mid", "m" * 8_000),
    ]
    state = build_state("q", docs, 3_000)
    assert state.estimated_tokens <= 3_000
    texts = {c.chunk_id: c for c in state.chunks}
    assert not texts["short"].cut and texts["short"].text == "s" * 400  # under the cap: whole
    assert texts["long"].cut and texts["mid"].cut
    assert texts["long"].text.endswith(CUT_MARKER)
    assert len(texts["long"].text) == len(texts["mid"].text)  # one common cap
    assert state.cut_ids == ("long", "mid")


def test_cutting_survives_text_that_json_escapes() -> None:
    docs = [document(f"q{i}", '"\n' * 5_000) for i in range(4)]
    state = build_state("q", docs, 2_000)
    assert state.estimated_tokens <= 2_000


# --- Sentences ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (
            "Yes. It reads the header (a.py:1-2). Then it splits it, e.g. on a space.",
            ["Yes. It reads the header (a.py:1-2).", "Then it splits it, e.g. on a space."],
        ),
        (
            "It calls x (a.py:1. b.py:2). get_value returns the first one (c.py:3).",
            ["It calls x (a.py:1. b.py:2).", "get_value returns the first one (c.py:3)."],
        ),
        ("It is 1.0 here, and 2 there. Four.", ["It is 1.0 here, and 2 there. Four."]),
        ("Short. Tiny.", ["Short. Tiny."]),
        ("", []),
    ],
)
def test_sentences(answer: str, expected: list[str]) -> None:
    assert split_sentences(answer) == expected


def test_every_grounding_variant_changes_exactly_one_sentence() -> None:
    paths = DatasetPaths(ROOT / "evals" / "fastapi-0124309")
    items = {i.id: i for i in read_items(paths.items)}
    for variant in ds.read_grounding(ds.grounding_path(paths)):
        reference = items[variant.id].reference_answer
        before = split_sentences(reference)
        after = split_sentences(variant.variant(reference))
        assert len(before) == len(after), variant.id
        changed = [b for a, b in zip(before, after, strict=True) if a != b]
        assert len(changed) == 1 and variant.changed_text in changed[0], variant.id


def test_an_answer_without_sentences_is_refused() -> None:
    with pytest.raises(StateError, match="no sentences"):
        Decider([ScriptedBackend()]).check_grounding(QUESTION, "   ", DOCUMENTS)


# --- Prompts -----------------------------------------------------------------------------------


def test_the_prompts_name_every_label_both_backends_use() -> None:
    for name in ("lookup", "structural", "both"):
        assert f"- {name}: {prompts.ROUTE_LABELS[name]}" in prompts.PLAN_SYSTEM
    for name in ("include", "exclude", "only"):
        assert f"- {name}: {prompts.TESTS_LABELS[name]}" in prompts.PLAN_SYSTEM
    for name, text in prompts.RELEVANCE_LABELS.items():
        assert f"- {name}: {text}" in prompts.GRADE_SYSTEM
    assert prompts.SUFFICIENT_INSTRUCTIONS in prompts.GRADE_SYSTEM
    assert "Sentence: It is 422." in prompts.supported_instructions("It is 422.")
    assert "'a.b'" in prompts.relevance_instructions("a.b")


# --- Settings and the factory ------------------------------------------------------------------


def test_settings_defaults() -> None:
    settings = Settings(_env_file=None)
    assert (settings.decider_backend, settings.decider_fallback) == ("jev", "llm")
    assert settings.decider_state_budget_tokens == 24_000
    assert settings.decider_prices_per_mtok["jev-1.14.0"] == {"input": 0.042, "output": 0.0}
    assert settings.decider_prices_per_mtok["claude-haiku-5-5"]["output"] == 0.50


def test_the_env_example_lists_the_decider_settings() -> None:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for name in (
        "DECIDER_FALLBACK",
        "DECIDER_STATE_BUDGET_TOKENS",
        "DECIDER_TIMEOUT_S",
        "DECIDER_PRICES_PER_MTOK",
    ):
        assert f"\n{name}=" in text
    line = next(x for x in text.splitlines() if x.startswith("DECIDER_PRICES_PER_MTOK="))
    assert json.loads(line.partition("=")[2]) == Settings(_env_file=None).decider_prices_per_mtok


@pytest.mark.parametrize(
    ("backend", "fallback", "expected"),
    [
        ("jev", "llm", ["jev", "llm"]),
        ("llm", "llm", ["llm"]),
        ("jev", "none", ["jev"]),
        ("llm", "jev", ["llm", "jev"]),
    ],
)
def test_backend_order(backend: str, fallback: str, expected: list[str]) -> None:
    settings = Settings(_env_file=None, decider_backend=backend, decider_fallback=fallback)
    assert backend_names(settings) == expected


def test_make_decider_builds_the_configured_backends(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path, decider_state_budget_tokens=5_000)
    registry = {"jev": lambda s: ScriptedBackend("jev"), "llm": lambda s: ScriptedBackend("llm")}
    decider = make_decider(settings, registry=registry)
    assert decider.name == "jev+llm" and decider.state_budget_tokens == 5_000
    assert decider.cache is not None and decider.cache.path == tmp_path / "cache" / "decider.sqlite"
    assert decider.prices.per_mtok == settings.decider_prices_per_mtok
    assert make_decider(settings, registry=registry, use_cache=False).cache is None


def test_make_decider_reports_a_backend_it_cannot_build(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path)
    with pytest.raises(DeciderConfigError, match="not available"):
        make_decider(settings, registry={"jev": "codegraph.decider.missing:X", "llm": "x:Y"})
    with pytest.raises(DeciderConfigError, match="unknown decider backend"):
        make_decider(settings, registry={})
