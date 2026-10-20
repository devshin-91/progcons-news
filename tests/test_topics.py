from datetime import UTC, datetime

from progcons.models import Article
from progcons.topics import cluster_articles


def article(title: str) -> Article:
    return Article(
        source_id="test",
        source_kind="rss",
        publisher="Test",
        category="politics",
        title=title,
        summary="",
        body="",
        url="https://example.com/x",
        canonical_url="https://example.com/x",
        published_at=datetime.now(UTC),
        content_hash="x",
        engagement=0,
    )


def test_cluster_articles_groups_similar_titles():
    clusters = cluster_articles(
        [
            article("정부 주택 공급 정책 발표"),
            article("주택 공급 정책 정부 발표"),
            article("국가대표 축구 경기 승리"),
        ]
    )
    sizes = sorted(len(cluster.article_indices) for cluster in clusters)
    assert sum(sizes) == 3
    assert sizes[-1] >= 2
