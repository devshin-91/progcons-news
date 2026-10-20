"""Finite GET-only plans shared by Locust and nGrinder. No server imports."""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from datetime import date
from urllib.parse import parse_qs, urlsplit

from simulation_model import home_path, latency_summary, read_plan, validate_base_url

REVISION = "2026-10-16.2"
HEADERS = {"Accept": "application/json", "Accept-Encoding": "identity",
           "User-Agent": "progcons-loadtest/" + REVISION}
EVENT_FIELDS = ["timestamp_utc", "request", "phase", "route", "cache_variant", "planned_seconds",
                "elapsed_start_seconds", "elapsed_end_seconds", "arrival_lag_ms", "status",
                "latency_ms", "response_body_bytes"]


def topic_ids(home: dict) -> list[int]:
    rows = []
    for group in home.get("all_categories", {}).values():
        rows.extend(group)
    for edition in home.get("briefings", {}).values():
        if edition.get("available"):
            rows.extend(edition.get("top_issues", []))
            for group in edition.get("categories", {}).values():
                rows.extend(group)
    return list(dict.fromkeys(int(row["topic_id"]) for row in rows if int(row["topic_id"]) > 0))


def plan_digest(plan: dict) -> str:
    data = {key: value for key, value in plan.items() if key != "plan_id"}
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=True).encode()).hexdigest()


def make_plan(base_url: str, day: str, workload: str, rate: float, duration: float,
              *, ids: list[int] | None = None, seed: int = 42) -> dict:
    validate_base_url(base_url)
    date.fromisoformat(day)
    if workload not in {"mixed", "cache-pressure"}:
        raise ValueError("mixed or cache-pressure required")
    if not (math.isfinite(rate) and .1 <= rate <= 1000
            and math.isfinite(duration) and 1 <= duration <= 3600):
        raise ValueError("rate .1..1000 and duration 1..3600 required")
    if rate * duration > 100000:
        raise ValueError("rate * duration must be <= 100000")
    base = urlsplit(base_url.rstrip("/"))
    origin = f"{base.scheme}://{base.netloc}"
    prefix = base.path.rstrip("/")
    ids = list(dict.fromkeys(ids or []))
    requests = []
    if workload == "mixed":
        if not ids or any(type(i) is not int or i <= 0 for i in ids):
            raise ValueError("mixed workload requires real positive published topic IDs")
        for index in range(math.floor(rate * duration)):
            kind = index % 5
            topic = ids[(index // 5) % len(ids)]
            route = "home" if kind < 3 else "topic" if kind == 3 else "opinion"
            path = home_path(day) if kind < 3 else (
                f"topics/{topic}" + ("/opinion-analysis" if kind == 4 else ""))
            requests.append({"request": index, "phase": "steady", "route": route,
                             "planned_seconds": round(index / rate, 6), "path": prefix + "/" + path,
                             "cache_variant": f"{day}:1:5:100" if kind < 3 else f"{route}:{topic}"})
    else:
        for row in read_plan(day, rate, duration, seed):
            requests.append({"request": row.request, "phase": row.phase, "route": row.route,
                             "planned_seconds": row.planned_seconds, "path": prefix + "/" + row.path,
                             "cache_variant": row.cache_variant})
    plan = {"schema": 1, "runner_version": REVISION, "workload": workload,
            "base_url": base_url.rstrip("/"), "origin": origin, "briefing_date": day,
            "duration_seconds": duration, "peak_offered_tps": rate, "seed": seed,
            "startup_seconds": 5, "timeout_seconds": 10, "max_lag_ms": 250,
            "headers": dict(HEADERS), "preflight_path": prefix + "/" + home_path(day),
            "published_topics": len(ids), "requests": requests,
            "note": "Finite shared schedule. Claim late requests over max_lag_ms as skipped-late, "
                    "not HTTP failures. GET/HTTP1/identity encoding; no cache reset or writes."}
    plan["plan_id"] = plan_digest(plan)
    validate_plan(plan)
    return plan


def validate_plan(plan: dict) -> None:
    if plan.get("workload") not in {"mixed", "cache-pressure"}:
        raise ValueError("unsupported workload")
    if plan.get("schema") != 1 or plan.get("plan_id") != plan_digest(plan):
        raise ValueError("unsupported schema or changed plan digest")
    validate_base_url(plan["base_url"])
    base = urlsplit(plan["base_url"])
    if base.port is not None and not 1 <= base.port <= 65535:
        raise ValueError("invalid port")
    if plan["origin"] != f"{base.scheme}://{base.netloc}" or re.search(r"[%\\\s]", base.path):
        raise ValueError("invalid origin or API prefix")
    if any(part in {".", ".."} for part in base.path.split("/")):
        raise ValueError("invalid API prefix")
    day = plan["briefing_date"]
    date.fromisoformat(day)
    if plan.get("preflight_path") != base.path.rstrip("/") + "/" + home_path(day):
        raise ValueError("invalid preflight path")
    if plan["headers"] != HEADERS:
        raise ValueError("shared headers changed")
    for field, low, high in (("duration_seconds", 1, 3600), ("startup_seconds", 1, 30),
                             ("timeout_seconds", .1, 120), ("max_lag_ms", 0, 1000)):
        value = plan[field]
        if not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
            raise ValueError("invalid " + field)
    rows = plan["requests"]
    if not 1 <= len(rows) <= 100000:
        raise ValueError("plan must contain 1..100000 requests")
    prefix, last = base.path.rstrip("/"), -1
    allowed_phases = {"steady"} if plan["workload"] == "mixed" else {"warmup", "pressure", "recovery"}
    for index, row in enumerate(rows):
        at, path, route = row["planned_seconds"], row["path"], row["route"]
        if (row["request"] != index or not isinstance(at, (int, float)) or not math.isfinite(at)
                or not last <= at < plan["duration_seconds"] or at < 0
                or row["phase"] not in allowed_phases):
            raise ValueError("invalid request index, phase or schedule")
        last = at
        if route in {"home", "home-baseline", "home-diverse-key"}:
            parts = urlsplit(path)
            q = parse_qs(parts.query)
            if (parts.path != prefix + "/home" or parts.netloc or parts.fragment
                    or set(q) != {"briefing_date", "top_limit", "category_limit", "ready_only"}
                    or any(len(v) != 1 for v in q.values()) or q["briefing_date"] != [day]
                    or q["ready_only"] != ["true"] or not 1 <= int(q["top_limit"][0]) <= 20
                    or not 1 <= int(q["category_limit"][0]) <= 100):
                raise ValueError("invalid home request")
        elif route in {"topic", "opinion"}:
            pattern = re.escape(prefix) + r"/topics/[1-9][0-9]*" + ("/opinion-analysis" if route == "opinion" else "")
            if not re.fullmatch(pattern, path):
                raise ValueError("invalid detail request")
        else:
            raise ValueError("unsupported route")


def summarize(plan: dict, samples: list[dict], *, engine: str, started_at: str,
              elapsed: float, max_in_flight: int = 0) -> dict:
    sent = [r for r in samples if not str(r["status"]).startswith("skipped-") and str(r["status"]) != "cancelled"]
    skipped = sum(str(r["status"]).startswith("skipped-") for r in samples)
    cancelled = sum(str(r["status"]) == "cancelled" for r in samples)
    errors = Counter(str(r["status"]) for r in sent if str(r["status"]) != "200")
    groups = {}
    for phase, route in sorted({(r["phase"], r["route"]) for r in plan["requests"]}):
        rs = [r for r in sent if r["phase"] == phase and r["route"] == route]
        observed = [r for r in samples if r["phase"] == phase and r["route"] == route]
        offered = sum(r["phase"] == phase and r["route"] == route for r in plan["requests"])
        groups[phase + "/" + route] = {"offered_requests": offered, "completed_requests": len(rs),
            "skipped_requests": sum(str(r["status"]).startswith("skipped-") for r in observed),
            "cancelled_requests": sum(str(r["status"]) == "cancelled" for r in observed),
            "unrecorded_requests": offered - len(observed),
            "errors": sum(str(r["status"]) != "200" for r in rs),
            "latency_ms": latency_summary([float(r["latency_ms"]) for r in rs]),
            "response_body_bytes": sum(int(r["response_body_bytes"]) for r in rs)}
    return {"engine": engine, "runner_version": REVISION, "plan_id": plan["plan_id"],
            "base_url": plan["base_url"], "workload": plan["workload"],
            "started_at_utc": started_at, "configured_seconds": plan["duration_seconds"],
            "elapsed_seconds": round(max(0, elapsed), 3), "offered_requests": len(plan["requests"]),
            "achieved_tps": round(len(sent) / elapsed, 3) if elapsed > 0 else 0,
            "completed_requests": len(sent), "skipped_requests": skipped, "cancelled_requests": cancelled,
            "unrecorded_requests": len(plan["requests"]) - len(samples),
            "errors": dict(errors), "error_rate": sum(errors.values()) / len(sent) if sent else None,
            "max_in_flight": max_in_flight, "groups": groups,
            "latency_ms": latency_summary([float(r["latency_ms"]) for r in sent]),
            "arrival_lag_ms": latency_summary([float(r["arrival_lag_ms"]) for r in sent]),
            "response_body_bytes": sum(int(r["response_body_bytes"]) for r in sent),
            "note": "Nearest-rank percentiles from full request samples, including errors. "
                    "Native tool TPS/percentiles can use different windows or rounding. "
                    "Skipped/unrecorded requests mean the plan was not fully executed."}
