from progcons.collectors.html import parse_listing
from progcons.config import SourceConfig


def test_parse_listing():
    source = SourceConfig.model_validate(
        {
            "id": "demo",
            "kind": "html",
            "category": "society",
            "url": "https://example.com/news",
            "publisher": "Demo",
            "selectors": {
                "article": "article",
                "title": "h2",
                "link": "a",
                "published_at": "time",
                "summary": "p",
            },
        }
    )
    rows = parse_listing(
        source,
        '<article><h2>기사 제목</h2><a href="/a/1">보기</a>'
        '<time datetime="2026-09-19T00:00:00+09:00"></time><p>요약</p></article>',
    )
    assert rows[0].url == "https://example.com/a/1"
    assert rows[0].title == "기사 제목"
