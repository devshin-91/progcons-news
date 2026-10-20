"""Shared cache of published presentation data, never a source of truth."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import UTC, date, datetime
from functools import lru_cache
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from sqlalchemy.engine import make_url

from .config import Settings
from .read_trace import read_stage
from .rights import require_live_data

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

log = logging.getLogger(__name__)
_VERSION = "home-v14-fixed-editions"
_TTL_SECONDS = 3600
_HOME_SNAPSHOT_SUFFIX = "snapshot-v1"


def _database_loader(name, *args, **kwargs):
    # Cache hits need neither ORM models nor presentation/analysis loaders.
    with read_stage("loader_import"):
        from . import presentation_service
    with read_stage("database_load"):
        return getattr(presentation_service, name)(*args, **kwargs)


def load_home(*args, **kwargs):
    return _database_loader("load_home", *args, **kwargs)


def load_topic_detail(*args, **kwargs):
    return _database_loader("load_topic_detail", *args, **kwargs)


def load_topic_page(*args, **kwargs):
    return _database_loader("load_topic_page", *args, **kwargs)


def load_topic_opinion(*args, **kwargs):
    return _database_loader("load_topic_opinion", *args, **kwargs)


def load_article_framings(*args, **kwargs):
    return _database_loader("load_article_framings", *args, **kwargs)


@lru_cache(maxsize=8)
def _client(url: str):
    from .redis_wire import RedisClient

    return RedisClient(url)


def _redis(settings: Settings):
    if not settings.redis_url:
        return None
    try:
        return _client(settings.redis_url)
    except ValueError as exc:
        log.warning("Redis cache is unavailable: %s", type(exc).__name__)
        return None


def _prefix(settings: Settings) -> str:
    # The optional namespace joins a Windows host URL and an in-container URL
    # that refer to the same database. Without it, keep URLs isolated.
    identity_source = settings.feed_cache_namespace or settings.database_url
    identity = hashlib.sha256(identity_source.encode()).hexdigest()[:20]
    return f"progcons:{_VERSION}:{identity}"


def _generation(client, settings: Settings) -> str:
    with read_stage("redis_generation"):
        key = f"{_prefix(settings)}:generation"
        value = client.get(key)
        if value is None:
            client.setnx(key, uuid.uuid4().hex)
            value = client.get(key)
        return value.decode("ascii")


def _key(settings: Settings, generation: str, top: int, categories: int,
         ready_only: bool, now: datetime, briefing_date: date | None = None) -> str:
    local_now = now.astimezone(ZoneInfo(settings.feed_timezone))
    day = briefing_date or local_now.date()
    if day < local_now.date():
        return f"{_prefix(settings)}:{generation}:{day}:archive:{int(ready_only)}:{top}:{categories}"
    edition_clock = f"{local_now:%Y-%m-%d}-{local_now.hour // 6}"
    refresh_bucket = int(now.timestamp()) // settings.home_auto_refresh_seconds
    return f"{_prefix(settings)}:{generation}:{day}:{edition_clock}:{refresh_bucket}:{int(ready_only)}:{top}:{categories}"


def _encoded(home: dict) -> str:
    return json.dumps(home, ensure_ascii=False, default=lambda value: value.isoformat())


def _snapshot_key(settings: Settings, generation: str, now: datetime,
                  briefing_date: date | None = None) -> str:
    # Keep topic caches/generation intact, but never read an old per-limit home
    # entry as a full snapshot. Date/edition/refresh boundaries remain unchanged.
    return f"{_key(settings, generation, 20, 100, True, now, briefing_date)}:{_HOME_SNAPSHOT_SUFFIX}"


def _project_home(snapshot: dict, top: int, category_limit: int) -> dict:
    """Apply only the limit-dependent fields of the published-home contract."""
    all_categories = snapshot["all_categories"]
    categories = {key: rows[:category_limit] for key, rows in all_categories.items()}
    published = [row["published_at"] for rows in categories.values()
                 for row in rows if row.get("published_at")]
    return {
        **snapshot,
        "top_issues": snapshot["top_issues"][:top],
        "categories": categories,
        "category_limit": category_limit,
        "category_has_more": {
            key: len(rows) > category_limit for key, rows in all_categories.items()
        },
        "archive_updated_at": max(published, default=None),
    }


def load_home_cached(
    factory: sessionmaker[Session], settings: Settings,
    top_limit: int = 5, category_limit: int = 6, *, ready_only: bool = True,
    briefing_date: date | None = None,
) -> dict:
    """Read a shared home snapshot, falling back to PostgreSQL if Redis fails."""
    top = max(1, min(top_limit, 20))
    categories = max(1, min(category_limit, 100))
    now = datetime.now(UTC)
    with read_stage("redis_client"):
        client = _redis(settings)
    shared = settings.home_shared_snapshot_enabled
    if client is None or not ready_only:
        return load_home(factory, settings, top, categories, ready_only=ready_only, now=now,
                         briefing_date=briefing_date)
    try:
        generation = _generation(client, settings)
        key = (_snapshot_key(settings, generation, now, briefing_date) if shared else
               _key(settings, generation, top, categories, True, now, briefing_date))
        with read_stage("redis_get"):
            payload = client.get(key)
        if payload is not None:
            with read_stage("cache_decode"):
                result = json.loads(payload)
                return _project_home(result, top, categories) if shared else result
    except Exception as exc:  # noqa: BLE001 - Redis/invalid cache data must not block DB reads.
        log.warning("Redis home read failed (%s); using database", type(exc).__name__)
        return load_home(factory, settings, top, categories, ready_only=True, now=now,
                         briefing_date=briefing_date)
    result = load_home(factory, settings, 20 if shared else top, 100 if shared else categories,
                       ready_only=True, now=now,
                       briefing_date=briefing_date)
    try:
        # A publication/restore may have changed the generation during the DB read.
        if _generation(client, settings) == generation:
            ttl = (_TTL_SECONDS if briefing_date and briefing_date <
                   now.astimezone(ZoneInfo(settings.feed_timezone)).date()
                   else settings.home_auto_refresh_seconds)
            client.setex(key, ttl, _encoded(result))
    except Exception as exc:  # noqa: BLE001 - Cache writes are best effort.
        log.warning("Redis home write failed (%s)", type(exc).__name__)
    return _project_home(result, top, categories) if shared else result


def _cached_topic(factory, settings: Settings, topic_id: int, kind: str, loader):
    with read_stage("redis_client"):
        client = _redis(settings)
    if client is None:
        return loader()
    try:
        generation = _generation(client, settings)
        key = f"{_prefix(settings)}:{generation}:topic:{topic_id}:{kind}"
        with read_stage("redis_get"):
            hit = client.get(key)
        if hit is not None:
            with read_stage("cache_decode"):
                return json.loads(hit)
    except Exception as exc:  # noqa: BLE001 - Redis/invalid cache data must not block DB reads.
        log.warning("Redis topic read failed (%s)", type(exc).__name__)
        return loader()
    result = loader()
    try:
        if result is not None and _generation(client, settings) == generation:
            client.setex(key, _TTL_SECONDS, _encoded(result))
    except Exception as exc:  # noqa: BLE001 - Cache writes are best effort.
        log.warning("Redis topic write failed (%s)", type(exc).__name__)
    return result


def load_topic_cached(factory, settings: Settings, topic_id: int) -> dict:
    return _cached_topic(factory, settings, topic_id, "detail",
                         lambda: load_topic_detail(factory, topic_id))


def load_page_cached(factory, settings: Settings, topic_id: int) -> dict:
    return _cached_topic(factory, settings, topic_id, "page",
                         lambda: load_topic_page(factory, topic_id, settings))


def load_opinion_cached(factory, settings: Settings, topic_id: int) -> dict | None:
    return _cached_topic(factory, settings, topic_id, "opinion",
                         lambda: load_topic_opinion(factory, topic_id, settings))


def load_framings_cached(factory, settings: Settings, topic_id: int) -> list[dict]:
    return _cached_topic(factory, settings, topic_id, "framings",
                         lambda: load_article_framings(factory, topic_id))


def refresh_feed_cache(factory: sessionmaker[Session], settings: Settings) -> dict:
    """Invalidate old snapshots and prepare the home before users request it."""
    require_live_data(settings)
    client = _redis(settings)
    if client is None:
        return {"status": "disabled"}
    try:
        generation = uuid.uuid4().hex
        client.set(f"{_prefix(settings)}:generation", generation)
    except Exception as exc:  # noqa: BLE001 - Redis invalidation is best effort.
        log.warning("Redis invalidation failed (%s)", type(exc).__name__)
        return {"status": "unavailable"}
    shared = settings.home_shared_snapshot_enabled
    limits = ((20, 100),) if shared else ((5, 5), (5, 6), (5, 100))
    warmed = 0
    for top, categories in limits:
        now = datetime.now(UTC)
        result = load_home(factory, settings, top, categories, ready_only=True, now=now)
        key = (_snapshot_key(settings, generation, now) if shared else
               _key(settings, generation, top, categories, True, now))
        try:
            if _generation(client, settings) != generation:
                return {"status": "superseded", "warmed": warmed}
            client.setex(key, settings.home_auto_refresh_seconds, _encoded(result))
            warmed += 1
        except Exception as exc:  # noqa: BLE001 - Cache warming must not block publication.
            log.warning("Redis cache warming failed (%s)", type(exc).__name__)
            return {"status": "unavailable", "warmed": warmed}
    return {"status": "warmed", "warmed": warmed}


def restore_target_matches_settings(settings: Settings, backend: str, database_name: str) -> bool:
    """Never warm a different database after a Docker restore."""
    if backend == "local":
        return True  # local restore uses exactly settings.database_url
    url = make_url(settings.database_url)
    return (
        url.drivername.startswith("postgresql")
        and url.host in {"localhost", "127.0.0.1"}
        and (url.port or 5432) == settings.postgres_port
        and url.database == database_name
    )
