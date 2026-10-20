import asyncio
import csv
import importlib.util
import json
import re
import sys
import time
from datetime import date, timedelta
from html import unescape
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from test_ui_connection import local_ui  # noqa: F401 - shared AppTest fixture

from progcons.ui_navigation import apply_navigation, navigation_href, navigation_target

ROOT = Path(__file__).resolve().parents[1]


def script(name, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_session_target_is_the_same_public_url_as_a_link_and_clears_old_topic():
    state = {"menu": "politics", "briefing_date": date(2026, 10, 10),
             "slot": "afternoon", "ui_theme": "dark", "selected_topic_id": 7}
    class Query(dict):
        def from_dict(self, value):
            self.clear()
            self.update(value)
    query = Query(topic="7", unrelated="old")
    expected = navigation_target(state, menu="economy")
    assert apply_navigation(state, query, menu="economy") == expected == query
    assert "topic" not in query and "selected_topic_id" not in state
    assert state["briefing_date"] == date(2026, 10, 10) and state["ui_theme"] == "dark"
    assert navigation_href(state, topic=10) == "?menu=economy&date=2026-10-10&slot=afternoon&theme=dark&topic=10"


def test_native_menu_and_detail_preserve_date_theme_slot_and_direct_urls(local_ui, monkeypatch):  # noqa: F811
    monkeypatch.setenv("PROGCONS_UI_SESSION_NAVIGATION", "true")
    app = local_ui.app.run()
    assert not app.exception and not app.error
    initial_date = app.session_state.briefing_date
    assert any(b.key == "nav_menu_economy" for b in app.button)
    app.button(key="nav_menu_economy").click().run()
    assert not app.exception and app.session_state.menu == "economy"
    app.button(key="nav_menu_politics").click().run()
    next(b for b in app.button if b.key.startswith("nav_topic_")).click().run()
    assert not app.exception and not app.error
    assert app.title[0].value == "DB 직접 조회 정책 이슈"
    assert app.session_state.briefing_date == initial_date
    assert app.session_state.ui_theme == "dark" and app.session_state.slot == "afternoon"
    topic = app.query_params["topic"]
    app.button(key="nav_menu_economy").click().run()
    assert "topic" not in app.query_params
    # A direct URL/history update still selects the correct page.
    app.query_params.update(menu="politics", topic=topic, theme="light")
    app.run()
    assert not app.exception and app.session_state.ui_theme == "light"
    assert app.title[0].value == "DB 직접 조회 정책 이슈"


def test_native_navigation_preserves_calendar_and_other_session(local_ui, monkeypatch):  # noqa: F811
    import streamlit.testing.v1 as testing
    monkeypatch.setenv("PROGCONS_UI_SESSION_NAVIGATION", "true")
    app = local_ui.app.run()
    other = testing.AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=30)
    day = app.session_state.briefing_date
    other.query_params.update(menu="economy", date=day.isoformat(), theme="light", slot="morning")
    other.run()
    app.button(key="nav_menu_culture").click().run()
    assert not app.exception and not other.exception
    assert other.session_state.menu == "economy" and other.session_state.ui_theme == "light"
    assert app.session_state.menu == "culture" and app.session_state.ui_theme == "dark"
    app.date_input[0].set_value(day - timedelta(days=1)).run()
    assert not app.exception and app.session_state.briefing_date == day - timedelta(days=1)
    assert other.session_state.briefing_date == day


def test_disabled_navigation_preserves_link_controls(local_ui, monkeypatch):  # noqa: F811
    monkeypatch.setenv("PROGCONS_UI_SESSION_NAVIGATION", "false")
    app = local_ui.app.run()
    assert not app.exception
    assert any('class="perspective-link"' in x.value for x in app.markdown)
    assert not any(b.key and b.key.startswith("nav_menu_") for b in app.button)


@pytest.mark.parametrize("segmented", [True, False])
def test_date_automation_uses_widget_event_and_never_changes_url_directly(monkeypatch, segmented):
    runner = script("bench_streamlit_ui", monkeypatch)
    calls = []
    class Locator:
        def __init__(self, selector):
            self.selector = selector
        def locator(self, selector):
            return Locator(selector)
        async def count(self):
            assert self.selector == '[role="spinbutton"]'
            return 3 if segmented else 0
        async def wait_for(self, **kwargs):
            assert self.selector == '[data-testid="stDateInputField"]'
            assert kwargs == {"state": "visible"}
        async def evaluate(self, js, value):
            assert self.selector == '[data-testid="stDateInputField"]'
            assert "ClipboardEvent('paste'" in js and "text/plain" in js
            assert not any(x in js for x in ("location", "sessionStorage", "clipboard.write"))
            calls.append(("paste", value))
        async def fill(self, value):
            assert not segmented and self.selector == 'input:visible'
            calls.append(("fill", value))
        async def press(self, value):
            calls.append(("press", value))
    class Page:
        def get_by_test_id(self, value):
            assert value == "stDateInput"
            return Locator(value)
    mode = asyncio.run(runner.set_widget_date(Page(), "2026-01-01"))
    assert mode == ("segmented-paste" if segmented else "legacy-input")
    assert calls == ([("paste", "2026-01-01")] if segmented else
                     [("fill", "2026-01-01"), ("press", "Enter"), ("press", "Tab")])
    with pytest.raises(ValueError):
        asyncio.run(runner.set_widget_date(Page(), "not-a-date"))


@pytest.mark.parametrize("session", [False, True])
def test_navigation_target_uses_the_automatically_selected_home_slot(local_ui, monkeypatch, session):  # noqa: F811
    monkeypatch.setenv("PROGCONS_UI_SESSION_NAVIGATION", str(session).lower())
    monkeypatch.setenv("PROGCONS_UI_DEMO_MODE", "true")
    app = local_ui.app
    app.query_params.clear()
    app.query_params.update(menu="top", date="2026-10-10", theme="light")
    app.run()
    assert not app.exception and not app.error
    assert app.session_state.slot == "evening"
    markup = "\n".join(x.value for x in app.markdown)
    href = unescape(re.search(r'(?:data-href|href)="([^"]*menu=politics[^"]*)"', markup)[1])
    expected = {k: values[-1] for k, values in parse_qs(urlsplit(href).query).items()}
    assert expected["slot"] == app.session_state.slot
    if session:
        app.button(key="nav_menu_politics").click().run()
        assert not app.exception and not app.error
        assert {k: values[-1] if isinstance(values, list) else values
                for k, values in app.query_params.items()} == expected


@pytest.mark.parametrize("expected,actual,changed,sockets,ok", [
    ("session", "session", False, 0, True), ("links", "links", True, 1, True),
    ("session", "session", True, 0, False), ("session", "session", False, 1, False),
    ("session", "links", False, 0, False), ("links", "links", False, 0, False),
])
def test_browser_validates_actual_document_and_socket_reuse(tmp_path, monkeypatch, expected, actual, changed, sockets, ok):
    timing_class = script("screen_timing", monkeypatch).BrowserTiming
    class Page:
        url = "http://test/?menu=economy"
        calls = 0
        def on(self, *_args):
            pass
        async def evaluate(self, _script):
            self.calls += 1
            return {"time_origin_ms": int(changed and self.calls > 1),
                    "marker": {"render_id": str(self.calls) * 32, "outcome": "ok",
                               "navigation_mode": actual}}
        async def wait_for_function(self, *_args, **_kwargs):
            pass
    class Context:
        async def add_init_script(self, _script):
            pass
    async def run():
        page = Page()
        with timing_class(tmp_path / "browser.jsonl", "run", expected) as timing:
            await timing.install(Context(), page)
            before = await timing.begin(page)
            timing.metrics[page][0] = sockets
            began = time.perf_counter()
            call = timing.finish(page, before, stamp="now", visit=0, action="menu", began=began,
                                 operation_end=began, status="ok")
            if ok:
                await call
            else:
                with pytest.raises(RuntimeError):
                    await call
    asyncio.run(run())
    row = json.loads((tmp_path / "browser.jsonl").read_text())
    assert (row["status"] == "ok") is ok


def create_pair(tmp_path):
    args = {}
    for arm, mode in (("a", "links"), ("b", "session")):
        folder = tmp_path / arm
        folder.mkdir()
        summary = {"run_label": arm, "workload": {"screen_timing": True}, "workload_sha256": "same",
                   "runner_version": "same", "expected_navigation": mode, "started_at_utc": "2026-10-17T00:00:00+00:00",
                   "elapsed_seconds": 10, "finished_visits": 1, "planned_visits": 1,
                   "action_counts": {"home": 1, "menu": 1, "detail": 1}}
        (folder / "ui-summary.json").write_text(json.dumps(summary))
        (folder / "scenario-plan.json").write_text('{"same":true}')
        events, browser, server, reads = [], [], [], []
        for i, action in enumerate(("home", "menu", "detail")):
            rid, tid = arm + str(i), arm + str(i) + "read"
            events.append({"visit": "0", "persona": "reader", "action": action, "url": "http://test/" + action})
            browser.append({"visit": 0, "action": action, "run_id": arm, "render_id": rid, "status": "ok",
                            "diagnostic_action_ms": 100, "completion_check_ms": 1, "navigation_mode": mode,
                            "document_changed": mode == "links" or action == "home",
                            "page_ws_window": {"opened": int(mode == "links" or action == "home")}})
            server.append({"timestamp_utc": "2026-10-17T00:00:01+00:00", "version": "0.16.60",
                           "streamlit_version": "1.65.0",
                           "run_id": arm, "render_id": rid, "navigation_mode": mode, "outcome": "ok",
                           "fragment_wall_ms": 10, "script_prefix_ms": 1, "parts": {}, "reads": [{"trace_id": tid}]})
            reads.append({"source": "ui", "run_id": arm, "trace_id": tid, "sql_observed": True,
                          "sql_queries": 0, "engine_initialized": False, "transport": "local",
                          "local_backend_lazy": True, "backend_config_sha256": "same"})
        with (folder / "ui-events.csv").open("w", newline="") as handle:
            writer = csv.DictWriter(handle, events[0].keys())
            writer.writeheader()
            writer.writerows(events)
        for name, values in (("browser-timing", browser), ("server", server), ("reads", reads)):
            (folder / (name + ".jsonl")).write_text("".join(json.dumps(v) + "\n" for v in values))
        parity = {"version": "0.16.60", "equal": True, "shared_snapshot": True, "all_date_pages_checked": True,
                  "checks": [{"operation": "home", "equal": True, "api_sha256": "same", "local_sha256": "same"}]}
        (folder / "parity.json").write_text(json.dumps(parity))
        args.update({arm + "_dir": folder, arm + "_server": folder / "server.jsonl",
                     arm + "_reads": folder / "reads.jsonl", arm + "_parity": folder / "parity.json"})
    return args


@pytest.mark.parametrize("mutation", [None, "socket", "mode", "sql", "outside", "target", "parity"])
def test_comparer_refuses_invalid_navigation_ab(tmp_path, monkeypatch, mutation):
    compare = script("compare_session_navigation", monkeypatch).compare
    args = create_pair(tmp_path)
    if mutation in {"socket", "mode"}:
        path = args["b_dir"] / "browser-timing.jsonl"
        rows = [json.loads(x) for x in path.read_text().splitlines()]
        if mutation == "socket":
            rows[1]["page_ws_window"]["opened"] = 1
        else:
            rows[1]["navigation_mode"] = "links"
    elif mutation in {"sql", "outside"}:
        path = args["b_reads"] if mutation == "sql" else args["b_server"]
        rows = [json.loads(x) for x in path.read_text().splitlines()]
        rows[0]["sql_queries" if mutation == "sql" else "timestamp_utc"] = 1 if mutation == "sql" else "2026-10-16T23:00:00+00:00"
    elif mutation == "target":
        path = args["b_dir"] / "ui-events.csv"
        path.write_text(path.read_text().replace("http://test/detail", "http://test/different"))
    elif mutation == "parity":
        path = args["b_parity"]
        p = json.loads(path.read_text())
        p["checks"][0]["api_sha256"] = "different"
        path.write_text(json.dumps(p))
    if mutation in {"socket", "mode", "sql", "outside"}:
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    result = compare(**args)
    assert result["eligible_for_comparison"] is (mutation is None)
    if mutation:
        assert result["issues"] and result["browser_reduction_percent"] == {}
