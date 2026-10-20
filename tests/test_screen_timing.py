import asyncio
import importlib.util
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_ui_connection import local_ui  # noqa: F401 - shared AppTest fixture

from progcons.screen_trace import attach_read, screen_part, trace_screen

ROOT = Path(__file__).resolve().parents[1]


def script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def read(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_screen_disabled_has_no_marker_or_io(tmp_path):
    with (trace_screen(SimpleNamespace(progcons_screen_trace_file=""), page={}, mode="local") as span,
          screen_part("not-validated-when-disabled")):
        attach_read("unused", 5, "home")
    assert span is None and not list(tmp_path.iterdir())


def test_nested_screen_spans_and_parts_are_isolated_and_include_linked_reads(tmp_path):
    path = tmp_path / "screen.jsonl"
    settings = SimpleNamespace(progcons_screen_trace_file=str(path), progcons_read_trace_run="one")
    with trace_screen(settings, page={"menu": "top"}, mode="local", prefix_ms=12) as parent:
        with screen_part("home_render"), screen_part("issue_cards"):
            pass
        attach_read("a" * 32, 10, "home")
        with trace_screen(settings, page={"topic": "7"}, mode="local") as child:
            attach_read("b" * 32, 2, "topic_page")
        attach_read("c" * 32, 1, "home")
    inner, outer = read(path)
    assert outer["render_id"] == parent.render_id != child.render_id == inner["render_id"]
    assert [r["trace_id"] for r in outer["reads"]] == ["a" * 32, "c" * 32]
    assert inner["script_prefix_ms"] is None and outer["script_prefix_ms"] == 12
    assert outer["parts"]["home_render"]["total_ms"] >= outer["parts"]["issue_cards"]["total_ms"]
    assert parent.render_id in parent.marker()


def test_interruption_is_recorded_without_suppressing_rerun_and_diagnostics_cannot_fail_ui(tmp_path):
    settings = SimpleNamespace(progcons_screen_trace_file=str(tmp_path / "screen.jsonl"), progcons_read_trace_run="one")
    class Rerun(BaseException):
        pass
    with pytest.raises(Rerun), trace_screen(settings, page={}, mode="local"):
        raise Rerun()
    assert read(tmp_path / "screen.jsonl")[0]["outcome"] == "interrupted"
    settings.progcons_screen_trace_file = str(tmp_path)
    with trace_screen(settings, page={}, mode="local"):
        pass


def test_app_screen_trace_correlates_actual_reads_and_preserves_content(local_ui, monkeypatch, tmp_path):  # noqa: F811
    screen_path, read_path = tmp_path / "screens.jsonl", tmp_path / "reads.jsonl"
    monkeypatch.setenv("PROGCONS_SCREEN_TRACE_FILE", str(screen_path))
    monkeypatch.setenv("PROGCONS_READ_TRACE_FILE", str(read_path))
    monkeypatch.setenv("PROGCONS_READ_TRACE_RUN", "screenTest")
    app = local_ui.app.run()
    assert not app.exception and not app.error
    screen = read(screen_path)[0]
    assert screen["run_id"] == "screenTest" and screen["outcome"] == "ok"
    assert {"navigation", "data_read", "home_render"} <= screen["parts"].keys()
    assert screen["reads"][0]["trace_id"] == read(read_path)[0]["trace_id"]
    assert any(screen["render_id"] in block.value for block in app.markdown)
    assert not any('data-progcons' in item.value for item in app.caption)


class FakePage:
    url = "http://test/?menu=top&date=2026-10-10"

    def __init__(self, timeout=False, outcome="ok"):
        self.calls, self.callback = 0, None
        self.timeout, self.outcome = timeout, outcome

    def on(self, _, callback):
        self.callback = callback

    async def evaluate(self, _script):
        self.calls += 1
        return {"time_origin_ms": self.calls,
                "marker": {"render_id": ("a" if self.calls == 1 else "b") * 32,
                           "outcome": self.outcome, "observed_ms": 100}, "navigation": {"ttfb_ms": 2}}

    async def wait_for_function(self, _script, *, arg, polling):
        assert arg == {"previous": "a" * 32, "run": "run"} and polling == "raf"
        if self.timeout:
            raise TimeoutError()


class FakeContext:
    async def add_init_script(self, script):
        assert "MutationObserver" in script


@pytest.mark.parametrize("failure", [None, "timeout", "error"])
def test_browser_requires_fresh_marker_and_records_failures(tmp_path, failure):
    cls = script("screen_timing").BrowserTiming
    page = FakePage(timeout=failure == "timeout", outcome="error" if failure == "error" else "ok")
    async def run():
        with cls(tmp_path / "browser.jsonl", "run") as timing:
            await timing.install(FakeContext(), page)
            before = await timing.begin(page)
            now = time.perf_counter()
            task = timing.finish(page, before, stamp="now", visit=0, action="home", began=now,
                                 operation_end=now, status="ok")
            if failure:
                with pytest.raises((TimeoutError, RuntimeError)):
                    await task
            else:
                await task
    asyncio.run(run())
    row = read(tmp_path / "browser.jsonl")[0]
    assert (row["status"] == "ok") is (failure is None)
    if failure != "timeout":
        assert row["render_id"] == "b" * 32
    assert row["page_ws_window"]["payload_bytes"] == 0


def test_join_rejects_duplicate_or_uncorrelated_marker(tmp_path):
    analyze = script("analyze_screen_timing").analyze
    summary = {"run_label": "run", "workload": {"screen_timing": True}, "planned_visits": 1,
               "finished_visits": 1, "action_counts": {"home": 1}}
    browser = {"render_id": "a", "run_id": "run", "status": "ok", "visit": 0, "action": "home",
               "diagnostic_action_ms": 100, "completion_check_ms": 1}
    server = {"render_id": "a", "run_id": "run", "outcome": "ok", "fragment_wall_ms": 10,
              "script_prefix_ms": 2, "parts": {"data_read": {"total_ms": 3}},
              "reads": [{"trace_id": "x"}]}
    linked = {"trace_id": "x", "source": "ui", "run_id": "run", "sql_observed": True,
              "transport": "local", "local_backend_lazy": True}
    (tmp_path / "ui-summary.json").write_text(json.dumps(summary))
    (tmp_path / "browser-timing.jsonl").write_text(json.dumps(browser) + "\n")
    screen_file, read_file = tmp_path / "server.jsonl", tmp_path / "reads.jsonl"
    screen_file.write_text(json.dumps(server) + "\n")
    read_file.write_text(json.dumps(linked) + "\n")
    assert analyze(tmp_path, screen_file, read_file)["eligible_for_diagnosis"]
    screen_file.write_text((json.dumps(server) + "\n") * 2)
    assert not analyze(tmp_path, screen_file, read_file)["eligible_for_diagnosis"]
    screen_file.write_text("")
    assert not analyze(tmp_path, screen_file, read_file)["eligible_for_diagnosis"]
