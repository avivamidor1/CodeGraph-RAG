from pathlib import Path

import pytest
from pydantic import ValidationError

from codegraph.config.settings import SECRET_FIELDS, MissingSecretError, Settings

ALL_FIELDS = list(Settings.model_fields)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """Remove any real settings from the environment so tests see only what they set."""
    for name in ALL_FIELDS:
        monkeypatch.delenv(name.upper(), raising=False)
    return monkeypatch


def make_settings(**kwargs) -> Settings:
    return Settings(_env_file=None, **kwargs)


def test_defaults_match_agreed_decisions(clean_env: pytest.MonkeyPatch) -> None:
    s = make_settings()
    assert s.embedding_provider == "voyage"
    assert s.embedding_model == "voyage-code-4"
    assert s.reranker_model == "rerank-3"
    assert s.reranker_fallback_model == "rerank-2.5"
    assert s.decider_backend == "jev"
    assert s.repos_dir == Path("data") / "repos"


def test_environment_overrides_defaults(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("EMBEDDING_PROVIDER", "local")
    clean_env.setenv("DECIDER_BACKEND", "llm")
    s = make_settings()
    assert s.embedding_provider == "local"
    assert s.decider_backend == "llm"


def test_invalid_choice_is_rejected(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DECIDER_BACKEND", "gpt")
    with pytest.raises(ValidationError):
        make_settings()


def test_env_file_is_loaded_and_empty_values_count_as_unset(
    clean_env: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("VOYAGE_API_KEY=from-file\nANTHROPIC_API_KEY=\nTARGET_REPO_REF=\n")
    s = Settings(_env_file=env_file)
    assert s.require_secret("voyage_api_key") == "from-file"
    assert s.anthropic_api_key is None
    assert s.target_repo_ref == "0.165.2"  # empty value falls back to the pinned default


def test_secrets_are_masked(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("VOYAGE_API_KEY", "super-secret-value")
    s = make_settings()
    assert "super-secret-value" not in repr(s)
    assert "super-secret-value" not in str(s.model_dump())
    assert s.require_secret("voyage_api_key") == "super-secret-value"


def test_missing_secrets_are_reported(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("TYPESAFE_API_KEY", "x")
    missing = make_settings().missing_secrets()
    assert "TYPESAFE_API_KEY" not in missing
    assert set(missing) == {f.upper() for f in SECRET_FIELDS} - {"TYPESAFE_API_KEY"}


def test_require_secret_errors(clean_env: pytest.MonkeyPatch) -> None:
    s = make_settings()
    with pytest.raises(MissingSecretError, match="ANTHROPIC_API_KEY"):
        s.require_secret("anthropic_api_key")
    with pytest.raises(ValueError):
        s.require_secret("embedding_model")
