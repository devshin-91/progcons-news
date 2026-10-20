#!/usr/bin/env python3
"""Read-only UI visits. Legacy --profile remains; --scenario adds lifecycle arrivals."""
from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import math
import random
import re
import time
from collections import Counter
from contextlib import nullcontext
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit, urlunsplit

from simulation_model import (
    WEIGHTS,
    latency_summary,
    percentile,
    ui_plan,
    ui_plan_document,
    validate_base_url,
)

RUNNER_VERSION = "2026-10-17.3"


async def set_widget_date(page, day):
    """Use the widget's paste handler for segmented fields; retain legacy input.

    This dispatches a DOM paste event to Streamlit's visible date field. It does
    not modify the URL/session state or access the system clipboard. Callers
    must still verify the changed URL and a fresh successful screen marker.
    """
    date.fromisoformat(day)
    widget = page.get_by_test_id("stDateInput")
    if await widget.locator('[role="spinbutton"]').count():
        field = widget.locator('[data-testid="stDateInputField"]')
        await field.wait_for(state="visible")
        await field.evaluate("""(element, value) => {
            const clipboard = new DataTransfer();
            clipboard.setData('text/plain', value);
            element.dispatchEvent(new ClipboardEvent('paste', {
                clipboardData: clipboard, bubbles: true, cancelable: true
            }));
        }""", day)
        return "segmented-paste"
    field = widget.locator("input:visible")
    await field.fill(day)
    await field.press("Enter")
    await field.press("Tab")
    return "legacy-input"

PROFILES = {name: list(weights.items()) for name, weights in WEIGHTS.items()}
validate_url = validate_base_url


def home_url(url: str, day: str | None) -> str:
    parts = urlsplit(url)
    query = {"menu": "top"}
    if day:
        query["date"] = day
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", urlencode(query), ""))


async def ready(page, *, detail: bool = False) -> None:
    selector = ".issue-kicker" if detail else ".briefing-banner"
    await page.locator(selector).wait_for(state="visible")
    await page.get_by_text(re.compile(r"초마다 확인 · 마지막 확인")).last.wait_for(state="visible")
    if await page.get_by_text("게시물을 불러올 수 없습니다.", exact=False).count():
        raise RuntimeError("application-error")


async def navigation_mode(page):
    nodes = page.locator("[data-progcons-navigation]")
    return (await nodes.first.get_attribute("data-progcons-navigation")
            if await nodes.count() else "links")


async def navigation_targets(page, kind):
    if await navigation_mode(page) == "session":
        return page.locator('[data-progcons-menu-target]:not([data-progcons-menu-target="top"])'
                            if kind == "menu" else "[data-progcons-topic-target]")
    return (page.locator(".app-menu a").filter(has_not_text="주요 이슈") if kind == "menu"
            else page.locator("a.perspective-link"))


async def navigation_href(page, kind, index):
    target = (await navigation_targets(page, kind)).nth(index)
    attribute = "data-href" if await navigation_mode(page) == "session" else "href"
    return await target.get_attribute(attribute)


async def click_navigation(page, kind, index, *, verify_url=False):
    mode = await navigation_mode(page)
    targets = await navigation_targets(page, kind)
    target = targets.nth(index)
    href = await target.get_attribute("data-href" if mode == "session" else "href")
    if not href or not same_origin(page.url, urljoin(page.url, href)):
        raise RuntimeError("invalid-navigation-target")
    query = {key: values[-1] for key, values in parse_qs(urlsplit(href).query).items()}
    if kind == "detail" and not query.get("topic"):
        raise RuntimeError("missing-topic-link")
    if mode == "session":
        label = await target.get_attribute("data-label") if kind == "menu" else "관점 보기 ↗"
        control = page.get_by_role("button", name=label, exact=True)
        if kind == "detail":
            control = control.nth(index)
    else:
        control = target
    await control.click()
    if verify_url or mode == "session":
        await page.wait_for_function("""expected => {
            const q = new URL(location.href).searchParams;
            return ['menu','date','slot','theme','topic'].every(k =>
                (q.get(k) || '') === (expected[k] || ''));
        }""", arg=query)
    await ready(page, detail=kind == "detail")


def same_origin(left: str, right: str) -> bool:
    def origin(value):
        p = urlsplit(value)
        return p.scheme, p.hostname, p.port or (443 if p.scheme == "https" else 80)
    return origin(left) == origin(right)


def prepare_plan(args) -> list | None:
    if not args.scenario:
        return None
    return ui_plan(args.scenario, args.visits, args.timeline_seconds, args.seed,
                   virtual_start=args.virtual_start_hour, virtual_hours=args.virtual_hours,
                   dwell_override=args.dwell_seconds, refreshes=args.refreshes)


def save_plan(args, plan) -> None:
    args.output_dir.mkdir(parents=True, exist_ok=True)
    document = ui_plan_document(plan, args.scenario, args.timeline_seconds,
                                args.virtual_start_hour, args.virtual_hours, args.seed)
    (args.output_dir / "scenario-plan.json").write_text(
        json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


async def discover_hot_url(browser, args) -> str:
    """Resolve one real visible topic once. Discovery warms UI and is excluded from visits."""
    context = await browser.new_context(locale="ko-KR", timezone_id="Asia/Seoul")
    try:
        page = await context.new_page()
        page.set_default_timeout(args.timeout * 1000)
        await page.goto(home_url(args.base_url, args.briefing_date), wait_until="domcontentloaded")
        await ready(page)
        links = await navigation_targets(page, "detail")
        if not await links.count():
            raise RuntimeError("no-published-hot-topic")
        target = urljoin(args.base_url, await navigation_href(page, "detail", 0) or "")
        if not same_origin(args.base_url, target) or not parse_qs(urlsplit(target).query).get("topic"):
            raise RuntimeError("invalid-hot-topic-link")
        return target
    finally:
        await context.close()


async def simulate(args) -> dict:
    from playwright.async_api import async_playwright

    plan = prepare_plan(args)
    if plan is not None:
        save_plan(args, plan)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    events, visit_rows = [], []
    failures = Counter()
    skipped_details = 0
    active = peak = 0
    interrupted = False
    discovery_error = None
    cleanup_error = None
    hot_url = None
    screen_timing = None
    if getattr(args, "screen_timing", False):
        from screen_timing import BrowserTiming
        screen_timing = BrowserTiming(args.output_dir / "browser-timing.jsonl", args.run_label,
                                     expected_navigation=getattr(args, "expect_navigation", None))
    semaphore = asyncio.Semaphore(args.users)
    event_fields = ["timestamp_utc", "elapsed_seconds", "visit", "persona", "action", "status", "latency_ms", "url"]
    visit_fields = ["visit", "persona", "planned_seconds", "virtual_hour", "dwell_seconds",
                    "timestamp_utc", "actual_start_seconds", "arrival_lag_ms", "status", "ended_seconds"]
    started = time.perf_counter()
    started_at = datetime.now(UTC).isoformat()
    with (screen_timing if screen_timing else nullcontext()), \
         (args.output_dir / "ui-events.csv").open("w", encoding="utf-8", newline="") as eh, \
         (args.output_dir / "ui-visits.csv").open("w", encoding="utf-8", newline="") as vh:
        writer, visit_writer = csv.DictWriter(eh, event_fields), csv.DictWriter(vh, visit_fields)
        writer.writeheader()
        visit_writer.writeheader()

        async def action(visit_id, persona, name, operation, page):
            before = await screen_timing.begin(page) if screen_timing else None
            stamp, began, status = datetime.now(UTC).isoformat(), time.perf_counter(), "ok"
            diagnostic_started = False
            try:
                await operation()
                if screen_timing:
                    diagnostic_started = True
                    await screen_timing.finish(page, before, stamp=stamp, visit=visit_id,
                                               action=name, began=began,
                                               operation_end=time.perf_counter(), status="ok")
            except asyncio.CancelledError:
                status = "cancelled"
                if screen_timing and not diagnostic_started:
                    screen_timing.failure(stamp=stamp, visit=visit_id, action=name,
                                          began=began, status=status, url=page.url)
                raise
            except Exception as exc:
                status = type(exc).__name__
                if screen_timing and not diagnostic_started:
                    screen_timing.failure(stamp=stamp, visit=visit_id, action=name,
                                          began=began, status=status, url=page.url)
                raise
            finally:
                row = {"timestamp_utc": stamp, "elapsed_seconds": round(began - started, 4),
                       "visit": visit_id, "persona": persona, "action": name, "status": status,
                       "latency_ms": round((time.perf_counter() - began) * 1000, 2), "url": page.url}
                events.append(row)
                writer.writerow(row)
                eh.flush()

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=not args.headed)
            try:
                if args.scenario == "burst":
                    try:
                        hot_url = await discover_hot_url(browser, args)
                    except Exception as exc:  # noqa: BLE001 - report browser discovery failure
                        discovery_error = type(exc).__name__
                # Browser startup/discovery is outside the shared arrival clock.
                started = time.perf_counter()
                started_at = datetime.now(UTC).isoformat()

                async def visit(visit_id):
                    nonlocal active, peak, skipped_details
                    spec = plan[visit_id] if plan is not None else None
                    rng = random.Random(args.seed + visit_id)
                    names, weights = zip(*PROFILES[args.profile])
                    persona = spec.persona if spec else rng.choices(names, weights=weights)[0]
                    at = spec.planned_seconds if spec else visit_id * args.arrival_interval
                    dwell = spec.dwell_seconds if spec else (args.dwell_seconds if args.dwell_seconds is not None else 10)
                    row = {"visit": visit_id, "persona": persona, "planned_seconds": at,
                           "virtual_hour": spec.virtual_hour if spec else "", "dwell_seconds": dwell}
                    context = None
                    acquired = False
                    row["status"] = "cancelled"
                    try:
                        await asyncio.sleep(max(0, started + at - time.perf_counter()))
                        if spec is not None and active >= args.users:
                            # Open arrivals: don't conceal generator capacity by queueing arrivals.
                            row["status"] = "skipped-capacity"
                            return
                        if spec is None:
                            await semaphore.acquire()
                            acquired = True
                        active += 1
                        peak = max(peak, active)
                        row.update(timestamp_utc=datetime.now(UTC).isoformat(),
                                   actual_start_seconds=round(time.perf_counter() - started, 4),
                                   arrival_lag_ms=round(max(0, time.perf_counter() - started - at) * 1000, 2))
                        context = await browser.new_context(locale="ko-KR", timezone_id="Asia/Seoul")
                        page = await context.new_page()
                        if screen_timing:
                            await screen_timing.install(context, page)
                        page.set_default_timeout(args.timeout * 1000)

                        async def open_home():
                            await page.goto(home_url(args.base_url, args.briefing_date), wait_until="domcontentloaded")
                            await ready(page)
                        await action(visit_id, persona, "home", open_home, page)
                        if persona in {"explorer", "deep_reader"} or (persona == "friend" and rng.random() < .2):
                            links = await navigation_targets(page, "menu")
                            if count := await links.count():
                                async def switch_menu():
                                    await click_navigation(page, "menu", rng.randrange(count),
                                                           verify_url=bool(screen_timing))
                                await action(visit_id, persona, "menu", switch_menu, page)
                        if args.archive_date and persona == "deep_reader":
                            async def change_date():
                                await set_widget_date(page, args.archive_date)
                                await page.wait_for_function(
                                    "day => new URLSearchParams(location.search).get('date') === day",
                                    arg=args.archive_date)
                                await page.locator(".briefing-banner").filter(has_text=args.archive_date).wait_for()
                                await ready(page)
                            await action(visit_id, persona, "date", change_date, page)
                        if persona in {"deep_reader", "explorer", "hot_issue_reader"}:
                            if hot_url and persona == "hot_issue_reader":
                                async def hot_detail():
                                    await page.goto(hot_url, wait_until="domcontentloaded")
                                    await ready(page, detail=True)
                                await action(visit_id, persona, "detail", hot_detail, page)
                            else:
                                links = await navigation_targets(page, "detail")
                                if count := await links.count():
                                    async def detail():
                                        await click_navigation(page, "detail",
                                                               0 if persona == "hot_issue_reader" else rng.randrange(count),
                                                               verify_url=bool(screen_timing))
                                    await action(visit_id, persona, "detail", detail, page)
                                else:
                                    skipped_details += 1
                                    writer.writerow({"timestamp_utc": datetime.now(UTC).isoformat(), "visit": visit_id,
                                                     "persona": persona, "action": "detail",
                                                     "status": "skipped-no-published-topic"})
                                    eh.flush()
                        await asyncio.sleep(dwell)
                        refreshes = spec.refreshes if spec else int(args.profile == "burst")
                        for _ in range(refreshes):
                            if spec is not None:
                                await asyncio.sleep(args.refresh_interval)
                            async def refresh():
                                is_detail = bool(parse_qs(urlsplit(page.url).query).get("topic"))
                                await page.reload(wait_until="domcontentloaded")
                                await ready(page, detail=is_detail)
                            await action(visit_id, persona, "reload", refresh, page)
                        row["status"] = "ok"
                    except asyncio.CancelledError:
                        row["status"] = "cancelled"
                        raise
                    except Exception as exc:  # noqa: BLE001 - isolate one visitor
                        row["status"] = type(exc).__name__
                        failures[type(exc).__name__] += 1
                    finally:
                        if "actual_start_seconds" in row:
                            if context is not None:
                                try:
                                    await context.close()
                                except Exception as exc:  # noqa: BLE001 - cleanup must preserve other visits
                                    if row["status"] == "ok":
                                        row["status"] = type(exc).__name__
                                        failures[type(exc).__name__] += 1
                            active -= 1
                        if acquired:
                            semaphore.release()
                        row["ended_seconds"] = round(time.perf_counter() - started, 4)
                        visit_rows.append(row)
                        visit_writer.writerow(row)
                        vh.flush()

                if discovery_error is None:
                    try:
                        await asyncio.wait_for(asyncio.gather(*(visit(i) for i in range(args.visits))),
                                               timeout=args.max_duration)
                    except (TimeoutError, asyncio.CancelledError):
                        interrupted = True
            finally:
                try:
                    await browser.close()
                except Exception as exc:  # noqa: BLE001 - keep completed measurements on browser disconnect
                    cleanup_error = type(exc).__name__

    action_errors = Counter(row["status"] for row in events if row["status"] not in {"ok", "cancelled"})
    statuses = Counter(row["status"] for row in visit_rows)
    latencies = [row["latency_ms"] for row in events if row["status"] == "ok"]
    action_latencies = {name: latency_summary([r["latency_ms"] for r in events if r["status"] == "ok" and r["action"] == name])
                        for name in sorted({row["action"] for row in events})}
    workload = {key: value for key, value in vars(args).items()
                if key not in {"output_dir", "run_label", "plan_only", "expect_navigation"}}
    workload_sha = hashlib.sha256(json.dumps(workload, sort_keys=True).encode()).hexdigest()
    result = {"run_label": args.run_label, "workload": workload, "workload_sha256": workload_sha,
              "expected_navigation": getattr(args, "expect_navigation", None),
              "clock": {"name": "perf_counter", "resolution": time.get_clock_info("perf_counter").resolution},
              "runner_version": RUNNER_VERSION, "started_at_utc": started_at,
              "readiness": "fresh-server-marker" if screen_timing else "legacy-visible-elements",
              "base_url": args.base_url, "profile": args.profile, "scenario": args.scenario,
              "planned_visits": args.visits, "started_visits": sum("actual_start_seconds" in r for r in visit_rows),
              "finished_visits": statuses["ok"], "capacity_skipped_visits": statuses["skipped-capacity"],
              "cancelled_visits": statuses["cancelled"], "interrupted": interrupted,
              "peak_active_contexts": peak, "users_limit": args.users,
              "elapsed_seconds": round(time.perf_counter() - started, 2),
              "failed_visits": sum(failures.values()), "visit_failure_types": dict(failures),
              "skipped_details": skipped_details, "discovery_error": discovery_error, "cleanup_error": cleanup_error,
              "hot_topic_id": parse_qs(urlsplit(hot_url).query).get("topic", [None])[0] if hot_url else None,
              "planned_personas": dict(Counter(r.persona for r in plan)) if plan else None,
              "started_personas": dict(Counter(r["persona"] for r in visit_rows if "actual_start_seconds" in r)),
              "arrival_lag_ms": latency_summary([r["arrival_lag_ms"] for r in visit_rows if "arrival_lag_ms" in r]),
              "action_counts": dict(Counter(row["action"] for row in events)), "errors": dict(action_errors),
              "latency_ms": {f"p{p}": percentile(latencies, p) for p in (50, 95, 99)},
              "action_latency_ms": action_latencies,
              "note": "Browser action latency, not HTTP latency. Contexts != live WebSocket count. "
                      "Legacy profile queues arrivals; scenario skips arrivals when generator context limit is full. "
                      "Burst discovery is excluded and can warm caches. No cross-session state assertion."}
    (args.output_dir / "ui-summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="UI URL, not /api")
    parser.add_argument("--briefing-date")
    parser.add_argument("--archive-date")
    parser.add_argument("--profile", choices=PROFILES)
    parser.add_argument("--scenario", choices=("growth", "burst"), help="Lifecycle arrivals; overrides legacy constant arrivals")
    parser.add_argument("--timeline-seconds", type=float, default=180)
    parser.add_argument("--virtual-start-hour", type=float, default=6)
    parser.add_argument("--virtual-hours", type=float, default=24)
    parser.add_argument("--refreshes", type=int, default=3)
    parser.add_argument("--refresh-interval", type=float, default=2)
    parser.add_argument("--users", type=int, default=2)
    parser.add_argument("--visits", type=int, default=10)
    parser.add_argument("--arrival-interval", type=float, default=2)
    parser.add_argument("--dwell-seconds", type=float, help="Override all persona dwell times; legacy default 10")
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--max-duration", type=float, default=600)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--run-label", default="", help="A/B run identifier; does not change server transport")
    parser.add_argument("--plan-only", action="store_true", help="Save scenario plan without launching a browser")
    parser.add_argument("--screen-timing", action="store_true", help="Wait for a fresh server marker and save browser timings")
    parser.add_argument("--expect-navigation", choices=("links", "session"),
                        help="Validate actual menu/detail document and WebSocket reuse")
    parser.add_argument("--output-dir", type=Path, default=Path("reports/performance/ui"))
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        validate_url(args.base_url)
        if args.run_label and not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", args.run_label):
            raise ValueError("run-label: 1..64 letters/digits/dot/underscore/hyphen")
        if args.screen_timing and (not args.run_label or args.scenario == "burst"):
            raise ValueError("screen-timing requires run-label; use early or growth (no burst discovery)")
        if args.expect_navigation and not args.screen_timing:
            raise ValueError("expect-navigation requires screen-timing")
        if any((args.output_dir / name).exists() for name in ("ui-events.csv", "ui-summary.json")):
            raise ValueError("output already contains a run; choose a new directory")
        if args.profile and args.scenario and args.profile != args.scenario:
            raise ValueError("profile and scenario must agree")
        args.profile = args.profile or args.scenario or "early"
        for value in (args.briefing_date, args.archive_date):
            if value:
                date.fromisoformat(value)
        if not (1 <= args.users <= 500 and 1 <= args.visits <= 10000 and 0 <= args.refreshes <= 100):
            raise ValueError("users 1..500, visits 1..10000, refreshes 0..100")
        for value in (args.arrival_interval, args.refresh_interval, args.virtual_start_hour):
            if not math.isfinite(value) or value < 0:
                raise ValueError("arrival/refresh intervals and virtual start must be finite and nonnegative")
        if args.dwell_seconds is not None and (not math.isfinite(args.dwell_seconds) or args.dwell_seconds < 0):
            raise ValueError("dwell must be finite and nonnegative")
        for value in (args.timeout, args.max_duration, args.timeline_seconds, args.virtual_hours):
            if not math.isfinite(value) or value <= 0:
                raise ValueError("timeout/duration/timeline/virtual hours must be finite and positive")
        if not args.virtual_hours <= 72:
            raise ValueError("virtual hours <= 72")
        if args.plan_only:
            if not args.scenario:
                raise ValueError("plan-only requires --scenario")
            plan = prepare_plan(args)
            save_plan(args, plan)
            print(json.dumps(ui_plan_document(plan, args.scenario, args.timeline_seconds,
                                             args.virtual_start_hour, args.virtual_hours, args.seed), indent=2))
            return 0
    except ValueError as exc:
        parser.error(str(exc))
    try:
        result = asyncio.run(simulate(args))
    except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001 - CLI boundary
        print(f"UI test stopped: {type(exc).__name__}")
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["interrupted"] or result["capacity_skipped_visits"] or result["discovery_error"] or result["cleanup_error"]:
        return 2
    return 1 if result["errors"] or result["failed_visits"] or result["skipped_details"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
