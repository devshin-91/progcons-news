import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from typer.testing import CliRunner

from progcons.analysis_schemas import TopicOpinionBundle
from progcons.cli import app
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.feed_service import home_payload
from progcons.gpt_client import StructuredResponseError
from progcons.models import (
    AnalysisJob,
    Article,
    Comment,
    CommentAnalysisRecord,
    FeedRelease,
    Topic,
    TopicAnalysisArtifact,
    TopicArticle,
    TopicOpinionRecord,
    TopicPublication,
)
from progcons.presentation_service import load_topic_detail, load_topic_opinion
from progcons.publishing import (
    JobClaim,
    _finish_job,
    backfill_publications,
    claim_next_job,
    enqueue_latest_release,
    finalize_release,
    resume_stalled_release_jobs,
    retry_failed_release_jobs,
    run_release_jobs,
    topic_input_state,
)
from progcons.ui_support import demo_payload


@pytest.mark.parametrize("recovery", ["retry", "resume"])
def test_partial_release_stays_public_and_recovery_reuses_successful_artifact(
    tmp_path, monkeypatch, recovery
):
    settings = Settings(_env_file=None, rights_profile="research",
        database_url=f"sqlite:///{tmp_path / 'partial.db'}", openai_api_key="test",
        min_comments_per_article=0, analysis_job_timeout_minutes=120)
    factory = build_session_factory(settings.database_url)
    _seed_topics(factory)
    release_id, _, _ = enqueue_latest_release(factory, settings)
    with session_scope(factory) as session:
        ids = list(session.scalars(select(AnalysisJob.topic_id).order_by(AnalysisJob.id)))
    control = {"fail": True, "calls": []}

    class Workflow:
        def __init__(self, *args, **kwargs):
            self.gpt = SimpleNamespace()

        def analyze_topic_with_record(self, topic_id, **kwargs):
            control["calls"].append(topic_id)
            if topic_id == ids[1] and control["fail"]:
                # The first topic is already visible while the second topic is
                # still running, before the final release finalization happens.
                with session_scope(factory) as session:
                    release = session.get(FeedRelease, release_id)
                    assert release.status == "ready" and release.ready_count == 1
                    assert release.published_at is not None
                raise StructuredResponseError("max_output_tokens", {
                    "schema": "CommentBatchAnalysisOutput", "status": "incomplete",
                    "usage": {"input": 200, "output": 8000, "reasoning": 7000}})
            payload = {k: v for k, v in demo_payload()[2][9001].items() if k not in {"status", "model"}}
            payload["topic_id"] = topic_id
            bundle = TopicOpinionBundle.model_validate(payload)
            with session_scope(factory) as session:
                state = topic_input_state(session, settings, topic_id)
                record = TopicOpinionRecord(topic_id=topic_id, article_set_hash=state.article_set_hash,
                    comment_set_hash=state.comment_set_hash, model=settings.openai_synthesis_model,
                    prompt_version=settings.opinion_prompt_version, result_json=bundle.model_dump_json())
                session.add(record)
                session.flush()
                record_id = record.id
            return SimpleNamespace(bundle=bundle, record_id=record_id)

    monkeypatch.setattr("progcons.publishing.OpinionAnalysisWorkflow", Workflow)
    monkeypatch.setattr("progcons.publishing.OpenAIResponsesGPT", lambda *a, **k: SimpleNamespace())
    monkeypatch.setattr("progcons.reader_briefing_service.generate_day_overviews",
                        lambda *a, **k: {"failed": 0})
    first = run_release_jobs(factory, settings, release_id, generate_overviews=False)
    assert first["published"] and first["partial"]
    assert first["job_status_counts"] == {"ready": 1, "failed": 1}
    assert first["error_details"][ids[1]]["reason"] == "max_output_tokens"
    with session_scope(factory) as session:
        release = session.get(FeedRelease, release_id)
        assert release.status == "ready" and release.ready_count == 1
        published_at = release.published_at
        artifact_id = session.scalar(select(AnalysisJob.artifact_id).where(AnalysisJob.topic_id == ids[0]))
    assert load_topic_opinion(factory, ids[0])["topic_id"] == ids[0]

    if recovery == "retry":
        # A second failure must not hide the successful publication.
        again = retry_failed_release_jobs(factory, settings, release_id)
        assert again["published"] and again["partial"] and again["retried_failed_jobs"] == 1
    else:
        with session_scope(factory) as session:
            failed = session.scalar(select(AnalysisJob).where(AnalysisJob.topic_id == ids[1]))
            failed.status = "running"
            failed.worker_id = "stopped-worker"
            failed.started_at = datetime.now(UTC)
        with pytest.raises(ValueError, match="제한 시간 내 running"):
            resume_stalled_release_jobs(factory, settings, release_id)
        with session_scope(factory) as session:
            failed = session.scalar(select(AnalysisJob).where(AnalysisJob.topic_id == ids[1]))
            failed.started_at = datetime.now(UTC) - timedelta(hours=3)

    control["fail"] = False
    result = (retry_failed_release_jobs if recovery == "retry" else resume_stalled_release_jobs)(
        factory, settings, release_id)
    assert result["published"] and not result["partial"]
    assert result["job_status_counts"] == {"ready": 2}
    assert control["calls"].count(ids[0]) == 1
    with session_scope(factory) as session:
        release = session.get(FeedRelease, release_id)
        assert release.published_at == published_at and release.ready_count == 2
        assert session.scalar(select(AnalysisJob.artifact_id).where(AnalysisJob.topic_id == ids[0])) == artifact_id
        assert session.scalar(select(func.count()).select_from(TopicPublication)) == 2
        assert session.scalar(select(func.count()).select_from(TopicAnalysisArtifact)) == 2


def _seed_topics(factory) -> None:
    snapshot_at = datetime.now(UTC)
    with session_scope(factory) as session:
        for index in range(2):
            article = Article(
                source_id="demo",
                source_kind="rss",
                publisher=f"언론사 {index}",
                category="politics",
                title=f"기사 {index}",
                summary="요약",
                body="본문",
                url=f"https://example.com/{index}",
                canonical_url=f"https://example.com/{index}",
                published_at=snapshot_at,
                content_hash=str(index) * 64,
                engagement=0,
            )
            session.add(article)
            session.flush()
            topic = Topic(
                snapshot_at=snapshot_at,
                category="politics",
                cluster_key=f"topic-{index}",
                label=f"이슈 {index}",
                keywords="이슈",
                article_count=1,
                publisher_count=1,
                volume_score=1,
                growth_score=1,
                diversity_score=1,
                engagement_score=0,
                issue_score=1 - index * 0.1,
            )
            session.add(topic)
            session.flush()
            session.add(TopicArticle(topic_id=topic.id, article_id=article.id))


def test_jobs_are_claimed_once_and_building_release_is_hidden(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'publishing.db'}"
    settings = Settings(
        database_url=database_url,
        openai_api_key="test",
        min_comments_per_article=0,
    )
    factory = build_session_factory(database_url)
    _seed_topics(factory)

    release_id, count, selection = enqueue_latest_release(factory, settings)
    assert count == 2
    assert selection["selected_topics"] == 2
    assert selection["queued_jobs"] == 2

    first = claim_next_job(factory, release_id, "worker-1")
    second = claim_next_job(factory, release_id, "worker-2")
    third = claim_next_job(factory, release_id, "worker-3")

    assert first is not None
    assert second is not None
    assert first.id != second.id
    assert third is None

    with session_scope(factory) as session:
        assert session.scalar(select(func.count()).select_from(AnalysisJob)) == 2
        release = session.get(FeedRelease, release_id)
        assert release.status == "building"
        assert home_payload(session, settings)["top_issues"] == []
        unpublished_id = session.scalar(select(Topic.id).order_by(Topic.id))

    with pytest.raises(ValueError, match="아직 게시되지 않았습니다"):
        load_topic_detail(factory, unpublished_id)

    same_release_id, _, _ = enqueue_latest_release(factory, settings)
    assert same_release_id == release_id
    with session_scope(factory) as session:
        assert session.scalar(select(func.count()).select_from(AnalysisJob)) == 2


def test_changed_input_fails_before_any_gpt_analysis(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'changed-input.db'}"
    settings = Settings(
        database_url=database_url, openai_api_key="test", min_comments_per_article=0
    )
    factory = build_session_factory(database_url)
    _seed_topics(factory)

    release_id, _, _ = enqueue_latest_release(factory, settings, limit=1)
    with session_scope(factory) as session:
        job = session.scalar(select(AnalysisJob).where(AnalysisJob.release_id == release_id))
        article_id = session.scalar(
            select(TopicArticle.article_id).where(TopicArticle.topic_id == job.topic_id)
        )
        session.get(Article, article_id).content_hash = "z" * 64
        topic_id = job.topic_id

    result = run_release_jobs(factory, settings, release_id)
    assert "입력 또는 분석 설정이 변경" in result["errors"][topic_id]
    with session_scope(factory) as session:
        job = session.scalar(select(AnalysisJob).where(AnalysisJob.release_id == release_id))
        assert job.status == "failed"
        assert job.error == result["errors"][topic_id]


def test_inspect_commands_show_persisted_release_and_topic_status(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'inspect.db'}"
    settings = Settings(database_url=database_url, min_comments_per_article=0)
    factory = build_session_factory(database_url)
    _seed_topics(factory)
    release_id, _, _ = enqueue_latest_release(factory, settings, limit=1)
    with session_scope(factory) as session:
        topic_id = session.scalar(
            select(AnalysisJob.topic_id).where(AnalysisJob.release_id == release_id)
        )

    monkeypatch.setattr("progcons.cli.context", lambda: (settings, factory))
    monkeypatch.setattr("progcons.cli.read_context", lambda: (settings, factory))
    runner = CliRunner()
    feed_result = runner.invoke(app, ["inspect-feed", str(release_id)])
    recent_result = runner.invoke(app, ["list-feeds", "--limit", "5"])
    topic_result = runner.invoke(app, ["inspect-topic", str(topic_id)])

    assert feed_result.exit_code == 0
    assert json.loads(feed_result.stdout)["jobs"][0]["status"] == "queued"
    assert json.loads(feed_result.stdout)["publication_count"] == 0
    assert recent_result.exit_code == 0, recent_result.exception
    assert json.loads(recent_result.stdout)[0]["release_id"] == release_id
    assert json.loads(recent_result.stdout)[0]["job_status_counts"] == {"queued": 1}
    assert topic_result.exit_code == 0
    topic_payload = json.loads(topic_result.stdout)
    assert topic_payload["latest_job"]["release_id"] == release_id
    assert topic_payload["opinion"] is None


def test_retry_feed_requeues_only_failed_jobs(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'retry.db'}"
    settings = Settings(
        database_url=database_url, openai_api_key="test", min_comments_per_article=0
    )
    factory = build_session_factory(database_url)
    _seed_topics(factory)
    release_id, _, _ = enqueue_latest_release(factory, settings)
    with session_scope(factory) as session:
        jobs = list(session.scalars(select(AnalysisJob).order_by(AnalysisJob.id)))
        jobs[0].status = "failed"
        jobs[0].error = "RuntimeError: 파싱 실패"
        jobs[1].status = "excluded"

    seen = {}

    def fake_run(factory_arg, settings_arg, selected_release_id, *, progress):
        with session_scope(factory_arg) as session:
            seen["statuses"] = list(
                session.scalars(select(AnalysisJob.status).order_by(AnalysisJob.id))
            )
        return {"release_id": selected_release_id, "errors": {}, "published": False}

    monkeypatch.setattr("progcons.publishing.run_release_jobs", fake_run)
    result = retry_failed_release_jobs(factory, settings, release_id)
    assert seen["statuses"] == ["queued", "excluded"]
    assert result["retried_failed_jobs"] == 1


def test_resume_feed_reclaims_only_timed_out_running_work(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'resume.db'}"
    settings = Settings(
        database_url=database_url, openai_api_key="test", min_comments_per_article=0,
        analysis_job_timeout_minutes=120,
    )
    factory = build_session_factory(database_url)
    _seed_topics(factory)
    release_id, _, _ = enqueue_latest_release(factory, settings)
    with session_scope(factory) as session:
        jobs = list(session.scalars(select(AnalysisJob).order_by(AnalysisJob.id)))
        jobs[0].status = "ready"
        jobs[1].status = "running"
        jobs[1].worker_id = "stopped-worker"
        jobs[1].started_at = datetime.now(UTC) - timedelta(hours=3)

    seen = {}

    def fake_run(factory_arg, settings_arg, selected_release_id, *, progress):
        with session_scope(factory_arg) as session:
            seen["statuses"] = list(
                session.scalars(select(AnalysisJob.status).order_by(AnalysisJob.id))
            )
        return {"release_id": selected_release_id, "errors": {}, "published": False}

    monkeypatch.setattr("progcons.publishing.run_release_jobs", fake_run)
    result = resume_stalled_release_jobs(factory, settings, release_id)
    assert result["reclaimed_stale_jobs"] == 1
    assert seen["statuses"] == ["ready", "queued"]


def test_resume_feed_does_not_reclaim_recent_work(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'recent.db'}"
    settings = Settings(
        database_url=database_url, openai_api_key="test", min_comments_per_article=0,
    )
    factory = build_session_factory(database_url)
    _seed_topics(factory)
    release_id, _, _ = enqueue_latest_release(factory, settings, limit=1)
    claim = claim_next_job(factory, release_id, "active-worker")
    assert claim is not None
    monkeypatch.setattr(
        "progcons.publishing.run_release_jobs",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not run")),
    )
    try:
        resume_stalled_release_jobs(factory, settings, release_id)
    except ValueError as exc:
        assert "running" in str(exc)
    else:
        raise AssertionError("fresh running work must remain claimed")
    with session_scope(factory) as session:
        assert session.get(AnalysisJob, claim.id).status == "running"


def test_home_feed_uses_current_seoul_calendar_day_and_exposes_publish_time(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'daily-feed.db'}"
    settings = Settings(category_agents_enabled=False,database_url=database_url, min_comments_per_article=0)
    factory = build_session_factory(database_url)
    _seed_topics(factory)

    _, _, opinions, _ = demo_payload()
    with session_scope(factory) as session:
        topics = list(session.scalars(select(Topic).order_by(Topic.id)))
        topic = topics[0]
        bundle = {
            key: value for key, value in opinions[9001].items() if key not in {"status", "model"}
        }
        bundle["topic_id"] = topic.id
        artifact = TopicAnalysisArtifact(
            topic_id=topic.id,
            input_hash="d" * 64,
            bundle_json=json.dumps(bundle, ensure_ascii=False),
            article_framings_json="[]",
        )
        release = FeedRelease(
            snapshot_at=topic.snapshot_at,
            release_hash="t" * 64,
            status="ready",
            expected_count=1,
            ready_count=1,
            published_at=datetime(2026, 9, 20, 14, 59, tzinfo=UTC),
        )
        session.add_all([artifact, release])
        session.flush()
        session.add(
            TopicPublication(
                release_id=release.id,
                topic_id=topic.id,
                artifact_id=artifact.id,
            )
        )
        older_bundle = dict(bundle)
        older_bundle["topic_id"] = topics[1].id
        older_artifact = TopicAnalysisArtifact(
            topic_id=topics[1].id,
            input_hash="o" * 64,
            bundle_json=json.dumps(older_bundle, ensure_ascii=False),
            article_framings_json="[]",
        )
        older_release = FeedRelease(
            snapshot_at=topics[1].snapshot_at,
            release_hash="o" * 64,
            status="ready",
            expected_count=1,
            ready_count=1,
            published_at=datetime(2026, 9, 20, 13, 0, tzinfo=UTC),
        )
        session.add_all([older_artifact, older_release])
        session.flush()
        session.add(
            TopicPublication(
                release_id=older_release.id,
                topic_id=topics[1].id,
                artifact_id=older_artifact.id,
            )
        )
        release_id = release.id

    # 14:59 UTC is 23:59 on the previous Seoul calendar day.
    previous_day = datetime(2026, 9, 20, 14, 59, tzinfo=UTC)
    now = datetime(2026, 9, 20, 15, 30, tzinfo=UTC)
    with session_scope(factory) as session:
        previous_day_home = home_payload(session, settings, now=previous_day)
        assert [item["topic_id"] for item in previous_day_home["top_issues"]] == [
            topic.id, topics[1].id,
        ]
        assert [item["topic_id"] for item in previous_day_home["categories"]["politics"]] == [
            topic.id, topics[1].id,
        ]
        assert all(previous_day_home["categories"].values())

        # Historical READY posts survive stricter runtime gates introduced later.
        stricter_settings = settings.model_copy(update={"min_comments_per_article": 300})
        stricter_home = home_payload(session, stricter_settings, now=previous_day)
        assert [item["topic_id"] for item in stricter_home["categories"]["politics"]] == [
            topic.id, topics[1].id,
        ]
        assert all(stricter_home["categories"].values())

        release = session.get(FeedRelease, release_id)
        release.published_at = datetime(2026, 9, 20, 15, 0, tzinfo=UTC)

    # 15:00 UTC is 00:00 on today's Seoul calendar day.
    with session_scope(factory) as session:
        home = home_payload(session, settings, now=now)
        assert home["feed_date"] == "2026-09-21"
        assert len(home["top_issues"]) == 1
        assert home["top_issues"][0]["published_at"] == datetime(2026, 9, 20, 15, 0, tzinfo=UTC)
        # Eligibility is decided at publication, even if live settings change later.
        stricter_home = home_payload(session, stricter_settings, now=now)
        assert [item["topic_id"] for item in stricter_home["top_issues"]] == [topic.id]

    monkeypatch.setattr("progcons.cli.context", lambda: (settings, factory))
    monkeypatch.setattr("progcons.cli.read_context", lambda: (settings, factory))
    result = CliRunner().invoke(app, ["show-home", "--briefing-date", "2026-09-20"])
    assert result.exit_code == 0, result.exception
    assert json.loads(result.stdout)["feed_date"] == "2026-09-20"
    assert [item["topic_id"] for item in json.loads(result.stdout)["top_issues"]] == [
        topics[1].id
    ]
    inspection = CliRunner().invoke(app, ["inspect-feed", str(release_id)])
    assert inspection.exit_code == 0, inspection.exception
    assert json.loads(inspection.stdout)["published_topic_ids"] == [topic.id]
    dated = CliRunner().invoke(app, ["list-feeds", "--briefing-date", "2026-09-20"])
    assert dated.exit_code == 0, dated.exception
    assert [item["release_id"] for item in json.loads(dated.stdout)] == [older_release.id]
    assert json.loads(dated.stdout)[0]["publication_count"] == 1


def test_legacy_analysis_is_backfilled_and_published_without_gpt(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'legacy.db'}"
    settings = Settings(database_url=database_url, min_comments_per_article=0)
    factory = build_session_factory(database_url)
    _seed_topics(factory)

    with session_scope(factory) as session:
        _, _, opinions, _ = demo_payload()
        topics = list(session.scalars(select(Topic).order_by(Topic.id)))
        for topic in topics:
            state = topic_input_state(session, settings, topic.id)
            bundle = {
                key: value
                for key, value in opinions[9001].items()
                if key not in {"status", "model"}
            }
            bundle["topic_id"] = topic.id
            session.add(
                TopicOpinionRecord(
                    topic_id=topic.id,
                    article_set_hash=state.article_set_hash,
                    comment_set_hash=state.comment_set_hash,
                    model=settings.openai_synthesis_model,
                    prompt_version=settings.opinion_prompt_version,
                    result_json=json.dumps(bundle, ensure_ascii=False),
                )
            )
        topic_id = topics[0].id

    result = backfill_publications(factory, settings)
    assert result == {"artifacts": 2, "releases": 1}
    with session_scope(factory) as session:
        home = home_payload(session, settings, category_limit=1)
        assert {row["topic_id"] for row in home["all_categories"]["politics"]} == {topic.id for topic in topics}
        assert home["top_issues"] == []  # Only a Manager edition can rank these posts.
        assert len(home["categories"]["politics"]) == 1
        assert home["category_has_more"]["politics"] is True

    opinion = load_topic_opinion(factory, topic_id)
    assert opinion is not None
    assert opinion["topic_id"] == topic_id


def test_published_visuals_restore_truncated_viewpoint_without_gpt(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'keywords.db'}"
    settings = Settings(database_url=database_url, min_comments_per_article=0)
    factory = build_session_factory(database_url)
    _seed_topics(factory)

    with session_scope(factory) as session:
        topic = session.scalar(select(Topic).order_by(Topic.id))
        article = session.scalar(
            select(Article).join(TopicArticle).where(TopicArticle.topic_id == topic.id)
        )
        _, _, opinions, _ = demo_payload()
        bundle = {
            key: value for key, value in opinions[9001].items() if key not in {"status", "model"}
        }
        bundle["topic_id"] = topic.id
        bundle["comment_analysis_count"] = 2
        bundle["comment_orientation_counts"] = {"progressive": 1, "conservative": 1}
        bundle["keyword_impacts"] = [
            impact for impact in bundle["keyword_impacts"]
            if impact["orientation"] == "conservative"
        ]
        bundle["keyword_relations"] = []
        record = TopicOpinionRecord(
            topic_id=topic.id,
            article_set_hash="a" * 64,
            comment_set_hash="c" * 64,
            model=settings.openai_synthesis_model,
            prompt_version=settings.opinion_prompt_version,
            result_json=json.dumps(bundle, ensure_ascii=False),
        )
        session.add(record)
        session.flush()
        artifact = TopicAnalysisArtifact(
            topic_id=topic.id,
            opinion_record_id=record.id,
            input_hash="k" * 64,
            bundle_json=record.result_json,
            article_framings_json="[]",
        )
        release = FeedRelease(
            snapshot_at=topic.snapshot_at,
            release_hash="r" * 64,
            status="ready",
            expected_count=1,
            ready_count=1,
            published_at=datetime.now(UTC),
        )
        session.add_all([artifact, release])
        session.flush()
        session.add(TopicPublication(
            release_id=release.id, topic_id=topic.id, artifact_id=artifact.id,
        ))
        for index, orientation in enumerate(("progressive", "conservative")):
            comment = Comment(
                article_id=article.id,
                platform="test",
                external_id=f"viewpoint-{index}",
                body=f"{orientation}주장 {orientation}근거",
                posted_at=datetime.now(UTC),
                content_hash=str(index) * 64,
            )
            session.add(comment)
            session.flush()
            session.add(CommentAnalysisRecord(
                topic_id=topic.id,
                comment_id=comment.id,
                content_hash=comment.content_hash,
                model=settings.openai_comment_model,
                prompt_version=settings.comment_prompt_version,
                result_json=json.dumps({
                    "comment_id": comment.id,
                    "issue_relevance": 0.9,
                    "orientation": orientation,
                    "confidence": 0.9,
                    "target": "이슈",
                    "stance": "support",
                    "theme": "쟁점",
                    "keywords": [f"{orientation}주장", f"{orientation}근거"],
                }, ensure_ascii=False),
            ))
        topic_id = topic.id

    opinion = load_topic_opinion(factory, topic_id, settings)
    assert {item["orientation"] for item in opinion["keyword_impacts"]} == {
        "progressive", "conservative"
    }
    assert {item["orientation"] for item in opinion["keyword_relations"]} == {
        "progressive", "conservative"
    }
    with session_scope(factory) as session:
        for comment in session.scalars(select(Comment)):
            comment.body = ""
    archived = load_topic_opinion(factory, topic_id, settings)
    assert archived["keyword_impacts"] == opinion["keyword_impacts"]
    assert archived["keyword_relations"] == opinion["keyword_relations"]
    with session_scope(factory) as session:
        artifact = session.scalar(select(TopicAnalysisArtifact).where(TopicAnalysisArtifact.topic_id == topic_id))
        payload = json.loads(artifact.bundle_json)
        payload.update(keyword_validation="source_verified", keyword_impacts=[], keyword_relations=[])
        artifact.bundle_json = json.dumps(payload, ensure_ascii=False)
    verified_empty = load_topic_opinion(factory, topic_id, settings)
    assert verified_empty["keyword_impacts"] == []
    assert verified_empty["keyword_display_basis"] == "publication_snapshot"


def test_only_topics_with_one_article_having_300_comments_are_enqueued(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'comment-gate.db'}"
    settings = Settings(
        database_url=database_url,
        openai_api_key="test",
        min_comments_per_article=300,
    )
    factory = build_session_factory(database_url)
    _seed_topics(factory)

    with session_scope(factory) as session:
        articles = list(session.scalars(select(Article).order_by(Article.id)))
        for index in range(300):
            session.add(
                Comment(
                    article_id=articles[0].id,
                    platform="test",
                    external_id=f"eligible-{index}",
                    body=f"댓글 {index}",
                    posted_at=datetime.now(UTC),
                    like_count=0,
                    reply_count=0,
                    content_hash=f"{index:064x}",
                )
            )

    release_id, count, _ = enqueue_latest_release(factory, settings)

    assert count == 1
    with session_scope(factory) as session:
        jobs = list(
            session.scalars(select(AnalysisJob).where(AnalysisJob.release_id == release_id))
        )
        assert len(jobs) == 1


def test_release_respects_published_topic_limit_per_category(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'category-limit.db'}"
    settings = Settings(
        database_url=database_url,
        openai_api_key="test",
        min_comments_per_article=0,
        published_topics_per_category=1,
    )
    factory = build_session_factory(database_url)
    _seed_topics(factory)

    release_id, count, selection = enqueue_latest_release(factory, settings)

    assert count == 1
    assert selection["category_cap_rejected_topics"] == 1
    with session_scope(factory) as session:
        jobs = list(
            session.scalars(select(AnalysisJob).where(AnalysisJob.release_id == release_id))
        )
        assert len(jobs) == 1


def test_backfill_excludes_topic_without_both_perspectives(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'perspective-gate.db'}"
    settings = Settings(database_url=database_url, min_comments_per_article=0, require_both_perspectives=True)
    factory = build_session_factory(database_url)
    _seed_topics(factory)

    with session_scope(factory) as session:
        _, _, opinions, _ = demo_payload()
        topics = list(session.scalars(select(Topic).order_by(Topic.id)))
        for index, topic in enumerate(topics):
            state = topic_input_state(session, settings, topic.id)
            bundle = {
                key: value
                for key, value in opinions[9001].items()
                if key not in {"status", "model"}
            }
            bundle["topic_id"] = topic.id
            if index == 1:
                bundle["framing"]["conservative_claims"] = []
            session.add(
                TopicOpinionRecord(
                    topic_id=topic.id,
                    article_set_hash=state.article_set_hash,
                    comment_set_hash=state.comment_set_hash,
                    model=settings.openai_synthesis_model,
                    prompt_version=settings.opinion_prompt_version,
                    result_json=json.dumps(bundle, ensure_ascii=False),
                )
            )

    result = backfill_publications(factory, settings)

    assert result == {"artifacts": 1, "releases": 1}
    with session_scope(factory) as session:
        home = home_payload(session, settings)
        assert len(home["all_categories"]["politics"]) == 1
        assert home["all_categories"]["politics"][0]["topic_id"] == topics[0].id

    release_id, _, _ = enqueue_latest_release(factory, settings)
    with session_scope(factory) as session:
        cached_job = session.scalar(
            select(AnalysisJob).where(
                AnalysisJob.release_id == release_id,
                AnalysisJob.topic_id == topics[1].id,
            )
        )
        assert cached_job is not None
        assert cached_job.force_recompute is False


def test_finished_one_sided_job_is_excluded_without_artifact(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'excluded-job.db'}"
    settings = Settings(database_url=database_url, min_comments_per_article=0, require_both_perspectives=True)
    factory = build_session_factory(database_url)
    _seed_topics(factory)

    with session_scope(factory) as session:
        topic = session.scalar(select(Topic).order_by(Topic.id))
        state = topic_input_state(session, settings, topic.id)
        release = FeedRelease(
            snapshot_at=topic.snapshot_at,
            release_hash="e" * 64,
            status="building",
            expected_count=1,
        )
        session.add(release)
        session.flush()
        job = AnalysisJob(
            release_id=release.id,
            topic_id=topic.id,
            input_hash=state.input_hash,
            article_set_hash=state.article_set_hash,
            comment_set_hash=state.comment_set_hash,
            status="running",
            worker_id="worker",
        )
        session.add(job)
        session.flush()
        claim = JobClaim(
            id=job.id,
            release_id=release.id,
            topic_id=topic.id,
            input_hash=state.input_hash,
            article_set_hash=state.article_set_hash,
            comment_set_hash=state.comment_set_hash,
            force_recompute=False,
        )
        release_id = release.id

    _, _, opinions, _ = demo_payload()
    payload = json.loads(json.dumps(opinions[9001], ensure_ascii=False))
    payload["topic_id"] = claim.topic_id
    payload["framing"]["conservative_claims"] = []
    payload.pop("status", None)
    payload.pop("model", None)
    bundle = TopicOpinionBundle.model_validate(payload)

    assert _finish_job(factory, settings, claim, "worker", bundle) is None
    assert finalize_release(factory, release_id) is False

    with session_scope(factory) as session:
        job = session.get(AnalysisJob, claim.id)
        release = session.get(FeedRelease, release_id)
        assert job.status == "excluded"
        assert "보수 주장" in job.error
        assert release.status == "empty"
        assert session.scalar(select(func.count()).select_from(TopicAnalysisArtifact)) == 0


def test_finished_job_uses_explicit_persisted_opinion_record(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'persisted-opinion.db'}"
    settings = Settings(database_url=database_url, min_comments_per_article=0)
    factory = build_session_factory(database_url)
    _seed_topics(factory)

    _, _, opinions, _ = demo_payload()
    with session_scope(factory) as session:
        topic = session.scalar(select(Topic).order_by(Topic.id))
        state = topic_input_state(session, settings, topic.id)
        payload = {
            key: value for key, value in opinions[9001].items() if key not in {"status", "model"}
        }
        payload["topic_id"] = topic.id
        bundle = TopicOpinionBundle.model_validate(payload)
        record = TopicOpinionRecord(
            topic_id=topic.id,
            article_set_hash=state.article_set_hash,
            comment_set_hash=state.comment_set_hash,
            model=settings.openai_synthesis_model,
            prompt_version=settings.opinion_prompt_version,
            result_json=bundle.model_dump_json(),
        )
        release = FeedRelease(
            snapshot_at=topic.snapshot_at,
            release_hash="r" * 64,
            status="building",
            expected_count=1,
        )
        session.add_all([record, release])
        session.flush()
        job = AnalysisJob(
            release_id=release.id,
            topic_id=topic.id,
            input_hash=state.input_hash,
            article_set_hash=state.article_set_hash,
            comment_set_hash=state.comment_set_hash,
            status="running",
            worker_id="worker",
        )
        session.add(job)
        session.flush()
        claim = JobClaim(
            id=job.id,
            release_id=release.id,
            topic_id=topic.id,
            input_hash=state.input_hash,
            article_set_hash=state.article_set_hash,
            comment_set_hash=state.comment_set_hash,
            force_recompute=False,
        )
        record_id = record.id

    artifact_id = _finish_job(
        factory,
        settings,
        claim,
        "worker",
        bundle,
        opinion_record_id=record_id,
    )

    assert artifact_id is not None
    with session_scope(factory) as session:
        job = session.get(AnalysisJob, claim.id)
        artifact = session.get(TopicAnalysisArtifact, artifact_id)
        assert job.status == "ready"
        assert job.artifact_id == artifact_id
        assert artifact.opinion_record_id == record_id


def test_credit_exhaustion_stops_after_one_attempt_and_preserves_the_queue(tmp_path, monkeypatch):
    from progcons.credit_recovery import credit_failure_releases
    settings = Settings(_env_file=None, rights_profile='research',
        database_url=f'sqlite:///{tmp_path / "quota.db"}', openai_api_key='test',
        min_comments_per_article=0)
    factory = build_session_factory(settings.database_url)
    _seed_topics(factory)
    release_id, _, _ = enqueue_latest_release(factory, settings)
    calls = []
    def fail(topic_id, **kwargs):
        calls.append(topic_id)
        raise RuntimeError('insufficient_quota: no prepaid credits')
    monkeypatch.setattr('progcons.publishing.OpinionAnalysisWorkflow',
        lambda *a, **k: SimpleNamespace(analyze_topic_with_record=fail, gpt=None))
    monkeypatch.setattr('progcons.publishing.OpenAIResponsesGPT', lambda *a, **k: None)
    result = run_release_jobs(factory, settings, release_id)
    assert result['stopped_by_credit'] and len(calls) == 1
    assert result['job_status_counts'] == {'failed': 1, 'queued': 1}
    rows = credit_failure_releases(factory)
    assert len(rows) == 1 and rows[0]['credit_failed_jobs'] == 1
    assert rows[0]['other_failed_jobs'] == 0
    with session_scope(factory) as session:
        assert session.get(FeedRelease, release_id).status == 'building'


def test_bulk_credit_retry_defaults_to_preview_without_api_calls(tmp_path, monkeypatch):
    from progcons import cli
    settings = Settings(_env_file=None, rights_profile='research',
        database_url=f'sqlite:///{tmp_path / "preview.db"}', openai_api_key='test',
        min_comments_per_article=0)
    factory = build_session_factory(settings.database_url)
    _seed_topics(factory)
    release_id, _, _ = enqueue_latest_release(factory, settings)
    with session_scope(factory) as session:
        job = session.scalar(select(AnalysisJob).order_by(AnalysisJob.id))
        job.status, job.error = 'failed', 'insufficient_quota'
    monkeypatch.setattr(cli, 'read_context', lambda: (settings, factory))
    monkeypatch.setattr(cli, 'retry_failed_release_jobs',
        lambda *a, **k: pytest.fail('preview must not retry'))
    result = CliRunner().invoke(app, ['retry-credit-failures'])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data['mode'] == 'preview' and data['selected_release_ids'] == [release_id]
    with session_scope(factory) as session:
        assert session.scalar(select(AnalysisJob.status).order_by(AnalysisJob.id)) == 'failed'


def test_luna_batch_wait_is_durable_and_resumes_only_completed_requests(tmp_path, monkeypatch, capsys):
    from progcons.cli import _progress_printer
    from progcons.llm_batch import resume_waiting_releases
    from progcons.llm_state import BatchPending, RouterState
    settings = Settings(_env_file=None, rights_profile='research',
        database_url=f"sqlite:///{tmp_path / 'batch-publication.db'}", openai_api_key='test',
        min_comments_per_article=0, llm_routing_mode='free_first_batch',
        llm_state_file=tmp_path / 'llm.db')
    factory = build_session_factory(settings.database_url)
    _seed_topics(factory)
    release_id, _, _ = enqueue_latest_release(factory, settings)
    state = RouterState(settings)
    calls = []
    events = []
    def progress(event):
        events.append(event)
        _progress_printer(event)
    class Workflow:
        def __init__(self, *args, **kwargs):
            self.gpt = SimpleNamespace()
        def analyze_topic_with_record(self, topic_id, **kwargs):
            calls.append(topic_id)
            key = str(topic_id)
            request = state.request(key)
            if not request or request['status'] != 'completed':
                state.enqueue(key, {})
                raise BatchPending(key)
            payload = {k: v for k, v in demo_payload()[2][9001].items() if k not in {'status', 'model'}}
            payload['topic_id'] = topic_id
            bundle = TopicOpinionBundle.model_validate(payload)
            with session_scope(factory) as session:
                current = topic_input_state(session, settings, topic_id)
                record = TopicOpinionRecord(topic_id=topic_id, article_set_hash=current.article_set_hash,
                    comment_set_hash=current.comment_set_hash, model=settings.openai_synthesis_model,
                    prompt_version=settings.opinion_prompt_version, result_json=bundle.model_dump_json())
                session.add(record)
                session.flush()
                record_id = record.id
            return SimpleNamespace(bundle=bundle, record_id=record_id)
    monkeypatch.setattr('progcons.publishing.OpinionAnalysisWorkflow', Workflow)
    monkeypatch.setattr('progcons.publishing.OpenAIResponsesGPT', lambda *a, **k: SimpleNamespace())
    first = run_release_jobs(factory, settings, release_id, generate_overviews=False, progress=progress)
    assert first['errors'] == {}
    assert first['job_status_counts'] == {'waiting_batch': 2}
    waits = [event for event in events if event['event'] == 'topic_done']
    assert [(event['index'], event['total']) for event in waits] == [(1, 2), (2, 2)]
    assert all(event['status'] == 'waiting_batch' and event['eta_seconds'] is None
               and event['duration_seconds'] >= 0 for event in waits)
    assert '완료 시각 미정' in capsys.readouterr().err
    with session_scope(factory) as session:
        assert session.get(FeedRelease, release_id).status == 'building'
    assert resume_waiting_releases(settings, factory) == []
    first_topic = calls[0]
    state.result(str(first_topic), {})
    result = resume_waiting_releases(settings, factory, progress=progress)
    assert result[0]['published'] and result[0]['partial']
    assert result[0]['job_status_counts'] == {'ready': 1, 'waiting_batch': 1}
    assert calls.count(first_topic) == 2
    assert resume_waiting_releases(settings, factory) == []
    assert calls.count(first_topic) == 2
