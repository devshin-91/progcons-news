from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy.engine import URL, make_url

import progcons.config as config_module
from progcons.config import (
    PROJECT_ROOT,
    Settings,
    ensure_explicit_database,
    load_sources,
    resolve_project_root,
)
from progcons.db import build_session_factory


def test_new_comment_limit_env_name(monkeypatch):
    monkeypatch.setenv("MAX_COMMENTS_SENT_TO_GPT_PER_TOPIC", "120")

    settings = Settings(_env_file=None)

    assert settings.max_comments_sent_to_gpt_per_topic == 120


@pytest.mark.parametrize("value", ["2", "3", "6"])
def test_manager_cycle_hours_from_environment_is_an_integer(monkeypatch, value):
    monkeypatch.setenv("MANAGER_CYCLE_HOURS", value)

    settings = Settings(_env_file=None)

    assert type(settings.manager_cycle_hours) is int
    assert settings.manager_cycle_hours == int(value)
    assert Settings(_env_file=None, **settings.model_dump()).manager_cycle_hours == int(value)


@pytest.mark.parametrize("assignment, expected", [
    ("2", 2), ("3", 3), ('"3"', 3), ("'3'", 3), (" 3 # 운영 주기", 3),
])
def test_manager_cycle_hours_from_dotenv(tmp_path, monkeypatch, assignment, expected):
    monkeypatch.delenv("MANAGER_CYCLE_HOURS", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(f"MANAGER_CYCLE_HOURS={assignment}\n", encoding="utf-8")

    settings = Settings(_env_file=env_file)

    assert type(settings.manager_cycle_hours) is int
    assert settings.manager_cycle_hours == expected


def test_manager_cycle_hours_environment_overrides_dotenv(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("MANAGER_CYCLE_HOURS=2\n", encoding="utf-8")
    monkeypatch.setenv("MANAGER_CYCLE_HOURS", "3")

    assert Settings(_env_file=env_file).manager_cycle_hours == 3


@pytest.mark.parametrize("value", ["1", "4", "3.0", "", "invalid"])
def test_manager_cycle_hours_rejects_invalid_environment_values(monkeypatch, value):
    monkeypatch.setenv("MANAGER_CYCLE_HOURS", value)

    with pytest.raises(ValidationError, match="manager_cycle_hours"):
        Settings(_env_file=None)


def test_shipped_dotenv_example_loads_manager_runtime_settings(monkeypatch):
    monkeypatch.delenv("MANAGER_CYCLE_HOURS", raising=False)
    settings = Settings(_env_file=PROJECT_ROOT / ".env.example")

    assert settings.manager_cycle_hours == 6
    assert settings.category_agent_execution_mode == "rolling_two"


def test_legacy_comment_limit_env_name_is_still_supported(monkeypatch):
    monkeypatch.delenv("MAX_COMMENTS_SENT_TO_GPT_PER_TOPIC", raising=False)
    monkeypatch.setenv("MAX_COMMENTS_PER_TOPIC", "75")

    settings = Settings(_env_file=None)

    assert settings.max_comments_sent_to_gpt_per_topic == 75


def test_topic_limits_have_operational_defaults():
    settings = Settings(_env_file=None)

    assert settings.local_postgres_backup_dir.name == "backups"
    assert settings.local_postgres_backup_retention_days == 3
    assert settings.source_cache_retention_hours == 72
    assert settings.decision_cache_retention_days == 7
    assert settings.local_postgres_compose_file.name == "compose.yaml"
    assert settings.topics_per_category == 10
    assert settings.published_topics_per_category == 8
    assert settings.max_comments_sent_to_gpt_per_topic == 300
    assert settings.research_min_raw_comments == 150
    assert settings.research_cohort_target == 200
    assert settings.research_metric_version == "division-severity-v4"
    assert settings.research_sampling_version == "comment-rich-articles-v1"
    assert settings.research_judge_prompt_version == "research-comment-judgement-v2-safe1"
    assert settings.research_topics_per_run == 2
    assert settings.research_max_runtime_minutes == 40
    assert settings.research_job_timeout_minutes == 120
    assert settings.research_refresh_hours == 6
    assert settings.research_schedule_minute == 20
    assert settings.research_family_dedup_version == "research-family-v3"
    assert settings.research_family_similarity_threshold == 0.82
    assert settings.research_family_cross_category_similarity_threshold == 0.90
    assert settings.research_family_window_hours == 168
    assert settings.research_comment_engagement_fraction == 0.5
    assert settings.auto_analyze_research_topics is False
    assert settings.auto_dedupe_published_topics is True
    assert settings.decision_ledger_enabled is True
    assert settings.decision_ledger_version == "decision-ledger-v2"
    assert settings.decision_title_similarity_threshold == 0.92
    assert settings.decision_embedding_enabled is True
    assert settings.decision_embedding_similarity_threshold == 0.90


def test_relative_project_paths_do_not_follow_current_working_directory(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.chdir(tmp_path)

    settings = Settings(_env_file=None)

    assert Path(make_url(settings.database_url).database) == PROJECT_ROOT / "data/progcons.db"
    assert settings.sources_file == PROJECT_ROOT / "config/sources.yaml"
    assert settings.comment_inbox_dir == PROJECT_ROOT / "data/comment_inbox"
    assert settings.local_postgres_backup_dir == PROJECT_ROOT / "backups"


def test_installed_package_uses_checkout_instead_of_venv(tmp_path, monkeypatch):
    project = tmp_path / "checkout"
    (project / "config").mkdir(parents=True)
    (project / "pyproject.toml").touch()
    (project / "config" / "sources.yaml").touch()
    installed_module = project / "venv/lib/python3.14/site-packages/progcons/config.py"
    monkeypatch.delenv("PROGCONS_PROJECT_ROOT", raising=False)

    assert resolve_project_root(installed_module, project) == project
    assert resolve_project_root(installed_module, project / "config") == project


def test_project_root_explicit_override_for_non_project_cwd(tmp_path, monkeypatch):
    project = tmp_path / "checkout"
    (project / "config").mkdir(parents=True)
    (project / "pyproject.toml").touch()
    (project / "config" / "sources.yaml").touch()
    monkeypatch.setenv("PROGCONS_PROJECT_ROOT", str(project))

    assert resolve_project_root(tmp_path / "venv/progcons/config.py", tmp_path) == project


def test_invalid_project_root_override_fails_clearly(tmp_path, monkeypatch):
    monkeypatch.setenv("PROGCONS_PROJECT_ROOT", str(tmp_path))

    with pytest.raises(RuntimeError, match="PROGCONS_PROJECT_ROOT"):
        resolve_project_root()


def test_relative_sqlite_database_is_created_under_project_root(tmp_path, monkeypatch):
    project_root = tmp_path / "project"
    outside = tmp_path / "outside"
    project_root.mkdir()
    outside.mkdir()
    monkeypatch.setattr(config_module, "PROJECT_ROOT", project_root)
    monkeypatch.chdir(outside)

    settings = Settings(_env_file=None, database_url="sqlite:///data/test.db")
    build_session_factory(settings.database_url)

    assert (project_root / "data/test.db").is_file()
    assert not (outside / "data").exists()


@pytest.mark.parametrize("driver", ["sqlite", "sqlite+pysqlite"])
def test_sqlite_url_escaping_creates_the_actual_database_directory(tmp_path, driver):
    # SQLAlchemy 2.1 escapes Windows separators and other special characters.
    # Keep a literal %20 in the name to detect an accidental second decoding.
    database = tmp_path / "자료 100%20 #검증" / "하위 폴더" / "test.db"
    rendered = URL.create(driver, database=str(database)).render_as_string(hide_password=False)
    factory = build_session_factory(rendered)
    try:
        assert database.is_file()
        with factory() as session:
            from sqlalchemy import text

            assert session.scalar(text("SELECT 1")) == 1
    finally:
        factory.kw["bind"].dispose()


def test_missing_database_url_is_not_silently_replaced_with_sqlite(tmp_path, monkeypatch):
    missing_env = tmp_path / ".env"
    monkeypatch.setattr(config_module, "PROJECT_ENV_FILE", missing_env)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    settings = Settings(_env_file=None)

    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        ensure_explicit_database(settings)


def test_raw_comment_gate_cannot_be_lower_than_scoring_gate():
    with pytest.raises(ValidationError, match="RESEARCH_MIN_RAW_COMMENTS"):
        Settings(
            _env_file=None,
            research_min_raw_comments=80,
            research_min_relevant_comments=100,
        )


def test_decision_review_threshold_cannot_exceed_auto_match_threshold():
    with pytest.raises(ValidationError, match="DECISION_TITLE_REVIEW_THRESHOLD"):
        Settings(
            _env_file=None,
            decision_title_review_threshold=0.95,
            decision_title_similarity_threshold=0.90,
        )


def test_research_comment_candidate_discovery_defaults_to_public_ranking_page():
    settings = Settings(_env_file=None)

    assert settings.auto_discover_naver_comment_candidates is True
    assert "popularMemo.naver" in settings.naver_comment_ranking_url
    assert settings.naver_comment_candidate_max_articles == 500


def test_research_news_search_sources_are_enabled_in_config():
    sources = load_sources(Settings(_env_file=None).sources_file)
    search_sources = [source for source in sources if source.kind in {"daum", "naver", "google_news"}]

    assert len(search_sources) == 21
    assert {s.category for s in search_sources} == {"politics", "international", "economy", "society", "culture", "sports", "tech_science"}
    assert all(source.enabled for source in search_sources)
