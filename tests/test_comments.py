import json
from datetime import UTC, datetime

from sqlalchemy import func, select

from progcons.comments import import_comment_inbox
from progcons.db import build_session_factory, session_scope
from progcons.models import Article, Comment


def _seed_article(factory) -> int:
    with session_scope(factory) as session:
        article = Article(
            source_id="test",
            source_kind="rss",
            publisher="테스트",
            category="politics",
            title="기사",
            summary="요약",
            body="본문",
            url="https://example.com/article",
            canonical_url="https://example.com/article",
            published_at=datetime.now(UTC),
            content_hash="a" * 64,
            engagement=0,
        )
        session.add(article)
        session.flush()
        return article.id


def test_comment_inbox_is_idempotent(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'comments.db'}"
    factory = build_session_factory(database_url)
    article_id = _seed_article(factory)
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    payload = {
        "comments": [
            {
                "external_id": "comment-1",
                "platform": "test",
                "body": "정책에 대한 댓글",
            }
        ]
    }
    (inbox / f"article-{article_id}.json").write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )

    first = import_comment_inbox(factory, inbox)
    second = import_comment_inbox(factory, inbox)

    assert first["inserted"] == 1
    assert second["inserted"] == 0
    with session_scope(factory) as session:
        assert session.scalar(select(func.count()).select_from(Comment)) == 1
