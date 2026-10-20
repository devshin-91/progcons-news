"""Shared home snapshots must preserve complete published-reader responses."""
import json
from datetime import UTC, date, datetime, timedelta

import pytest

from progcons import feed_cache
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.models import (
    FeedRelease,
    ManagerCycle,
    Topic,
    TopicAnalysisArtifact,
    TopicPublication,
)
from progcons.presentation_service import load_home
from progcons.ui_support import demo_payload


class Redis:
    def __init__(self):
        self.values = {}
        self.ttls = {}

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value):
        self.values[key] = value.encode()

    def setnx(self, key, value):
        if key not in self.values:
            self.set(key, value)

    def setex(self, key, seconds, value):
        self.set(key, value)
        self.ttls[key] = seconds


class Clock(datetime):
    instant = datetime(2026, 10, 16, 5, tzinfo=UTC)

    @classmethod
    def now(cls, tz=None):
        return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)


def normalized(value):
    return json.loads(feed_cache._encoded(value))


def test_all_limit_combinations_share_one_snapshot_and_keep_response_metadata(monkeypatch):
    settings = Settings(_env_file=None, redis_url="redis://localhost/0")
    redis = Redis()
    monkeypatch.setattr(feed_cache, "_client", lambda _url: redis)
    monkeypatch.setattr(feed_cache, "datetime", Clock)
    rows = [{"topic_id": i, "published_at": datetime(2026, 10, 10, tzinfo=UTC)
             + timedelta(minutes=i)} for i in range(105)]
    snapshot = {"top_issues": rows[:20], "all_categories": {"culture": rows, "empty": []},
                "briefings": {"evening": {"summary": "저장된 브리핑"}}, "updated_at": rows[-1]["published_at"]}
    calls = []

    def loader(_factory, _settings, top, categories, **kwargs):
        calls.append((top, categories, kwargs))
        return snapshot

    monkeypatch.setattr(feed_cache, "load_home", loader)
    day = date(2026, 10, 10)
    for top in range(1, 21):
        for categories in range(1, 101):
            home = normalized(feed_cache.load_home_cached(
                None, settings, top, categories, briefing_date=day))
            assert home["top_issues"] == normalized(rows[:top])
            assert home["categories"] == {"culture": normalized(rows[:categories]), "empty": []}
            assert len(home["all_categories"]["culture"]) == 105
            assert home["category_limit"] == categories
            assert home["category_has_more"] == {"culture": True, "empty": False}
            assert home["archive_updated_at"] == rows[categories - 1]["published_at"].isoformat()
            assert home["briefings"] == snapshot["briefings"]
            assert home["updated_at"] == snapshot["updated_at"].isoformat()
    assert [(top, cat) for top, cat, _ in calls] == [(20, 100)]
    assert len(redis.ttls) == 1 and set(redis.ttls.values()) == {3600}
    first = feed_cache.load_home_cached(None, settings, 1, 1, briefing_date=day)
    first["all_categories"]["culture"].clear()
    assert len(feed_cache.load_home_cached(None, settings, 2, 2, briefing_date=day)
               ["all_categories"]["culture"]) == 105


@pytest.mark.parametrize("managed", [False, True])
@pytest.mark.parametrize("day", [date(2026, 10, 10), date(2026, 10, 16), date(2026, 10, 17)])
def test_snapshot_matches_real_database_home_for_dates_limits_and_manager(
    tmp_path, monkeypatch, managed, day
):
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'snapshot.db'}",
                        redis_url="redis://localhost/0", category_agents_enabled=managed)
    factory = build_session_factory(settings.database_url)
    opinions = demo_payload()[2]
    with session_scope(factory) as session:
        selected = []
        for i in range(8):
            stamp = datetime.combine(day, datetime.min.time(), UTC) + timedelta(hours=i)
            topic = Topic(snapshot_at=stamp, category="culture" if i % 2 else "politics",
                          cluster_key=f"snapshot-{i}", label=f"공개 이슈 {i}", keywords="이슈",
                          article_count=1, publisher_count=1, volume_score=.5, growth_score=.5,
                          diversity_score=.5, engagement_score=.5, issue_score=i / 10)
            session.add(topic)
            session.flush()
            bundle = {k: v for k, v in opinions[9001].items() if k not in {"status", "model"}}
            bundle["topic_id"] = topic.id
            artifact = TopicAnalysisArtifact(topic_id=topic.id, input_hash=str(i)*64,
                                            bundle_json=json.dumps(bundle), article_framings_json="[]")
            release = FeedRelease(snapshot_at=stamp, release_hash=str(i)*64,
                                  status="ready" if i != 2 else "building",
                                  published_at=stamp, expected_count=1, ready_count=1)
            session.add_all([artifact, release])
            session.flush()
            session.add(TopicPublication(topic_id=topic.id, release_id=release.id,
                                         artifact_id=artifact.id, published_at=stamp))
            selected.append({"topic_id": topic.id, "category": topic.category,
                             "published_at": stamp.isoformat(), "label": topic.label})
        if managed:
            visible = datetime.combine(day, datetime.min.time(), UTC)
            session.add(ManagerCycle(window_key=f"snapshot-{day}", window_end=visible,
                                     status="completed", finished_at=visible, main_visible_at=visible,
                                     main_rows_json=json.dumps(list(reversed(selected[:2]))),
                                     main_summary="저장된 Manager 요약",
                                     report_json=json.dumps({"window": {
                                         "main_scheduled_at": visible.isoformat()}})))
    redis = Redis()
    monkeypatch.setattr(feed_cache, "_client", lambda _url: redis)
    monkeypatch.setattr(feed_cache, "datetime", Clock)
    calls = []

    def counted(*args, **kwargs):
        calls.append(1)
        return load_home(*args, **kwargs)

    monkeypatch.setattr(feed_cache, "load_home", counted)
    for top, categories in [(1, 1), (2, 2), (5, 6), (20, 100), (0, 0), (21, 101)]:
        expected = load_home(factory, settings, max(1, min(top, 20)),
                             max(1, min(categories, 100)), now=Clock.instant, briefing_date=day)
        actual = feed_cache.load_home_cached(factory, settings, top, categories, briefing_date=day)
        assert normalized(actual) == normalized(expected)
    assert len(calls) == 1
    assert set(redis.ttls.values()) == ({3600} if day < Clock.instant.date()
                                        else {settings.home_auto_refresh_seconds})


def test_invalid_cache_falls_back_and_unpublished_requests_bypass_snapshot(monkeypatch):
    settings = Settings(_env_file=None, redis_url="redis://localhost/0")
    redis = Redis()
    monkeypatch.setattr(feed_cache, "_client", lambda _url: redis)
    monkeypatch.setattr(feed_cache, "datetime", Clock)
    generation = feed_cache._generation(redis, settings)
    redis.set(feed_cache._snapshot_key(settings, generation, Clock.instant), "[]")
    calls = []

    def loader(_factory, _settings, top, categories, **kwargs):
        calls.append((top, categories, kwargs["ready_only"]))
        return {"fallback": True}

    monkeypatch.setattr(feed_cache, "load_home", loader)
    assert feed_cache.load_home_cached(None, settings, 2, 3) == {"fallback": True}
    assert feed_cache.load_home_cached(None, settings, 4, 5, ready_only=False) == {"fallback": True}
    assert calls == [(2, 3, True), (4, 5, False)]


def test_legacy_variant_is_not_read_as_snapshot_and_generation_race_is_not_cached(monkeypatch):
    settings = Settings(_env_file=None, redis_url="redis://localhost/0")
    redis = Redis()
    monkeypatch.setattr(feed_cache, "_client", lambda _url: redis)
    monkeypatch.setattr(feed_cache, "datetime", Clock)
    generation = feed_cache._generation(redis, settings)
    legacy = feed_cache._key(settings, generation, 20, 100, True, Clock.instant)
    redis.set(legacy, '{"legacy": true}')
    calls = []

    def loader(*args, **kwargs):
        calls.append(1)
        redis.set(f"{feed_cache._prefix(settings)}:generation", "new-publication")
        return {"top_issues": [], "all_categories": {}, "briefings": {}}

    monkeypatch.setattr(feed_cache, "load_home", loader)
    home = feed_cache.load_home_cached(None, settings)
    assert home["archive_updated_at"] is None
    assert feed_cache._snapshot_key(settings, generation, Clock.instant) not in redis.values
    assert normalized(json.loads(redis.get(legacy))) == {"legacy": True}
    feed_cache.load_home_cached(None, settings, 2, 10)
    feed_cache.load_home_cached(None, settings, 10, 2)
    assert len(calls) == 2


def test_toggle_restores_per_limit_cache_and_three_variant_warming(monkeypatch):
    settings = Settings(_env_file=None, redis_url="redis://localhost/0",
                        home_shared_snapshot_enabled=False)
    redis = Redis()
    monkeypatch.setattr(feed_cache, "_client", lambda _url: redis)
    calls = []

    def loader(_factory, _settings, top, categories, **kwargs):
        calls.append((top, categories))
        return {"original_limits": [top, categories]}

    monkeypatch.setattr(feed_cache, "load_home", loader)
    for top, categories in [(1, 2), (3, 4), (1, 2)]:
        assert feed_cache.load_home_cached(None, settings, top, categories) == {
            "original_limits": [top, categories]}
    assert calls == [(1, 2), (3, 4)]
    assert feed_cache.refresh_feed_cache(None, settings) == {"status": "warmed", "warmed": 3}
    assert calls[-3:] == [(5, 5), (5, 6), (5, 100)]
    assert all(not key.endswith("snapshot-v1") for key in redis.values)
