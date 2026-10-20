"""Public portfolio mode must not expose data from an old local database."""

import json
from datetime import UTC, datetime

import pytest
from fastapi import HTTPException

from progcons import api
from progcons.collection import collect_all
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.models import FeedRelease, Topic, TopicAnalysisArtifact, TopicPublication
from progcons.presentation_service import load_topic_opinion
from progcons.rights import RightsConfigurationError
from progcons.ui_support import demo_payload


def test_portfolio_api_uses_synthetic_data_without_opening_existing_db(monkeypatch):
    settings = Settings(rights_profile="portfolio", rights_dataset_confirmed=False)
    monkeypatch.setattr(api, "settings", settings)

    class ForbiddenFactory:
        def __call__(self):
            raise AssertionError("Existing news DB was opened in portfolio mode")

    monkeypatch.setattr(api, "factory", ForbiddenFactory())
    assert api.get_home()["top_issues"][0]["topic_id"] == 9001
    assert api.get_topic(9001)["articles"][0]["url"] == ""
    assert api.get_topic_opinion_analysis(9001)["framing"]["limitations"]
    assert api.get_topic_article_framings(9001)
    with pytest.raises(HTTPException) as comments:
        api.get_article_comments(1)
    assert comments.value.status_code == 404
    with pytest.raises(HTTPException) as analysis:
        api.create_topic_analysis(1)
    assert analysis.value.status_code == 403
    with pytest.raises(HTTPException) as old_analysis:
        api.get_article_analysis(1)
    assert old_analysis.value.status_code == 404
    assert old_analysis.value.detail == "원본 분석 레코드 조회 API는 제공하지 않습니다."


def test_portfolio_collection_fails_before_db_or_network(monkeypatch):
    settings = Settings(rights_profile="portfolio", rights_dataset_confirmed=False)
    with pytest.raises(RightsConfigurationError):
        collect_all(settings, object())


def test_old_published_article_excerpt_is_removed_from_response(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'historic.db'}"
    factory = build_session_factory(database_url)
    now = datetime.now(UTC)
    _, _, opinions, _ = demo_payload()
    bundle = {key: value for key, value in opinions[9001].items() if key not in {"status", "model"}}
    bundle["citations"][0]["text"] = "HISTORIC-ARTICLE-EXCERPT"

    with session_scope(factory) as session:
        topic = Topic(
            snapshot_at=now, category="society", cluster_key="historic",
            label="old", article_count=1, publisher_count=1,
            volume_score=1, growth_score=1, diversity_score=1,
            engagement_score=0, issue_score=1,
        )
        session.add(topic)
        session.flush()
        bundle["topic_id"] = topic.id
        artifact = TopicAnalysisArtifact(
            topic_id=topic.id, input_hash="a" * 64,
            bundle_json=json.dumps(bundle, ensure_ascii=False),
            article_framings_json="[]",
        )
        release = FeedRelease(
            snapshot_at=now, release_hash="b" * 64, status="ready",
            expected_count=1, ready_count=1, published_at=now,
        )
        session.add_all([artifact, release])
        session.flush()
        session.add(TopicPublication(
            release_id=release.id, topic_id=topic.id, artifact_id=artifact.id,
        ))
        topic_id = topic.id

    response = load_topic_opinion(factory, topic_id)
    assert response is not None
    assert "HISTORIC-ARTICLE-EXCERPT" not in json.dumps(response, default=str)
    assert all("text" not in citation for citation in response["citations"])
