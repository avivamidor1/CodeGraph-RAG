"""Project settings, loaded from environment variables and a local .env file.

Environment variable names are the field names in upper case, for example
``VOYAGE_API_KEY`` or ``EMBEDDING_MODEL``. Real environment variables take
priority over values in ``.env``.

Secrets are optional here so that unit tests and CI run without keys; code that
needs a key asks for it with ``require_secret`` and gets a clear error if it is
missing. ``codegraph doctor`` (sub-task 0.7) reports every missing secret.
"""

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SECRET_FIELDS = (
    "anthropic_api_key",
    "voyage_api_key",
    "typesafe_api_key",
    "langfuse_public_key",
    "langfuse_secret_key",
)

EMBEDDING_DIMENSIONS = (256, 512, 1024, 2048)  # what voyage-code-4 offers


class ApiKeyEntry(BaseModel):
    """One API key (Stage 10.5): its id (logged and rate-limited by), the SHA-256 of the key
    (never the key), and its kind: ``client`` and ``ui`` may ask (only ``ui`` may name an end
    user), ``metrics`` may only read ``/metrics``. Made with ``codegraph serve key``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^[A-Za-z0-9._-]{1,40}$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    kind: Literal["client", "ui", "metrics"] = "client"


class MissingSecretError(RuntimeError):
    """Raised when code needs a secret that is not set."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,  # `KEY=` copied from .env.example counts as unset
        extra="ignore",
    )

    # --- Secrets (set in .env, never committed) ---
    anthropic_api_key: SecretStr | None = None
    voyage_api_key: SecretStr | None = None
    typesafe_api_key: SecretStr | None = None
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None

    # --- Services ---
    # LANGFUSE_BASE_URL is the current SDK name; LANGFUSE_HOST (older name) is also accepted.
    langfuse_base_url: str = Field(
        default="http://localhost:3000",
        validation_alias=AliasChoices("LANGFUSE_BASE_URL", "LANGFUSE_HOST", "langfuse_base_url"),
    )
    langfuse_environment: str = "development"
    # Stage 10: the Langfuse address a user's browser opens, for trace links (inside a
    # container LANGFUSE_BASE_URL is host.docker.internal); unset, LANGFUSE_BASE_URL. With the
    # project id set, links are built without asking Langfuse for it.
    langfuse_public_url: str | None = None
    langfuse_project_id: str | None = None
    qdrant_url: str = "http://localhost:6335"  # host port from docker-compose.yml
    # 12.9: the server's key (its QDRANT__SERVICE__API_KEY); unset in development
    qdrant_api_key: SecretStr | None = None
    qdrant_collection: str = "codegraph_chunks"
    # --- Serving (Stage 10): the app's own collection, never QDRANT_COLLECTION, and the
    # folder of serving bundles (``codegraph serve bundle``), one per served commit; unset,
    # DATA_DIR/serve (the ``bundle_dir`` property) ---
    serve_collection: str = "codegraph_serve"
    serve_bundle_dir: Path | None = None
    # 12.9: SERVE_BOOTSTRAP=on: `serve api` first fetches the served index when it is missing
    # (codegraph.serving.bootstrap): the archive at SERVE_BUNDLE_URL, whose SHA-256 must be
    # SERVE_BUNDLE_SHA256, with SERVE_FETCH_TOKEN (read-only) for a private GitHub release.
    serve_bootstrap: Literal["on", "off"] = "off"
    serve_bundle_url: str | None = None
    serve_bundle_sha256: str | None = Field(default=None, pattern=r"^[0-9a-fA-F]{64}$")
    serve_fetch_token: SecretStr | None = None
    # 12.13: the nightly update (codegraph serve nightly, a GitHub Action). A Railway project
    # token and the API's service id; GitHub's own token and this repository, which the Action
    # sets; and the most one update may cost.
    railway_token: SecretStr | None = None
    railway_service_id: str | None = None
    github_token: SecretStr | None = None
    github_repository: str | None = None
    nightly_max_cost_usd: float = Field(default=0.25, gt=0)
    # --- The API (Stage 10.4; 10.5 adds the limits): agent runs at once, one thread each ---
    app_max_concurrent_runs: int = Field(default=4, ge=1)
    # 10.5. Keys: a JSON list of ApiKeyEntry, best as the secret file app_api_keys. Auth off is
    # refused unless the API binds to loopback (APP_HOST, which `serve api` binds to).
    app_api_keys: list[ApiKeyEntry] = Field(default_factory=list)
    app_auth: Literal["on", "off"] = "on"
    app_host: str = "127.0.0.1"
    app_port: int = Field(default=8000, ge=1, le=65535)
    # Agent runs per key (per end user for a ui key) a minute, and the daily spend cap (UTC
    # days, every run's cost_usd); a run is admitted only while spent + the reserve fits.
    app_rate_limit_per_minute: int = Field(default=10, ge=1)
    app_daily_budget_usd: float = Field(default=1.0, ge=0)
    app_run_cost_reserve_usd: float = Field(default=0.02, ge=0)
    # Past the run slots: at most this many wait, each at most this long (then 503).
    app_max_queued_runs: int = Field(default=8, ge=0)
    app_queue_timeout_s: float = Field(default=15.0, gt=0)
    app_run_timeout_s: float = Field(default=120.0, gt=0)  # the answer's deadline (504)
    app_index_poll_s: float = Field(default=30.0, gt=0)  # the index watcher's period
    app_shutdown_grace_s: float = Field(default=30.0, ge=0)  # runs in flight at shutdown
    app_max_body_bytes: int = Field(default=16_384, ge=1024)
    app_cors_origins: list[str] = Field(default_factory=list)  # empty: no CORS
    app_docs: bool = True  # /docs and /redoc (the OpenAPI document is always served)
    # 10.6: JSON log level; questions in the access log only when this is on; the Langfuse
    # environment of the app's traces, kept apart from the evaluation's (LANGFUSE_ENVIRONMENT)
    app_log_level: Literal["debug", "info", "warning", "error"] = "info"
    app_log_questions: bool = False
    app_langfuse_environment: str = "production"
    # 10.7: conversations (a time to live, a turn limit, the turns the condenser sees) and the
    # condenser (Haiku, low effort, thinking off: 8.7's rewrite settings; its prompt is
    # CONVERSATION_PROMPT_VERSION in codegraph.conversation.prompts)
    # 12.2: the app's own state (spend, issued traces, conversations; 12.3 adds users). With
    # APP_DATABASE_URL (best as the secret file app_database_url) it is Postgres, in the
    # schema APP_DATABASE_SCHEMA, which must exist (the app never creates it); unset, SQLite
    # in DATA_DIR/cache/app.sqlite. A cheap read every APP_DB_HEARTBEAT_H hours keeps a
    # Supabase Free project from pausing for inactivity.
    app_database_url: SecretStr | None = None
    app_database_schema: str = Field(default="codegraph", pattern=r"^[a-z_][a-z0-9_]{0,62}$")
    app_db_heartbeat_h: float = Field(default=24.0, gt=0)
    # 12.3: people. APP_USER_AUTH=on makes a ui key's runs and reads need a signed-in user
    # (X-User-Session); client keys are unchanged. The admin is APP_ADMIN_EMAIL (created
    # approved at startup). Links point at APP_PUBLIC_URL (the UI). Caps: approved users (the
    # admin not counted) and pending requests; public routes are limited per client IP an
    # hour and per email a day. Links: approval 7 days, sign-in 30 minutes; sessions 30 days.
    app_user_auth: Literal["on", "off"] = "off"
    app_admin_email: str | None = None
    app_public_url: str = "http://127.0.0.1:8080"
    app_max_users: int = Field(default=10, ge=0)
    app_max_pending: int = Field(default=50, ge=0)
    # 12.5: how email goes out: "log" (development: links appear in the log; refused with
    # APP_USER_AUTH=on and a public APP_PUBLIC_URL) or "resend", which needs RESEND_API_KEY
    # (best as the secret file resend_api_key) and a sender on a domain verified there,
    # EMAIL_FROM ("Name <address>" or an address).
    email_backend: Literal["log", "resend"] = "log"
    email_from: str | None = None
    resend_api_key: SecretStr | None = None
    app_default_budget_usd: float = Field(default=0.30, ge=0)
    # 12.4: held from a user's budget while their run is in flight (one at a time), then
    # replaced by the run's cost; also what a run of unknown cost is charged. Over 2x the
    # largest run measured with D* ($0.013, 13.5): raise it with a dearer answer model.
    app_run_reserve_usd: float = Field(default=0.03, gt=0)
    app_approval_link_ttl_h: float = Field(default=168.0, gt=0)
    app_signin_link_ttl_min: float = Field(default=30.0, gt=0)
    app_session_ttl_d: float = Field(default=30.0, gt=0)
    app_public_per_ip_hour: int = Field(default=5, ge=1)
    app_public_per_email_day: int = Field(default=3, ge=1)
    app_conversation_ttl_h: float = Field(default=24.0, gt=0)
    app_conversation_max_turns: int = Field(default=20, ge=1)
    app_conversation_window: int = Field(default=3, ge=1)
    condense_llm_model: str = "claude-haiku-5-5"
    condense_llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    condense_llm_thinking: Literal["adaptive", "disabled"] = "disabled"
    condense_llm_max_tokens: int = Field(default=1024, ge=256)

    # --- Target repository, pinned so every index and evaluation uses the same code ---
    target_repo_url: str = "https://github.com/fastapi/fastapi.git"
    target_repo_ref: str = "0.165.2"  # release tag
    target_repo_commit: str = "0124309edd2a59c8413716739e267c4f4e6e2d14"  # commit of that tag
    # Dependencies whose names (not code) the name lookup reads, at the versions in the target's
    # uv.lock: 'codegraph graph dependencies' (R2, codegraph.graph.dependencies)
    target_dependencies: list[str] = ["starlette", "pydantic"]
    data_dir: Path = Path("data")
    eval_dir: Path = Path("evals")  # evaluation datasets, committed (unlike data/)
    graph_dir: Path = Path("data/graph")  # the code graph and its stats (Stage 4)

    # --- What gets indexed: globs relative to the repo root (Stage 1 decision) ---
    # JSON lists in the environment, for example INDEX_EXCLUDE='["tests/**"]'.
    # The library, its tests, the docs' example apps and the English docs; not
    # scripts/ and not the translated docs.
    index_include: list[str] = Field(
        default_factory=lambda: [
            "fastapi/**/*.py",
            "tests/**/*.py",
            "docs_src/**/*.py",
            "docs/en/**/*.md",
        ]
    )
    index_exclude: list[str] = Field(default_factory=list)

    # --- Chunking ---
    # A definition over this many tokens (estimated as characters / 4) is split into
    # parts at parameter and statement boundaries. A class becomes a skeleton chunk.
    chunk_max_tokens: int = Field(default=1500, ge=100)

    # --- Embeddings ---
    embedding_provider: Literal["voyage", "local"] = "voyage"
    embedding_model: str = "voyage-code-4"
    local_embedding_model: str = "Qwen/Qwen3-Embedding-0.6B"
    # voyage-code-4 offers 256, 512, 1024 (its default) and 2048 dimensions.
    embedding_dimension: int = 1024

    # --- BM25 (code-aware tokens as Qdrant sparse vectors; Stage 3) ---
    bm25_k1: float = Field(default=1.2, gt=0)  # term-frequency saturation
    bm25_b: float = Field(default=0.75, ge=0, le=1)  # document length normalization
    # Stage 9: an index update re-encodes every sparse vector when the corpus' average length
    # has moved more than this fraction from the stored pivot (or with --refresh-bm25).
    bm25_refresh_drift: float = Field(default=0.01, ge=0)

    # --- Reranker ---
    reranker_provider: Literal["voyage", "local"] = "voyage"
    reranker_model: str = "rerank-3"
    reranker_fallback_model: str = "rerank-2.5"
    local_reranker_model: str = "Qwen/Qwen3-Reranker-0.6B"

    # --- Voyage prices, USD per million tokens, for cost reports (after the free tokens) ---
    voyage_prices_per_mtok: dict[str, float] = Field(
        default_factory=lambda: {"voyage-code-4": 0.12, "rerank-3": 0.05, "rerank-2.5": 0.05}
    )

    # --- Decision layer ---
    decider_backend: Literal["jev", "llm"] = "jev"
    # The TypeSafe Models API lists "jev-latest" and "jev-preview". An alias moves
    # over time, so evaluation runs record the concrete model each response reports.
    jev_model: str = "jev-latest"
    # Tried when the primary backend fails; "none" makes a failure an error instead.
    decider_fallback: Literal["jev", "llm", "none"] = "llm"
    # Estimated tokens (characters / 4) of chunk state per request; Jev allows 32k per
    # question and counted 0.83-1.10x this estimate (Stage 6.1).
    decider_state_budget_tokens: int = Field(default=24_000, ge=1_000)
    decider_timeout_s: float = Field(default=30.0, gt=0)
    # The Haiku decider. Chosen on dev in 6.7: medium effort with adaptive thinking was more
    # accurate than low with thinking off (sufficiency, grounding, routing) for ~1.3x the cost.
    decider_llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    decider_llm_thinking: Literal["adaptive", "disabled"] = "adaptive"
    decider_llm_max_tokens: int = Field(default=4096, ge=256)
    # --- Model prices: USD per million tokens per usage bucket, keyed by the model a response
    # reports, for every Claude and Jev call (decisions, the graph planner, answers). The
    # buckets are Anthropic's usage names: input (uncached), output, cache reads, cache writes.
    # Jev: $0.042 input, output free (typesafe.ai/pricing, checked in 6.1). Haiku 5.5 (prompts
    # up to 100K tokens) and Sonnet 5.5: cache reads 0.1x input (Sonnet 5.5: $0.10), 5-minute
    # cache writes 1.25x input (checked in 7.1). Renamed from DECIDER_PRICES_PER_MTOK in 7.2;
    # the old name is still read.
    llm_prices_per_mtok: dict[str, dict[str, float]] = Field(
        default_factory=lambda: {
            "jev-1.14.0": {"input": 0.042, "output": 0.0},
            "claude-haiku-5-5": {
                "input": 0.10,
                "output": 0.50,
                "cache_read_input_tokens": 0.01,
                "cache_creation_input_tokens": 0.125,
            },
            "claude-sonnet-5-5": {
                "input": 2.00,
                "output": 10.00,
                "cache_read_input_tokens": 0.10,
                "cache_creation_input_tokens": 2.50,
            },
            # judge-v2's model and its second opinion (checked in Eval 2, 2026-12-24).
            "claude-sonnet-5-6": {
                "input": 2.00,
                "output": 10.00,
                "cache_read_input_tokens": 0.10,
                "cache_creation_input_tokens": 2.50,
            },
            "claude-opus-5-6": {
                "input": 4.00,
                "output": 20.00,
                "cache_read_input_tokens": 0.20,
                "cache_creation_input_tokens": 5.00,
            },
            # The server-side fallback for Sonnet 5.5's refusals answers on Sonnet 5.
            "claude-sonnet-5": {
                "input": 2.00,
                "output": 10.00,
                "cache_read_input_tokens": 0.20,
                "cache_creation_input_tokens": 2.50,
            },
        },
        validation_alias=AliasChoices(
            "LLM_PRICES_PER_MTOK", "DECIDER_PRICES_PER_MTOK", "llm_prices_per_mtok"
        ),
    )

    # --- The agent (Stage 7; the decisions behind each value are in the Stage 7 file) ---
    agent_hybrid_top_k: int = Field(default=10, ge=1, le=50)  # chunks per hybrid search
    # The pool the grader sees: C's top 20 fits the decider's state budget (measured in 7.1).
    agent_max_context_chunks: int = Field(default=20, ge=1)
    # Fix 1: the merge orders a round's new chunks by rerank score for the round's query (graph
    # chunks scored by RERANKER_MODEL), and pins up to AGENT_BRIDGE_PINS cut chunks that connect
    # two strong kept ones in the code graph (graded relevant, or in the merge's first
    # AGENT_HYBRID_TOP_K). False and 0 give the merge before the fix.
    agent_merge_rerank: bool = True
    agent_bridge_pins: int = Field(default=2, ge=0)
    # R2 (retrieval-v2): look the question's names up exactly in the parsed source, and tell the
    # answer model which are not there (codegraph.graph.names)
    agent_name_lookup: bool = True
    # Stage 8.8: one rewrite matched two at 2.5 s less a question; none lost 11 points.
    agent_max_rewrites: int = Field(default=1, ge=0)
    agent_graph_max_tool_calls: int = Field(default=4, ge=1)  # per graph search, all rounds
    agent_graph_max_rounds: int = Field(default=2, ge=1)
    agent_planner_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    agent_planner_max_tokens: int = Field(default=4096, ge=256)
    # 8.11: mark the planner's fixed prefix (tool definitions and system prompt) for Anthropic's
    # prompt cache, so later calls within five minutes read it at a tenth of the input price
    # (the graph search's cost fell 63% on dev)
    agent_planner_cache: bool = True
    # 8.6: the answer's context trimmed: test chunks longer than this many lines cut to windows
    # of AGENT_CONTEXT_TEST_WINDOW lines around the question's terms, and each graph outline
    # cut to this many entries (0 turns either off). 14% less context on dev, no loss.
    agent_context_test_max_lines: int = Field(default=30, ge=0)
    agent_context_test_window: int = Field(default=3, ge=0)
    agent_context_outline_max_entries: int = Field(default=12, ge=0)
    # 8.7: the query rewrite (Haiku, the query writer) at its own effort, apart from the Haiku
    # decider's DECIDER_LLM_*: low effort without thinking wrote queries that found as much,
    # in 1.3 s instead of 2.5 s. Entity extraction keeps DECIDER_LLM_* (low changed 12 of 20).
    writer_rewrite_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    writer_rewrite_thinking: Literal["adaptive", "disabled"] = "disabled"
    # Sufficient when the yes probability reaches the threshold of the backend that answered
    # (tuned on dev in 6.7).
    agent_sufficient_thresholds: dict[str, float] = Field(
        default_factory=lambda: {"jev": 0.90, "llm": 0.80}
    )
    agent_supported_threshold: float = Field(default=0.50, ge=0, le=1)
    # Stage 6: the decided test policy hid answers that sit in the tests, so it is recorded
    # but not applied unless this is on (Stage 8 compares).
    agent_apply_test_policy: bool = False
    # Search both routes when the route's confidence is below this; unset is off (Stage 8).
    agent_route_fallback_confidence: float | None = Field(default=None, ge=0, le=1)

    # --- Claude models ---
    fast_llm_model: str = "claude-haiku-5-5"  # routing fallback, entity extraction, rewrites
    # Final answers. Haiku 5.5 by the user's decision after Stage 8.12: as correct as Sonnet
    # 5.5 on dev (89.2 against 89.4) and 91.6 on test, at a tenth of the cost, but less
    # faithful to its citations (8.8: -8.7). Sonnet 5.5 is the high-faithfulness option:
    # ANSWER_LLM_MODEL=claude-sonnet-5-5 ANSWER_LLM_FALLBACKS=default.
    answer_llm_model: str = "claude-haiku-5-5"
    # Medium is the starting point for multistep work (7.1). Sonnet's thinking cannot be
    # disabled: between_tools is the only thinking-off mode.
    answer_llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    answer_llm_thinking: Literal["adaptive", "between_tools"] = "adaptive"
    answer_llm_max_tokens: int = Field(default=16_000, ge=1024)
    # Anthropic's server-side fallback when the answer model refuses ("default"), or none
    # (every Haiku run in Stage 8 used none; Sonnet's runs used default).
    answer_llm_fallbacks: Literal["default", "none"] = "none"
    # Writes candidate evaluation questions (Stage 2.4); every candidate is checked by hand.
    dataset_llm_model: str = "claude-sonnet-5-5"
    dataset_llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "high"
    # The answer judges (Stage 8.2): correctness against reviewed key points, faithfulness
    # against the cited lines. Haiku 5.5 by the user's decision (cheap, not the answer
    # model); Stage 8.3 checks it against hand grades before its scores are trusted.
    judge_llm_model: str = "claude-haiku-5-5"
    judge_llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    judge_llm_thinking: Literal["adaptive", "disabled"] = "adaptive"
    judge_llm_max_tokens: int = Field(default=8192, ge=1024)
    judge_timeout_s: float = Field(default=60.0, gt=0)
    # judge-v2 (Eval 2): Haiku 5.5 first, by the user's decision (2026-12-24). Sonnet 5.6 is
    # compared with it on hand-graded answers before a judge is chosen (Phase 3).
    judge_v2_llm_model: str = "claude-haiku-5-5"
    judge_v2_llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    judge_v2_llm_max_tokens: int = Field(default=16_000, ge=1024)
    judge_v2_timeout_s: float = Field(default=300.0, gt=0)

    @property
    def repos_dir(self) -> Path:
        return self.data_dir / "repos"

    @property
    def chunks_dir(self) -> Path:
        return self.data_dir / "chunks"

    @property
    def bundle_dir(self) -> Path:
        """Serving bundles (Stage 10): ``SERVE_BUNDLE_DIR``, or ``DATA_DIR/serve``."""
        return self.serve_bundle_dir or self.data_dir / "serve"

    @property
    def cache_dir(self) -> Path:
        """Paid API results (embeddings, rerank scores), so re-runs cost nothing."""
        return self.data_dir / "cache"

    @field_validator("embedding_dimension")
    @classmethod
    def _known_dimension(cls, value: int) -> int:
        if value not in EMBEDDING_DIMENSIONS:
            raise ValueError(f"must be one of {EMBEDDING_DIMENSIONS}")
        return value

    @field_validator("agent_sufficient_thresholds")
    @classmethod
    def _thresholds_in_range(cls, value: dict[str, float]) -> dict[str, float]:
        if not all(0 <= v <= 1 for v in value.values()):
            raise ValueError("thresholds must be between 0 and 1")
        return value

    def missing_secrets(self) -> list[str]:
        """Environment variable names of secrets that are not set."""
        return [name.upper() for name in SECRET_FIELDS if getattr(self, name) is None]

    def require_secret(self, name: str) -> str:
        """Return a secret's value, or raise a clear error if it is not set."""
        if name not in SECRET_FIELDS:
            raise ValueError(f"{name!r} is not a secret setting")
        value: SecretStr | None = getattr(self, name)
        if value is None or not value.get_secret_value():
            raise MissingSecretError(
                f"{name.upper()} is not set. Add it to .env (see .env.example)."
            )
        return value.get_secret_value()


@lru_cache
def get_settings() -> Settings:
    """The process-wide settings, loaded once. With ``SECRETS_DIR`` set (``/run/secrets`` in
    Compose, Stage 10), secrets are also read from one file per setting there; environment
    variables and ``.env`` take priority over those files (pydantic-settings' order)."""
    return Settings(_secrets_dir=os.environ.get("SECRETS_DIR") or None)
