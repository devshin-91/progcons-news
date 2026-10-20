from __future__ import annotations

import asyncio
import csv
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def module(name, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("scenario_test_" + name, SCRIPTS / (name + ".py"))
    loaded = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = loaded
    spec.loader.exec_module(loaded)
    return loaded


def test_shared_virtual_clock_reproducible_weights_and_dwell(monkeypatch):
    m = module("simulation_model", monkeypatch)
    plan = m.ui_plan("growth", 1000, 240, seed=91)
    assert plan == m.ui_plan("growth", 1000, 240, seed=91)
    assert plan != m.ui_plan("growth", 1000, 240, seed=92)
    assert m.persona_counts("growth", 1000) == {"office": 300, "deep_reader": 200, "lurker": 400, "explorer": 100}
    assert [r.planned_seconds for r in plan] == sorted(r.planned_seconds for r in plan)
    office = [r for r in plan if r.persona == "office"]
    peak_hours = [r for r in office if 7 <= r.virtual_hour < 9 or 11 <= r.virtual_hour < 13 or 17 <= r.virtual_hour < 19]
    assert len(peak_hours) > .6 * len(office)
    for row in plan:
        assert 0 <= row.planned_seconds < 240
        assert abs(row.virtual_hour - (6 + row.planned_seconds / 240 * 24) % 24) < .001
        lo, hi = m.DWELL[row.persona]
        assert lo <= row.dwell_seconds <= hi


def test_burst_plan_forms_a_surge_and_does_not_make_dwell_virtual(monkeypatch):
    m = module("simulation_model", monkeypatch)
    plan = m.ui_plan("burst", 1000, 100, dwell_override=1.5, refreshes=4)
    assert sum(20 <= row.planned_seconds < 60 for row in plan) > 600
    assert all(row.refreshes == 4 and row.dwell_seconds == 1.5 for row in plan)


def test_pressure_keys_use_server_effective_bounds_and_no_salts(monkeypatch):
    m = module("simulation_model", monkeypatch)
    plan = m.read_plan("2026-10-10", 5, 120)
    assert len(plan) == 312
    pressure = [row for row in plan if row.route == "home-diverse-key"]
    assert len(pressure) == 192
    assert len({r.cache_variant for r in pressure}) == 192
    for row in plan:
        p = urlsplit(row.path)
        q = parse_qs(p.query)
        assert p.path == "home"
        assert set(q) == {"briefing_date", "top_limit", "category_limit", "ready_only"}
        assert 1 <= int(q["top_limit"][0]) <= 20
        assert 1 <= int(q["category_limit"][0]) <= 100
        assert q["ready_only"] == ["true"]
        if row.phase != "pressure":
            assert row.path == m.home_path("2026-10-10")
    assert plan == m.read_plan("2026-10-10", 5, 120)


def read_args(tmp_path, **extra):
    args = {"base_url": "http://test/api", "briefing_date": "2026-10-10", "rate": 200,
            "duration": .2, "users": 2, "seed": 42, "plan_only": False, "timeout": 1,
            "output_dir": tmp_path, "use_env_proxy": False}
    args.update(extra)
    return SimpleNamespace(**args)


def test_read_runner_overload_is_recorded_and_recovers(monkeypatch, tmp_path):
    runner = module("bench_read_scenario", monkeypatch)
    requests = []

    async def handle(request):
        requests.append(request)
        assert request.method == "GET" and request.url.path == "/api/home"
        await asyncio.sleep(.018)
        return httpx.Response(200, json={"all_categories": {}})
    result = asyncio.run(runner.simulate(read_args(tmp_path), transport=httpx.MockTransport(handle)))
    assert result["max_in_flight"] <= 2
    assert result["skipped_requests"] > 0
    assert not result["errors"]
    assert result["unrecorded_requests"] == 0
    assert result["phases"]["recovery"]["completed_requests"] > 0
    assert sum(p["completed_requests"] + p["skipped_requests"] for p in result["phases"].values()) == result["offered_requests"]
    assert len(requests) == result["completed_requests"] + 1  # discovery excluded
    assert json.loads((tmp_path / "api-summary.json").read_text())["preflight_excluded"]
    with (tmp_path / "api-events.csv").open() as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == result["offered_requests"]


def test_read_runner_errors_are_not_hidden_in_percentiles(monkeypatch, tmp_path):
    runner = module("bench_read_scenario", monkeypatch)
    n = 0

    async def handle(request):
        nonlocal n
        n += 1
        if n == 1:
            return httpx.Response(200, json={"all_categories": {}})
        if n % 2:
            raise httpx.ReadTimeout("private body is never exported", request=request)
        return httpx.Response(503)
    result = asyncio.run(runner.simulate(read_args(tmp_path, users=20), transport=httpx.MockTransport(handle)))
    assert result["errors"]["503"] > 0 and result["errors"]["ReadTimeout"] > 0
    assert result["error_rate"] == 1
    assert "private body" not in (tmp_path / "api-events.csv").read_text()


def test_read_plan_only_never_makes_network_calls(monkeypatch, tmp_path):
    runner = module("bench_read_scenario", monkeypatch)

    async def forbidden(request):
        pytest.fail("plan-only performed network I/O")
    result = asyncio.run(runner.simulate(read_args(tmp_path, plan_only=True), transport=httpx.MockTransport(forbidden)))
    assert result["plan_only"]
    assert (tmp_path / "scenario-plan.json").is_file()


def ui_args(runner, tmp_path, *extra):
    args = runner.build_parser().parse_args(["--base-url", "http://test/", "--briefing-date", "2026-10-10",
        "--output-dir", str(tmp_path), "--visits", "10", "--users", "2", "--arrival-interval", "0",
        "--dwell-seconds", "0", *extra])
    args.profile = args.profile or args.scenario or "early"
    return args


class Locator:
    def __init__(self, page, selector):
        self.page, self.selector = page, selector

    def locator(self, selector):
        return Locator(self.page, self.selector + " " + selector)

    def filter(self, **kwargs):
        return self

    @property
    def last(self):
        return self

    @property
    def first(self):
        return self

    def nth(self, n):
        return self

    async def wait_for(self, **kwargs):
        return None

    async def count(self):
        return 0 if self.selector == "application-error" or '[role="spinbutton"]' in self.selector else 1

    async def get_attribute(self, name):
        return "/?date=2026-10-10&topic=7"

    async def click(self):
        if self.selector == "a.perspective-link":
            self.page.url = "http://test/?date=2026-10-10&topic=7"

    async def fill(self, value):
        self.page.date = value

    async def press(self, value):
        self.page.url = "http://test/?date=" + self.page.date


class Page:
    url = "http://test/"

    def set_default_timeout(self, timeout):
        pass

    def locator(self, selector):
        return Locator(self, selector)

    def get_by_text(self, value, **kwargs):
        return Locator(self, "application-error" if isinstance(value, str) and "불러올 수" in value else "timer")

    def get_by_test_id(self, selector):
        return Locator(self, selector)

    async def goto(self, url, **kwargs):
        self.url = url

    async def wait_for_function(self, script, **kwargs):
        assert parse_qs(urlsplit(self.url).query)["date"] == [kwargs["arg"]]

    async def reload(self, **kwargs):
        pass


class Context:
    def __init__(self):
        self.closed = False
        self.page = Page()

    async def new_page(self):
        return self.page

    async def close(self):
        self.closed = True


class Browser:
    def __init__(self):
        self.contexts = []

    async def new_context(self, **kwargs):
        await asyncio.sleep(.002)
        context = Context()
        self.contexts.append(context)
        return context

    async def close(self):
        assert all(c.closed for c in self.contexts)


class Playwright:
    def __init__(self, browser):
        self.browser, self.chromium = browser, self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def launch(self, **kwargs):
        return self.browser


def fake_playwright(monkeypatch):
    playwright_api = pytest.importorskip(
        "playwright.async_api", reason="Browser runner tests require the optional Playwright package"
    )
    browser = Browser()
    monkeypatch.setattr(playwright_api, "async_playwright", lambda: Playwright(browser))
    return browser


def test_legacy_early_keeps_seeded_behavior_and_closes_contexts(monkeypatch, tmp_path):
    runner = module("bench_streamlit_ui", monkeypatch)
    browser = fake_playwright(monkeypatch)
    result = asyncio.run(runner.simulate(ui_args(runner, tmp_path)))
    assert result["finished_visits"] == 10
    assert result["action_counts"] == {"home": 10, "menu": 3, "detail": 1}
    assert result["action_latency_ms"]["home"]["samples"] == 10
    assert len(browser.contexts) == 10 and all(c.closed for c in browser.contexts)
    assert not result["errors"]


def test_open_arrivals_drop_capacity_instead_of_silently_queueing(monkeypatch, tmp_path):
    runner = module("bench_streamlit_ui", monkeypatch)
    fake_playwright(monkeypatch)
    from simulation_model import Visit
    monkeypatch.setattr(runner, "prepare_plan", lambda args: [Visit(i, "office", 0, 8, .02) for i in range(4)])
    args = ui_args(runner, tmp_path, "--scenario", "growth", "--visits", "4", "--users", "1")
    result = asyncio.run(runner.simulate(args))
    assert result["finished_visits"] == 1
    assert result["capacity_skipped_visits"] == 3
    assert result["started_personas"] == {"office": 1}
    assert result["peak_active_contexts"] == 1


def test_burst_uses_one_discovered_topic_and_multiple_refreshes(monkeypatch, tmp_path):
    runner = module("bench_streamlit_ui", monkeypatch)
    browser = fake_playwright(monkeypatch)
    from simulation_model import Visit
    monkeypatch.setattr(runner, "prepare_plan", lambda args: [Visit(0, "hot_issue_reader", 0, 8, 0, 3)])
    args = ui_args(runner, tmp_path, "--scenario", "burst", "--visits", "1", "--refresh-interval", "0")
    result = asyncio.run(runner.simulate(args))
    assert result["hot_topic_id"] == "7"
    assert result["action_counts"] == {"home": 1, "detail": 1, "reload": 3}
    assert len(browser.contexts) == 2  # discovery + one measured visit
    assert not result["discovery_error"]


def test_interrupted_visits_keep_partial_summary_and_close_browser(monkeypatch, tmp_path):
    runner = module("bench_streamlit_ui", monkeypatch)
    fake_playwright(monkeypatch)
    args = ui_args(runner, tmp_path, "--visits", "1", "--dwell-seconds", "1", "--max-duration", ".015")
    result = asyncio.run(runner.simulate(args))
    assert result["interrupted"]
    assert result["cancelled_visits"] == 1
    assert json.loads((tmp_path / "ui-summary.json").read_text())["interrupted"]


def test_growth_archive_action_uses_actual_archive_date(monkeypatch, tmp_path):
    runner = module("bench_streamlit_ui", monkeypatch)
    fake_playwright(monkeypatch)
    from simulation_model import Visit
    monkeypatch.setattr(runner, "prepare_plan", lambda args: [Visit(0, "deep_reader", 0, 23, 0)])
    args = ui_args(runner, tmp_path, "--scenario", "growth", "--visits", "1", "--archive-date", "2026-10-09")
    result = asyncio.run(runner.simulate(args))
    assert result["action_counts"] == {"home": 1, "menu": 1, "date": 1, "detail": 1}
    assert result["finished_visits"] == 1


def test_browser_disconnect_during_cleanup_preserves_results(monkeypatch, tmp_path):
    runner = module("bench_streamlit_ui", monkeypatch)
    browser = fake_playwright(monkeypatch)

    async def disconnected():
        raise RuntimeError("browser closed")
    monkeypatch.setattr(browser, "close", disconnected)
    result = asyncio.run(runner.simulate(ui_args(runner, tmp_path, "--visits", "1")))
    assert result["finished_visits"] == 1
    assert result["cleanup_error"] == "RuntimeError"
    assert json.loads((tmp_path / "ui-summary.json").read_text())["cleanup_error"] == "RuntimeError"
