from progcons.dedup import title_similarity
from progcons.normalizer import RawArticle, canonicalize_url, normalize


def test_canonicalize_url_removes_tracking_parameters():
    assert (
        canonicalize_url("HTTPS://Example.com/a/?utm_source=x&id=3#top")
        == "https://example.com/a?id=3"
    )


def test_normalize_cleans_html_and_hashes():
    row = normalize(
        RawArticle(
            source_id="x",
            source_kind="rss",
            publisher="매체",
            category="politics",
            title="<b>정책</b>  발표",
            url="https://example.com/1",
        )
    )
    assert row.title == "정책 발표"
    assert len(row.content_hash) == 64


def test_title_similarity():
    assert title_similarity("정부 주택 공급 정책 발표", "정부, 주택 공급 정책 발표") > 0.9
    assert title_similarity("[속보] 정부 주택 공급 정책 발표", "정부 주택 공급 정책 발표") == 1
