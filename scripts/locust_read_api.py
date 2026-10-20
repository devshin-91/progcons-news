"""Single-process finite-plan HTTP load; use --workload-plan and --result-dir."""
from __future__ import annotations

import csv
import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import gevent
import requests
from loadtest_common import EVENT_FIELDS, summarize, validate_plan
from locust import HttpUser, constant, events, task
from locust.exception import StopUser
from locust.runners import LocalRunner
from locust.stats import PERCENTILES_TO_REPORT, StatsCSV

ADAPTER_REVISION = "2026-10-16.3"


def clock_metadata():
    info = time.get_clock_info("perf_counter")
    return {"name": "perf_counter", "implementation": info.implementation,
            "resolution_seconds": info.resolution, "monotonic": info.monotonic}


class Run:
    def __init__(self, plan, output):
        self.plan, self.output = plan, output
        output.mkdir(parents=True, exist_ok=True)
        self.handle = (output / "requests.csv").open("x", encoding="utf-8", newline="")
        self.writer = csv.DictWriter(self.handle, EVENT_FIELDS)
        self.writer.writeheader()
        self.handle.flush()
        self.next_index = self.active = self.peak = 0
        self.samples = []
        # Use one high-resolution clock for arrivals, durations and deadlines.
        # Windows Python 3.11 monotonic() can quantize short requests to zero.
        self.started = time.perf_counter() + plan["startup_seconds"]
        self.started_utc = (datetime.now(UTC) + timedelta(seconds=plan["startup_seconds"])).isoformat()
        self.finished = False

    def claim(self):
        if self.next_index == len(self.plan["requests"]):
            return None
        spec = self.plan["requests"][self.next_index]
        self.next_index += 1
        return spec

    def record(self, spec, stamp, began, status, latency=0, size=0):
        row = {key: spec[key] for key in ("request", "phase", "route", "cache_variant", "planned_seconds")}
        row.update(timestamp_utc=stamp, elapsed_start_seconds=round(began - self.started, 6),
                   elapsed_end_seconds=round(time.perf_counter() - self.started, 6),
                   arrival_lag_ms=round(max(0, began - self.started - spec["planned_seconds"]) * 1000, 3),
                   status=status, latency_ms=round(latency, 3), response_body_bytes=size)
        self.samples.append(row)
        self.writer.writerow(row)
        self.handle.flush()


@events.init_command_line_parser.add_listener
def arguments(parser, **kwargs):
    parser.add_argument("--workload-plan", type=Path, required=True)
    parser.add_argument("--result-dir", type=Path, required=True)


@events.test_start.add_listener
def start(environment, **kwargs):
    environment.read_run = None
    try:
        if not isinstance(environment.runner, LocalRunner):
            raise TypeError("this finite plan requires one local process; no master/worker mode")
        options = environment.parsed_options
        raw = options.workload_plan.read_bytes()
        plan = json.loads(raw)
        validate_plan(plan)
        if environment.host and environment.host.rstrip("/") != plan["origin"]:
            raise ValueError("--host must equal plan origin (without /api)")
        if not 1 <= options.num_users <= 500:
            raise ValueError("users must be 1..500")
        # One unmeasured request per engine, not one per user. No environment proxy.
        with requests.Session() as client:
            client.trust_env = False
            response = client.get(plan["origin"] + plan["preflight_path"],
                                  headers=plan["headers"], timeout=plan["timeout_seconds"],
                                  allow_redirects=False)
            if response.status_code != 200:
                raise ValueError("home preflight failed")
        run = Run(plan, options.result_dir)
        environment.read_run = run
        ApiReader.host = plan["origin"]
        import locust
        metadata = {"engine": "locust", "engine_version": locust.__version__,
                    "runner_version": ADAPTER_REVISION, "plan_runner_version": plan["runner_version"],
                    "clock": clock_metadata(),
                    "plan_id": plan["plan_id"], "plan_file_sha256": hashlib.sha256(raw).hexdigest(),
                    "started_at_utc": run.started_utc, "users_limit": options.num_users,
                    "preflight_excluded": True, "preflight_warms_home": True,
                    "headers": plan["headers"], "max_lag_ms": plan["max_lag_ms"]}
        (run.output / "run.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")

        def finish():
            gevent.sleep(max(0, run.started + plan["duration_seconds"] - time.perf_counter()))
            deadline = run.started + plan["duration_seconds"] + plan["timeout_seconds"] + 2
            while len(run.samples) < len(plan["requests"]) and time.perf_counter() < deadline:
                gevent.sleep(.05)
            environment.runner.quit()
        gevent.spawn(finish)
    except (OSError, ValueError, KeyError, TypeError, requests.RequestException) as exc:
        print("Load initialization failed: " + type(exc).__name__ + ": " + str(exc))
        environment.process_exit_code = 2
        gevent.spawn(environment.runner.quit)


@events.test_stop.add_listener
def stop(environment, **kwargs):
    run = getattr(environment, "read_run", None)
    if run is None or run.finished:
        return
    run.finished = True
    run.handle.close()
    result = summarize(run.plan, run.samples, engine="locust", started_at=run.started_utc,
                       elapsed=time.perf_counter() - run.started, max_in_flight=run.peak)
    result.update(runner_version=ADAPTER_REVISION, plan_runner_version=run.plan["runner_version"],
                  clock=clock_metadata(), users_limit=environment.parsed_options.num_users)
    # Periodic native CSV can lag the final response; save a native final snapshot too.
    with (run.output / "native-final-stats.csv").open("x", encoding="utf-8", newline="") as handle:
        StatsCSV(environment, PERCENTILES_TO_REPORT).requests_csv(csv.writer(handle))
    (run.output / "summary.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    code = (2 if result["skipped_requests"] or result["unrecorded_requests"] or result["cancelled_requests"]
            else 1 if result["errors"] else 0)
    environment.process_exit_code = max(environment.process_exit_code or 0, code)
    print(json.dumps(result, indent=2))


class ApiReader(HttpUser):
    wait_time = constant(0)

    def on_start(self):
        self.client.trust_env = False

    @task
    def read_one(self):
        run = getattr(self.environment, "read_run", None)
        if run is None or run.finished:
            raise StopUser()
        spec = run.claim()
        if spec is None:
            raise StopUser()
        gevent.sleep(max(0, run.started + spec["planned_seconds"] - time.perf_counter()))
        began, stamp = time.perf_counter(), datetime.now(UTC).isoformat()
        if (began - run.started - spec["planned_seconds"]) * 1000 > run.plan["max_lag_ms"]:
            run.record(spec, stamp, began, "skipped-late")
            return
        run.active += 1
        run.peak = max(run.peak, run.active)
        status, size = "cancelled", 0
        try:
            with self.client.get(spec["path"], name=spec["route"], catch_response=True,
                                 headers=run.plan["headers"], timeout=run.plan["timeout_seconds"],
                                 allow_redirects=False) as response:
                status = response.status_code or type(response.error).__name__
                size = len(response.content or b"")
                if status != 200:
                    response.failure(str(status))
        finally:
            elapsed = (time.perf_counter() - began) * 1000
            run.active -= 1
            run.record(spec, stamp, began, status, elapsed, size)
