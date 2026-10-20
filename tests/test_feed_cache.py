from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta

import pytest

from progcons import feed_cache
from progcons.config import Settings
from progcons.redis_wire import RedisClient


class MemoryRedis:
    def __init__(self):
        self.values: dict[str, bytes] = {}

    def setnx(self, key, value):
        if key in self.values:
            return False
        self.set(key, value)
        return True

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value):
        self.values[key] = value.encode()

    def setex(self, key, _seconds, value):
        self.set(key, value)


def home_fixture(top_issues):
    return {"top_issues": top_issues, "all_categories": {}, "categories": {},
            "category_has_more": {}, "category_limit": 6, "archive_updated_at": None}


def test_restore_invalidation_warms_new_home_before_first_read(monkeypatch):
    redis = MemoryRedis()
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://progcons:test@127.0.0.1:5433/progcons",
        postgres_port=5433,
        redis_url="redis://127.0.0.1:6379/0",
    )
    monkeypatch.setattr(feed_cache, "_client", lambda _url: redis)
    rows = {"feed_date": "test", **home_fixture([1])}
    calls = []

    def fake_home(_factory, _settings, top, category, ready_only=True, now=None, briefing_date=None):
        calls.append((top, category, ready_only))
        return dict(rows)

    monkeypatch.setattr(feed_cache, "load_home", fake_home)
    assert feed_cache.load_home_cached(None, settings) == rows
    assert feed_cache.load_home_cached(None, settings) == rows
    assert calls == [(20, 100, True)]

    rows["top_issues"] = [2]
    assert feed_cache.refresh_feed_cache(None, settings) == {"status": "warmed", "warmed": 1}
    assert feed_cache.load_home_cached(None, settings) == rows
    assert calls == [(20, 100, True), (20, 100, True)]
    assert feed_cache.restore_target_matches_settings(settings, "docker", "progcons")
    assert not feed_cache.restore_target_matches_settings(settings, "docker", "other")


def test_redis_outage_falls_back_to_database(monkeypatch):
    class BrokenRedis:
        def setnx(self, *_args):
            raise ConnectionError("offline")

    monkeypatch.setattr(feed_cache, "_client", lambda _url: BrokenRedis())
    monkeypatch.setattr(feed_cache, "load_home", lambda *_args, **_kwargs: {"top_issues": [1]})
    settings = Settings(_env_file=None, redis_url="redis://127.0.0.1:6379/0")
    assert feed_cache.load_home_cached(None, settings) == {"top_issues": [1]}
    assert feed_cache.refresh_feed_cache(None, settings)["status"] == "unavailable"


def test_redis_protocol_encodes_unicode_and_reads_bulk_strings():
    assert RedisClient._encode(("GET", "한국어")) == (
        b"*2\r\n$3\r\nGET\r\n$9\r\n" + "한국어".encode() + b"\r\n"
    )
    assert RedisClient._read(io.BytesIO(b"$5\r\nhello\r\n")) == b"hello"
    assert RedisClient._read(io.BytesIO(b"$-1\r\n")) is None


def test_shared_namespace_uses_same_cache_for_host_and_container_urls():
    host = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://progcons:pw@127.0.0.1:5433/progcons",
        feed_cache_namespace="docker-local-18",
    )
    container = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://progcons:pw@db:5432/progcons",
        feed_cache_namespace="docker-local-18",
    )
    other = Settings(
        _env_file=None,
        database_url=container.database_url,
        feed_cache_namespace="windows-native-18",
    )
    assert feed_cache._prefix(host) == feed_cache._prefix(container)
    assert feed_cache._prefix(host) != feed_cache._prefix(other)
    assert feed_cache._prefix(host) != feed_cache._prefix(
        Settings(_env_file=None, database_url=host.database_url)
    )


@pytest.mark.parametrize("interval", [15, 60, 90])
def test_home_refreshes_without_invalidation_even_when_redis_keeps_old_values(monkeypatch, interval):
    class Clock(datetime):
        instant = datetime.fromtimestamp(1_800_000_000, UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)

    redis = MemoryRedis()
    settings = Settings(_env_file=None, redis_url="redis://localhost/0", home_auto_refresh_seconds=interval)
    monkeypatch.setattr(feed_cache, "datetime", Clock)
    monkeypatch.setattr(feed_cache, "_client", lambda _url: redis)
    rows = home_fixture([1])
    calls = []

    def home(*_args, **_kwargs):
        calls.append(Clock.instant)
        return dict(rows)

    monkeypatch.setattr(feed_cache, "load_home", home)
    assert feed_cache.load_home_cached(None, settings)["top_issues"] == [1]
    rows["top_issues"] = [2]
    Clock.instant += timedelta(seconds=interval - 1)
    assert feed_cache.load_home_cached(None, settings)["top_issues"] == [1]
    Clock.instant += timedelta(seconds=2)
    assert feed_cache.load_home_cached(None, settings)["top_issues"] == [2]
    assert len(calls) == 2


def test_past_date_cache_survives_the_minute_tick_but_not_publication_invalidation(monkeypatch):
    from datetime import date
    class Clock(datetime):
        instant = datetime(2026, 10, 6, 5, tzinfo=UTC)
        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)
    settings = Settings(_env_file=None, redis_url='redis://localhost/0')
    redis = MemoryRedis()
    monkeypatch.setattr(feed_cache, 'datetime', Clock)
    monkeypatch.setattr(feed_cache, '_client', lambda url: redis)
    calls = []
    def home(*args, **kwargs):
        calls.append(1)
        return home_fixture([len(calls)])
    monkeypatch.setattr(feed_cache, 'load_home', home)
    yesterday = date(2026, 10, 5)
    first = feed_cache.load_home_cached(None, settings, briefing_date=yesterday)
    Clock.instant += timedelta(minutes=10)
    assert feed_cache.load_home_cached(None, settings, briefing_date=yesterday) == first
    assert len(calls) == 1
    feed_cache.refresh_feed_cache(None, settings)
    assert feed_cache.load_home_cached(None, settings, briefing_date=yesterday) != first
