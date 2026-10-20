from __future__ import annotations

import httpx

from progcons.collectors.daum import DaumCollector
from progcons.collectors.google_news import GoogleNewsCollector
from progcons.config import Settings, SourceConfig


def test_daum_collector_uses_official_web_search_with_news_domain(monkeypatch):
    source = SourceConfig(
        id="daum-test",
        kind="daum",
        category="politics",
        queries=["국회"],
        allowed_domains=["v.daum.net"],
        max_items=1,
    )
    settings = Settings(kakao_rest_api_key="rest-key")
    collector = DaumCollector(source, settings)
    captured: dict[str, object] = {}

    def fake_get(url: str, **kwargs) -> httpx.Response:
        captured.update(url=url, headers=kwargs.get("headers"), params=kwargs.get("params"))
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={
                "meta": {"is_end": True},
                "documents": [
                    {
                        "title": "국회 정책 논의",
                        "contents": "정책 논의가 진행됐다.",
                        "url": "https://v.daum.net/v/202609220001",
                        "datetime": "2026-09-22T10:00:00.000+09:00",
                    }
                ],
            },
        )

    monkeypatch.setattr(collector, "get", fake_get)

    rows = collector.collect()

    assert captured["url"] == "https://dapi.kakao.com/v2/search/web"
    assert captured["headers"] == {"Authorization": "KakaoAK rest-key"}
    assert captured["params"] == {
        "query": "국회 site:v.daum.net",
        "sort": "recency",
        "page": 1,
        "size": 1,
    }
    assert len(rows) == 1
    assert rows[0].source_kind == "daum"
    assert rows[0].platform == "daum_news"
    assert rows[0].publisher == "Daum 뉴스"


def test_google_news_collector_reads_locale_scoped_rss_and_strips_publisher(monkeypatch):
    source = SourceConfig(
        id="google-test",
        kind="google_news",
        category="international",
        queries=["외교"],
        max_items=10,
    )
    collector = GoogleNewsCollector(source, Settings())
    captured: dict[str, str] = {}
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Google News</title>
      <item>
        <title>외교 협상 재개 - 연합뉴스</title>
        <link>https://news.google.com/rss/articles/example</link>
        <guid>google-example-id</guid>
        <pubDate>Tue, 22 Sep 2026 01:00:00 GMT</pubDate>
        <description>외교 협상이 재개됐다.</description>
        <source url="https://www.yna.co.kr">연합뉴스</source>
      </item>
    </channel></rss>""".encode()

    def fake_get(url: str, **kwargs) -> httpx.Response:
        captured["url"] = url
        return httpx.Response(200, request=httpx.Request("GET", url), content=xml)

    monkeypatch.setattr(collector, "get", fake_get)

    rows = collector.collect()

    assert "q=%EC%99%B8%EA%B5%90" in captured["url"]
    assert "hl=ko" in captured["url"]
    assert "gl=KR" in captured["url"]
    assert "ceid=KR%3Ako" in captured["url"]
    assert len(rows) == 1
    assert rows[0].title == "외교 협상 재개"
    assert rows[0].publisher == "연합뉴스"
    assert rows[0].platform == "google_news"
    assert rows[0].platform_external_id == "google-example-id"


def test_daum_collector_drops_results_outside_configured_news_domains(monkeypatch):
    source = SourceConfig(
        id="daum-test",
        kind="daum",
        category="society",
        queries=["사회"],
        allowed_domains=["v.daum.net"],
        max_items=1,
    )
    collector = DaumCollector(source, Settings(kakao_rest_api_key="rest-key"))

    def fake_get(url: str, **kwargs) -> httpx.Response:
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={
                "meta": {"is_end": True},
                "documents": [
                    {
                        "title": "비뉴스 문서",
                        "contents": "문서",
                        "url": "https://example.com/post",
                        "datetime": "2026-09-22T10:00:00.000+09:00",
                    }
                ],
            },
        )

    monkeypatch.setattr(collector, "get", fake_get)

    assert collector.collect() == []
