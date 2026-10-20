from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from progcons.category_agents import CycleWindow, category_source_start
from progcons.comment_schemas import CommentImportItem
from progcons.comments import import_comments
from progcons.config import ONGOING_ISSUE_CATEGORIES, Settings
from progcons.db import build_session_factory, session_scope
from progcons.eligibility import topic_input_hashes
from progcons.feed_service import home_payload
from progcons.models import (
    Article,
    ArticlePlatformRef,
    Comment,
    ResearchCohortTopic,
    Topic,
    TopicArticle,
    TopicOpinionRecord,
    TopicPublication,
)
from progcons.naver_comments import NaverCommentPage, sync_naver_comments
from progcons.opinion_service import OpinionAnalysisWorkflow
from progcons.publishing import (
    NoPublishableTopics,
    _finish_job,
    claim_next_job,
    enqueue_latest_release,
    finalize_release,
    topic_input_state,
)
from progcons.topics import discover_topics
from progcons.ui_support import demo_payload

NOW = datetime(2026, 10, 3, 4, 10, tzinfo=UTC)  # 13:10 KST, eight hours after the article.


def _topic(session, category, article_id, stamp):
    topic = Topic(snapshot_at=stamp, category=category, cluster_key="continuing-family",
        label="공공 사업 감사 결과와 후속 조사", keywords="공공 사업 감사", article_count=1,
        publisher_count=1, volume_score=1, growth_score=0, diversity_score=1,
        engagement_score=1, issue_score=.8)
    session.add(topic)
    session.flush()
    session.add(TopicArticle(topic_id=topic.id, article_id=article_id))
    session.add(ResearchCohortTopic(topic_id=topic.id, topic_family_key="continuing-family", category=category))
    return topic.id


def _publish(factory, settings, release_id):
    from progcons.analysis_schemas import TopicOpinionBundle

    claim = claim_next_job(factory, release_id, "test-worker")
    assert claim is not None
    bundle = TopicOpinionBundle.model_validate({
        key: value for key, value in demo_payload()[2][9001].items() if key not in {"model", "status"}
    })
    bundle.topic_id = claim.topic_id
    with session_scope(factory) as session:
        record = TopicOpinionRecord(topic_id=claim.topic_id, article_set_hash=claim.article_set_hash,
            comment_set_hash=claim.comment_set_hash, model=settings.openai_synthesis_model,
            prompt_version=settings.opinion_prompt_version, result_json=bundle.model_dump_json())
        session.add(record)
        session.flush()
        record_id = record.id
    assert _finish_job(factory, settings, claim, "test-worker", bundle, opinion_record_id=record_id)
    assert finalize_release(factory, release_id)
    return claim


@pytest.mark.parametrize("category", ONGOING_ISSUE_CATEGORIES)
def test_old_article_with_new_low_engagement_comments_is_reanalyzed_in_another_period(tmp_path, monkeypatch, category):
    from progcons import naver_comments, publishing

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(naver_comments, "datetime", Clock)

    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'continuing.db'}",
        rights_profile="research", auto_collect_naver_comments=True, min_comments_per_article=50,
        naver_comment_max_per_article=50, max_comments_sent_to_gpt_per_topic=10,
        naver_comment_request_delay_seconds=0, redis_url=None)
    factory = build_session_factory(settings.database_url)
    stamp = NOW - timedelta(hours=8)
    monkeypatch.setattr(publishing, "utcnow", lambda: stamp)
    with session_scope(factory) as session:
        article = Article(source_id="naver-test", source_kind="naver", publisher="테스트일보",
            category=category, title="공공 사업 감사 결과와 후속 조사", summary="감사 이후 후속 조사가 진행됐다.",
            body="감사 이후 후속 조사가 진행됐다.", url="https://example.com/continuing",
            canonical_url="https://example.com/continuing", published_at=stamp, content_hash="a" * 64)
        session.add(article)
        session.flush()
        article_id = article.id
        session.add(ArticlePlatformRef(article_id=article_id, platform="naver_news",
            external_id="001:0000000001", url="https://n.news.naver.com/article/001/0000000001",
            comment_count=50, checked_at=NOW))
        old_topic = _topic(session, category, article_id, stamp)
    initial = [CommentImportItem(platform="naver_news", external_id=f"comment-{i}",
        body=f"수집 댓글 {i}", posted_at=stamp + timedelta(seconds=i), like_count=i) for i in range(1, 51)]
    assert import_comments(factory, article_id, initial).inserted == 50
    initial_release, _, _ = enqueue_latest_release(factory, settings, topic_ids=[old_topic])
    prior = _publish(factory, settings, initial_release)
    with session_scope(factory) as session:
        noop_topic = _topic(session, category, article_id, NOW - timedelta(hours=2))
    with pytest.raises(NoPublishableTopics) as unchanged:
        enqueue_latest_release(factory, settings, topic_ids=[noop_topic], allow_family_updates=True)
    assert unchanged.value.selection["already_published_family_topics"] == 1

    class FreshComments:
        def __init__(self):
            self.sorts = []

        def fetch_page(self, _ref, *, page, page_size, sort="favorite"):
            if page_size == 1:
                return NaverCommentPage(total_count=51, comments=[])
            self.sorts.append(sort)
            newest = CommentImportItem(platform="naver_news", external_id="comment-51",
                body="후속 조사에 대한 새로운 의견", posted_at=NOW, like_count=0)
            rows = [newest, *reversed(initial)]
            offset = (page - 1) * settings.naver_comment_page_size
            return NaverCommentPage(total_count=51, comments=rows[offset:offset + page_size])

    client = FreshComments()
    assert sync_naver_comments(factory, settings, category=category, client=client)["checked"] == 0
    comments = sync_naver_comments(factory, settings, category=category, client=client, refresh_existing=True)
    assert comments["checked"] == 1 and comments["inserted"] == 1
    assert client.sorts == ["new"]  # Recheck at the previous per-fetch cap too.
    window = CycleWindow.at(NOW, settings.feed_timezone)
    assert stamp < window.source_start.astimezone(UTC)
    start = category_source_start(settings, window, category)
    topics = discover_topics(settings, factory, category=category, snapshot_at=window.start,
        published_after=start, published_before=NOW)
    assert len(topics) == 1
    fresh_topic = topics[0].id
    with session_scope(factory) as session:
        session.add(ResearchCohortTopic(topic_id=fresh_topic, topic_family_key="continuing-family", category=category))
        assert session.scalar(select(func.count(Article.id))) == 1
        assert session.scalar(select(func.count(Comment.id))) == 51
        state = topic_input_state(session, settings, fresh_topic)
    assert state.article_set_hash == prior.article_set_hash
    assert state.comment_set_hash != prior.comment_set_hash
    workflow = OpinionAnalysisWorkflow(settings, factory, object(), publishing_mode=True)
    _, articles, sampled = workflow._load(fresh_topic)
    assert any(c.external_id == "comment-51" for c in sampled)
    assert topic_input_hashes(articles, sampled) == (state.article_set_hash, state.comment_set_hash)
    release_id, count, selection = enqueue_latest_release(factory, settings,
        topic_ids=[fresh_topic], allow_family_updates=True)
    assert count == selection["queued_jobs"] == 1
    assert selection["decision_ledger_rejected_topics"] == 0  # Earlier duplicate decision cannot block fresh input.
    monkeypatch.setattr(publishing, "utcnow", lambda: NOW)
    _publish(factory, settings, release_id)
    with session_scope(factory) as session:
        home = home_payload(session, settings, now=NOW)
        assert home["briefings"]["dawn"]["categories"][category][0]["topic_id"] == old_topic
        assert home["briefings"]["afternoon"]["categories"][category][0]["topic_id"] == fresh_topic
        assert session.scalar(select(func.count(TopicPublication.id))) == 2


def test_other_categories_keep_their_source_window_and_retention_bounds_continuing_scope():
    settings = Settings(_env_file=None)
    window = CycleWindow.at(NOW, settings.feed_timezone)
    for category in ("culture", "sports", "tech_science"):
        assert category_source_start(settings, window, category) == window.source_start
    settings = settings.model_copy(update={"lookback_hours": 96, "source_cache_retention_hours": 72})
    assert category_source_start(settings, window, "politics") == window.start - timedelta(hours=72)


def test_rechecking_updates_existing_comment_metrics_without_creating_duplicate_rows(tmp_path):
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'metrics.db'}")
    factory = build_session_factory(settings.database_url)
    with session_scope(factory) as session:
        article = Article(source_id="test", source_kind="rss", publisher="테스트", category="politics",
            title="후속 조사", summary="후속 조사", body="후속 조사", url="https://example.com/metrics",
            canonical_url="https://example.com/metrics", published_at=NOW, content_hash="b" * 64)
        session.add(article)
        session.flush()
        article_id = article.id
        _topic(session, "politics", article_id, NOW)
    item = CommentImportItem(platform="naver_news", external_id="metric-1", body="동일 의견", like_count=1)
    assert import_comments(factory, article_id, [item]).inserted == 1
    changed = item.model_copy(update={"like_count": 12, "reply_count": 3})
    assert import_comments(factory, article_id, [changed]).updated == 0
    result = import_comments(factory, article_id, [changed], refresh_existing=True)
    assert result.updated == 1 and result.inserted == 0 and result.skipped == 0
    assert import_comments(factory, article_id, [changed], refresh_existing=True).updated == 0
    with session_scope(factory) as session:
        assert session.scalar(select(func.count(Comment.id))) == 1
        comment = session.scalar(select(Comment))
        assert (comment.like_count, comment.reply_count) == (12, 3)


@pytest.mark.parametrize("category", ONGOING_ISSUE_CATEGORIES)
def test_midnight_rejection_does_not_block_same_issue_reaching_fifty_comments_at_evening(tmp_path, category):
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'late-eligible.db'}")
    factory = build_session_factory(settings.database_url)
    midnight = datetime(2026, 10, 2, 15, 30, tzinfo=UTC)  # Oct 3 00:30 KST
    evening = midnight + timedelta(hours=19)
    with session_scope(factory) as session:
        article = Article(source_id="test",source_kind="naver",publisher="테스트",category=category,
            title="DMZ 사고 후 조사와 안전 조치",summary="사고 원인 조사와 후속 안전 조치가 진행됐다.",
            body="자체 작성 사고 조사 자료",url="https://example.com/dmz",canonical_url="https://example.com/dmz",
            content_hash="d"*64,published_at=midnight)
        session.add(article);session.flush()
        article_id = article.id
        session.add(ArticlePlatformRef(article_id=article_id,platform="naver_news",external_id="001:dmz",
            url="https://n.news.naver.com/article/001/dmz",comment_count=0,checked_at=midnight))
        initial = _topic(session,category,article_id,midnight)
    with pytest.raises(NoPublishableTopics) as rejected:
        enqueue_latest_release(factory,settings,topic_ids=[initial],allow_family_updates=True)
    assert rejected.value.selection["comment_rejected_topics"] == 1
    comments = [CommentImportItem(platform="naver_news",external_id=f"dmz-{i}",body=f"안전 조치 의견 {i}",posted_at=evening) for i in range(50)]
    assert import_comments(factory,article_id,comments).inserted == 50
    window = CycleWindow.at(evening,settings.feed_timezone)
    assert window.start.astimezone(UTC) > midnight
    topics = discover_topics(settings,factory,category=category,snapshot_at=window.start,
        published_after=category_source_start(settings,window,category),published_before=evening)
    assert len(topics) == 1 and topics[0].article_count == 1
    with session_scope(factory) as session:
        session.add(ResearchCohortTopic(topic_id=topics[0].id,topic_family_key="continuing-family",category=category))
    _, count, selection = enqueue_latest_release(factory,settings,topic_ids=[topics[0].id],allow_family_updates=True)
    assert count == selection["selected_topics"] == 1
    assert selection["decision_ledger_rejected_topics"] == 0
