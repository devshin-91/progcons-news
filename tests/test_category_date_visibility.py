"""A selected calendar day must not become a noon publication cutoff."""
import json
import re
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from typer.testing import CliRunner

from progcons import category_agents, feed_cache, feed_service, publishing, ui_support
from progcons.category_agents import CATEGORIES
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.models import (
    FeedRelease,
    ManagerCycle,
    Topic,
    TopicAnalysisArtifact,
    TopicPublication,
)
from progcons.ui_support import LocalBackend, demo_payload

TZ = ZoneInfo("Asia/Seoul")
TODAY = date(2026, 10, 2)
YESTERDAY = date(2026, 10, 1)
READ_AT = datetime(2026, 10, 2, 22, 5, tzinfo=TZ)


class Clock(datetime):
    instant = READ_AT

    @classmethod
    def now(cls, tz=None):
        return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)


class MemoryRedis:
    def __init__(self):
        self.values = {}

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value):
        self.values[key] = value.encode()

    def setnx(self, key, value):
        if key not in self.values:
            self.set(key, value)

    def setex(self, key, seconds, value):
        self.set(key, value)


def seed_post(session, category, stamp, *, ready=True):
    stamp = stamp.astimezone(UTC)
    label = f"{category} {stamp.isoformat()}의 독립적인 사건"
    topic = Topic(snapshot_at=stamp, category=category, cluster_key=label,
        label=label, keywords="검증 사건", article_count=3, publisher_count=2,
        volume_score=.5, growth_score=.5, diversity_score=.5, engagement_score=.5, issue_score=.7)
    release = FeedRelease(snapshot_at=stamp, release_hash=label, status="ready" if ready else "building",
        published_at=stamp if ready else None, expected_count=1, ready_count=1 if ready else 0)
    session.add_all([topic, release])
    session.flush()
    bundle = {k: v for k, v in demo_payload()[2][9001].items() if k not in {"status", "model"}}
    bundle["topic_id"] = topic.id
    artifact = TopicAnalysisArtifact(topic_id=topic.id, input_hash=label, status="success",
        bundle_json=json.dumps(bundle), article_framings_json="[]")
    session.add(artifact)
    session.flush()
    session.add(TopicPublication(topic_id=topic.id, artifact_id=artifact.id,
        release_id=release.id, published_at=stamp))
    return topic.id, release.id


@pytest.fixture
def published_days(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'dated-home.db'}",
        rights_profile="research", min_comments_per_article=0, category_agents_enabled=True,
        redis_url=None, openai_api_key=None)
    factory = build_session_factory(settings.database_url)
    ids = {}
    cycles = {}
    with session_scope(factory) as session:
        for day in (YESTERDAY, TODAY):
            ids[day] = {}
            for slot, hour in (("dawn", 2), ("morning", 7), ("afternoon", 14), ("evening", 21)):
                stamp = datetime.combine(day, datetime.min.time(), TZ).replace(hour=hour, minute=50)
                ids[day][slot] = {category: seed_post(session, category, stamp)[0] for category in CATEGORIES}
            evening = ids[day]["evening"]
            visible = datetime.combine(day, datetime.min.time(), TZ).replace(hour=21, minute=58)
            cycle = ManagerCycle(window_key=f"{day}:20-22", window_end=visible.replace(hour=22, minute=0).astimezone(UTC),
                status="completed", main_visible_at=visible.astimezone(UTC), main_rows_json=json.dumps([
                    {"topic_id": evening[category], "category": category, "label": f"{category} 주요 사건",
                     "published_at": visible.isoformat(), "brief": "저장된 사건의 배경과 쟁점을 설명한다."}
                    for category in ("politics", "culture")]),
                main_summary="주요 사건의 배경과 쟁점을 연결해서 설명한다.")
            session.add(cycle)
            session.flush()
            cycles[day] = cycle.id
    monkeypatch.setattr(feed_cache, "datetime", Clock)
    monkeypatch.setattr(feed_service, "datetime", Clock)
    monkeypatch.setattr(category_agents, "datetime", Clock)
    monkeypatch.setattr(Clock, "instant", READ_AT)
    yield settings, factory, ids, cycles
    factory.kw["bind"].dispose()


@pytest.mark.parametrize("day", [TODAY, YESTERDAY])
@pytest.mark.parametrize("cache", ["disabled", "available", "outage"])
def test_selected_day_keeps_afternoon_and_evening_posts_in_every_field(published_days, monkeypatch, day, cache):
    settings, factory, ids, _ = published_days
    if cache != "disabled":
        class BrokenRedis:
            def setnx(self, *args):
                raise ConnectionError("synthetic Redis outage")
        client = MemoryRedis() if cache == "available" else BrokenRedis()
        settings = settings.model_copy(update={"redis_url": "redis://127.0.0.1:6379/0"})
        monkeypatch.setattr(feed_cache, "_client", lambda url: client)
    first = feed_cache.load_home_cached(factory, settings, category_limit=100, briefing_date=day)
    second = feed_cache.load_home_cached(factory, settings, category_limit=100, briefing_date=day)
    for home in (first, second):
        assert home["feed_date"] == day.isoformat()
        assert home["briefings"]["evening"]["top_issues"]
        for slot in ("dawn", "morning", "afternoon", "evening"):
            for category in CATEGORIES:
                rows = home["briefings"][slot]["categories"].get(category, [])
                assert [row["topic_id"] for row in rows] == [ids[day][slot][category]]
    if cache == "available":
        other_day = YESTERDAY if day == TODAY else TODAY
        other = feed_cache.load_home_cached(factory, settings, category_limit=100, briefing_date=other_day)
        assert other["feed_date"] == other_day.isoformat()
        assert other["briefings"]["evening"]["categories"]["culture"][0]["topic_id"] == ids[other_day]["evening"]["culture"]


def test_selected_date_does_not_reveal_posts_or_manager_snapshots_from_future_hours(published_days, monkeypatch):
    settings, factory, ids, _ = published_days
    monkeypatch.setattr(Clock, "instant", READ_AT.replace(hour=8))
    home = feed_cache.load_home_cached(factory, settings, briefing_date=TODAY)
    assert home["briefings"]["morning"]["categories"]["culture"][0]["topic_id"] == ids[TODAY]["morning"]["culture"]
    for slot in ("afternoon", "evening"):
        assert not home["briefings"][slot]["categories"]
        assert not home["briefings"][slot]["top_issues"]
        assert home["briefings"][slot]["status"] == "scheduled"


def test_api_and_show_home_use_the_same_date_and_visibility_rules(published_days, monkeypatch):
    settings, factory, ids, _ = published_days
    monkeypatch.setenv("DATABASE_URL", settings.database_url)
    from progcons import api, cli
    monkeypatch.setattr(api, "settings", settings)
    monkeypatch.setattr(api, "factory", factory)
    response = TestClient(api.app).get("/home", params={"briefing_date": TODAY.isoformat(), "category_limit": 100})
    assert response.status_code == 200
    api_home = response.json()
    monkeypatch.setattr(cli, "read_context", lambda: (settings, factory))
    monkeypatch.setattr(cli, "context", lambda: pytest.fail("show-home must not change the database schema"))
    result = CliRunner().invoke(cli.app, ["show-home", "--briefing-date", TODAY.isoformat(), "--category-limit", "100"])
    assert result.exit_code == 0, result.output
    cli_home = json.loads(result.stdout)
    for home in (api_home, cli_home):
        for category in CATEGORIES:
                assert [row["topic_id"] for row in home["briefings"]["evening"]["categories"].get(category, [])] == [ids[TODAY]["evening"][category]]
                assert [row["topic_id"] for row in home["all_categories"][category]] == [
                    ids[TODAY][slot][category] for slot in ("evening", "afternoon", "morning", "dawn")]


def test_actual_streamlit_backend_displays_all_periods_for_selected_date(published_days, monkeypatch):
    testing = pytest.importorskip("streamlit.testing.v1")
    import streamlit as st
    settings, factory, ids, _ = published_days
    backend = object.__new__(LocalBackend)
    backend.settings, backend.factory = settings, factory
    monkeypatch.setattr(ui_support, "LocalBackend", lambda: backend)
    monkeypatch.setenv("PROGCONS_UI_DEMO_MODE", "false")
    monkeypatch.setenv("RIGHTS_PROFILE", "research")
    app = testing.AppTest.from_file(str(Path(__file__).resolve().parents[1] / "streamlit_app.py"), default_timeout=30)
    st.cache_resource.clear()
    try:
        for category in ("politics", "culture"):
            app.query_params.update(date=TODAY.isoformat(), menu=category, slot="evening")
            app.run()
            assert not app.exception and not app.error
            cards = [m.value for m in app.markdown if '<div id="issue-' in m.value]
            assert [int(re.search(r'id="issue-(\d+)"', card).group(1)) for card in cards] == [ids[TODAY][slot][category] for slot in ("evening", "afternoon", "morning", "dawn")]
            assert not any('class="issue-rank"' in card for card in cards)
    finally:
        st.cache_resource.clear()


def test_agent_release_refreshes_cached_categories_while_manager_is_still_running(published_days, monkeypatch):
    settings, factory, ids, cycles = published_days
    settings = settings.model_copy(update={"redis_url": "redis://127.0.0.1:6379/0", "openai_api_key": "test"})
    redis = MemoryRedis()
    monkeypatch.setattr(feed_cache, "_client", lambda url: redis)
    monkeypatch.setattr(publishing, "utcnow", lambda: READ_AT.astimezone(UTC))
    monkeypatch.setattr(publishing, "OpenAIResponsesGPT", lambda *a, **k: object())
    monkeypatch.setattr(publishing, "OpinionAnalysisWorkflow", lambda *a, **k: SimpleNamespace())
    monkeypatch.setattr("progcons.reader_briefing_service.generate_day_overviews",
        lambda *a, **k: pytest.fail("Agent completion must not generate Manager overviews"))
    with session_scope(factory) as session:
        session.get(ManagerCycle, cycles[TODAY]).status = "running"
        new_id, release_id = seed_post(session, "culture", READ_AT, ready=False)
    before = feed_cache.load_home_cached(factory, settings, category_limit=100, briefing_date=TODAY)
    assert new_id not in {r["topic_id"] for r in before["all_categories"]["culture"]}
    generation = feed_cache._generation(redis, settings)
    result = publishing.run_release_jobs(factory, settings, release_id,
        worker_id=f"agent:{cycles[TODAY]}:culture", generate_overviews=False)
    assert result["published"]
    after = feed_cache.load_home_cached(factory, settings, category_limit=100, briefing_date=TODAY)
    assert feed_cache._generation(redis, settings) != generation
    assert [r["topic_id"] for r in after["briefings"]["evening"]["categories"]["culture"]] == [new_id, ids[TODAY]["evening"]["culture"]]
    assert not after["briefings"]["evening"]["top_issues"]
    with session_scope(factory) as session:
        assert session.get(ManagerCycle, cycles[TODAY]).status == "running"
        assert session.scalar(select(FeedRelease.status).where(FeedRelease.id == release_id)) == "ready"


def test_daily_feed_fetches_saved_reader_copy_in_one_query(published_days):
    from sqlalchemy import event
    settings, factory, _ids, _cycles = published_days
    statements = []
    engine = factory.kw['bind']
    def count(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    event.listen(engine, 'before_cursor_execute', count)
    try:
        with factory() as session:
            home = feed_service.home_payload(session, settings, briefing_date=TODAY, now=READ_AT)
    finally:
        event.remove(engine, 'before_cursor_execute', count)
    assert len([r for rows in home['all_categories'].values() for r in rows]) == 28
    copy_queries = [sql for sql in statements if 'FROM topic_reader_briefings' in sql]
    assert len(copy_queries) == 1
