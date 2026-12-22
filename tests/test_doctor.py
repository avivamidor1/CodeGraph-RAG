import pytest

from codegraph.config import Settings
from codegraph.config.settings import SECRET_FIELDS
from codegraph.doctor import (
    DEFAULT_CHECKS,
    CheckResult,
    check_anthropic,
    check_jev,
    check_langfuse,
    check_voyage_embed,
    check_voyage_rerank,
    exit_code,
    format_report,
    guarded,
    run_doctor,
)


@pytest.fixture
def no_secrets(monkeypatch: pytest.MonkeyPatch) -> Settings:
    for name in SECRET_FIELDS:
        monkeypatch.delenv(name.upper(), raising=False)
    return Settings(_env_file=None)


def test_guard_turns_exceptions_into_failures() -> None:
    @guarded("boom")
    def broken(_: Settings) -> CheckResult:
        raise ConnectionError("connection refused")

    result = broken(Settings(_env_file=None))
    assert result == CheckResult("boom", "fail", "ConnectionError: connection refused")


def test_guard_shortens_long_messages() -> None:
    @guarded("long")
    def noisy(_: Settings) -> CheckResult:
        raise RuntimeError("x" * 1000)

    assert len(broken_detail := noisy(Settings(_env_file=None)).detail) <= 240
    assert broken_detail.endswith("...")


@pytest.mark.parametrize(
    ("check", "secret"),
    [
        (check_langfuse, "LANGFUSE_PUBLIC_KEY"),
        (check_anthropic, "ANTHROPIC_API_KEY"),
        (check_voyage_embed, "VOYAGE_API_KEY"),
        (check_voyage_rerank, "VOYAGE_API_KEY"),
        (check_jev, "TYPESAFE_API_KEY"),
    ],
)
def test_missing_key_fails_without_calling_the_service(
    no_secrets: Settings, check, secret: str
) -> None:
    result = check(no_secrets)
    assert result.status == "fail"
    assert secret in result.detail


def test_every_default_check_is_guarded() -> None:
    names = [check.check_name for check in DEFAULT_CHECKS]
    assert names == [
        "qdrant",
        "qdrant-index",
        "graph",
        "langfuse",
        "anthropic",
        "voyage-embed",
        "voyage-rerank",
        "jev",
        "serve-index",
        "serve-api",
        "app-store",
        "email",
        "public-url",
    ]


def test_app_store_check_warns_before_the_store_exists_and_passes_after(tmp_path) -> None:
    from codegraph.api.store import SqliteStore
    from codegraph.doctor import check_app_store

    settings = Settings(_env_file=None, data_dir=tmp_path)
    assert check_app_store(settings).status == "warn"
    assert not (tmp_path / "cache" / "app.sqlite").exists()  # the doctor writes nothing
    SqliteStore(tmp_path / "cache" / "app.sqlite").close()
    result = check_app_store(settings)
    assert result.status == "pass" and "sqlite" in result.detail


def test_report_and_exit_code() -> None:
    ok = CheckResult("a", "pass", "fine")
    warn = CheckResult("bb", "warn", "fallback used")
    fail = CheckResult("c", "fail", "down")

    assert exit_code([ok, warn]) == 0
    assert exit_code([ok, fail]) == 1
    assert format_report([ok]).endswith("all 1 checks passed")
    report = format_report([ok, warn, fail])
    assert "WARN  bb  fallback used" in report
    assert report.endswith("1 passed, 1 warning(s), 1 failed")


def test_run_doctor_runs_given_checks_in_order() -> None:
    @guarded("one")
    def one(_: Settings) -> CheckResult:
        return CheckResult("one", "pass", "")

    @guarded("two")
    def two(_: Settings) -> CheckResult:
        return CheckResult("two", "warn", "")

    results = run_doctor(Settings(_env_file=None), (one, two))
    assert [r.name for r in results] == ["one", "two"]
