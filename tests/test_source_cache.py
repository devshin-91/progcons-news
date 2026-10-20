from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from progcons.collection import COLLECTORS, collect_source
from progcons.comment_schemas import CommentImportItem
from progcons.comments import import_comments
from progcons.config import Settings, SourceConfig
from progcons.db import build_session_factory, session_scope
from progcons.models import (
    Article,
    Comment,
    IssueDecision,
    Topic,
    TopicAnalysisArtifact,
    TopicArticle,
    TopicOpinionRecord,
)
from progcons.normalizer import RawArticle
from progcons.source_cache import prune_source_cache


class TwoArticleCollector:
    def __init__(self, source, settings):
        self.source = source

    def collect(self):
        return [
            RawArticle(
                source_id=self.source.id,
                source_kind="rss",
                publisher="테스트",
                category="society",
                title=title,
                summary="요약",
                body="수집한 기사 본문",
                url=f"https://example.com/{slug}",
                published_at=datetime.now(UTC),
            )
            for slug, title in (("linked", "연결된 기사"), ("orphan", "연결되지 않은 기사"))
        ]


def test_expired_text_is_scrubbed_and_fresh_collection_refills_same_identity(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'temporary.db'}"
    settings = Settings(database_url=database_url, rights_profile="research")
    factory = build_session_factory(database_url)
    source = SourceConfig(id="source", kind="rss", category="society", url="https://example.com")
    monkeypatch.setitem(COLLECTORS, "rss", TwoArticleCollector)

    first = collect_source(source, settings, factory)
    assert first.inserted_count == 2
    now = datetime.now(UTC)
    expired = now - timedelta(days=10)
    with session_scope(factory) as session:
        articles = {row.title: row for row in session.scalars(select(Article))}
        linked = articles["연결된 기사"]
        linked_id = linked.id
        topic = Topic(
            category="society", cluster_key="issue", label="이슈", article_count=1,
            publisher_count=1, volume_score=1, growth_score=1, diversity_score=1,
            engagement_score=1, issue_score=1,
        )
        session.add(topic)
        session.flush()
        session.add(TopicArticle(topic_id=topic.id, article_id=linked_id))
        legacy = '{"citations":[{"title":"연결된 기사","text":"예전 원문 문장"}]}'
        session.add(TopicOpinionRecord(
            topic_id=topic.id, article_set_hash="a" * 64, comment_set_hash="b" * 64,
            model="test", prompt_version="test", result_json=legacy,
        ))
        session.add(TopicAnalysisArtifact(
            topic_id=topic.id, input_hash="c" * 64, bundle_json=legacy,
            article_framings_json="[]",
        ))
        for row in articles.values():
            row.collected_at = expired
        session.add(IssueDecision(
            entity_type="article_candidate", entity_key="old", stage="collection",
            decision="defer", reason_code="test", title="오래된 판정",
            normalized_title="오래된 판정", title_fingerprint="a" * 64,
            input_hash="b" * 64, decision_version="test", updated_at=expired,
        ))

    item = CommentImportItem(platform="test", external_id="comment-1", body="임시 댓글")
    import_comments(factory, linked_id, [item], settings=settings)
    with session_scope(factory) as session:
        session.scalar(select(Comment)).collected_at = expired

    result = prune_source_cache(factory, settings, now=now)
    assert result["deleted_unlinked_articles"] == 1
    assert result["scrubbed_articles"] == 1
    assert result["scrubbed_comments"] == 1
    assert result["deleted_decisions"] == 1
    assert result["cleaned_legacy_bundles"] == 2
    with factory() as session:
        assert session.get(Article, linked_id).body == ""
        assert session.get(Article, linked_id).summary == ""
        assert session.scalar(select(Comment)).body == ""
        assert session.scalar(select(func.count(IssueDecision.id))) == 0
        assert '"text"' not in session.scalar(select(TopicOpinionRecord)).result_json
        assert '"text"' not in session.scalar(select(TopicAnalysisArtifact)).bundle_json

    second = collect_source(source, settings, factory)
    assert second.inserted_count == 1
    import_comments(factory, linked_id, [item], settings=settings)
    with factory() as session:
        assert session.get(Article, linked_id).body == "수집한 기사 본문"
        assert session.scalar(select(Comment)).body == "임시 댓글"
        assert session.scalar(select(func.count(Comment.id))) == 1


def test_fresh_duplicate_does_not_extend_cache_lifetime(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'dedup.db'}"
    settings = Settings(database_url=database_url, rights_profile="research")
    factory = build_session_factory(database_url)
    source = SourceConfig(id="source", kind="rss", category="society", url="https://example.com")
    monkeypatch.setitem(COLLECTORS, "rss", TwoArticleCollector)
    collect_source(source, settings, factory)
    old = datetime.now(UTC) - timedelta(hours=60)
    with session_scope(factory) as session:
        for article in session.scalars(select(Article)):
            article.collected_at = old

    collect_source(source, settings, factory)
    with factory() as session:
        assert all(article.collected_at == old.replace(tzinfo=None) for article in session.scalars(select(Article)))
