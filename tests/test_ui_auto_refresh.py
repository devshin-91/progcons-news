import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from progcons import config, ui_support
from progcons.briefing import build_editions


def test_timer_fragment_reads_new_data_without_button_clicks_and_preserves_navigation(tmp_path, monkeypatch):
    testing = pytest.importorskip("streamlit.testing.v1")
    import streamlit as st
    from streamlit.testing.v1.local_script_runner import LocalScriptRunner

    class Clock(datetime):
        instant = datetime(2026, 10, 3, 4, 10, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)

    clock_module = ModuleType("progcons_refresh_test_clock")
    clock_module.datetime = Clock
    monkeypatch.setitem(sys.modules, clock_module.__name__, clock_module)
    env_file = tmp_path / "ui.env"
    env_file.write_text("RIGHTS_PROFILE=research\nPROGCONS_UI_DEMO_MODE=false\n", encoding="utf-8")
    monkeypatch.setattr(config, "PROJECT_ENV_FILE", env_file)
    monkeypatch.setenv("RIGHTS_PROFILE", "research")
    monkeypatch.setenv("PROGCONS_UI_DEMO_MODE", "false")
    monkeypatch.delenv("PROGCONS_API_URL", raising=False)
    monkeypatch.setenv("PROGCONS_UI_FORCE_API", "false")
    state = {"label": "처음 게시된 가상 정책 이슈", "calls": 0}

    def home(**kwargs):
        state["calls"] += 1
        payload = ui_support.demo_payload()[0]
        row = dict(payload["categories"]["politics"][0])
        row.update(label=state["label"], published_at=Clock.instant - timedelta(minutes=5))
        day = kwargs["briefing_date"]
        return {**payload, "feed_date": day.isoformat(),
            "categories": {"politics": [row]}, "all_categories": {"politics": [row]},
            "briefings": build_editions([row], day, "Asia/Seoul", Clock.instant)}

    backend = SimpleNamespace(settings=SimpleNamespace(home_auto_refresh_seconds=60), home=home)
    monkeypatch.setattr(ui_support, "LocalBackend", lambda: backend)
    source = (Path(__file__).resolve().parents[1] / "streamlit_app.py").read_text(encoding="utf-8")
    source = source.replace("from datetime import date, datetime, timedelta",
        "from datetime import date, timedelta\nfrom progcons_refresh_test_clock import datetime")
    app = testing.AppTest.from_string(source, default_timeout=30)
    day = Clock.instant.astimezone(ZoneInfo("Asia/Seoul")).date().isoformat()
    app.query_params.update(menu="politics", date=day, slot="afternoon", theme="dark")
    st.cache_resource.clear()
    try:
        app.run()
        assert not app.error and not app.exception
        assert state["calls"] == 1
        assert any(state["label"] in item.value for item in app.markdown)
        fragment_ids = list(app._fragment_storage._fragments)
        assert len(fragment_ids) == 1
        original_request = LocalScriptRunner.request_rerun

        def timer_request(runner, data):
            return original_request(runner, replace(data, fragment_id_queue=fragment_ids))

        # Send the same fragment-only request as the browser timer, without a widget action.
        monkeypatch.setattr(LocalScriptRunner, "request_rerun", timer_request)
        Clock.instant += timedelta(seconds=60)
        state["label"] = "추가 댓글 분석 후 갱신된 가상 정책 이슈"
        app.run()
        assert not app.error and not app.exception
        assert state["calls"] == 2
        assert any(state["label"] in item.value for item in app.markdown)
        assert any("60초마다 확인 · 마지막 확인 10-03 13:11:00" in item.value for item in app.caption)
        assert app.session_state.menu == "politics"
        assert app.session_state.slot == "afternoon"
        assert app.session_state.ui_theme == "dark"
        assert app.session_state.briefing_date.isoformat() == day
    finally:
        st.cache_resource.clear()


def test_api_ui_reads_refresh_interval_from_dotenv(tmp_path, monkeypatch):
    testing = pytest.importorskip("streamlit.testing.v1")
    env_file = tmp_path / "ui.env"
    env_file.write_text("HOME_AUTO_REFRESH_SECONDS=90\n", encoding="utf-8")
    monkeypatch.setattr(config, "PROJECT_ENV_FILE", env_file)
    monkeypatch.setenv("PROGCONS_UI_DEMO_MODE", "true")
    monkeypatch.setenv("RIGHTS_PROFILE", "portfolio")
    monkeypatch.delenv("HOME_AUTO_REFRESH_SECONDS", raising=False)
    app = testing.AppTest.from_file(str(Path(__file__).resolve().parents[1] / "streamlit_app.py"), default_timeout=30)
    app.run()
    assert not app.error and not app.exception
    assert any("90초마다 확인 · 마지막 확인" in item.value for item in app.caption)
