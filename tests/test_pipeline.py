from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from progcons.cli import _progress_printer
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.models import FeedRelease
from progcons.pipeline import (
    _comments_stage,
    _prepare_stage,
    run_collection_pipeline,
    run_full_pipeline,
)
from progcons.publishing import NoPublishableTopics, prepare_latest_release


def test_pipeline_reports_missing_key_as_blocked_without_crashing(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'pipeline.db'}"
    settings = Settings(
        database_url=database_url,
        openai_api_key=None,
        auto_analyze_topics=True,
        auto_import_comment_files=False,
        auto_collect_naver_comments=False,
    )
    factory = build_session_factory(database_url)
    monkeypatch.setattr(
        "progcons.pipeline.collect_all",
        lambda _settings, _factory, progress=None: [
            SimpleNamespace(
                source_id="test",
                status="success",
                fetched_count=2,
                inserted_count=2,
                error=None,
            )
        ],
    )
    monkeypatch.setattr(
        "progcons.pipeline.discover_topics",
        lambda _settings, _factory, method, top_k: [SimpleNamespace(id=11)],
    )
    events = []

    result = run_full_pipeline(settings, factory, progress=events.append)

    assert result["status"] == "completed_with_blocks"
    assert result["stages"]["collection"]["inserted"] == 2
    assert result["stages"]["discovery"]["topic_ids"] == [11]
    assert result["stages"]["discovery"]["research_analysis"]["status"] == "separate_worker"
    assert result["stages"]["publishing"]["status"] == "blocked"
    assert events[0]["event"] == "pipeline_start"
    assert [event["stage"] for event in events if event["event"] == "stage_start"] == [
        "collection",
        "comments",
        "discovery",
        "publishing",
    ]
    assert events[-1] == {"event": "pipeline_done", "status": "completed_with_blocks"}


def test_scheduled_collection_does_not_discover_or_publish(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'collect.db'}")
    events = []
    monkeypatch.setattr("progcons.pipeline.collect_all", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(
        "progcons.pipeline._comments_stage",
        lambda *_args, **_kwargs: {"status": "completed", "inserted": 3},
    )

    def forbidden(*_args, **_kwargs):
        raise AssertionError("수집 시각에는 이슈 탐지·게시를 실행하면 안 됩니다")

    monkeypatch.setattr("progcons.pipeline.discover_topics", forbidden)
    monkeypatch.setattr("progcons.pipeline.prepare_latest_release", forbidden)
    monkeypatch.setattr("progcons.pipeline.prune_source_cache", lambda *_args: {})
    result = run_collection_pipeline(settings, object(), progress=events.append)

    assert result["comments"]["inserted"] == 3
    assert [event["stage"] for event in events if event["event"] == "stage_done"] == [
        "collection", "comments",
    ]


def test_naver_comments_completion_announces_next_inbox_step(tmp_path, monkeypatch, capsys):
    inbox_dir = tmp_path / "inbox"
    inbox_dir.mkdir()
    settings = Settings(
        _env_file=None,
        comment_inbox_dir=inbox_dir,
        auto_import_comment_files=True,
    )
    monkeypatch.setattr(
        "progcons.pipeline.collect_naver_comment_candidates",
        lambda *_args, **_kwargs: {"status": "completed"},
    )

    def fake_naver(*_args, progress=None, **_kwargs):
        progress({
            "event": "naver_comments_done", "checked": 1, "eligible": 0,
            "inserted": 0, "errors": 0,
        })
        return {"status": "completed", "inserted": 0}

    monkeypatch.setattr("progcons.pipeline.sync_naver_comments", fake_naver)
    events = []

    _comments_stage(settings, object(), progress=events.append)

    assert [event["event"] for event in events] == [
        "naver_comments_done", "comment_inbox_start", "comment_inbox_done",
    ]
    for event in events:
        _progress_printer(event)
    output = capsys.readouterr().err
    assert output.index("NAVER 댓글 처리 완료") < output.index("댓글 inbox 파일 확인·적재 중")
    assert output.index("댓글 inbox 파일 확인·적재 중") < output.index("댓글 inbox completed")


def test_prepare_release_reuses_cohort_registration_from_pipeline(tmp_path, monkeypatch):
    monkeypatch.setattr("progcons.article_bodies.hydrate_latest_articles", lambda *a, **k: {})
    registrations = []
    dedupe_calls = []
    monkeypatch.setattr(
        "progcons.research_cohort.register_latest_topics",
        lambda *_args: registrations.append(True),
    )
    monkeypatch.setattr(
        "progcons.publication_dedup.dedupe_published_topics",
        lambda *_args, **kwargs: (
            dedupe_calls.append(kwargs["research_families_current"]) or {"removed_count": 0}
        ),
    )

    def no_candidates(*_args, **_kwargs):
        raise NoPublishableTopics("분석 대상 없음", {})

    monkeypatch.setattr("progcons.publishing.enqueue_latest_release", no_candidates)
    settings = Settings(_env_file=None)

    with pytest.raises(NoPublishableTopics):
        prepare_latest_release(object(), settings, research_cohort_registered=True)
    assert registrations == []
    assert dedupe_calls == [True]

    with pytest.raises(NoPublishableTopics):
        prepare_latest_release(object(), settings)
    assert registrations == [True]
    assert dedupe_calls == [True, False]

    database_url = f"sqlite:///{tmp_path / 'release-result.db'}"
    factory = build_session_factory(database_url)
    with session_scope(factory) as session:
        session.add(FeedRelease(
            snapshot_at=datetime.now(UTC), release_hash="f" * 64,
            status="empty", expected_count=0, ready_count=0,
        ))
    monkeypatch.setattr(
        "progcons.publishing.enqueue_latest_release",
        lambda *_args, **_kwargs: (1, 1, {}),
    )
    monkeypatch.setattr(
        "progcons.publishing.run_release_jobs",
        lambda *_args, **_kwargs: {"errors": [], "published": True},
    )
    result = prepare_latest_release(factory, settings, research_cohort_registered=True)
    assert result["published_before_dedup"] is True
    assert result["published"] is False
    assert result["final_release_status"] == "empty"
    assert result["retained_topic_ids"] == []
    assert registrations == [True]
    assert dedupe_calls[-2:] == [True, True]


def test_pipeline_respects_analysis_setting_unless_explicitly_overridden(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'pipeline-setting.db'}"
    settings = Settings(
        _env_file=None,
        database_url=database_url,
        openai_api_key=None,
        auto_analyze_topics=False,
        auto_import_comment_files=False,
        auto_collect_naver_comments=False,
    )
    factory = build_session_factory(database_url)
    monkeypatch.setattr("progcons.pipeline.collect_all", lambda *_args, **_kwargs: [])
    monkeypatch.setattr("progcons.pipeline.discover_topics", lambda *_args, **_kwargs: [])

    automatic = run_full_pipeline(settings, factory)
    assert automatic["stages"]["publishing"] == {
        "status": "skipped", "reason": "AUTO_ANALYZE_TOPICS=false",
    }

    explicit = run_full_pipeline(settings, factory, analyze=True)
    assert explicit["stages"]["publishing"]["status"] == "blocked"

    excluded = run_full_pipeline(
        settings.model_copy(update={"auto_analyze_topics": True}), factory, analyze=False,
    )
    assert excluded["stages"]["publishing"] == {
        "status": "skipped", "reason": "--no-analyze 옵션",
    }


def test_pipeline_rejects_unknown_discovery_method(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'pipeline.db'}"
    settings = Settings(database_url=database_url)
    factory = build_session_factory(database_url)

    with pytest.raises(ValueError, match="tfidf 또는 embedding"):
        run_full_pipeline(settings, factory, method="unknown")


def test_no_publishable_topics_is_a_skipped_stage_with_selection(tmp_path, monkeypatch):
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'no-candidates.db'}",
        openai_api_key="test",
    )
    factory = build_session_factory(settings.database_url)
    selection = {
        "latest_snapshot_topics": 70,
        "comment_eligible_topics": 19,
        "unique_candidate_families": 11,
        "already_published_family_topics": 8,
        "decision_ledger_rejected_topics": 3,
        "selected_topics": 0,
    }

    def no_candidates(*_args, **_kwargs):
        raise NoPublishableTopics("이미 게시 또는 활성 판정으로 제외", selection)

    monkeypatch.setattr("progcons.research_cohort.register_latest_topics", lambda *_: None)
    monkeypatch.setattr("progcons.publication_dedup.dedupe_published_topics", lambda *_, **__: {})
    monkeypatch.setattr("progcons.publishing.enqueue_latest_release", no_candidates)
    events = []

    result = _prepare_stage(settings, factory, progress=events.append)

    assert result == {"status": "skipped", "reason": "이미 게시 또는 활성 판정으로 제외", "selection": selection}
    assert any(
        event["event"] == "prepare_stage_skipped" and event["selection"] == selection
        for event in events
    )
    assert not any(event["event"] == "prepare_stage_failed" for event in events)


def test_skipped_candidate_log_shows_reason_and_counts(capsys):
    _progress_printer({
        "event": "prepare_stage_skipped",
        "stage": "최신 이슈 후보 선별·작업 큐 생성",
        "duration_seconds": 0.1,
        "reason": "모두 기존 게시 family 또는 활성 판정으로 제외",
        "selection": {
            "latest_snapshot_topics": 70,
            "comment_eligible_topics": 19,
            "unique_candidate_families": 11,
            "already_published_family_topics": 8,
            "decision_ledger_rejected_topics": 3,
            "selected_topics": 0,
        },
    })
    log = capsys.readouterr().err
    assert "건너뜀" in log and "댓글 통과 19개" in log
    assert "기존 게시 8개" in log and "판정 제외 3개" in log
    assert "사유: 모두 기존 게시 family" in log
