import json
from datetime import UTC, datetime

from sqlalchemy import func, select

from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.migration import migrate_database
from progcons.models import (
    Article,
    FeedRelease,
    Topic,
    TopicAnalysisArtifact,
    TopicArticle,
    TopicOpinionRecord,
)
from progcons.presentation_service import load_topic_opinion
from progcons.publishing import topic_input_state
from progcons.ui_support import demo_payload


def test_sqlite_data_copy_preserves_completed_analysis(tmp_path):
    source_url = f"sqlite:///{tmp_path / 'source.db'}"
    target_url = f"sqlite:///{tmp_path / 'target.db'}"
    settings = Settings(database_url=source_url, min_comments_per_article=0)
    source_factory = build_session_factory(source_url)

    with session_scope(source_factory) as session:
        article = Article(
            source_id="demo",
            source_kind="rss",
            publisher="A일보",
            category="politics",
            title="정책 발표",
            summary="요약",
            body="본문",
            url="https://example.com/migration",
            canonical_url="https://example.com/migration",
            published_at=datetime.now(UTC),
            content_hash="m" * 64,
            engagement=0,
        )
        session.add(article)
        session.flush()
        topic = Topic(
            category="politics",
            cluster_key="migration",
            label="정책 발표",
            keywords="정책",
            article_count=1,
            publisher_count=1,
            volume_score=1,
            growth_score=1,
            diversity_score=1,
            engagement_score=0,
            issue_score=0.8,
        )
        session.add(topic)
        session.flush()
        session.add(TopicArticle(topic_id=topic.id, article_id=article.id))
        session.flush()
        state = topic_input_state(session, settings, topic.id)
        _, _, opinions, _ = demo_payload()
        bundle = {
            key: value for key, value in opinions[9001].items() if key not in {"status", "model"}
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
        topic_id = topic.id

    result = migrate_database(
        source_url,
        target_url,
        settings,
        allow_sqlite_target_for_tests=True,
    )

    assert result["json_errors"] == 0
    assert result["verified"]["topic_opinion_analyses"] == {"source": 1, "target": 1}
    target_factory = build_session_factory(target_url)
    with session_scope(target_factory) as session:
        assert session.scalar(select(func.count()).select_from(Article)) == 1
        assert session.scalar(select(func.count()).select_from(TopicAnalysisArtifact)) == 1
        release = session.scalar(select(FeedRelease))
        assert release.status == "ready"

    migrated = load_topic_opinion(target_factory, topic_id)
    assert migrated is not None
    assert migrated["topic_id"] == topic_id
