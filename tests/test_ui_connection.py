import json
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.exc import OperationalError

from progcons import config, ui_support
from progcons.db import build_session_factory, session_scope
from progcons.models import FeedRelease, Topic, TopicAnalysisArtifact, TopicPublication


@pytest.fixture
def local_ui(tmp_path, monkeypatch):
    testing = pytest.importorskip("streamlit.testing.v1")
    import streamlit as st

    env_file = tmp_path / "ui.env"
    env_file.write_text("RIGHTS_PROFILE=research\n", encoding="utf-8")
    monkeypatch.setattr(config, "PROJECT_ENV_FILE", env_file)
    monkeypatch.setenv("RIGHTS_PROFILE", "research")
    monkeypatch.setenv("PROGCONS_UI_DEMO_MODE", "false")
    monkeypatch.setenv("PROGCONS_UI_FORCE_API", "false")
    monkeypatch.setenv("PROGCONS_API_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("MANAGER_CYCLE_HOURS", "3")
    monkeypatch.setenv("HOME_AUTO_REFRESH_SECONDS", "60")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'ui.db'}")
    factory = build_session_factory(f"sqlite:///{tmp_path / 'ui.db'}")
    now = datetime.now(UTC)
    with session_scope(factory) as session:
        topic = Topic(snapshot_at=now, category="politics", cluster_key="direct-db",
            label="DB 직접 조회 정책 이슈", keywords="정책", article_count=1, publisher_count=1,
            volume_score=1, growth_score=1, diversity_score=1, engagement_score=0, issue_score=0.8)
        session.add(topic)
        session.flush()
        bundle = {key: value for key, value in ui_support.demo_payload()[2][9001].items()
            if key not in {"status", "model"}}
        bundle["topic_id"] = topic.id
        bundle_json = json.dumps(bundle, ensure_ascii=False)
        artifact = TopicAnalysisArtifact(topic_id=topic.id, input_hash="i" * 64,
            bundle_json=bundle_json, article_framings_json="[]")
        release = FeedRelease(snapshot_at=now, release_hash="r" * 64, status="ready",
            expected_count=1, ready_count=1, published_at=now)
        session.add_all([artifact, release])
        session.flush()
        session.add(TopicPublication(release_id=release.id, topic_id=topic.id, artifact_id=artifact.id))

    backends = []
    original_backend = ui_support.LocalBackend

    def record_backend():
        backend = original_backend()
        backends.append(backend)
        return backend

    monkeypatch.setattr(ui_support, "LocalBackend", record_backend)

    def published_home():
        backend = original_backend()
        try:
            return backend.home(briefing_date=now.astimezone(ZoneInfo("Asia/Seoul")).date())
        finally:
            backend.factory.kw["bind"].dispose()

    calls = []

    def unavailable_api(client, path, allow_404=False):
        calls.append((client.base_url, path))
        raise ui_support.ApiError("synthetic API unavailable")

    monkeypatch.setattr(ui_support.ApiClient, "get", unavailable_api)
    app = testing.AppTest.from_file(str(Path(__file__).resolve().parents[1] / "streamlit_app.py"),
        default_timeout=30)
    app.query_params.update(menu="politics", date=now.astimezone(ZoneInfo("Asia/Seoul")).date().isoformat(),
        slot="afternoon", theme="dark")
    st.cache_resource.clear()
    try:
        yield SimpleNamespace(app=app, factory=factory, artifact_id=artifact.id, bundle_json=bundle_json,
            calls=calls, backends=backends, record_backend=record_backend, env_file=env_file,
            published_home=published_home)
    finally:
        st.cache_resource.clear()
        for backend in backends:
            backend.factory.kw["bind"].dispose()
        factory.kw["bind"].dispose()


def assert_navigation(app):
    nav = [item.value for item in app.markdown if '<nav class="app-nav"' in item.value]
    assert len(nav) == 1
    assert all(label in nav[0] for label in ("주요 이슈", "정치", "국제", "사회", "경제", "문화", "스포츠", "IT·과학"))
    assert app.session_state.menu == "politics"
    assert app.session_state.ui_theme == "dark"
    # AppTest releases differ: a single query value can remain a list or
    # collapse to str. Compare the last URL value, as st.query_params does.
    query_date = app.query_params["date"]
    if isinstance(query_date, list):
        assert query_date
        query_date = query_date[-1]
    assert app.session_state.briefing_date.isoformat() == query_date
    assert app.session_state.slot == "afternoon"


def test_unmapped_article_claims_and_input_coverage_render_in_detail(local_ui):
    bundle = json.loads(local_ui.bundle_json)
    bundle["framing"]["progressive_claims"] = []
    bundle["framing"]["conservative_claims"] = []
    bundle["framing"]["unmapped_claims"] = [{"claim": "정치적 책임을 요구했다는 보도다.",
        "explanation": "제공된 자료에서 발언의 정치 방향은 확인되지 않는다.",
        "article_ids": [4000], "evidence_ids": ["A4000:P001"]}]
    bundle["framing"]["limitations"] = ["본문 없이 요약만 확보한 기사다."]
    bundle["article_input_coverage"] = [{"article_id": 4000, "evidence_origin": "summary", "characters": 180}]
    with session_scope(local_ui.factory) as session:
        session.get(TopicAnalysisArtifact, local_ui.artifact_id).bundle_json = json.dumps(bundle, ensure_ascii=False)
    local_ui.app.query_params["topic"] = str(bundle["topic_id"])
    app = local_ui.app.run()
    assert not app.exception and not app.error
    assert any(item.value == "보도된 주장·반론" for item in app.subheader)
    assert any("정치적 책임을 요구했다" in item.value for item in app.markdown)
    assert any("본문 0개 · 요약 1개 · 제목만 0개" in item.value for item in app.caption)
    assert any("정치 방향은 확인되지 않는다" in item.value for item in app.caption)


def test_safety_exclusion_shows_partial_badge_and_visible_detail_warning(local_ui):
    bundle = json.loads(local_ui.bundle_json)
    bundle["comment_exclusion_counts"] = {"refusal": 10}
    with session_scope(local_ui.factory) as session:
        session.get(TopicAnalysisArtifact, local_ui.artifact_id).bundle_json = json.dumps(bundle, ensure_ascii=False)
    app = local_ui.app.run()
    assert not app.exception
    assert any("댓글 · 부분 분석" in item.value for item in app.markdown)
    app.query_params["topic"] = str(bundle["topic_id"])
    app.run()
    assert not app.exception
    assert any("안전 중단으로 10개 제외" in item.value for item in app.warning)


@pytest.mark.parametrize("setting_source", ["environment", "dotenv"])
@pytest.mark.parametrize("lazy", ["false", "true"])
def test_false_reads_real_db_with_api_url_set_and_api_offline(local_ui, monkeypatch, setting_source, lazy):
    monkeypatch.setenv("PROGCONS_LOCAL_BACKEND_LAZY", lazy)
    if setting_source == "dotenv":
        local_ui.env_file.write_text("RIGHTS_PROFILE=research\nPROGCONS_UI_FORCE_API=false\n"
            "PROGCONS_API_URL=http://127.0.0.1:1\n", encoding="utf-8")
        monkeypatch.delenv("PROGCONS_UI_FORCE_API")
        monkeypatch.delenv("PROGCONS_API_URL")
    modules_before = set(sys.modules)
    app = local_ui.app.run()
    assert not app.exception and not app.error
    assert any("DB 직접 조회 정책 이슈" in item.value for item in app.markdown)
    assert any("실시간 브리핑" in item.value for item in app.markdown)
    assert local_ui.calls == []
    assert len(local_ui.backends) == 1
    assert "progcons.api" not in set(sys.modules) - modules_before
    assert "fastapi" not in set(sys.modules) - modules_before
    assert_navigation(app)


@pytest.mark.parametrize("force_api", ["true", None])
def test_explicit_api_or_legacy_url_keeps_api_route(local_ui, monkeypatch, force_api):
    if force_api is None:
        monkeypatch.delenv("PROGCONS_UI_FORCE_API")
    else:
        monkeypatch.setenv("PROGCONS_UI_FORCE_API", force_api)
    payload = local_ui.published_home()

    def get_api(client, path, allow_404=False):
        local_ui.calls.append((client.base_url, path))
        return payload

    monkeypatch.setattr(ui_support.ApiClient, "get", get_api)
    app = local_ui.app.run()
    assert not app.exception and not app.error
    assert len(local_ui.calls) == 1 and local_ui.calls[0][1].startswith("/home?")
    assert local_ui.backends == []
    assert_navigation(app)


@pytest.mark.parametrize("retry", ["button", "timer"])
def test_api_error_keeps_navigation_and_retry_recovers(local_ui, monkeypatch, retry):
    monkeypatch.setenv("PROGCONS_UI_FORCE_API", "true")
    app = local_ui.app.run()
    assert not app.exception and len(app.error) == 1
    assert_navigation(app)
    assert any("60초마다 자동으로 다시 확인합니다." in item.value for item in app.caption)
    payload = local_ui.published_home()
    monkeypatch.setattr(ui_support.ApiClient, "get", lambda *args, **kwargs: payload)
    if retry == "button":
        app.button(key="retry_page").click().run()
    else:
        from streamlit.testing.v1.local_script_runner import LocalScriptRunner

        original_request = LocalScriptRunner.request_rerun
        storage = getattr(app, "_fragment_storage", None)
        if storage is not None:
            fragment_ids = list(storage._fragments)
            assert fragment_ids
            monkeypatch.setattr(LocalScriptRunner, "request_rerun", lambda runner, data:
                original_request(runner, replace(data, fragment_id_queue=fragment_ids)))
        # Older AppTest has no retained fragment storage. In that release,
        # verify recovery by a full rerun; current releases exercise fragment
        # rerun above, and both must keep navigation and show the recovered feed.
        app.run()
    assert not app.exception and not app.error
    assert any("DB 직접 조회 정책 이슈" in item.value for item in app.markdown)
    assert_navigation(app)


def test_invalid_saved_analysis_keeps_local_mode_and_retry_recovers(local_ui):
    with session_scope(local_ui.factory) as session:
        session.get(TopicAnalysisArtifact, local_ui.artifact_id).bundle_json = "invalid saved analysis"
    app = local_ui.app.run()
    assert not app.exception and len(app.error) == 1
    assert_navigation(app)
    assert local_ui.calls == []
    with session_scope(local_ui.factory) as session:
        session.get(TopicAnalysisArtifact, local_ui.artifact_id).bundle_json = local_ui.bundle_json
    app.button(key="retry_page").click().run()
    assert not app.exception and not app.error
    assert any("DB 직접 조회 정책 이슈" in item.value for item in app.markdown)
    assert local_ui.calls == []
    assert_navigation(app)


def test_local_backend_startup_error_keeps_navigation_and_retries(local_ui, monkeypatch):
    def unavailable_database():
        raise OperationalError("private database statement", {}, RuntimeError("private connection"))

    monkeypatch.setattr(ui_support, "LocalBackend", unavailable_database)
    app = local_ui.app.run()
    assert not app.exception and len(app.error) == 1
    assert_navigation(app)
    assert "private" not in app.error[0].value
    assert local_ui.calls == []
    monkeypatch.setattr(ui_support, "LocalBackend", local_ui.record_backend)
    app.button(key="retry_page").click().run()
    assert not app.exception and not app.error
    assert any("DB 직접 조회 정책 이슈" in item.value for item in app.markdown)
    assert local_ui.calls == []
    assert_navigation(app)


def test_unset_api_settings_default_to_real_db(local_ui, monkeypatch):
    monkeypatch.delenv("PROGCONS_UI_FORCE_API")
    monkeypatch.delenv("PROGCONS_API_URL")
    app = local_ui.app.run()
    assert not app.exception and not app.error
    assert any("DB 직접 조회 정책 이슈" in item.value for item in app.markdown)
    assert local_ui.calls == [] and len(local_ui.backends) == 1
    assert_navigation(app)


def test_force_api_without_url_uses_default_address(local_ui, monkeypatch):
    monkeypatch.setenv("PROGCONS_UI_FORCE_API", "true")
    monkeypatch.delenv("PROGCONS_API_URL")
    payload = local_ui.published_home()

    def get_api(client, path, allow_404=False):
        local_ui.calls.append((client.base_url, path))
        return payload

    monkeypatch.setattr(ui_support.ApiClient, "get", get_api)
    app = local_ui.app.run()
    assert not app.exception and not app.error
    assert local_ui.calls[0][0] == "http://127.0.0.1:8000"
    assert local_ui.backends == []
    assert_navigation(app)


def test_detail_does_not_depend_on_loading_the_entire_home(local_ui, monkeypatch):
    def unavailable_home(*args, **kwargs):
        raise RuntimeError('unrelated date feed failure')
    def backend_without_home():
        backend = local_ui.record_backend()
        backend.home = unavailable_home
        return backend
    monkeypatch.setattr(ui_support, 'LocalBackend', backend_without_home)
    topic_id = json.loads(local_ui.bundle_json)['topic_id']
    local_ui.app.query_params['topic'] = str(topic_id)
    app = local_ui.app.run()
    assert not app.exception and not app.error
    assert app.title[0].value == 'DB 직접 조회 정책 이슈'


def test_calendar_change_without_date_url_survives_fragment_rerun(local_ui):
    from datetime import timedelta
    day = datetime.now(ZoneInfo('Asia/Seoul')).date()
    yesterday = day - timedelta(days=1)
    local_ui.app.query_params.clear()
    local_ui.app.query_params['menu'] = 'politics'
    app = local_ui.app.run()
    assert not app.exception
    app.date_input[0].set_value(yesterday).run()
    assert not app.exception and not app.error
    assert app.session_state.briefing_date == yesterday
    app.run()
    assert app.session_state.briefing_date == yesterday
    app.query_params['date'] = day.isoformat()
    app.run()
    assert not app.exception and app.session_state.briefing_date == day


def test_local_ui_records_actual_transport_and_sql_without_api(local_ui, monkeypatch, tmp_path):
    path = tmp_path / "local-trace.jsonl"
    monkeypatch.setenv("PROGCONS_READ_TRACE_FILE", str(path))
    monkeypatch.setenv("PROGCONS_READ_TRACE_RUN", "B1")
    app = local_ui.app.run()
    assert not app.exception and not app.error
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["transport"] == "local" and rows[0]["run_id"] == "B1"
    assert rows[0]["sql_observed"] and rows[0]["sql_queries"] > 0
    assert local_ui.calls == []


def test_api_ui_records_actual_transport_and_preserves_error_retry(local_ui, monkeypatch, tmp_path):
    path = tmp_path / "api-trace.jsonl"
    monkeypatch.setenv("PROGCONS_READ_TRACE_FILE", str(path))
    monkeypatch.setenv("PROGCONS_READ_TRACE_RUN", "A1")
    monkeypatch.setenv("PROGCONS_UI_FORCE_API", "true")
    app = local_ui.app.run()
    assert not app.exception and app.error
    row = json.loads(path.read_text().splitlines()[0])
    assert row["transport"] == "api" and row["error_type"] == "ApiError"
    assert row["sql_queries"] is None and not row["sql_observed"]
