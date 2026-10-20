from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from progcons.collection import collect_source
from progcons.config import Settings, SourceConfig
from progcons.db import build_session_factory
from progcons.models import Article, ArticlePlatformRef
from progcons.normalizer import RawArticle
from progcons.rights import RightsConfigurationError


def licensed_source(source_id="licensed-test"):
    return SourceConfig(
        id=source_id,
        kind="rss",
        category="society",
        url="https://example.com/feed.xml",
        publisher="테스트일보",
        allowed_domains=["example.com"],
        rights_reference="synthetic-test-license",
        rights_for_storage=True,
        rights_for_local_analysis=True,
        rights_for_ai=True,
        rights_for_public_display=True,
    )


def test_news_search_input_is_rejected_before_collection(tmp_path):
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'blocked.db'}")
    factory = build_session_factory(settings.database_url)
    source = SourceConfig(id="naver-test", kind="naver", category="society")

    with pytest.raises(RightsConfigurationError, match="집계 검색/API"):
        collect_source(source, settings, factory)

    with factory() as session:
        assert session.scalar(select(func.count(Article.id))) == 0


@pytest.mark.parametrize(
    "missing_right",
    ["rights_for_storage", "rights_for_local_analysis", "rights_for_ai"],
)
def test_source_missing_a_processing_right_stops_before_io(missing_right):
    source = licensed_source().model_copy(update={missing_right: False})

    with pytest.raises(RightsConfigurationError, match=missing_right):
        collect_source(source, Settings(), object())


class FakeNaverCollector:
    def __init__(self, source, settings):
        self.source = source

    def collect(self):
        return [
            RawArticle(
                source_id=self.source.id,
                source_kind="rss",
                publisher="테스트일보",
                category=self.source.category,
                title="플랫폼 참조 테스트 기사",
                url="https://example.com/article/1",
                published_at=datetime.now(UTC),
                platform="test_feed",
                platform_external_id="001:0000000001",
                platform_url="https://example.com/ref/1",
            )
        ]


def test_collection_saves_platform_ref_and_reuses_it(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'collection.db'}"
    settings = Settings(database_url=database_url)
    source = licensed_source()
    factory = build_session_factory(database_url)
    monkeypatch.setitem(
        __import__("progcons.collection", fromlist=["COLLECTORS"]).COLLECTORS,
        "rss",
        FakeNaverCollector,
    )

    first = collect_source(source, settings, factory)
    second = collect_source(source, settings, factory)

    assert first.inserted_count == 1
    assert second.inserted_count == 0
    with factory() as session:
        assert session.scalar(select(func.count(Article.id))) == 1
        assert session.scalar(select(func.count(ArticlePlatformRef.id))) == 1
        ref = session.scalar(select(ArticlePlatformRef))
        assert ref.external_id == "001:0000000001"


def test_category_query_expansion_preserves_yaml_base_queries_and_time_bounds(tmp_path, monkeypatch):
    from datetime import timedelta
    from types import SimpleNamespace

    import yaml

    from progcons import collection

    sources = [SourceConfig(id="culture-search", kind="naver", category="culture", queries=["영화"]),
               SourceConfig(id="sports-search", kind="naver", category="sports", queries=["경기"]),
               licensed_source("culture-rss").model_copy(update={"category": "culture"})]
    source_file = tmp_path / "sources.yaml"
    source_file.write_text(yaml.safe_dump({"sources": [s.model_dump(mode="json") for s in sources]},
                                        allow_unicode=True), encoding="utf-8")
    original = source_file.read_bytes()
    settings = Settings(_env_file=None, rights_profile="research", sources_file=source_file,
                        agent_max_extra_queries=2)
    before = datetime.now(UTC)
    after = before - timedelta(hours=2)
    received = []

    def fake_collect(source, settings, factory, **kwargs):
        received.append((source, kwargs))
        return SimpleNamespace(status="success", fetched_count=0, inserted_count=0, error=None)

    monkeypatch.setattr(collection, "collect_source", fake_collect)
    collection.collect_all(settings, object(), category="culture", public_mode=True,
        extra_queries=["역사 논란", "흥행", "수상"], published_after=after, published_before=before)
    assert [s.id for s, _ in received] == ["culture-search", "culture-rss"]
    assert received[0][0].queries == ["영화", "역사 논란", "흥행"]
    assert received[1][0].queries == sources[2].queries
    assert all(options == {"published_after": after, "published_before": before, "public_mode": True}
               for _, options in received)
    assert source_file.read_bytes() == original and sources[0].queries == ["영화"]


class FakeConflictingNaverCollector:
    def __init__(self, source, settings):
        self.source = source

    def collect(self):
        return [
            RawArticle(
                source_id=self.source.id,
                source_kind="rss",
                publisher="테스트일보",
                category=self.source.category,
                title="동일 기사 제목",
                url="https://example.com/article/same",
                published_at=datetime.now(UTC),
                platform="test_feed",
                platform_external_id="214:0000000002",
                platform_url="https://example.com/ref/2",
            )
        ]


def test_collection_keeps_first_platform_ref_when_dedup_maps_another_oid_aid(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'collection-conflict.db'}"
    settings = Settings(database_url=database_url)
    source = licensed_source()
    factory = build_session_factory(database_url)
    with factory.begin() as session:
        article = Article(
            source_id="ranking",
            source_kind="rss",
            publisher="테스트일보",
            category="society",
            title="동일 기사 제목",
            summary="",
            body="",
            url="https://example.com/article/same",
            canonical_url="https://example.com/article/same",
            published_at=datetime.now(UTC),
            content_hash="d" * 64,
            engagement=0,
        )
        session.add(article)
        session.flush()
        session.add(
            ArticlePlatformRef(
                article_id=article.id,
                platform="test_feed",
                external_id="214:0000000001",
                url="https://example.com/ref/1",
            )
        )
    monkeypatch.setitem(
        __import__("progcons.collection", fromlist=["COLLECTORS"]).COLLECTORS,
        "rss",
        FakeConflictingNaverCollector,
    )

    run = collect_source(source, settings, factory)

    assert run.status == "success"
    assert run.inserted_count == 0
    with factory() as session:
        refs = list(session.scalars(select(ArticlePlatformRef)))
        assert len(refs) == 1
        assert refs[0].external_id == "214:0000000001"


class FakeGoogleCollector:
    def __init__(self, source, settings):
        self.source = source

    def collect(self):
        return [
            RawArticle(
                source_id=self.source.id,
                source_kind="rss",
                publisher="테스트일보",
                category=self.source.category,
                title="멀티 플랫폼 동일 기사",
                url="https://example.com/rss/articles/same",
                published_at=datetime.now(UTC),
                platform="partner_feed",
                platform_external_id="google-same",
                platform_url="https://example.com/rss/articles/same",
            )
        ]


def test_cross_platform_title_duplicate_adds_platform_ref_to_existing_article(
    tmp_path, monkeypatch
):
    database_url = f"sqlite:///{tmp_path / 'cross-platform.db'}"
    settings = Settings(database_url=database_url)
    source = licensed_source("partner-test")
    factory = build_session_factory(database_url)
    with factory.begin() as session:
        session.add(
            Article(
                source_id="licensed-test",
                source_kind="rss",
                publisher="테스트일보",
                category="society",
                title="멀티 플랫폼 동일 기사",
                summary="",
                body="기존 본문",
                url="https://example.com/original",
                canonical_url="https://example.com/original",
                published_at=datetime.now(UTC),
                content_hash="a" * 64,
                engagement=0,
            )
        )
    monkeypatch.setitem(
        __import__("progcons.collection", fromlist=["COLLECTORS"]).COLLECTORS,
        "rss",
        FakeGoogleCollector,
    )

    run = collect_source(source, settings, factory)

    assert run.status == "success"
    assert run.inserted_count == 0
    with factory() as session:
        assert session.scalar(select(func.count(Article.id))) == 1
        ref = session.scalar(select(ArticlePlatformRef))
        assert ref.platform == "partner_feed"
        assert ref.external_id == "google-same"


@pytest.mark.parametrize("code", ["40P01", "40001"])
def test_collection_retries_a_deadlock_or_serialization_failure(tmp_path, monkeypatch, code):
    from sqlalchemy.exc import OperationalError

    from progcons import collection
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'retry.db'}")
    factory = build_session_factory(settings.database_url)
    monkeypatch.setitem(collection.COLLECTORS, "rss", FakeNaverCollector)
    original = collection._store_candidate
    calls = []
    class Conflict(Exception):
        sqlstate = code
    def fail_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("synthetic transaction conflict", {}, Conflict("retry"))
        return original(*args, **kwargs)
    monkeypatch.setattr(collection, "_store_candidate", fail_once)
    monkeypatch.setattr(collection.time, "sleep", lambda _: None)
    result = collect_source(licensed_source(), settings, factory)
    assert result.status == "success" and result.inserted_count == 1
    assert len(calls) == 2


def test_later_collection_failure_keeps_committed_articles_and_partial_counts(tmp_path, monkeypatch):
    from progcons import collection
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'partial.db'}")
    factory = build_session_factory(settings.database_url)
    class TwoRows(FakeNaverCollector):
        def collect(self):
            first = super().collect()[0]
            from dataclasses import replace
            second = replace(first, title="완전히 다른 두 번째 기사", url="https://example.com/article/2",
                             platform_external_id="002:0000000002")
            return [first, second]
    monkeypatch.setitem(collection.COLLECTORS, "rss", TwoRows)
    original = collection._store_candidate
    calls = []
    def fail_second(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("두 번째 저장 실패")
        return original(*args, **kwargs)
    monkeypatch.setattr(collection, "_store_candidate", fail_second)
    result = collect_source(licensed_source(), settings, factory)
    assert result.status == "failed" and result.fetched_count == 2 and result.inserted_count == 1
    assert "두 번째 저장 실패" in result.error
    with factory() as session:
        assert session.scalar(select(func.count(Article.id))) == 1
        assert session.scalar(select(func.count(ArticlePlatformRef.id))) == 1
