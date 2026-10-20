import importlib.util
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.models import FeedRelease, Topic, TopicAnalysisArtifact, TopicPublication
from progcons.read_trace import (
    TRACE_HEADER,
    observe_factory,
    request_headers,
    trace_read,
)
from progcons.ui_support import ApiClient, LocalBackend, demo_payload


def script(name):
    path = Path(__file__).resolve().parents[1] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_trace_is_disabled_by_default_and_failures_do_not_change_the_read(tmp_path):
    settings = Settings(_env_file=None)
    with trace_read(settings, source="ui", transport="local", operation="home"):
        assert request_headers() == {}
    assert not list(tmp_path.iterdir())
    settings.progcons_read_trace_file = str(tmp_path)  # A directory is not a log file.
    with trace_read(settings, source="ui", transport="local", operation="home"):
        assert len(request_headers()[TRACE_HEADER]) == 32
    assert not list(tmp_path.iterdir())


def test_sql_tracing_isolated_per_thread_counts_failures_and_does_not_log_sql(tmp_path):
    path = tmp_path / "trace.jsonl"
    settings = Settings(_env_file=None, progcons_read_trace_file=str(path))
    factory = build_session_factory(f"sqlite:///{tmp_path / 'trace.db'}")

    def read(index):
        with trace_read(settings, source="ui", transport="local", operation="home",
                        engine=factory.kw["bind"]), factory() as session:
            for _ in range(index + 1):
                session.execute(text("SELECT :private_value"), {"private_value": "secret-text"})

    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(read, range(4)))
        recorded = rows(path)
        assert sorted(row["sql_queries"] for row in recorded) == [1, 2, 3, 4]
        assert len({row["trace_id"] for row in recorded}) == 4
        assert all(row["sql_ms"] >= 0 and row["sql_errors"] == 0 for row in recorded)
        with (pytest.raises(OperationalError),
              trace_read(settings, source="ui", transport="local", operation="home",
                         engine=factory.kw["bind"]), factory() as session):
            session.execute(text("SELECT missing_column FROM missing_private_table"))
        failed = rows(path)[-1]
        assert failed["sql_queries"] == failed["sql_errors"] == 1
        assert failed["error_type"]
        assert not any(word in path.read_text() for word in
                       ("secret-text", "SELECT", "missing_private_table", "sqlite:"))
    finally:
        factory.kw["bind"].dispose()


@pytest.fixture(params=[False, True], ids=["eager", "deferred"])
def live_backend(tmp_path, monkeypatch, request):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'reader.db'}")
    monkeypatch.setenv("RIGHTS_PROFILE", "research")
    monkeypatch.setenv("REDIS_URL", "")
    monkeypatch.setenv("CATEGORY_AGENTS_ENABLED", "false")
    monkeypatch.setenv("PROGCONS_READ_TRACE_FILE", str(tmp_path / "reads.jsonl"))
    monkeypatch.setenv("PROGCONS_READ_TRACE_RUN", "fixture")
    monkeypatch.setenv("PROGCONS_LOCAL_BACKEND_LAZY", str(request.param))
    factory = build_session_factory(f"sqlite:///{tmp_path / 'reader.db'}")
    stamp = datetime(2026, 10, 10, 12, tzinfo=UTC)
    with session_scope(factory) as session:
        topic = Topic(snapshot_at=stamp, category="politics", cluster_key="transport",
                      label="공개 정책 이슈", keywords="정책", article_count=1, publisher_count=1,
                      volume_score=1, growth_score=1, diversity_score=1, engagement_score=0, issue_score=.8)
        session.add(topic)
        session.flush()
        bundle = {k: v for k, v in demo_payload()[2][9001].items() if k not in {"status", "model"}}
        bundle["topic_id"] = topic.id
        artifact = TopicAnalysisArtifact(topic_id=topic.id, input_hash="a" * 64,
            bundle_json=json.dumps(bundle, ensure_ascii=False), article_framings_json="[]")
        release = FeedRelease(snapshot_at=stamp, release_hash="b" * 64, status="ready",
                              expected_count=1, ready_count=1, published_at=stamp)
        session.add_all([artifact, release])
        session.flush()
        session.add(TopicPublication(release_id=release.id, topic_id=topic.id, artifact_id=artifact.id))
        topic_id = topic.id
    backend = LocalBackend()
    try:
        yield backend, topic_id, tmp_path / "reads.jsonl"
    finally:
        backend.factory.dispose()
        factory.kw["bind"].dispose()


@pytest.mark.parametrize("cached", [False, True])
def test_real_api_and_local_parity_and_correlated_sql_spans(live_backend, monkeypatch, cached):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from progcons import api, feed_cache

    backend, topic_id, path = live_backend
    if cached:
        class Redis:
            def __init__(self):
                self.values = {}

            def get(self, key):
                return self.values.get(key)

            def setnx(self, key, value):
                self.values.setdefault(key, value.encode())

            def setex(self, key, _ttl, value):
                self.values[key] = value.encode()

        redis = Redis()
        backend.settings.redis_url = "redis://fixture/0"
        monkeypatch.setattr(feed_cache, "_client", lambda _url: redis)
    monkeypatch.setattr(api, "settings", backend.settings)
    monkeypatch.setattr(api, "factory", backend.factory)
    with TestClient(api.app) as http:
        client = ApiClient("http://testserver")
        client._http = http
        with trace_read(backend.settings, source="ui", transport="api", operation="home"):
            a = client.get("/home?top_limit=5&category_limit=100&briefing_date=2026-10-10")
        with trace_read(backend.settings, source="ui", transport="local", operation="home"):
            observe_factory(backend.factory, backend.settings)
            b = backend.home(5, 100, True, date(2026, 10, 10))
        checker = script("check_ui_transport")
        assert checker.digest(a) == checker.digest(b)
        assert a["all_categories"]["politics"][0]["topic_id"] == topic_id
        assert checker.check(client, backend, date(2026, 10, 10), topic_id)["equal"]
        checked = checker.check(client, backend, date(2026, 10, 10), all_pages=True)
        assert checked["equal"] and checked["checked_pages"] == 1
        with pytest.raises(ValueError, match="max-pages"):
            checker.check(client, backend, date(2026, 10, 10), all_pages=True, max_pages=0)
        with pytest.raises(ValueError, match="not present"):
            checker.check(client, backend, date(2026, 10, 10), 999999)
    recorded = rows(path)
    ui_api = next(row for row in recorded if row["source"] == "ui" and row["transport"] == "api")
    service = next(row for row in recorded if row["source"] == "api")
    local = next(row for row in recorded if row["transport"] == "local")
    assert ui_api["trace_id"] == service["trace_id"]
    assert ui_api["sql_queries"] is None and not ui_api["sql_observed"]
    assert service["sql_queries"] > 0
    assert (local["sql_queries"] == 0) if cached else (local["sql_queries"] > 0)
    assert service["backend_config_sha256"] == local["backend_config_sha256"]


def test_compare_rejects_missing_load_wrong_transport_and_missing_api_spans(tmp_path):
    import csv

    compare = script("compare_ui_transport").compare
    folders, traces = [], []
    for label, mode, latency in (("A1", "api", 100), ("B1", "local", 80)):
        folder = tmp_path / label
        folder.mkdir()
        folders.append(folder)
        summary = {"workload_sha256": "same", "workload": {"visits": 1}, "runner_version": "v",
                   "run_label": label, "planned_visits": 1, "finished_visits": 1,
                   "action_counts": {"home": 1}}
        (folder / "ui-summary.json").write_text(json.dumps(summary))
        with (folder / "ui-events.csv").open("w", newline="") as handle:
            writer = csv.DictWriter(handle, ("visit", "persona", "action", "url", "latency_ms", "status"))
            writer.writeheader()
            writer.writerow({"visit": 0, "persona": "office", "action": "home", "url": "http://test/",
                             "latency_ms": latency, "status": "ok"})
        row = {"source": "ui", "transport": mode, "run_id": label, "trace_id": label,
               "operation": "home", "duration_ms": latency, "error_type": None,
               "sql_observed": mode == "local", "sql_queries": 0 if mode == "local" else None,
               "sql_ms": 0 if mode == "local" else None, "backend_config_sha256": "same",
               "version": "0.16.55", "sql_errors": 0}
        trace = folder / "reads.jsonl"
        trace.write_text(json.dumps(row) + "\n")
        if mode == "api":
            with trace.open("a") as handle:
                handle.write(json.dumps({**row, "source": "api", "transport": "service",
                                         "sql_observed": True, "sql_queries": 0, "sql_ms": 0}) + "\n")
        traces.append(trace)
    result = compare(*folders, *traces)
    assert result["eligible_for_comparison"]
    assert result["browser_p95_reduction_percent"] == {"home": 20}
    original_b_trace = traces[1].read_text()
    b_row = json.loads(original_b_trace)
    for changes in ({"transport": "api"}, {"backend_config_sha256": "different"}):
        traces[1].write_text(json.dumps({**b_row, **changes}) + "\n")
        assert not compare(*folders, *traces)["eligible_for_comparison"]
    traces[1].write_text(original_b_trace)
    traces[0].write_text(traces[0].read_text().splitlines()[0] + "\n")
    rejected = compare(*folders, *traces)
    assert not rejected["eligible_for_comparison"]
    assert rejected["browser_p95_reduction_percent"] == {}
    (folders[1] / "ui-summary.json").write_text(json.dumps({**summary, "capacity_skipped_visits": 1}))
    rejected = compare(*folders, *traces)
    assert any("failed/skipped" in issue for issue in rejected["issues"])


def test_timestamp_normalization_does_not_hide_content_changes():
    checker = script("check_ui_transport")
    assert checker.digest({"published_at": "2026-10-10T12:00:00Z"}) == checker.digest(
        {"published_at": datetime(2026, 10, 10, 12, tzinfo=UTC)})
    assert checker.digest({"title": "A"}) != checker.digest({"title": "B"})


def test_deferred_cache_hits_need_no_engine_and_keep_all_reader_contracts(tmp_path, monkeypatch):
    from progcons import db, feed_cache

    monkeypatch.setenv("DATABASE_URL", "sqlite:///:memory:")
    monkeypatch.setenv("RIGHTS_PROFILE", "research")
    monkeypatch.setenv("PROGCONS_LOCAL_BACKEND_LAZY", "true")
    monkeypatch.setenv("REDIS_URL", "redis://synthetic/0")
    monkeypatch.setenv("PROGCONS_READ_TRACE_FILE", str(tmp_path / "cache.jsonl"))
    monkeypatch.setattr(db, "build_session_factory", lambda *_a, **_k: pytest.fail("DB on cache hit"))
    values = {"detail": {"topic_id": 7}, "page": {"topic": {"topic_id": 7}, "opinion": None},
              "opinion": None, "framings": [], "home": {"top_issues": [], "all_categories": {}}}

    class Cache:
        def get(self, key):
            if key.endswith(":generation"):
                return b"g"
            value = values["home"] if key.endswith(":snapshot-v1") else values[key.rsplit(":", 1)[-1]]
            return json.dumps(value).encode()

    monkeypatch.setattr(feed_cache, "_client", lambda _url: Cache())
    backend = LocalBackend()
    operations = (("home", lambda: backend.home(5, 100)), ("detail", lambda: backend.topic(7)),
                  ("page", lambda: backend.page(7)), ("opinion", lambda: backend.opinion(7)),
                  ("framings", lambda: backend.article_framings(7)))
    for operation, call in operations:
        with trace_read(backend.settings, source="ui", transport="local", operation=operation):
            observe_factory(backend.factory, backend.settings)
            result = call()
        if operation != "home":
            assert result == values[operation]
        assert backend.factory.peek_engine() is None
    recorded = rows(tmp_path / "cache.jsonl")
    assert all(r["local_backend_lazy"] and r["sql_observed"] and r["sql_queries"] == 0
               and r["engine_initialized"] is False for r in recorded)
    backend.factory.dispose()  # Does not initialize an unused engine.


@pytest.mark.parametrize("outage", [False, True], ids=["miss", "redis-down"])
def test_local_factory_fallback_still_reads_db_and_observes_sql(live_backend, monkeypatch, outage):
    from progcons import feed_cache

    backend, topic_id, path = live_backend
    backend.settings.redis_url = "redis://synthetic/0"

    class Cache:
        def get(self, key):
            if outage:
                raise ConnectionError("private Redis detail must not be logged")
            return b"g" if key.endswith(":generation") else None

        def setex(self, *_args):
            pass

    monkeypatch.setattr(feed_cache, "_client", lambda _url: Cache())
    if backend.settings.progcons_local_backend_lazy:
        assert backend.factory.peek_engine() is None
    with trace_read(backend.settings, source="ui", transport="local", operation="home"):
        observe_factory(backend.factory, backend.settings)
        result = backend.home(5, 100, True, date(2026, 10, 10))
    assert result["all_categories"]["politics"][0]["topic_id"] == topic_id
    row = rows(path)[-1]
    assert row["sql_observed"] and row["sql_queries"] > 0 and not row["sql_errors"]
    assert row["engine_initialized"] and not row["error_type"]
    assert any(s["name"] == "database_load" for s in row["stages"])
    assert "private Redis detail" not in path.read_text()


def test_deferred_factory_serializes_first_setup_and_retries_after_failure(monkeypatch):
    from progcons import db
    from progcons.reader_factory import ReaderSessionFactory

    original, calls = db.build_session_factory, []

    def build(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("transient setup failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(db, "build_session_factory", build)
    factory = ReaderSessionFactory("sqlite:///:memory:")
    with pytest.raises(RuntimeError):
        factory.resolve()
    assert factory.peek_engine() is None
    with ThreadPoolExecutor(max_workers=8) as pool:
        resolved = list(pool.map(lambda _n: factory.resolve(), range(24)))
    assert len(calls) == 2 and len({id(f) for f in resolved}) == 1
    factory.dispose()


def test_cold_synthetic_profile_avoids_models_and_keeps_payloads_equal():
    pytest.importorskip("streamlit")
    pytest.importorskip("plotly")
    result = script("profile_local_reader").profile(1, 4)
    assert result["all_payloads_equal"]
    eager, deferred = result["summaries"]["eager"], result["summaries"]["deferred"]
    assert eager["engine_initialized"] == eager["models_imported"] == 1
    assert deferred["engine_initialized"] == deferred["models_imported"] == 0
    assert eager["first_read_sql_queries"] == deferred["first_read_sql_queries"] == 0


def test_local_init_compare_requires_both_local_and_opposite_verified_options(tmp_path):
    import csv

    folders, traces = [], []
    for label, lazy in (("initA1", False), ("initB1", True)):
        folder = tmp_path / label
        folder.mkdir()
        folders.append(folder)
        (folder / "ui-summary.json").write_text(json.dumps({"workload_sha256": "same",
            "workload": {"visits": 1}, "runner_version": "v", "run_label": label,
            "planned_visits": 1, "finished_visits": 1, "action_counts": {"home": 1}}))
        with (folder / "ui-events.csv").open("w", newline="") as handle:
            writer = csv.DictWriter(handle, ("visit", "persona", "action", "url", "latency_ms", "status"))
            writer.writeheader()
            writer.writerow({"visit": 0, "persona": "office", "action": "home", "url": "http://test/",
                             "latency_ms": 100, "status": "ok"})
        row = {"source": "ui", "transport": "local", "run_id": label, "trace_id": label,
               "operation": "home", "duration_ms": 30, "error_type": None, "sql_observed": True,
               "sql_queries": 0, "sql_ms": 0, "sql_errors": 0, "backend_config_sha256": "same",
               "version": "0.16.56", "timestamp_utc": "2026-10-17T00:00:00+00:00",
               "local_backend_lazy": lazy, "stages": [{"name": "backend_open", "duration_ms": 25}]}
        path = folder / "trace.jsonl"
        path.write_text(json.dumps(row) + "\n")
        traces.append(path)
    compare = script("compare_ui_transport").compare
    result = compare(*folders, *traces, experiment="local-init")
    assert result["eligible_for_comparison"]
    assert result["ui_reads"]["A"]["home"]["first_read_ms"] == 30
    original = json.loads(traces[1].read_text())
    for changes in ({"local_backend_lazy": False}, {"transport": "api"}, {"stages": []}):
        traces[1].write_text(json.dumps({**original, **changes}) + "\n")
        result = compare(*folders, *traces, experiment="local-init")
        assert not result["eligible_for_comparison"] and not result["browser_p95_reduction_percent"]
