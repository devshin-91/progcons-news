import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.models import (
    Article,
    FeedRelease,
    ResearchCohortTopic,
    Topic,
    TopicAnalysisArtifact,
    TopicArticle,
    TopicOpinionRecord,
    TopicPublication,
)
from progcons.publication_dedup import dedupe_published_topics
from progcons.publishing import (
    backfill_publications,
    enqueue_latest_release,
    pipeline_input_hash,
)
from progcons.research_cohort import register_topic_ids
from progcons.ui_support import demo_payload


def _topic(snapshot_at: datetime, category: str, suffix: str, strength: int) -> Topic:
    return Topic(
        snapshot_at=snapshot_at,
        category=category,
        cluster_key=f"cluster-{suffix}",
        label="한반도 평화 정상회담 공동 발표",
        keywords="한반도 평화 정상회담 공동 발표",
        article_count=strength,
        publisher_count=strength,
        volume_score=0.5,
        growth_score=0.5,
        diversity_score=0.5,
        engagement_score=0.5,
        issue_score=0.4 + strength / 100,
    )


def _artifact(topic_id: int, suffix: str, analyzed_comments: int) -> TopicAnalysisArtifact:
    _, _, opinions, _ = demo_payload()
    bundle = {key: value for key, value in opinions[9001].items() if key not in {"status", "model"}}
    bundle["topic_id"] = topic_id
    bundle["comment_analysis_count"] = analyzed_comments
    return TopicAnalysisArtifact(
        topic_id=topic_id,
        input_hash=suffix * 64,
        status="success",
        bundle_json=json.dumps(bundle, ensure_ascii=False),
        article_framings_json="[]",
    )


@pytest.mark.parametrize("new_strength,new_comments", [(5, 50), (1, 1)])
def test_published_dedup_keeps_latest_cross_category_family_and_preserves_data(
    tmp_path, new_strength, new_comments
):
    database_url = f"sqlite:///{tmp_path / 'published-dedup.db'}"
    settings = Settings(
        database_url=database_url,
        min_comments_per_article=0,
        research_min_raw_comments=1,
        research_min_relevant_comments=1,
    )
    factory = build_session_factory(database_url)
    now = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)

    with session_scope(factory) as session:
        shared = Article(
            source_id="multi-platform",
            source_kind="google_news",
            publisher="연합뉴스",
            category="politics",
            title="한반도 평화 정상회담 공동 발표",
            summary="정상회담 공동 발표",
            body="본문",
            url="https://example.com/shared",
            canonical_url="https://example.com/shared",
            published_at=now,
            content_hash="a" * 64,
            engagement=10,
        )
        session.add(shared)
        session.flush()
        weaker = _topic(now, "politics", "old", 2)
        stronger = _topic(now + timedelta(hours=1), "international", "new", new_strength)
        session.add_all([weaker, stronger])
        session.flush()
        session.add_all(
            [
                TopicArticle(topic_id=weaker.id, article_id=shared.id),
                TopicArticle(topic_id=stronger.id, article_id=shared.id),
            ]
        )
        old_release = FeedRelease(
            snapshot_at=weaker.snapshot_at,
            release_hash="1" * 64,
            status="ready",
            expected_count=1,
            ready_count=1,
            published_at=now,
        )
        new_release = FeedRelease(
            snapshot_at=stronger.snapshot_at,
            release_hash="2" * 64,
            status="ready",
            expected_count=1,
            ready_count=1,
            published_at=now + timedelta(hours=1),
        )
        session.add_all([old_release, new_release])
        session.flush()
        old_artifact = _artifact(weaker.id, "3", 20)
        new_artifact = _artifact(stronger.id, "4", new_comments)
        old_article_hash, old_comment_hash = "7" * 64, "8" * 64
        new_article_hash, new_comment_hash = "9" * 64, "a" * 64
        old_record = TopicOpinionRecord(
            topic_id=weaker.id,
            article_set_hash=old_article_hash,
            comment_set_hash=old_comment_hash,
            model=settings.openai_synthesis_model,
            prompt_version=settings.opinion_prompt_version,
            status="success",
            result_json=old_artifact.bundle_json,
        )
        new_record = TopicOpinionRecord(
            topic_id=stronger.id,
            article_set_hash=new_article_hash,
            comment_set_hash=new_comment_hash,
            model=settings.openai_synthesis_model,
            prompt_version=settings.opinion_prompt_version,
            status="success",
            result_json=new_artifact.bundle_json,
        )
        session.add_all([old_record, new_record])
        session.flush()
        old_artifact.opinion_record_id = old_record.id
        old_artifact.input_hash = pipeline_input_hash(
            settings,
            weaker.id,
            old_article_hash,
            old_comment_hash,
        )
        new_artifact.opinion_record_id = new_record.id
        new_artifact.input_hash = pipeline_input_hash(
            settings,
            stronger.id,
            new_article_hash,
            new_comment_hash,
        )
        session.add_all([old_artifact, new_artifact])
        session.flush()
        session.add_all(
            [
                TopicPublication(
                    release_id=old_release.id,
                    topic_id=weaker.id,
                    artifact_id=old_artifact.id,
                    published_at=now,
                ),
                TopicPublication(
                    release_id=new_release.id,
                    topic_id=stronger.id,
                    artifact_id=new_artifact.id,
                    published_at=now + timedelta(hours=1),
                ),
            ]
        )
        topic_ids = [weaker.id, stronger.id]
        stronger_id = stronger.id

    preview = dedupe_published_topics(factory, settings, apply=False)
    assert preview["duplicate_families"] == 1
    assert preview["would_remove_count"] == 1
    assert preview["removed_count"] == 0

    applied = dedupe_published_topics(factory, settings, apply=True)
    assert applied["removed_count"] == 1
    assert applied["retained_publications"][0]["topic_id"] == stronger_id

    with session_scope(factory) as session:
        cohorts = list(
            session.scalars(
                select(ResearchCohortTopic).where(ResearchCohortTopic.topic_id.in_(topic_ids))
            )
        )
        assert len({cohort.topic_family_key for cohort in cohorts}) == 1
        assert session.scalar(select(func.count(TopicPublication.id))) == 1
        assert session.scalar(select(func.count(TopicAnalysisArtifact.id))) == 2
        assert session.scalar(select(func.count(Topic.id))) == 2

    backfill_publications(factory, settings)
    with session_scope(factory) as session:
        assert session.scalar(select(func.count(TopicPublication.id))) == 1


def test_enqueue_skips_family_that_is_already_published(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'published-family-skip.db'}"
    settings = Settings(
        database_url=database_url,
        min_comments_per_article=0,
        research_min_raw_comments=1,
        research_min_relevant_comments=1,
    )
    factory = build_session_factory(database_url)
    now = datetime.now(UTC)

    with session_scope(factory) as session:
        article = Article(
            source_id="shared",
            source_kind="naver",
            publisher="연합뉴스",
            category="politics",
            title="동일 사건",
            summary="동일 사건 요약",
            body="본문",
            url="https://example.com/event",
            canonical_url="https://example.com/event",
            published_at=now,
            content_hash="b" * 64,
            engagement=0,
        )
        session.add(article)
        session.flush()
        published = _topic(now, "politics", "published", 2)
        repeated = _topic(now + timedelta(hours=1), "politics", "repeated", 3)
        session.add_all([published, repeated])
        session.flush()
        session.add_all(
            [
                TopicArticle(topic_id=published.id, article_id=article.id),
                TopicArticle(topic_id=repeated.id, article_id=article.id),
            ]
        )
        release = FeedRelease(
            snapshot_at=published.snapshot_at,
            release_hash="5" * 64,
            status="ready",
            expected_count=1,
            ready_count=1,
            published_at=now,
        )
        session.add(release)
        session.flush()
        artifact = _artifact(published.id, "6", 30)
        session.add(artifact)
        session.flush()
        session.add(
            TopicPublication(
                release_id=release.id,
                topic_id=published.id,
                artifact_id=artifact.id,
                published_at=now,
            )
        )
        topic_ids = [published.id, repeated.id]

    register_topic_ids(factory, settings, topic_ids)

    with pytest.raises(ValueError, match="기존 게시 family 또는 활성 Decision Ledger"):
        enqueue_latest_release(factory, settings)
