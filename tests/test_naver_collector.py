from __future__ import annotations

import httpx

from progcons.collectors.naver import NaverCollector
from progcons.config import Settings, SourceConfig


def test_naver_collector_uses_api_hub_endpoint_and_headers(monkeypatch):
    source = SourceConfig(
        id="naver-test",
        kind="naver",
        category="society",
        queries=["뉴스"],
        max_items=1,
    )
    settings = Settings(
        NAVER_CLIENT_ID="test-client-id",
        NAVER_CLIENT_SECRET="test-client-secret",
    )
    collector = NaverCollector(source, settings)
    captured: dict[str, object] = {}

    def fake_get(url: str, **kwargs) -> httpx.Response:
        captured["url"] = url
        captured["headers"] = kwargs.get("headers")
        captured["params"] = kwargs.get("params")
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={
                "items": [
                    {
                        "title": "테스트 뉴스",
                        "description": "테스트 요약",
                        "originallink": "https://example.com/news/1",
                        "link": "https://n.news.naver.com/mnews/article/001/0000000001",
                        "pubDate": "Sat, 19 Sep 2026 00:00:00 +0900",
                    }
                ]
            },
        )

    monkeypatch.setattr(collector, "get", fake_get)

    rows = collector.collect()

    assert captured["url"] == "https://naverapihub.apigw.ntruss.com/search/v1/news"
    assert captured["headers"] == {
        "X-NCP-APIGW-API-KEY-ID": "test-client-id",
        "X-NCP-APIGW-API-KEY": "test-client-secret",
    }
    assert captured["params"] == {
        "query": "뉴스",
        "display": 1,
        "start": 1,
        "sort": "date",
    }
    assert rows[0].title == "테스트 뉴스"
    assert rows[0].publisher == "example.com"
    assert rows[0].platform == "naver_news"
    assert rows[0].platform_external_id == "001:0000000001"


def test_naver_collector_paginates_up_to_source_max_items(monkeypatch):
    source = SourceConfig(
        id="naver-test",
        kind="naver",
        category="society",
        queries=["뉴스"],
        max_items=250,
    )
    settings = Settings(
        NAVER_CLIENT_ID="test-client-id",
        NAVER_CLIENT_SECRET="test-client-secret",
    )
    collector = NaverCollector(source, settings)
    calls: list[dict[str, object]] = []

    def fake_get(url: str, **kwargs) -> httpx.Response:
        params = kwargs["params"]
        calls.append(params)
        start = int(params["start"])
        display = int(params["display"])
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={
                "items": [
                    {
                        "title": f"뉴스 {number}",
                        "description": "요약",
                        "originallink": f"https://example.com/news/{number}",
                        "link": (f"https://n.news.naver.com/mnews/article/001/{number:010d}"),
                        "pubDate": "Sat, 19 Sep 2026 00:00:00 +0900",
                    }
                    for number in range(start, start + display)
                ]
            },
        )

    monkeypatch.setattr(collector, "get", fake_get)

    rows = collector.collect()

    assert len(rows) == 250
    assert [(call["start"], call["display"]) for call in calls] == [
        (1, 100),
        (101, 100),
        (201, 50),
    ]
