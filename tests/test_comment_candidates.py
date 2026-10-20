from datetime import UTC, datetime

from sqlalchemy import func, select

from progcons.comment_candidates import (
    NaverCommentCandidate,
    collect_naver_comment_candidates,
    parse_naver_comment_ranking,
)
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.models import Article, ArticlePlatformRef

RANKING_HTML = """
<div class="rankingnews_box">
  <strong class="rankingnews_name">테스트일보</strong>
  <ul class="rankingnews_list">
    <li>
      <div class="list_content">
        <a class="list_title" href="https://n.news.naver.com/article/001/0000000007?ntype=RANKING">
          정책 토론 기사
        </a>
        <span class="list_time">2시간전</span>
      </div>
      <a class="list_img" href="https://n.news.naver.com/article/001/0000000007?ntype=RANKING"></a>
    </li>
  </ul>
</div>
"""


class FakeRankingClient:
    def __init__(self, rows):
        self.rows = rows

    def fetch(self):
        return self.rows


def _existing_article(factory) -> int:
    with session_scope(factory) as session:
        article = Article(
            source_id="naver-politics",
            source_kind="naver",
            publisher="테스트일보",
            category="politics",
            title="정책 토론 기사",
            summary="요약",
            body="본문",
            url="https://example.com/policy",
            canonical_url="https://example.com/policy",
            published_at=datetime.now(UTC),
            content_hash="c" * 64,
            engagement=0,
        )
        session.add(article)
        session.flush()
        return article.id


def test_ranking_parser_ignores_duplicate_image_link_and_reads_metadata():
    now = datetime(2026, 9, 20, 12, tzinfo=UTC)

    rows = parse_naver_comment_ranking(RANKING_HTML, now=now)

    assert len(rows) == 1
    assert rows[0].external_id == "001:0000000007"
    assert rows[0].publisher == "테스트일보"
    assert rows[0].published_at == datetime(2026, 9, 20, 10, tzinfo=UTC)
    assert rows[0].url == "https://n.news.naver.com/mnews/article/001/0000000007"


def test_candidate_collection_links_existing_article_and_is_idempotent(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'candidate.db'}"
    factory = build_session_factory(database_url)
    article_id = _existing_article(factory)
    settings = Settings(database_url=database_url, rights_profile="research")
    rows = [
        NaverCommentCandidate(
            oid="001",
            aid="0000000007",
            title="정책 토론 기사",
            publisher="테스트일보",
            url="https://n.news.naver.com/mnews/article/001/0000000007",
            published_at=datetime.now(UTC),
        )
    ]
    client = FakeRankingClient(rows)

    first = collect_naver_comment_candidates(factory, settings, client=client)
    second = collect_naver_comment_candidates(factory, settings, client=client)

    assert first["matched_existing_articles"] == 1
    assert first["articles_created"] == 0
    assert first["refs_created"] == 1
    assert second["existing_refs"] == 1
    with factory() as session:
        assert session.scalar(select(func.count(Article.id))) == 1
        assert session.scalar(select(func.count(ArticlePlatformRef.id))) == 1
        ref = session.scalar(select(ArticlePlatformRef))
        assert ref.article_id == article_id


def test_candidate_collection_creates_seed_article_when_search_did_not_find_it(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'candidate-new.db'}"
    factory = build_session_factory(database_url)
    settings = Settings(database_url=database_url, rights_profile="research")
    row = NaverCommentCandidate(
        oid="214",
        aid="0000000008",
        title="국회에서 새 정책을 논의했다",
        publisher="MBC",
        url="https://n.news.naver.com/mnews/article/214/0000000008",
        published_at=datetime.now(UTC),
    )

    result = collect_naver_comment_candidates(
        factory,
        settings,
        client=FakeRankingClient([row]),
    )

    assert result["articles_created"] == 1
    assert result["refs_created"] == 1
    with factory() as session:
        article = session.scalar(select(Article))
        assert article.source_id == "naver-comment-ranking"
        assert article.category == "politics"
        assert article.publisher == "MBC"
        assert article.url == row.url


def test_candidate_collection_skips_second_naver_identity_for_same_matched_article(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'candidate-conflict.db'}"
    factory = build_session_factory(database_url)
    settings = Settings(database_url=database_url, rights_profile="research")
    now = datetime.now(UTC)
    rows = [
        NaverCommentCandidate(
            oid="214",
            aid="0000000010",
            title="여러 언론사에 같은 제목으로 보도된 기사",
            publisher="MBC",
            url="https://n.news.naver.com/mnews/article/214/0000000010",
            published_at=now,
        ),
        NaverCommentCandidate(
            oid="001",
            aid="0000000011",
            title="여러 언론사에 같은 제목으로 보도된 기사",
            publisher="연합뉴스",
            url="https://n.news.naver.com/mnews/article/001/0000000011",
            published_at=now,
        ),
    ]

    result = collect_naver_comment_candidates(
        factory,
        settings,
        client=FakeRankingClient(rows),
    )

    assert result["articles_created"] == 1
    assert result["refs_created"] == 1
    assert result["ref_conflicts_skipped"] == 1
    with factory() as session:
        assert session.scalar(select(func.count(Article.id))) == 1
        assert session.scalar(select(func.count(ArticlePlatformRef.id))) == 1
