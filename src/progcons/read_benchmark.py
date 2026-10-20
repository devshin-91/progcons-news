"""Read-only API workload for the briefing to issue-detail journey."""

from __future__ import annotations

import asyncio
import csv
import math
import time
from collections import Counter
from contextlib import ExitStack
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx


def _percentile(values: list[float], percentage: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = math.ceil(len(ordered) * percentage / 100) - 1
    return round(ordered[max(0, rank)], 2)


def _topic_ids(home: dict) -> list[int]:
    # The selected day's visible editions, including category-only posts.
    ids: list[int] = []
    for rows in home.get("all_categories", {}).values():
        ids.extend(int(row["topic_id"]) for row in rows)
    for edition in home.get("briefings", {}).values():
        if not edition.get("available"):
            continue
        for row in edition.get("top_issues", []):
            ids.append(int(row["topic_id"]))
        for rows in edition.get("categories", {}).values():
            ids.extend(int(row["topic_id"]) for row in rows)
    return list(dict.fromkeys(ids))


async def measure_read_api(
    base_url: str,
    *,
    briefing_date: date | None = None,
    users: int = 20,
    rate: float = 10.0,
    duration: float = 60.0,
    timeout: float = 10.0,
    samples_csv: Path | None = None,
    window_seconds: float = 10.0,
) -> dict:
    """Pace independent readers and report both offered and achieved throughput.

    Every user sends at most one request at a time. The shared schedule offers
    ``rate`` requests per second, staggered across ``users`` readers. This does
    not fabricate missing published topics or send write requests.
    """
    parsed = urlsplit(base_url)
    if (parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.query
            or parsed.fragment or parsed.username or parsed.password):
        raise ValueError("base_url은 http(s) API 주소여야 합니다 (예: http://127.0.0.1:8000).")
    if (users < 1 or not all(math.isfinite(value) and value > 0
                             for value in (rate, duration, timeout, window_seconds))):
        raise ValueError("users, rate, duration, timeout은 모두 양수여야 합니다.")

    home_path = "/home?top_limit=5&category_limit=100&ready_only=true"
    if briefing_date is not None:
        home_path += f"&briefing_date={briefing_date.isoformat()}"
    total = max(1, math.floor(rate * duration))
    samples: list[tuple[str, float, int | str, float, float, float]] = []
    with ExitStack() as files:
        writer = None
        if samples_csv is not None:
            samples_csv.parent.mkdir(parents=True, exist_ok=True)
            handle = files.enter_context(samples_csv.open("w", encoding="utf-8", newline=""))
            writer = csv.writer(handle)
            writer.writerow(["started_at_utc", "elapsed_start_seconds", "elapsed_end_seconds",
                             "route", "status", "latency_ms", "schedule_lag_ms"])
            handle.flush()
        return await _measure(base_url, users=users, rate=rate, duration=duration,
                              timeout=timeout, home_path=home_path, briefing_date=briefing_date,
                              total=total, samples=samples, writer=writer,
                              handle=handle if writer is not None else None,
                              window_seconds=window_seconds)


async def _measure(base_url, *, users, rate, duration, timeout, home_path, briefing_date,
                   total, samples, writer, handle, window_seconds):
    active = peak_active = 0
    limits = httpx.Limits(max_connections=users, max_keepalive_connections=users)
    async with httpx.AsyncClient(base_url=base_url.rstrip("/") + "/", timeout=timeout,
                                 limits=limits) as client:
        # Preflight is outside the measured window. A date without posts still
        # exercises the empty home view; detail requests require real IDs.
        response = await client.get(home_path.lstrip("/"))
        response.raise_for_status()
        home = response.json()
        ids = _topic_ids(home)
        started_at = datetime.now(UTC)
        started = time.perf_counter()

        async def reader(reader_id: int) -> None:
            nonlocal active, peak_active
            for index in range(reader_id, total, users):
                deadline = started + index / rate
                await asyncio.sleep(max(0.0, deadline - time.perf_counter()))
                if time.perf_counter() >= started + duration:
                    break  # A slow server must not create an unbounded catch-up run.
                kind = index % 5
                topic_id = ids[(index // 5) % len(ids)] if ids else None
                path = (home_path if kind < 3 or topic_id is None
                        else f"/topics/{topic_id}" if kind == 3
                        else f"/topics/{topic_id}/opinion-analysis")
                label = "home" if kind < 3 or topic_id is None else (
                    "topic" if kind == 3 else "opinion")
                began = time.perf_counter()
                request_at = datetime.now(UTC).isoformat()
                active += 1
                peak_active = max(peak_active, active)
                try:
                    result = await client.get(path.lstrip("/"))
                    status: int | str = result.status_code
                except httpx.HTTPError as exc:
                    status = type(exc).__name__
                finally:
                    active -= 1
                ended = time.perf_counter()
                latency = (ended - began) * 1000
                lag = max(0.0, (began - deadline) * 1000)
                samples.append((label, latency, status, began - started, ended - started, lag))
                if writer is not None:
                    writer.writerow([request_at, round(began - started, 4),
                                     round(ended - started, 4), label, status,
                                     round(latency, 2), round(lag, 2)])
                    handle.flush()

        await asyncio.gather(*(reader(i) for i in range(min(users, total))))
    elapsed = time.perf_counter() - started
    latencies = [sample[1] for sample in samples]
    errors = Counter(str(sample[2]) for sample in samples if sample[2] != 200)
    windows = []
    for index in range(max(1, math.ceil(elapsed / window_seconds))):
        lower = index * window_seconds
        upper = min(elapsed, lower + window_seconds)
        rows = [sample for sample in samples if lower <= sample[4] < upper]
        windows.append({"start_seconds": round(lower, 3), "end_seconds": round(upper, 3),
                        "completed_requests": len(rows),
                        "achieved_tps": round(len(rows) / max(upper - lower, 1e-9), 2),
                        "errors": sum(row[2] != 200 for row in rows),
                        "latency_ms": {f"p{p}": _percentile([row[1] for row in rows], p)
                                       for p in (50, 95, 99)}})
    return {
        "base_url": base_url,
        "started_at_utc": started_at.isoformat(),
        "preflight_excluded": True,
        "preflight_warms_home": True,
        "briefing_date": briefing_date.isoformat() if briefing_date else home.get("feed_date"),
        "users": users,
        "offered_tps": rate,
        "offered_requests": total,
        "duration_seconds": round(elapsed, 2),
        "completed_requests": len(samples),
        "skipped_requests": total - len(samples),
        "achieved_tps": round(len(samples) / elapsed, 2),
        "max_in_flight": peak_active,
        "published_topics": len(ids),
        "request_counts": dict(Counter(sample[0] for sample in samples)),
        "errors": dict(errors),
        "error_rate": round(sum(errors.values()) / len(samples), 4) if samples else 0.0,
        "schedule_lag_ms_p95": _percentile([sample[5] for sample in samples], 95),
        "windows": windows,
        "latency_ms": {"p50": _percentile(latencies, 50),
                       "p95": _percentile(latencies, 95),
                       "p99": _percentile(latencies, 99)},
    }
