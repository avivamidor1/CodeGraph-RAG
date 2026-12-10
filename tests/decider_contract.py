"""The contract every decider backend must pass (Stage 6.3).

A backend's test module subclasses ``DeciderContract`` and provides two fixtures:
``make_backend`` (a callable returning a fresh, working backend) and ``make_failing_backend``
(one whose service fails, for example a transport answering 500). The scripted fake runs it in
``test_decider_frame.py``; Jev (6.4) and Haiku (6.5) run it on recorded responses, so both
backends pass the same tests.
"""

from collections.abc import Callable
from pathlib import Path
from typing import get_args

import pytest

from codegraph.decider import Decider, DeciderBackend, DeciderError
from codegraph.decider.models import Relevance, Route, TestPolicy
from codegraph.decider.prompts import PROMPT_VERSION
from codegraph.retrieval.cache import BytesCache
from tests.decider_support import ANSWER, DOCUMENTS, QUESTION, RecordingLangfuse, document

BackendFactory = Callable[[], DeciderBackend]


class DeciderContract:
    @pytest.fixture
    def langfuse(self) -> RecordingLangfuse:
        return RecordingLangfuse()

    @pytest.fixture
    def decider(
        self, make_backend: BackendFactory, langfuse: RecordingLangfuse, tmp_path: Path
    ) -> Decider:
        return Decider(
            [make_backend()], cache=BytesCache(tmp_path / "decider.sqlite"), langfuse=langfuse
        )

    # --- The decisions ---

    def test_plan_gives_a_route_and_a_test_policy(self, decider: Decider) -> None:
        plan = decider.plan(QUESTION)
        assert plan.route.label in get_args(Route)
        assert plan.tests.label in get_args(TestPolicy)
        for scored in (plan.route, plan.tests):
            assert 0.0 <= scored.confidence <= 1.0
        assert plan.meta.backend == decider.backends[0].name
        assert plan.meta.prompt_version == PROMPT_VERSION
        assert not plan.meta.cached and plan.meta.fallback_from == ()

    def test_grade_gives_one_grade_per_chunk_in_order(self, decider: Decider) -> None:
        grade = decider.grade_context(QUESTION, DOCUMENTS)
        assert [c.chunk_id for c in grade.chunks] == [d.metadata["chunk_id"] for d in DOCUMENTS]
        assert all(c.label in get_args(Relevance) for c in grade.chunks)
        assert all(0.0 <= c.confidence <= 1.0 for c in grade.chunks)
        assert isinstance(grade.sufficient.sufficient, bool)
        assert 0.0 <= grade.sufficient.confidence <= 1.0

    def test_a_chunk_given_twice_is_graded_once(self, decider: Decider) -> None:
        grade = decider.grade_context(QUESTION, [*DOCUMENTS, DOCUMENTS[0]])
        assert len(grade.chunks) == len(DOCUMENTS)

    def test_grounding_gives_one_verdict_per_sentence(self, decider: Decider) -> None:
        result = decider.check_grounding(QUESTION, ANSWER, DOCUMENTS)
        assert [s.index for s in result.sentences] == [0, 1]
        assert result.sentences[0].text.startswith("No. The validation error handler")
        assert all(0.0 <= s.confidence <= 1.0 for s in result.sentences)
        assert result.grounded == all(s.supported for s in result.sentences)

    # --- The frame around it ---

    def test_a_repeated_decision_comes_from_the_cache(
        self, decider: Decider, langfuse: RecordingLangfuse
    ) -> None:
        first = decider.grade_context(QUESTION, DOCUMENTS)
        generations = len(langfuse.of_type("generation"))
        second = decider.grade_context(QUESTION, DOCUMENTS)
        assert len(langfuse.of_type("generation")) == generations  # no new request
        assert second.meta.cached and not first.meta.cached
        assert second.chunks == first.chunks
        assert second.meta.elapsed_ms == first.meta.elapsed_ms  # the original latency is kept
        assert second.meta.cost_usd == first.meta.cost_usd

    def test_each_decision_is_traced_with_its_requests(
        self, decider: Decider, langfuse: RecordingLangfuse
    ) -> None:
        plan = decider.plan(QUESTION)
        (span,) = langfuse.named("decide.plan")
        assert span["input"] == {"question": QUESTION}
        assert span["output"]["route"] == plan.route.label
        assert span["output"]["backend"] == plan.meta.backend
        assert span["output"]["model"] == plan.meta.model
        generations = [g for g in langfuse.of_type("generation") if g["parent"] == "decide.plan"]
        assert len(generations) == len(plan.meta.calls) >= 1
        assert generations[-1]["model"] == plan.meta.model
        assert generations[-1]["usage_details"]

    def test_a_state_over_budget_is_cut_and_recorded(
        self, make_backend: BackendFactory, tmp_path: Path
    ) -> None:
        big = [document(f"big.{i}", "x = 1\n" * 2_000) for i in range(3)]
        decider = Decider([make_backend()], state_budget_tokens=2_000)
        grade = decider.grade_context(QUESTION, big)
        assert set(grade.meta.cut_chunks) == {"big.0", "big.1", "big.2"}
        assert [c.chunk_id for c in grade.chunks] == ["big.0", "big.1", "big.2"]

    def test_a_failing_service_raises_a_decider_error(
        self, make_failing_backend: BackendFactory
    ) -> None:
        decider = Decider([make_failing_backend()])
        with pytest.raises(DeciderError):
            decider.plan(QUESTION)

    def test_a_failing_primary_falls_back(
        self,
        make_failing_backend: BackendFactory,
        make_backend: BackendFactory,
        langfuse: RecordingLangfuse,
    ) -> None:
        failing = make_failing_backend()
        decider = Decider([failing, make_backend()], langfuse=langfuse)
        plan = decider.plan(QUESTION)
        assert plan.meta.fallback_from == (failing.name,)
        (span,) = langfuse.named("decide.plan")
        assert span["output"]["fallback_from"] == [failing.name]
        assert span["output"]["errors"]
