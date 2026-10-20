"""Real-browser functional gate before running a navigation A/B workload."""
import argparse
import asyncio
import json
import math
import re
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from bench_streamlit_ui import (
    RUNNER_VERSION,
    click_navigation,
    home_url,
    navigation_targets,
    ready,
    set_widget_date,
    validate_url,
)
from screen_timing import SNAPSHOT, BrowserTiming


async def check(args):
    from playwright.async_api import async_playwright

    args.output_dir.mkdir(parents=True, exist_ok=True)
    results, contexts = [], []
    result = {"run_label": args.run_label, "expected_navigation": args.expect_navigation,
              "runner_version": RUNNER_VERSION,
              "started_at_utc": datetime.now(UTC).isoformat(), "passed": False, "checks": results}
    with BrowserTiming(args.output_dir / "browser-timing.jsonl", args.run_label,
                       args.expect_navigation) as timing, args.output_dir.joinpath("checks.jsonl").open("x", encoding="utf-8") as output:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=not args.headed)

            async def step(name, page, operation):
                before = await timing.begin(page)
                began, stamp = time.perf_counter(), datetime.now(UTC).isoformat()
                entered = False
                try:
                    await operation()
                    entered = True
                    await timing.finish(page, before, stamp=stamp, visit=0, action=name,
                                        began=began, operation_end=time.perf_counter(), status="ok")
                    results.append({"check": name, "status": "ok"})
                except BaseException as exc:
                    if not entered:
                        timing.failure(stamp=stamp, visit=0, action=name, began=began,
                                       status=type(exc).__name__, url=page.url)
                    results.append({"check": name, "status": type(exc).__name__})
                    raise
                finally:
                    output.write(json.dumps(results[-1]) + "\n")
                    output.flush()

            async def open_url(page, url, *, detail=False):
                await page.goto(url, wait_until="domcontentloaded")
                await ready(page, detail=detail)

            async def query_is(page, **values):
                await page.wait_for_function("""v => Object.entries(v).every(([k,x]) =>
                    (new URL(location.href).searchParams.get(k) || '') === x)""", arg=values)

            async def expect_marker(page, **values):
                marker = (await page.evaluate(SNAPSHOT))["marker"]
                if not marker or any(marker.get(key) != value for key, value in values.items()):
                    raise RuntimeError("screen-state-mismatch")

            try:
                pages = []
                for _ in range(2):
                    context = await browser.new_context(locale="ko-KR", timezone_id="Asia/Seoul")
                    contexts.append(context)
                    page = await context.new_page()
                    await timing.install(context, page)
                    page.set_default_timeout(args.timeout * 1000)
                    pages.append(page)
                first, second = pages
                await step("home", first, lambda: open_url(first, home_url(args.base_url, args.briefing_date)))
                await step("other_session_home", second,
                           lambda: open_url(second, home_url(args.base_url, args.briefing_date)))
                first_marker = (await first.evaluate(SNAPSHOT))["marker"]
                await step("menu", first, lambda: click_navigation(first, "menu", 0, verify_url=True))
                menu_url = first.url
                if not await (await navigation_targets(first, "detail")).count():
                    raise RuntimeError("selected-menu-has-no-published-details")
                await step("detail", first, lambda: click_navigation(first, "detail", 0, verify_url=True))
                detail_url = first.url
                await expect_marker(first, date=args.briefing_date, theme=first_marker["theme"],
                                    slot=first_marker["slot"])
                await expect_marker(second, menu="top", date=args.briefing_date, topic="")
                results.append({"check": "session_isolation_date_theme_slot", "status": "ok"})

                async def history(back):
                    await (first.go_back(wait_until="domcontentloaded") if back else
                           first.go_forward(wait_until="domcontentloaded"))
                    q = parse_qs(urlsplit(menu_url if back else detail_url).query)
                    await query_is(first, menu=q["menu"][-1], topic="" if back else q["topic"][-1])
                    await ready(first, detail=not back)

                await step("history_back", first, lambda: history(True))
                await expect_marker(first, topic="")
                await step("history_forward", first, lambda: history(False))
                await expect_marker(first, topic=parse_qs(urlsplit(detail_url).query)["topic"][-1])
                await step("reload", first, lambda: open_url(first, detail_url, detail=True))
                await step("direct_detail", second, lambda: open_url(second, detail_url, detail=True))
                await step("return_home", first, lambda: open_url(first, home_url(args.base_url, args.briefing_date)))

                async def change_date():
                    archive = (date.fromisoformat(args.briefing_date) - timedelta(days=1)).isoformat()
                    result["date_input_strategy"] = await set_widget_date(first, archive)
                    await query_is(first, date=archive)
                    await ready(first)

                await step("date", first, change_date)
                await expect_marker(first, date=(date.fromisoformat(args.briefing_date) - timedelta(days=1)).isoformat())
                # The preceding day may have no published editions. Test slot
                # links on the known populated date rather than requiring it.
                await step("restore_date", first,
                           lambda: open_url(first, home_url(args.base_url, args.briefing_date)))

                async def change_slot():
                    await first.locator(".time-slot").filter(has_text="저녁").click()
                    await query_is(first, slot="evening")
                    await ready(first)

                await step("slot", first, change_slot)
                await expect_marker(first, slot="evening")
                current_theme = (await first.evaluate(SNAPSHOT))["marker"]["theme"]

                async def change_theme():
                    title = "다크 모드로 전환" if current_theme == "light" else "라이트 모드로 전환"
                    await first.get_by_title(title, exact=True).click()
                    await query_is(first, theme="dark" if current_theme == "light" else "light")
                    await ready(first)

                await step("theme", first, change_theme)
                await expect_marker(first, theme="dark" if current_theme == "light" else "light", slot="evening")
                result["passed"] = True
            except Exception as exc:  # noqa: BLE001 - preserve every functional check result
                result["error_type"] = type(exc).__name__
                result["error"] = str(exc)[:1600]
            finally:
                for context in contexts:
                    try:
                        await context.close()
                    except Exception as exc:  # noqa: BLE001 - cleanup must preserve results
                        result.setdefault("cleanup_errors", []).append(type(exc).__name__)
                try:
                    await browser.close()
                except Exception as exc:  # noqa: BLE001 - cleanup must preserve results
                    result.setdefault("cleanup_errors", []).append(type(exc).__name__)
                if result.get("cleanup_errors"):
                    result["passed"] = False
                (args.output_dir / "navigation-check.json").write_text(
                    json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--briefing-date", required=True)
    parser.add_argument("--expect-navigation", required=True, choices=("links", "session"))
    parser.add_argument("--run-label", required=True)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--timeout", type=float, default=30)
    args = parser.parse_args()
    validate_url(args.base_url)
    date.fromisoformat(args.briefing_date)
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", args.run_label):
        parser.error("run-label requires 1..64 letters/digits/dot/underscore/hyphen")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("timeout must be finite and positive")
    if date.fromisoformat(args.briefing_date) == date.min:
        parser.error("briefing-date needs a preceding day for the calendar check")
    if args.output_dir.exists() and any(args.output_dir.iterdir()):
        parser.error("choose an empty output directory")
    result = asyncio.run(check(args))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
