import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.util.instrumentation import InstrumentationScope

from codegraph.config import MissingSecretError, Settings
from codegraph.tracing import get_langfuse, should_export_span

LANGFUSE_VARS = (
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "LANGFUSE_BASE_URL",
    "LANGFUSE_HOST",
)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in LANGFUSE_VARS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_base_url_default(clean_env: pytest.MonkeyPatch) -> None:
    assert Settings(_env_file=None).langfuse_base_url == "http://localhost:3000"


@pytest.mark.parametrize("var", ["LANGFUSE_BASE_URL", "LANGFUSE_HOST"])
def test_base_url_accepts_current_and_old_names(clean_env: pytest.MonkeyPatch, var: str) -> None:
    clean_env.setenv(var, "http://langfuse.internal:3000")
    assert Settings(_env_file=None).langfuse_base_url == "http://langfuse.internal:3000"


def test_client_needs_keys(clean_env: pytest.MonkeyPatch) -> None:
    with pytest.raises(MissingSecretError, match="LANGFUSE_PUBLIC_KEY"):
        get_langfuse(Settings(_env_file=None))


def span(scope: str | None, **attributes: str) -> ReadableSpan:
    return ReadableSpan(
        name="call",
        attributes=attributes,
        instrumentation_scope=InstrumentationScope(scope) if scope else None,
    )


def test_export_filter_drops_the_anthropic_sdk_spans() -> None:
    gen_ai = {"gen_ai.response.model": "claude-sonnet-5-5"}
    assert should_export_span(span("langfuse-sdk"))
    assert should_export_span(span("opentelemetry.instrumentation.langchain"))
    assert should_export_span(span("some.other.library", **gen_ai))  # the default keeps gen_ai
    assert not should_export_span(span("com.anthropic.sdk.python", **gen_ai))
    assert not should_export_span(span("sqlalchemy"))  # the default drops unrelated spans
