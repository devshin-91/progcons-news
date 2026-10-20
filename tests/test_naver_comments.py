from __future__ import annotations

from datetime import UTC, datetime

import httpx
from sqlalchemy import func, select

from progcons.comment_schemas import CommentImportItem
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.models import Article, ArticlePlatformRef, Comment
from progcons.naver_comments import (
    NaverArticleRef,
    NaverCommentClient,
    NaverCommentPage,
    sync_naver_comments,
)


def _article_with_ref(factory) -> tuple[int, int]:
    with session_scope(factory) as session:
        article = Article(
            source_id="naver-test",
            source_kind="naver",
            publisher="테스트일보",
            category="society",
            title="댓글 수집 테스트",
            summary="",
            body="",
            url="https://example.com/article/1",
            canonical_url="https://example.com/article/1",
            published_at=datetime.now(UTC),
            content_hash="a" * 64,
            engagement=0,
        )
        session.add(article)
        session.flush()
        ref = ArticlePlatformRef(
            article_id=article.id,
            platform="naver_news",
            external_id="001:0000000001",
            url="https://n.news.naver.com/mnews/article/001/0000000001",
        )
        session.add(ref)
        session.flush()
        return article.id, ref.id


class FakeCommentClient:
    def fetch_page(self, ref, *, page: int, page_size: int) -> NaverCommentPage:
        if page_size == 1:
            return NaverCommentPage(total_count=305, comments=[])
        offset = (page - 1) * 100
        remaining = max(0, 305 - offset)
        count = min(page_size, remaining)
        return NaverCommentPage(
            total_count=305,
            comments=[
                CommentImportItem(
                    platform="naver_news",
                    external_id=f"{ref.external_id}:{offset + index + 1}",
                    body=f"댓글 {offset + index + 1}",
                    posted_at=datetime.now(UTC),
                    like_count=index,
                )
                for index in range(count)
            ],
        )


def test_sync_naver_comments_checks_threshold_and_imports_rows(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'naver-comments.db'}"
    factory = build_session_factory(database_url)
    article_id, ref_id = _article_with_ref(factory)
    settings = Settings(
        rights_profile="research",
        database_url=database_url,
        auto_collect_naver_comments=True,
        min_comments_per_article=300,
        naver_comment_max_per_article=500,
        naver_comment_request_delay_seconds=0,
    )

    result = sync_naver_comments(factory, settings, client=FakeCommentClient())

    assert result["status"] == "completed"
    assert result["checked"] == 1
    assert result["eligible"] == 1
    assert result["inserted"] == 305
    with factory() as session:
        assert (
            session.scalar(select(func.count(Comment.id)).where(Comment.article_id == article_id))
            == 305
        )
        ref = session.get(ArticlePlatformRef, ref_id)
        assert ref.comment_count == 305
        assert ref.status == "checked"

    cached = sync_naver_comments(factory, settings, client=FakeCommentClient())
    assert cached["checked"] == 0
    assert cached["inserted"] == 0


def test_naver_comment_client_parses_jsonp(monkeypatch):
    settings = Settings(naver_comment_request_delay_seconds=0)
    client = NaverCommentClient(settings)
    ref = NaverArticleRef(
        ref_id=1,
        article_id=2,
        external_id="001:0000000001",
        url="https://n.news.naver.com/mnews/article/001/0000000001",
    )
    payload = (
        '_callback({"result":{"count":{"exposeCount":301},"commentList":['
        '{"commentNo":"7","contents":"정책 댓글","regTime":"2026-09-20T01:00:00+09:00",'
        '"sympathyCount":12,"replyCount":3}]}});'
    )

    monkeypatch.setattr(
        client,
        "_get",
        lambda *_args, **_kwargs: httpx.Response(
            200,
            request=httpx.Request("GET", client.endpoint),
            text=payload,
        ),
    )

    page = client.fetch_page(ref, page=1, page_size=1)

    assert page.total_count == 301
    assert page.comments[0].external_id == "001:0000000001:7"
    assert page.comments[0].like_count == 12
    assert page.comments[0].reply_count == 3
