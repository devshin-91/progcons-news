from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import AliasChoices, BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


def _is_project_root(path: Path) -> bool:
    return (path / "pyproject.toml").is_file() and (path / "config" / "sources.yaml").is_file()


def resolve_project_root(package_file: Path | None = None, cwd: Path | None = None) -> Path:
    """Locate the checkout even when progcons was installed into site-packages."""
    override = os.getenv("PROGCONS_PROJECT_ROOT")
    if override:
        root = Path(override).expanduser().resolve()
        if not _is_project_root(root):
            raise RuntimeError(
                f"PROGCONS_PROJECT_ROOT={root}에 pyproject.toml과 config/sources.yaml이 없습니다."
            )
        return root

    working_directory = (cwd or Path.cwd()).resolve()
    for candidate in (working_directory, *working_directory.parents):
        if _is_project_root(candidate):
            return candidate

    installed_module = (package_file or Path(__file__)).resolve()
    for candidate in installed_module.parents:
        if _is_project_root(candidate):
            return candidate

    # A wheel can run without a checkout when all required values are supplied
    # via environment variables. Never guess a root under venv/site-packages.
    return working_directory


PROJECT_ROOT = resolve_project_root()
PROJECT_ENV_FILE = PROJECT_ROOT / ".env"


def _project_path(value: Path) -> Path:
    return value if value.is_absolute() else (PROJECT_ROOT / value).resolve()


def _project_sqlite_url(value: str) -> str:
    url = make_url(value)
    if not url.drivername.startswith("sqlite") or not url.database or url.database == ":memory:":
        return value
    database = Path(url.database)
    if database.is_absolute():
        return value
    return url.set(database=str((PROJECT_ROOT / database).resolve())).render_as_string(
        hide_password=False
    )


def ensure_explicit_database(settings: Settings) -> None:
    """Stop app entry points from silently creating a fallback SQLite database."""
    environment_url = os.getenv("DATABASE_URL")
    dotenv_has_url = False
    if PROJECT_ENV_FILE.is_file():
        for raw_line in PROJECT_ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _ = line.split("=", 1)
            if key.strip().upper() == "DATABASE_URL":
                dotenv_has_url = True
                break
    if environment_url or dotenv_has_url:
        return
    if make_url(settings.database_url).drivername.startswith("sqlite"):
        raise RuntimeError(
            f"DATABASE_URL을 찾지 못했습니다. 프로젝트 설정 파일 {PROJECT_ENV_FILE}을 "
            "만들거나 DATABASE_URL 환경 변수를 지정하세요."
        )


Category = Literal[
    "politics", "economy", "society", "international", "tech_science", "culture", "sports"
]
ONGOING_ISSUE_CATEGORIES = ("politics", "international", "society", "economy")


class SelectorConfig(BaseModel):
    article: str
    title: str
    link: str
    published_at: str | None = None
    summary: str | None = None


class SourceConfig(BaseModel):
    id: str
    kind: Literal["naver", "daum", "google_news", "rss", "html", "browser"]
    enabled: bool = True
    category: Category
    url: str | None = None
    publisher: str | None = None
    queries: list[str] = Field(default_factory=list)
    allowed_domains: list[str] = Field(default_factory=list)
    max_items: int = Field(default=100, ge=1, le=1000)
    fetch_body: bool = False
    # A source is usable for analysis only after its actual permission is documented.
    rights_reference: str | None = None
    rights_for_storage: bool = False
    rights_for_local_analysis: bool = False
    # AI input here means sending content to the external LLM provider, not training.
    rights_for_ai: bool = False
    rights_for_public_display: bool = False
    rights_for_full_text: bool = False
    wait_for: str | None = None
    selectors: SelectorConfig | None = None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    database_url: str = "sqlite:///data/progcons.db"
    redis_url: str | None = None
    feed_cache_namespace: str | None = None
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    migration_source_url: str = "sqlite:///data/progcons.db"
    postgres_database_url: str | None = None
    local_postgres_backup_dir: Path = Path("backups")
    local_postgres_backup_retention_days: int = Field(default=3, ge=0, le=3_650)
    local_postgres_compose_file: Path = Path("compose.yaml")
    sources_file: Path = Path("config/sources.yaml")
    # research restores the original private research pipeline; portfolio is synthetic.
    # licensed keeps the stricter public-data checks.
    rights_profile: Literal["research", "portfolio", "licensed"] = "portfolio"
    # Set only after auditing the existing database, including old articles,
    # comments, and cached/public analyses. Prefer a fresh licensed database.
    rights_dataset_confirmed: bool = False
    rights_comments_confirmed: bool = False
    comment_inbox_dir: Path = Path("data/comment_inbox")
    auto_import_comment_files: bool = True
    auto_collect_naver_comments: bool = True
    auto_discover_naver_comment_candidates: bool = True
    # Temporary source material is erased by prune-source-cache. Publication
    # summaries and linked source metadata are a separate, durable product.
    source_cache_retention_hours: int = Field(default=72, ge=1, le=168)
    decision_cache_retention_days: int = Field(default=7, ge=1, le=21)
    naver_comment_ranking_url: str = "https://news.naver.com/main/ranking/popularMemo.naver"
    naver_comment_candidate_max_articles: int = Field(default=500, ge=1, le=2_000)
    naver_comment_template_id: str = "default_society"
    naver_comment_page_size: int = Field(default=100, ge=1, le=100)
    naver_comment_max_per_article: int = Field(default=500, ge=1, le=10_000)
    naver_comment_max_articles_per_run: int = Field(default=1000, ge=1, le=20_000)
    naver_comment_check_ttl_minutes: int = Field(default=180, ge=0)
    naver_comment_request_delay_seconds: float = Field(default=0.2, ge=0, le=10)
    naver_client_id: str | None = None
    naver_client_secret: str | None = None
    kakao_rest_api_key: str | None = None
    google_news_language: str = "ko"
    google_news_country: str = "KR"
    google_news_edition: str = "KR:ko"
    openai_api_key: str | None = None
    # This upgrade defaults to free providers followed by asynchronous Luna Batch.
    llm_routing_mode: Literal["openai", "free_first_batch"] = "free_first_batch"
    openrouter_api_key: str | None = Field(default=None, repr=False)
    groq_api_key: str | None = Field(default=None, repr=False)
    gemini_api_key: str | None = Field(default=None, repr=False)
    # Provider model APIs do not expose account billing status. Require free-only credentials.
    groq_free_plan_confirmed: bool = False
    gemini_unbilled_project_confirmed: bool = False
    llm_state_file: Path = Path("data/llm_router.sqlite3")
    llm_catalog_ttl_seconds: int = Field(default=300, ge=0, le=3600)
    llm_completion_first_enabled: bool = False
    analysis_frozen_inputs_enabled: bool = False
    # Strict mode requires explicit schema/provider/model approval. Empty means no free calls.
    llm_qualified_free_only: bool = False
    llm_qualified_free_models: dict[str, dict[str, list[str]]] = Field(default_factory=dict)
    llm_latency_policy_enabled: bool = False
    llm_free_total_seconds: int = Field(default=30, ge=5, le=300)
    llm_free_total_attempts: int = Field(default=2, ge=1, le=10)
    llm_comment_part_size: int = Field(default=4, ge=1, le=20)
    llm_comment_part_token_budget: int = Field(default=6500, ge=2000, le=32000)
    llm_openai_direct_enabled: bool = False
    manager_shared_discovery_enabled: bool = False
    llm_free_timeout_seconds: float = Field(default=35, ge=1, le=120)
    llm_free_max_attempts: int = Field(default=100, ge=1, le=100)
    llm_model_unavailable_retry_seconds: int = Field(default=86400, ge=300, le=604800)
    llm_provider_auth_retry_seconds: int = Field(default=300, ge=60, le=3600)
    llm_groq_default_tpm: int = Field(default=8000, ge=512, le=1_000_000)
    llm_openrouter_models: list[str] = Field(default_factory=list)
    llm_groq_models: list[str] = Field(default_factory=list)
    llm_gemini_models: list[str] = Field(default_factory=list)
    llm_batch_poll_seconds: int = Field(default=60, ge=10, le=3600)
    # Local wait budget; a remote cancellation must finish before paid failover.
    llm_batch_max_wait_seconds: int = Field(default=7200, ge=60, le=86400)
    llm_batch_size: int = Field(default=100, ge=1, le=1000)
    llm_batch_resume_seconds: int = Field(default=120, ge=1, le=600)
    llm_queued_input_retention_hours: int = Field(default=72, ge=24, le=168)
    llm_result_retention_days: int = Field(default=7, ge=2, le=30)
    # Paid emergency backups are independent of the free Gemini credentials.
    llm_paid_backup_enabled: bool = True
    anthropic_api_key: str | None = Field(default=None, repr=False)
    gemini_paid_api_key: str | None = Field(default=None, repr=False)
    llm_anthropic_backup_model: str = "claude-haiku-5-5"
    llm_gemini_paid_backup_model: str = "gemini-2.5-flash-lite"
    llm_paid_backup_daily_request_limit: int = Field(default=100, ge=0, le=100_000)
    llm_paid_backup_max_output_tokens: int = Field(default=8000, ge=1000, le=32_000)
    llm_paid_backup_timeout_seconds: float = Field(default=35, ge=1, le=120)
    llm_paid_backup_tick_seconds: float = Field(default=90, ge=1, le=600)
    llm_paid_backup_jobs_per_tick: int = Field(default=5, ge=1, le=100)
    # Concurrent paid HTTP calls inside one pump. 1 = original strictly serial behaviour.
    llm_paid_backup_concurrency: int = Field(default=1, ge=1, le=8)
    # Legacy behaviour: a single refusal/policy block excludes the whole model for every later request. Off by default.
    llm_paid_backup_exclude_model_on_block: bool = False
    llm_luna_outage_cooldown_seconds: int = Field(default=300, ge=10, le=3600)
    openai_max_concurrent_requests: int = Field(default=2, ge=1, le=7)
    openai_tokens_per_minute: int = Field(default=180_000, ge=1000)
    openai_requests_per_minute: int = Field(default=60, ge=1)
    openai_request_timeout_seconds: float = Field(default=120, ge=1, le=600)
    openai_request_wait_seconds: float = Field(default=600, ge=1, le=3600)
    openai_max_output_tokens: int = Field(default=12_000, ge=1000, le=32_000)
    openai_comment_request_batch_size: int = Field(default=10, ge=1, le=30)
    openai_extract_model: str = "gpt-6-luna"
    openai_synthesis_model: str = "gpt-6-luna"
    openai_verify_model: str = "gpt-6-luna"
    openai_stance_model: str = "gpt-6-luna"
    openai_comment_model: str = "gpt-6-luna"
    manager_model: str = "gpt-6-sol"
    manager_reasoning_effort: str = "medium"
    agent_search_model: str = "gpt-6-luna"
    agent_search_reasoning_effort: str = "medium"
    category_agents_enabled: bool = True
    category_agent_workers: int = Field(default=7, ge=1, le=7)
    category_collection_workers: int = Field(default=2, ge=0, le=7)
    collection_provider_interval_seconds: float = Field(default=.25, ge=0, le=10)
    manager_cycle_hours: Literal[2, 3, 6] = 6
    manager_fixed_briefing_schedule: bool = True
    category_agent_execution_mode: Literal["rolling_two", "sequential", "sequential_then_parallel", "parallel"] = "rolling_two"
    # Soft work target; grace extends the Manager's foreground work budget.
    category_agent_timeout_minutes: int = Field(default=180, ge=1, le=360)
    manager_cycle_grace_minutes: int = Field(default=150, ge=0, le=360)
    manager_cycle_reserve_minutes: int = Field(default=30, ge=5, le=60)
    manager_agent_log_dir: Path = PROJECT_ROOT / "logs"
    api_usage_environment: Literal["operations", "cohort"] = "operations"
    agent_web_search_enabled: bool = True
    agent_max_extra_queries: int = Field(default=3, ge=0, le=10)
    agent_search_timeout_seconds: float = Field(default=120, ge=1, le=180)
    agent_search_max_tool_calls: int = Field(default=2, ge=1, le=8)
    admin_password: str = Field(default="", repr=False)
    admin_password_file: Path | None = Field(default=None, repr=False)
    admin_pipeline_status_file: Path | None = None
    @field_validator("admin_password_file", "admin_pipeline_status_file", mode="before")
    @classmethod
    def optional_admin_file(cls, value):
        return None if value == "" else value
    # Empty or unsuitable credentials disable HTTP write APIs; never reuse an LLM key.
    api_write_token: str = Field(default="", repr=False)
    @field_validator("analysis_prompt_version", "research_judge_prompt_version")
    @classmethod
    def reviewed_prompt_cache_version(cls, value: str) -> str:
        from .prompt_review import cache_prompt_version
        return cache_prompt_version(value)

    @field_validator("opinion_prompt_version")
    @classmethod
    def framing_prompt_cache_version(cls, value: str) -> str:
        from .prompt_review import cache_prompt_version
        return cache_prompt_version(value.removesuffix("-frames2").removesuffix("-comments2")) + "-comments2-frames2"

    @property
    def comment_prompt_version(self) -> str:
        # The text classification semantics are unchanged; preserve completed
        # comment checkpoints while invalidating whole-topic partial results.
        return self.opinion_prompt_version.removesuffix("-frames2").removesuffix("-comments2")

    analysis_prompt_version: str = "article-analysis-v1"
    opinion_prompt_version: str = "opinion-analysis-v5-korean-context"
    max_article_chars: int = 8_000
    analysis_max_articles: int = 6
    article_body_refresh_enabled: bool = True
    article_body_timeout_seconds: float = Field(default=10, ge=1, le=30)
    comment_batch_size: int = 30
    # Policy-flagged comment batches tolerated per topic before the remaining batches are skipped.
    # 1 = original behaviour (stop at the first flagged batch). Higher values exclude only the flagged
    # batches and keep analysing the others; flagged prompts are never resent either way.
    comment_safety_flagged_batch_cap: int = Field(default=1, ge=1, le=30)
    # 0 = original rule (stop once `cap` batches were flagged). >0: stop only when at least `cap` batches were
    # flagged AND flagged/(flagged+succeeded batches) >= this ratio, or when `hard_cap` flagged batches is reached.
    comment_safety_flagged_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    comment_safety_flagged_hard_cap: int = Field(default=10, ge=1, le=100)
    # 댓글 이유·조건·소수 의견 구역(candidate105): 생성과 화면 표시를 따로 켠다(둘 다 기본 꺼짐).
    comment_reasons_enabled: bool = False
    comment_reasons_display: bool = False
    # Recollect-cohort request files (logs/recollect-requests). Off by default. Limits are runaway guards (field maximums), not cost controls.
    recollect_requests_enabled: bool = False
    recollect_max_topics_per_request: int = Field(default=50, ge=1, le=50)
    recollect_call_cap_per_request: int = Field(default=5000, ge=1, le=5000)
    recollect_call_cap_per_day: int = Field(default=20000, ge=1, le=20000)
    recollect_policy_flag_cap_per_request: int = Field(default=200, ge=1, le=200)
    comment_relevance_threshold: float = 0.65
    max_comments_sent_to_gpt_per_topic: int = Field(
        default=300,
        ge=0,
        validation_alias=AliasChoices(
            "MAX_COMMENTS_SENT_TO_GPT_PER_TOPIC",
            "MAX_COMMENTS_PER_TOPIC",
        ),
    )
    min_comments_per_article: int = Field(default=50, ge=0)
    # Enabled explicitly by the v21 apply script; legacy installations remain compatible.
    analysis_dispatch_cutoff_enabled: bool = False
    secondary_analysis_gate_enabled: bool = False
    secondary_min_articles: int = Field(default=5, ge=1)
    secondary_min_publishers: int = Field(default=3, ge=1)
    secondary_topics_per_cycle: int = Field(default=2, ge=1)
    topics_per_category: int = Field(default=10, ge=1)
    published_topics_per_category: int = Field(default=8, ge=1)
    min_comments_by_category: dict[str, int] = Field(
        default_factory=lambda: {"culture": 0, "sports": 0, "tech_science": 0}
    )
    require_both_perspectives: bool = False
    research_metric_version: str = "division-severity-v4"
    research_sampling_version: str = "comment-rich-articles-v1"
    research_judge_model: str = "gpt-6-luna"
    research_judge_prompt_version: str = "research-comment-judgement-v2"
    research_comment_batch_size: int = Field(default=30, ge=1, le=100)
    research_min_raw_comments: int = Field(default=150, ge=1)
    research_min_relevant_comments: int = Field(default=100, ge=1)
    research_min_orientation_comments: int = Field(default=20, ge=1)
    research_confidence_threshold: float = Field(default=0.60, ge=0.0, le=1.0)
    research_bootstrap_samples: int = Field(default=1_000, ge=0, le=100_000)
    research_cohort_target: int = Field(default=200, ge=1)
    research_topics_per_run: int = Field(default=2, ge=1)
    research_max_runtime_minutes: int = Field(default=40, ge=1, le=1_440)
    research_job_timeout_minutes: int = Field(default=120, ge=1, le=10_080)
    research_refresh_hours: int = Field(default=6, ge=1, le=24)
    research_schedule_minute: int = Field(default=20, ge=0, le=59)
    research_family_dedup_version: str = "research-family-v3"
    research_family_similarity_threshold: float = Field(default=0.82, ge=0.0, le=1.0)
    research_family_review_threshold: float = Field(default=0.72, ge=0.0, le=1.0)
    research_family_cross_category_similarity_threshold: float = Field(default=0.90, ge=0.0, le=1.0)
    research_family_window_hours: int = Field(default=168, ge=1)
    research_comment_engagement_fraction: float = Field(default=0.50, ge=0.0, le=1.0)
    auto_analyze_research_topics: bool = False
    auto_dedupe_published_topics: bool = True
    decision_ledger_enabled: bool = True
    decision_ledger_version: str = "decision-ledger-v2"
    decision_title_similarity_threshold: float = Field(default=0.92, ge=0.0, le=1.0)
    decision_title_review_threshold: float = Field(default=0.75, ge=0.0, le=1.0)
    decision_embedding_enabled: bool = True
    decision_embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    decision_embedding_similarity_threshold: float = Field(default=0.90, ge=0.0, le=1.0)
    decision_candidate_limit: int = Field(default=1000, ge=1, le=100_000)
    decision_insufficient_comments_retry_minutes: int = Field(default=60, ge=1)
    decision_one_sided_retry_minutes: int = Field(default=360, ge=1)
    decision_analysis_failure_retry_minutes: int = Field(default=60, ge=1)
    analysis_job_timeout_minutes: int = 120
    feed_timezone: str = "Asia/Seoul"
    home_auto_refresh_seconds: int = Field(default=60, ge=15, le=3_600)
    home_shared_snapshot_enabled: bool = True
    # Empty by default. Short-lived reader A/B diagnostics, not an access log.
    progcons_read_trace_file: str = ""
    progcons_read_trace_run: str = ""
    progcons_screen_trace_file: str = ""
    progcons_ui_session_navigation: bool = False
    # Validated on two laptops: initialize DB dependencies only when needed.
    progcons_local_backend_lazy: bool = True
    auto_analyze_topics: bool = False
    user_agent: str = "ProgConsResearchBot/0.1 (+contact@example.com)"
    request_timeout_seconds: float = 20
    lookback_hours: int = 24

    def publication_comment_minimum(self, category: str) -> int:
        return self.min_comments_by_category.get(category, self.min_comments_per_article)

    @field_validator("manager_cycle_hours", mode="before")
    @classmethod
    def parse_manager_cycle_hours(cls, value: Any) -> Any:
        # Dotenv and OS environment values arrive as strings; Literal[int]
        # does not coerce them. Keep the allowed values and integer worker payload.
        if isinstance(value, str) and value.strip() in {"2", "3", "6"}:
            return int(value.strip())
        return value

    @model_validator(mode="after")
    def validate_research_sample_thresholds(self) -> Settings:
        self.database_url = _project_sqlite_url(self.database_url)
        self.migration_source_url = _project_sqlite_url(self.migration_source_url)
        self.local_postgres_backup_dir = _project_path(self.local_postgres_backup_dir)
        self.local_postgres_compose_file = _project_path(self.local_postgres_compose_file)
        self.sources_file = _project_path(self.sources_file)
        self.comment_inbox_dir = _project_path(self.comment_inbox_dir)
        self.llm_state_file = _project_path(self.llm_state_file)
        if self.admin_pipeline_status_file is not None:
            self.admin_pipeline_status_file = _project_path(self.admin_pipeline_status_file)
        if self.admin_password_file is not None:
            self.admin_password_file = _project_path(self.admin_password_file)
            if not self.admin_password:
                if self.admin_password_file.is_symlink() or self.admin_password_file.stat().st_mode & 0o007:
                    raise RuntimeError("admin_password_file_must_not_be_a_symlink_or_world_accessible")
                self.admin_password = self.admin_password_file.read_text(encoding="utf-8").rstrip("\r\n")
                if not self.admin_password or "\n" in self.admin_password or "\r" in self.admin_password:
                    raise RuntimeError("admin_password_file_must_contain_one_nonempty_line")
        if any(value < 0 for value in self.min_comments_by_category.values()):
            raise ValueError("MIN_COMMENTS_BY_CATEGORY 값은 0 이상이어야 합니다.")
        if self.research_min_raw_comments < self.research_min_relevant_comments:
            raise ValueError(
                "RESEARCH_MIN_RAW_COMMENTS는 RESEARCH_MIN_RELEVANT_COMMENTS 이상이어야 합니다."
            )
        if self.decision_title_review_threshold > self.decision_title_similarity_threshold:
            raise ValueError(
                "DECISION_TITLE_REVIEW_THRESHOLD는 "
                "DECISION_TITLE_SIMILARITY_THRESHOLD 이하여야 합니다."
            )
        return self


def load_sources(path: Path) -> list[SourceConfig]:
    payload: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [SourceConfig.model_validate(item) for item in payload.get("sources", [])]


# progcons-secret-source-v52
from .secret_settings import configure as _configure_secret_sources_v52

_configure_secret_sources_v52(Settings)
