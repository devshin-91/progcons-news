from __future__ import annotations

import asyncio
import csv
import importlib
from datetime import date

import httpx

from progcons import read_benchmark


def test_csv_windows_use_visible_category_topics_and_exclude_preflight(monkeypatch, tmp_path):
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/api/home":
            return httpx.Response(200, json={"feed_date": "2026-10-10",
                "all_categories": {"politics": [{"topic_id": 101}]}, "briefings": {}})
        return httpx.Response(200, json={})

    original = httpx.AsyncClient
    monkeypatch.setattr(read_benchmark.httpx, "AsyncClient", lambda **kwargs:
                        original(transport=httpx.MockTransport(handler), **kwargs))
    output = tmp_path / "measurements/requests.csv"
    result = asyncio.run(read_benchmark.measure_read_api(
        "http://localhost/api", users=2, rate=100, duration=.1,
        window_seconds=.03, samples_csv=output))
    with output.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == result["completed_requests"] == 10
    assert len(requests) == 11  # Discovery preflight is not a measured request.
    assert result["published_topics"] == 1
    assert result["request_counts"] == {"home": 6, "topic": 2, "opinion": 2}
    assert sum(window["completed_requests"] for window in result["windows"]) == 10
    assert all(row["started_at_utc"].endswith("+00:00") for row in rows)
    assert all(float(row["elapsed_end_seconds"]) >= float(row["elapsed_start_seconds"])
               for row in rows)
    assert all(request.method == "GET" for request in requests)


def test_slow_server_stops_launching_after_duration(monkeypatch):
    async def handler(request):
        if request.url.path == "/home":
            return httpx.Response(200, json={"all_categories": {}, "briefings": {}})
        return httpx.Response(200, json={})

    calls = 0

    async def slow(request):
        nonlocal calls
        calls += 1
        if calls > 1:
            await asyncio.sleep(.06)
        return await handler(request)

    original = httpx.AsyncClient
    monkeypatch.setattr(read_benchmark.httpx, "AsyncClient", lambda **kwargs:
                        original(transport=httpx.MockTransport(slow), **kwargs))
    result = asyncio.run(read_benchmark.measure_read_api(
        "http://localhost", users=1, rate=1000, duration=.02))
    assert result["completed_requests"] == 1
    assert result["skipped_requests"] == 19
    assert result["duration_seconds"] < .5


def test_reader_load_uses_available_editions_and_reports_failures(monkeypatch):
    paths = []

    def handler(request):
        paths.append(str(request.url))
        if request.url.path == "/api/home":
            return httpx.Response(200, json={
                "feed_date": "2026-09-29",
                "briefings": {
                    "morning": {"available": True, "top_issues": [{"topic_id": 72}],
                                "categories": {"politics": [{"topic_id": 72},
                                                            {"topic_id": 73}]}},
                    "night": {"available": False, "top_issues": [],
                              "categories": {"politics": [{"topic_id": 99}]}},
                },
            })
        if request.url.path.endswith("/opinion-analysis"):
            return httpx.Response(503)
        return httpx.Response(200, json={})

    original_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(read_benchmark.httpx, "AsyncClient",
                        lambda **kwargs: original_client(transport=transport, **kwargs))
    result = asyncio.run(read_benchmark.measure_read_api(
        "http://localhost/api", briefing_date=date(2026, 9, 29),
        users=4, rate=100, duration=0.1,
    ))
    assert result["published_topics"] == 2
    assert result["request_counts"] == {"home": 6, "topic": 2, "opinion": 2}
    assert result["errors"] == {"503": 2}
    assert result["completed_requests"] == 10
    assert result["max_in_flight"] <= 4
    assert all("/topics/99" not in path for path in paths)
    assert all("briefing_date=2026-09-29" in path for path in paths if "/home" in path)


def test_dated_topic_list_contains_every_visible_edition_only(monkeypatch):
    monkeypatch.setenv("RIGHTS_PROFILE", "portfolio")
    api = importlib.import_module("progcons.api")
    monkeypatch.setattr(api, "_portfolio_demo", lambda: False)
    calls = []

    def fake_home(_factory, _settings, _top, _category, *, ready_only, briefing_date):
        calls.append((ready_only, briefing_date))
        return {"all_categories": {"politics": [
            {"topic_id": 2, "category": "politics", "published_at": "2026-09-29T02:00:00Z"},
            {"topic_id": 1, "category": "politics", "published_at": "2026-09-29T01:00:00Z"}
        ]}, "briefings": {
            "morning": {"available": True, "categories": {
                "politics": [{"topic_id": 1, "category": "politics",
                              "published_at": "2026-09-29T01:00:00+09:00"}]}},
            "lunch": {"available": True, "categories": {
                "politics": [{"topic_id": 2, "category": "politics",
                              "published_at": "2026-09-29T08:00:00+09:00"}]}},
            "night": {"available": False, "categories": {
                "politics": [{"topic_id": 3, "category": "politics",
                              "published_at": "2026-09-29T21:00:00+09:00"}]}},
        }}

    monkeypatch.setattr(api, "load_home_cached", fake_home)
    rows = api.list_topics(category="politics", briefing_date=date(2026, 9, 29))
    assert [row["topic_id"] for row in rows] == [2, 1]
    assert calls == [(True, date(2026, 9, 29))]
