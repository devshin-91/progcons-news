from __future__ import annotations

import csv
import hashlib
import importlib
import json
import subprocess
import sys
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def common(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    return importlib.import_module("loadtest_common")


def test_mixed_plan_has_exact_journey_and_deterministic_ids(common):
    p = common.make_plan("http://test/api", "2026-10-10", "mixed", 10, 180, ids=[9877, 9878])
    assert len(p["requests"]) == 1800
    assert Counter(r["route"] for r in p["requests"]) == {"home": 1080, "topic": 360, "opinion": 360}
    assert p["requests"][3]["path"] == "/api/topics/9877"
    assert p["requests"][4]["path"] == "/api/topics/9877/opinion-analysis"
    assert p["requests"][8]["path"] == "/api/topics/9878"
    assert p == common.make_plan("http://test/api", "2026-10-10", "mixed", 10, 180, ids=[9877, 9878])


def test_pressure_manifest_matches_existing_3b_plan(common):
    from simulation_model import read_plan
    p = common.make_plan("http://test/api", "2026-10-10", "cache-pressure", 5, 120)
    assert len(p["requests"]) == 312
    assert len({r["cache_variant"] for r in p["requests"]}) == 193
    assert [r["path"] for r in p["requests"]] == ["/api/" + r.path for r in read_plan("2026-10-10", 5, 120)]
    assert p["headers"]["Accept-Encoding"] == "identity"


@pytest.mark.parametrize("path", ["http://elsewhere/home", "/api/../admin", "/api/home?x=1", "/api/topics/0"])
def test_plan_rejects_modified_and_non_read_paths(common, path):
    p = common.make_plan("http://test/api", "2026-10-10", "mixed", 5, 1, ids=[1])
    p["requests"][0]["path"] = path
    with pytest.raises(ValueError, match="digest"):
        common.validate_plan(p)
    p["plan_id"] = common.plan_digest(p)
    with pytest.raises(ValueError):
        common.validate_plan(p)


def test_preparation_rejects_invalid_arguments_before_network(common, monkeypatch, tmp_path):
    prepare = importlib.import_module("prepare_loadtest")
    def forbidden(*args, **kwargs):
        pytest.fail("invalid plan accessed network")
    monkeypatch.setattr(prepare.httpx, "Client", forbidden)
    monkeypatch.setattr(sys, "argv", ["prepare", "--base-url", "http://test/api", "--briefing-date", "invalid",
                                     "--output", str(tmp_path / "plan.json")])
    assert prepare.main() == 2


def make_log(common, tmp_path, *, partial=False):
    p = common.make_plan("http://test/api", "2026-10-10", "mixed", 5, 1, ids=[1])
    plan = tmp_path / "plan.json"
    raw = json.dumps(p).encode()
    plan.write_bytes(raw)
    meta = {"plan_id": p["plan_id"], "plan_file_sha256": hashlib.sha256(raw).hexdigest(),
            "started_at_utc": "2026-10-15T18:00:00Z", "users_limit": 2}
    lines = ["prefix PROGCONS_META " + json.dumps(meta)]
    for spec in p["requests"][:2 if partial else 5]:
        row = {k: spec[k] for k in ("request", "phase", "route", "cache_variant", "planned_seconds")}
        row.update(timestamp_utc="2026-10-15T18:00:00Z", elapsed_start_seconds=spec["planned_seconds"],
                   elapsed_end_seconds=spec["planned_seconds"] + .05, arrival_lag_ms=0,
                   status=200, latency_ms=50, response_body_bytes=100)
        lines.append("prefix PROGCONS_EVENT " + json.dumps(row))
    if not partial:
        lines.append('prefix PROGCONS_END {"max_in_flight": 1}')
    log = tmp_path / "agent.log"
    log.write_text("\n".join(lines))
    return plan, log


def test_ngrinder_import_reconciles_and_keeps_partial_runs(common, tmp_path):
    importer = importlib.import_module("import_ngrinder_results")
    plan, log = make_log(common, tmp_path)
    result = importer.convert(plan, log, tmp_path / "full")
    assert result["completed_requests"] == 5 and not result["unrecorded_requests"]
    assert result["latency_ms"]["p95"] == 50 and result["max_in_flight"] == 1
    plan, log = make_log(common, tmp_path, partial=True)
    result = importer.convert(plan, log, tmp_path / "partial")
    assert result["unrecorded_requests"] == 3 and not result["end_record_present"]


def test_ngrinder_import_rejects_duplicate_samples_and_changed_plan(common, tmp_path):
    importer = importlib.import_module("import_ngrinder_results")
    plan, log = make_log(common, tmp_path)
    text = log.read_text()
    log.write_text(text + "\n" + text.splitlines()[1])
    with pytest.raises(ValueError, match="duplicate"):
        importer.convert(plan, log, tmp_path / "bad")
    log.write_text(text)
    plan.write_bytes(plan.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="bytes"):
        importer.convert(plan, log, tmp_path / "changed")


@pytest.fixture
def http_fixture():
    state = {"requests": [], "delay": 0, "error": False}
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        def do_GET(self):
            state["requests"].append((self.path, dict(self.headers)))
            time.sleep(state["delay"])
            payload = json.dumps({"all_categories": {"test": [{"topic_id": 1}]}}).encode()
            code = 503 if state["error"] and "opinion-analysis" in self.path else 200
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", state
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def test_ngrinder_truncated_tail_preserves_complete_events(common, tmp_path):
    importer = importlib.import_module("import_ngrinder_results")
    plan, log = make_log(common, tmp_path, partial=True)
    log.write_text(log.read_text() + '\nprefix PROGCONS_EVENT {"request":')
    result = importer.convert(plan, log, tmp_path / "truncated")
    assert result["completed_requests"] == 2 and result["unrecorded_requests"] == 3
    assert result["truncated_final_log_line"]


def test_cancelled_request_is_not_an_http_failure_or_completed_response(common):
    p = common.make_plan("http://test/api", "2026-10-10", "mixed", 5, 1, ids=[1])
    row = dict(p["requests"][0], status="cancelled", latency_ms=10, arrival_lag_ms=0, response_body_bytes=0)
    result = common.summarize(p, [row], engine="test", started_at="2026-10-16T00:00:00Z", elapsed=1)
    assert result["cancelled_requests"] == 1 and result["completed_requests"] == 0
    assert not result["errors"] and result["unrecorded_requests"] == 4


def test_locust_keeps_short_latency_and_schedule_with_coarse_monotonic(tmp_path):
    if importlib.util.find_spec("locust") is None:
        pytest.skip("install requirements-loadtest.txt for adapter integration")
    # Isolate Locust's monkey-patching. Different clock epochs also catch mixing
    # monotonic() and perf_counter() in request start/end or scheduled arrivals.
    entry = """import sys, types
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / 'scripts'))
import locust
import locust_read_api as adapter
from loadtest_common import make_plan
now = [100.0]
adapter.time = types.SimpleNamespace(perf_counter=lambda: now[0], monotonic=lambda: 500.0)
adapter.gevent.sleep = lambda seconds: now.__setitem__(0, now[0] + seconds)
plan = make_plan('http://test/api', '2026-10-10', 'mixed', 10, 1, ids=[1])
plan['startup_seconds'] = 1
run = adapter.Run(plan, Path(sys.argv[1]))
class Response:
    status_code = 200
    content = b'ok'
    def __enter__(self):
        now[0] += .004
        return self
    def __exit__(self, *args):
        pass
user = types.SimpleNamespace(environment=types.SimpleNamespace(read_run=run),
                             client=types.SimpleNamespace(get=lambda *a, **kw: Response()))
adapter.ApiReader.read_one(user)
adapter.ApiReader.read_one(user)
run.handle.close()
assert [r['latency_ms'] for r in run.samples] == [4.0, 4.0], run.samples
assert [r['elapsed_start_seconds'] for r in run.samples] == [0.0, .1], run.samples
assert [r['elapsed_end_seconds'] for r in run.samples] == [.004, .104], run.samples
assert [r['arrival_lag_ms'] for r in run.samples] == [0.0, 0.0], run.samples
assert [r['status'] for r in run.samples] == [200, 200], run.samples
"""
    result = subprocess.run([sys.executable, "-c", entry, str(tmp_path / "result")],
                            cwd=ROOT, capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("mode", ["normal", "errors", "overload"])
def test_real_locust_finite_plan_against_local_http(common, tmp_path, http_fixture, mode):
    # Importing Locust monkey-patches threading; isolate it in the subprocess below.
    if importlib.util.find_spec("locust") is None:
        pytest.skip("install requirements-loadtest.txt for adapter integration")
    origin, server = http_fixture
    rate, users = (30, 1) if mode == "overload" else (10, 2)
    server["error"] = mode == "errors"
    server["delay"] = .35 if mode == "overload" else 0
    p = common.make_plan(origin + "/api", "2026-10-10", "mixed", rate, 1, ids=[1])
    p.update(startup_seconds=1, timeout_seconds=1)
    p["plan_id"] = common.plan_digest(p)
    plan = tmp_path / "workload.json"
    plan.write_text(json.dumps(p))
    output = tmp_path / "locust"
    output.mkdir()
    # This cloud executor can expose host /proc IDs outside its getpid namespace.
    # Correct only the test subprocess' self-monitoring; no production adapter patch.
    entry = """import os, runpy, psutil
if os.path.exists('/proc/self/stat'):
    visible = int(open('/proc/self/stat').read().split()[0])
    if visible != os.getpid():
        original = psutil.Process
        class VisibleProcess(original):
            def __init__(self, pid=None):
                super().__init__(visible if pid is None else pid)
        psutil.Process = VisibleProcess
runpy.run_module('locust', run_name='__main__')
"""
    result = subprocess.run([sys.executable, "-c", entry, "-f", str(ROOT / "scripts/locust_read_api.py"),
        "--headless", "--host", origin, "-u", str(users), "-r", str(users), "--run-time", "8s",
        "--stop-timeout", "2", "--only-summary", "--workload-plan", str(plan),
        "--result-dir", str(output), "--csv", str(output / "native")],
        cwd=ROOT, capture_output=True, text=True, timeout=45, check=False)
    (tmp_path / "process.txt").write_text(result.stdout + "\n" + result.stderr)
    assert (output / "summary.json").exists(), result.stdout + result.stderr
    summary = json.loads((output / "summary.json").read_text())
    metadata = json.loads((output / "run.json").read_text())
    assert summary["runner_version"] == metadata["runner_version"] == "2026-10-16.3"
    assert summary["plan_runner_version"] == metadata["plan_runner_version"] == p["runner_version"]
    assert summary["clock"] == metadata["clock"]
    assert summary["clock"]["name"] == "perf_counter" and summary["clock"]["monotonic"]
    assert summary["unrecorded_requests"] == 0
    assert summary["completed_requests"] + summary["skipped_requests"] == rate
    assert len(server["requests"]) == summary["completed_requests"] + 1
    assert all(h["Accept-Encoding"] == "identity" for _, h in server["requests"])
    with (output / "native-final-stats.csv").open() as f:
        native = list(csv.DictReader(f))
    aggregate = next(r for r in native if r["Name"] == "Aggregated")
    assert int(aggregate["Request Count"]) == summary["completed_requests"]
    if mode == "overload":
        assert result.returncode == 2 and summary["skipped_requests"] > 0
        assert summary["max_in_flight"] == 1
    elif mode == "errors":
        assert result.returncode == 1 and summary["errors"] == {"503": 2}
    else:
        assert result.returncode == 0 and not summary["errors"]
        assert {k: v["completed_requests"] for k, v in summary["groups"].items()} == {
            "steady/home": 6, "steady/topic": 2, "steady/opinion": 2}


def test_ngrinder_initializes_http_plugin_before_worker(common, tmp_path, http_fixture):
    """Optional real nGrinder/JDK smoke: old lifecycle fails, fixed lifecycle GETs.

    Set NGRINDER_TEST_JAVA to JDK 11 java and NGRINDER_TEST_LIBS to the
    unmodified official 3.5.9-p1 WAR's extracted WEB-INF/lib directory.
    """
    import os
    java, libs = os.environ.get("NGRINDER_TEST_JAVA"), os.environ.get("NGRINDER_TEST_LIBS")
    if not java or not libs:
        pytest.skip("set NGRINDER_TEST_JAVA and NGRINDER_TEST_LIBS for real nGrinder smoke")
    libraries = Path(libs)
    classpath = os.pathsep.join(str(libraries / name) for name in [
        "ngrinder-runtime-3.5.9-p1.jar", "ngrinder-core-3.5.9-p1.jar",
        "ngrinder-groovy-3.5.9-p1.jar", "*"])
    origin, server = http_fixture
    plan = common.make_plan(origin + "/api", "2026-10-10", "mixed", 5, 1, ids=[1])
    plan["startup_seconds"] = 1
    plan["plan_id"] = common.plan_digest(plan)
    original = (ROOT / "deploy/loadtest/ProgconsReadApi.groovy").read_text()
    initializer = '        Class.forName("org.ngrinder.http.HTTPRequest", true, ProgconsReadApi.classLoader)\n'
    assert initializer in original
    # Official JUnit helper creates genuine worker/statistics/instrumentation
    # contexts, but leaves GrinderProperties null. Fill only that missing field.
    # Do not mock HTTPRequest, HTTPPlugin, statistics registration or worker state.
    runner = '''import static net.grinder.script.Grinder.grinder
import net.grinder.scriptengine.groovy.junit.GrinderRunner
import net.grinder.common.GrinderProperties
class ConfiguredGrinderRunner extends GrinderRunner {
    ConfiguredGrinderRunner(Class<?> target) { super(target) }
    protected void initializeGrinderContext() {
        super.initializeGrinderContext()
        def field = grinder.class.getDeclaredField("m_properties")
        field.accessible = true
        field.set(grinder, new GrinderProperties())
    }
}
'''
    for mode in ("before", "after"):
        work = tmp_path / mode
        (work / "resources").mkdir(parents=True)
        (work / "resources/workload.json").write_text(json.dumps(plan))
        script = original.replace(initializer, "") if mode == "before" else original
        script = script.replace("@RunWith(GrinderRunner)", "@RunWith(ConfiguredGrinderRunner)")
        (work / "ProgconsReadApi.groovy").write_text(script)
        (work / "ConfiguredGrinderRunner.groovy").write_text(runner)
        compile_result = subprocess.run([java, "-cp", classpath,
            "org.codehaus.groovy.tools.FileSystemCompiler", "-d", str(work),
            "ConfiguredGrinderRunner.groovy", "ProgconsReadApi.groovy"], cwd=work,
            capture_output=True, text=True, timeout=30, check=False)
        assert compile_result.returncode == 0, compile_result.stdout + compile_result.stderr
        result = subprocess.run([java,
            "-javaagent:" + str(libraries / "grinder-dcr-agent-3.9.1.jar"),
            "-cp", str(work) + os.pathsep + classpath,
            "org.junit.runner.JUnitCore", "ProgconsReadApi"], cwd=work,
            capture_output=True, text=True, timeout=30, check=False)
        output = result.stdout + result.stderr
        (work / "runtime.txt").write_text(output)
        if mode == "before":
            assert result.returncode != 0
            assert "registerDataLogExpression() is not supported from worker threads" in output
        else:
            assert result.returncode == 0, output
            assert "OK (1 test)" in output
            lines = [line for line in output.splitlines() if "PROGCONS_EVENT " in line]
            assert len(lines) == 1, output
            sample = json.loads(lines[0].split("PROGCONS_EVENT ", 1)[1])
            assert sample["status"] == 200 and sample["response_body_bytes"] > 0
            assert "registerDataLogExpression() is not supported" not in output
    # Old run: preflight only. Fixed run: preflight plus measured HTTP request.
    assert len(server["requests"]) == 3
