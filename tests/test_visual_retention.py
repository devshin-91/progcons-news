import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.models import (
    Article,
    Comment,
    FeedRelease,
    Topic,
    TopicAnalysisArtifact,
    TopicArticle,
    TopicPublication,
)
from progcons.presentation_service import load_topic_opinion
from progcons.source_cache import prune_source_cache
from progcons.ui_support import demo_payload, keyword_graph_figure
from progcons.ui_theme import PALETTES, resolve_theme


@pytest.mark.parametrize("validation", ["legacy_analysis", "source_verified"])
def test_publication_visuals_survive_source_expiry_without_comment_cache(tmp_path, validation):
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'archive.db'}", rights_profile="research")
    factory = build_session_factory(settings.database_url)
    expired = datetime.now(UTC) - timedelta(days=10)
    expected = {k: v for k, v in demo_payload()[2][9001].items() if k not in {"status", "model"}}
    expected["keyword_validation"] = validation
    with session_scope(factory) as session:
        article = Article(source_id="test", source_kind="rss", publisher="테스트", category="society",
                          title="기사", url="https://example.com/a", canonical_url="https://example.com/a",
                          content_hash="a" * 64, published_at=expired, body="기사 원문", summary="요약", collected_at=expired)
        topic = Topic(category="society", cluster_key="archived", label="과거 이슈", article_count=1,
                      publisher_count=1, volume_score=1, growth_score=1, diversity_score=1, engagement_score=1, issue_score=1)
        session.add_all([article, topic]); session.flush()
        session.add(TopicArticle(topic_id=topic.id, article_id=article.id))
        session.add(Comment(article_id=article.id, platform="test", external_id="one", body="댓글 원문",
                            content_hash="a" * 64, posted_at=expired, collected_at=expired))
        expected["topic_id"] = topic.id
        artifact = TopicAnalysisArtifact(topic_id=topic.id, input_hash="a" * 64,
                                          bundle_json=json.dumps(expected, ensure_ascii=False), article_framings_json="[]")
        release = FeedRelease(snapshot_at=expired, release_hash="r" * 64, status="ready", expected_count=1,
                              ready_count=1, published_at=expired)
        session.add_all([artifact, release]); session.flush()
        session.add(TopicPublication(topic_id=topic.id, release_id=release.id, artifact_id=artifact.id))
        topic_id, artifact_id = topic.id, artifact.id
    before = load_topic_opinion(factory, topic_id, settings)
    result = prune_source_cache(factory, settings)
    assert result["scrubbed_comments"] == 1
    assert result["scrubbed_articles"] == 1
    after = load_topic_opinion(factory, topic_id, settings)
    assert after["keyword_impacts"] == before["keyword_impacts"] == expected["keyword_impacts"]
    assert after["keyword_relations"] == before["keyword_relations"] == expected["keyword_relations"]
    assert after["keyword_display_basis"] == "publication_snapshot"
    assert after["keyword_validation"] == validation
    with factory() as session:
        assert session.scalar(select(Comment)).body == ""
        assert json.loads(session.get(TopicAnalysisArtifact, artifact_id).bundle_json)["keyword_impacts"] == expected["keyword_impacts"]
    assert len(keyword_graph_figure(after["keyword_impacts"], after["keyword_relations"]).data) >= 3


def test_appearance_defaults_to_light_and_body_text_has_readable_contrast():
    assert resolve_theme(None) == "light"
    assert resolve_theme("system") == "light"
    assert resolve_theme("dark") == "dark"
    def luminance(value):
        rgb = [int(value[i:i+2], 16) / 255 for i in (1, 3, 5)]
        channels = [c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4 for c in rgb]
        return sum(c * w for c, w in zip(channels, (.2126, .7152, .0722), strict=True))
    for palette in PALETTES.values():
        for key in ("text", "muted", "accent", "progressive", "conservative", "neutral", "balanced"):
            a, b = sorted((luminance(palette[key]), luminance(palette["surface"])))
            assert (b + .05) / (a + .05) >= 4.5, key
