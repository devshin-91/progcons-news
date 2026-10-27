"""Continuously observe a scheduled slot; never submit/resume/control workers."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-at", help="Target slot with timezone; default next configured slot")
    parser.add_argument("--publish-at", help="Publication slot with timezone")
    parser.add_argument("--interval", type=int, default=15)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if args.interval < 5:
        parser.error("--interval >= 5")
    root = Path(__file__).resolve().parents[2]
    os.chdir(root)
    os.umask(0o077)
    from dotenv import load_dotenv
    credentials = root / ".env.worker"
    if not credentials.is_file() or credentials.stat().st_mode & 0o077:
        raise SystemExit(".env.worker 파일과 권한 600을 확인하세요.")
    os.environ["PROGCONS_PROJECT_ROOT"] = str(root)
    load_dotenv(credentials, override=True)
    from apscheduler.triggers.cron import CronTrigger

    from progcons.config import Settings
    from progcons.db import build_session_factory
    from progcons.pipeline_status import pipeline_snapshot
    from progcons.schedule_display import attach_agent_progress, render_schedule
    from progcons.schedule_status import schedule_observation, schedule_status
    settings = Settings()
    schedule = schedule_status(settings)
    start = datetime.fromisoformat(args.start_at or schedule["next_cycle_at"])
    publication = datetime.fromisoformat(args.publish_at) if args.publish_at else (
        CronTrigger(hour="0,6,12,18", minute=0, timezone=settings.feed_timezone)
        .get_next_fire_time(None, start)) if schedule["fixed_schedule"] else None
    if start.tzinfo is None or (publication and publication.tzinfo is None):
        parser.error("대상 시각에는 시간대가 필요합니다.")
    if publication and publication <= start:
        parser.error("게시 시각은 시작 시각 이후여야 합니다.")
    factory = build_session_factory(settings.database_url, create_schema=False)
    directory = root / "logs/schedule-watch" / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    directory.mkdir(parents=True, mode=0o700)
    try:
        while True:
            try:
                snapshot = pipeline_snapshot(settings, factory)
                report = schedule_observation(snapshot, start, publication)
                report = attach_agent_progress(report, snapshot)
                temporary = directory / "report.tmp"
                temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
                temporary.replace(directory / "report.json")
                with (directory / "progress.jsonl").open("a", encoding="utf-8") as log:
                    log.write(json.dumps(report, ensure_ascii=False, default=str) + "\n")
                if sys.stdout.isatty() and not args.once:
                    print("\033[2J\033[H", end="")
                print(render_schedule(report, settings.feed_timezone))
                print(f"보고서 {directory / 'report.json'} | 조회 전용 · Ctrl+C는 모니터만 종료", flush=True)
            except Exception as exc:  # noqa: BLE001 - failed reads never become success or expose credentials
                failure = {"observed_at": datetime.now(UTC).isoformat(), "state": "MONITOR_ERROR",
                           "error_type": type(exc).__name__, "target_cycle_at": start.isoformat(),
                           "target_publication_at": publication.isoformat() if publication else None}
                (directory / "report.json").write_text(json.dumps(failure, ensure_ascii=False, indent=2), encoding="utf-8")
                print(f"조회 실패: {type(exc).__name__}. 다음 조회에서 재확인합니다.", flush=True)
                if args.once:
                    return 1
            if args.once:
                return 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 130
    finally:
        factory.kw["bind"].dispose()


if __name__ == "__main__":
    raise SystemExit(main())
