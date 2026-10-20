import json
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.feed_service import home_payload
from progcons.models import FeedRelease, Topic, TopicAnalysisArtifact, TopicPublication
from progcons.publication_dedup import dedupe_published_topics
from progcons.ui_support import demo_payload


def test_category_posts_stay_in_their_publication_slot_and_old_slots_survive_updates(tmp_path):
    timezone = ZoneInfo("Asia/Seoul")
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'slots.db'}", category_agents_enabled=False)
    factory = build_session_factory(settings.database_url)
    _, _, opinions, _ = demo_payload()
    with session_scope(factory) as session:
        topic = Topic(snapshot_at=datetime(2026, 10, 2, 6, tzinfo=timezone), category="culture",
            cluster_key="same-family", label="영화의 역사 표현에 대한 논쟁", keywords="영화 역사 표현",
            article_count=3, publisher_count=2, volume_score=.5, growth_score=.5, diversity_score=.5, engagement_score=.5, issue_score=.7)
        session.add(topic)
        session.flush()
        publication_ids = []
        for i, (hour, minute) in enumerate(((7, 10), (11, 59), (12, 1))):
            stamp = datetime(2026, 10, 2, hour, minute, tzinfo=timezone).astimezone(UTC)
            bundle = {key: value for key, value in opinions[9001].items() if key not in {"status", "model"}}
            bundle["topic_id"] = topic.id
            artifact = TopicAnalysisArtifact(topic_id=topic.id, input_hash=str(i)*64,
                status="success", bundle_json=json.dumps(bundle), article_framings_json="[]")
            release = FeedRelease(snapshot_at=stamp, release_hash=str(i)*64, status="ready",
                published_at=stamp, expected_count=1, ready_count=1)
            session.add_all([artifact, release])
            session.flush()
            publication = TopicPublication(topic_id=topic.id, release_id=release.id,
                artifact_id=artifact.id, published_at=stamp)
            session.add(publication)
            session.flush()
            publication_ids.append(publication.id)
    now = datetime(2026, 10, 2, 13, tzinfo=timezone)
    with session_scope(factory) as session:
        home = home_payload(session, settings, now=now)
        editions = home["briefings"]
        morning = editions["morning"]["categories"]["culture"]
        afternoon = editions["afternoon"]["categories"]["culture"]
        assert len(morning) == len(afternoon) == 1
        assert morning[0]["published_at"].astimezone(timezone).hour == 11
        assert afternoon[0]["published_at"].astimezone(timezone).hour == 12
        assert not editions["evening"]["categories"] and not editions["dawn"]["categories"]
    report = dedupe_published_topics(factory, settings, apply=True, research_families_current=True)
    assert report["removed_count"] == 1
    with session_scope(factory) as session:
        assert set(session.scalars(select(TopicPublication.id))) == set(publication_ids[1:])
        assert session.scalar(select(func.count(TopicAnalysisArtifact.id))) == 3
        editions = home_payload(session, settings, now=now)["briefings"]
        assert len(editions["morning"]["categories"]["culture"]) == 1
        assert len(editions["afternoon"]["categories"]["culture"]) == 1
