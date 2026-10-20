"""Stage 3B: bounded read-only API cache-key diversity with warmup and recovery."""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import time
from collections import Counter
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
from simulation_model import (
    RUNNER_VERSION,
    home_path,
    latency_summary,
    read_plan,
    validate_base_url,
)


def summarize(plan, samples, *, duration, rate, users, started_at, elapsed, interrupted):
    sent = [row for row in samples if row["status"] != "skipped-capacity"]
    errors = Counter(str(row["status"]) for row in sent if not isinstance(row["status"], int)
                     or not 200 <= row["status"] < 300)
    phases = {}
    for phase in ("warmup", "pressure", "recovery"):
        rows = [row for row in samples if row["phase"] == phase]
        measured = [row for row in rows if row["status"] != "skipped-capacity"]
        planned = [row for row in plan if row.phase == phase]
        phases[phase] = {"offered_requests": len(planned), "completed_requests": len(measured),
                         "skipped_requests": len(rows) - len(measured),
                         "errors": sum(not isinstance(row["status"], int) or not 200 <= row["status"] < 300
                                       for row in measured),
                         "latency_ms": latency_summary([row["latency_ms"] for row in measured]),
                         "distinct_requested_variants": len({row["cache_variant"] for row in measured})}
    return {"runner_version": RUNNER_VERSION, "scenario": "cache-pressure", "started_at_utc": started_at,
            "configured_seconds": duration, "elapsed_seconds": round(elapsed, 3), "peak_offered_tps": rate,
            "users_limit": users, "offered_requests": len(plan), "completed_requests": len(sent),
            "skipped_requests": len(samples) - len(sent), "unrecorded_requests": len(plan) - len(samples),
            "errors": dict(errors), "error_rate": round(sum(errors.values()) / len(sent), 4) if sent else None,
            "achieved_tps": round(len(sent) / elapsed, 3) if elapsed else 0,
            "interrupted": interrupted, "latency_ms": latency_summary([row["latency_ms"] for row in sent]),
            "arrival_lag_ms": latency_summary([row["arrival_lag_ms"] for row in sent]), "phases": phases,
            "distinct_requested_variants": len({row["cache_variant"] for row in sent}),
            "response_body_bytes": sum(row["response_body_bytes"] for row in sent),
            "note": "GET only. rate is peak total RPS, warmup/recovery use rate/5. "
                    "Key diversity is not measured cache misses; existing cache/disabled Redis can change behavior. "
                    "Latency includes errors; phases use planned request start, not response completion. "
                    "Response bytes are decoded body size, not total wire traffic."}


async def simulate(args, *, transport=None) -> dict:
    plan = read_plan(args.briefing_date, args.rate, args.duration, args.seed)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    plan_doc = {"runner_version": RUNNER_VERSION, "scenario": "cache-pressure", "seed": args.seed,
                "peak_offered_tps": args.rate, "duration_seconds": args.duration,
                "requests": [asdict(row) for row in plan]}
    (args.output_dir / "scenario-plan.json").write_text(json.dumps(plan_doc, indent=2) + "\n", encoding="utf-8")
    if args.plan_only:
        return {"plan_only": True, "offered_requests": len(plan),
                "distinct_planned_variants": len({row.cache_variant for row in plan})}
    samples, active, peak = [], 0, 0
    interrupted = False
    fields = ["timestamp_utc", "request", "phase", "route", "cache_variant", "planned_seconds",
              "elapsed_start_seconds", "elapsed_end_seconds", "arrival_lag_ms", "status", "latency_ms",
              "response_body_bytes"]
    limits = httpx.Limits(max_connections=args.users, max_keepalive_connections=args.users)
    async with httpx.AsyncClient(base_url=args.base_url.rstrip("/") + "/", timeout=args.timeout,
                                 limits=limits, follow_redirects=False, trust_env=args.use_env_proxy,
                                 transport=transport) as client:
        # Discovery establishes that a real home endpoint works and warms only baseline key.
        response = await client.get(home_path(args.briefing_date))
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or not any(key in payload for key in ("briefings", "all_categories", "top_issues")):
            raise ValueError("expected-home-payload")
        started, started_at = time.monotonic(), datetime.now(UTC).isoformat()
        with (args.output_dir / "api-events.csv").open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fields)
            writer.writeheader()

            async def send(spec):
                nonlocal active, peak
                await asyncio.sleep(max(0, started + spec.planned_seconds - time.monotonic()))
                row = {"timestamp_utc": datetime.now(UTC).isoformat(), "request": spec.request,
                       "phase": spec.phase, "route": spec.route, "cache_variant": spec.cache_variant,
                       "planned_seconds": spec.planned_seconds}
                if active >= args.users:
                    row.update(status="skipped-capacity", elapsed_start_seconds=round(time.monotonic() - started, 4),
                               elapsed_end_seconds=round(time.monotonic() - started, 4),
                               arrival_lag_ms=0, latency_ms=0, response_body_bytes=0)
                    samples.append(row)
                    writer.writerow(row)
                    handle.flush()
                    return
                active += 1
                peak = max(peak, active)
                began = time.monotonic()
                status, size = "cancelled", 0
                try:
                    result = await client.get(spec.path)
                    status, size = result.status_code, len(result.content)
                except asyncio.CancelledError:
                    raise
                except httpx.HTTPError as exc:
                    status = type(exc).__name__
                finally:
                    active -= 1
                    row.update(elapsed_start_seconds=round(began - started, 4),
                               elapsed_end_seconds=round(time.monotonic() - started, 4),
                               arrival_lag_ms=round(max(0, began - started - spec.planned_seconds) * 1000, 2),
                               status=status, latency_ms=round((time.monotonic() - began) * 1000, 2),
                               response_body_bytes=size)
                    samples.append(row)
                    writer.writerow(row)
                    handle.flush()
            try:
                await asyncio.wait_for(asyncio.gather(*(send(row) for row in plan)),
                                       timeout=args.duration + args.timeout + 5)
            except (TimeoutError, asyncio.CancelledError):
                interrupted = True
        elapsed = time.monotonic() - started
    result = summarize(plan, samples, duration=args.duration, rate=args.rate, users=args.users,
                       started_at=started_at, elapsed=elapsed, interrupted=interrupted)
    result.update(base_url=args.base_url, briefing_date=args.briefing_date, max_in_flight=peak,
                  preflight_excluded=True, preflight_warms_baseline=True, use_env_proxy=args.use_env_proxy)
    (args.output_dir / "api-summary.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="API base, e.g. http://192.168.0.78/api")
    parser.add_argument("--briefing-date", required=True)
    parser.add_argument("--rate", type=float, default=5, help="Peak total requests/sec; baseline phases use rate/5")
    parser.add_argument("--duration", type=float, default=120)
    parser.add_argument("--users", type=int, default=5, help="Maximum in-flight HTTP requests")
    parser.add_argument("--timeout", type=float, default=10)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--plan-only", action="store_true")
    parser.add_argument("--use-env-proxy", action="store_true", help="Honor HTTP(S)_PROXY; default direct connection")
    parser.add_argument("--output-dir", type=Path, default=Path("reports/performance/cache-pressure"))
    args = parser.parse_args()
    try:
        validate_base_url(args.base_url)
        date.fromisoformat(args.briefing_date)
        if not 1 <= args.users <= 500:
            raise ValueError("users 1..500")
        if not (math.isfinite(args.rate) and .1 <= args.rate <= 1000
                and math.isfinite(args.duration) and 10 <= args.duration <= 3600
                and math.isfinite(args.timeout) and 0 < args.timeout <= 120):
            raise ValueError("rate .1..1000; duration 10..3600; timeout (0,120]")
        if sum(math.floor(args.rate * args.duration * weight + 1e-9) for weight in (.04, .4, .08)) > 100000:
            raise ValueError("maximum 100000 scheduled requests; reduce rate/duration")
    except ValueError as exc:
        parser.error(str(exc))
    try:
        result = asyncio.run(simulate(args))
    except (httpx.HTTPError, ValueError, OSError, KeyboardInterrupt) as exc:
        print(f"Read scenario stopped: {type(exc).__name__}")
        return 2
    print(json.dumps(result, indent=2))
    if result.get("plan_only"):
        return 0
    if result["interrupted"] or result["skipped_requests"] or result["unrecorded_requests"]:
        return 2
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
