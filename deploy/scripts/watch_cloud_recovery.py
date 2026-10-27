"""Bounded, read-only recovery watcher. No worker control or provider calls."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from progcons.recovery_monitor import RecoveryTracker, render_recovery


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cycle", type=int, required=True)
    parser.add_argument("--interval", type=int, default=15)
    parser.add_argument("--stall-minutes", type=int, default=10)
    parser.add_argument("--max-minutes", type=int, default=30)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--from-json", type=Path, help="Offline snapshot; implies --once")
    args = parser.parse_args()
    if args.cycle < 1 or args.interval < 5 or min(args.stall_minutes, args.max_minutes) < 1:
        parser.error("cycle >= 1, interval >= 5, minutes >= 1 이어야 합니다.")
    root = Path(__file__).resolve().parents[2]
    os.chdir(root)
    os.umask(0o077)
    target = root / "logs" / "recovery-watch" / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    target.mkdir(parents=True, mode=0o700)
    factory = None
    timezone = "Asia/Seoul"
    final = {"status": "STARTING", "cycle_id": args.cycle}

    def save(name, value):
        temporary = target / (name + ".tmp")
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        temporary.replace(target / name)

    try:
        if args.from_json:
            snapshot = json.loads(args.from_json.read_text(encoding="utf-8"))
            get_snapshot = lambda: snapshot
        else:
            from dotenv import load_dotenv
            credentials = root / ".env.worker"
            if not credentials.is_file() or credentials.stat().st_mode & 0o077:
                raise ValueError(".env.worker 파일과 권한 600을 확인하세요.")
            os.environ["PROGCONS_PROJECT_ROOT"] = str(root)
            load_dotenv(credentials, override=True)
            from progcons.config import Settings
            from progcons.db import build_session_factory
            from progcons.pipeline_status import pipeline_snapshot
            settings = Settings()
            timezone = settings.feed_timezone
            factory = build_session_factory(settings.database_url, create_schema=False)
            get_snapshot = lambda: pipeline_snapshot(settings, factory)
        tracker = RecoveryTracker(args.cycle, stall_seconds=args.stall_minutes * 60,
                                  max_seconds=args.max_minutes * 60)
        print(f"보고서: {target / 'report.json'}", flush=True)
        while True:
            snapshot = get_snapshot()
            save("latest-snapshot.json", snapshot)
            final = tracker.observe(snapshot, time.monotonic())
            save("report.json", final)
            with (target / "progress.jsonl").open("a", encoding="utf-8") as log:
                log.write(json.dumps(final, ensure_ascii=False, default=str) + "\n")
            if sys.stdout.isatty() and not args.once and not args.from_json:
                print("\033[2J\033[H", end="")
            print(render_recovery(final, timezone), flush=True)
            print(f"보고서: {target / 'report.json'}", flush=True)
            if final["status"] != "RUNNING" or args.once or args.from_json:
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        final = {**final, "status": "MONITOR_INTERRUPTED"}
        save("report.json", final)
    except Exception as exc:  # noqa: BLE001 - persist a safe monitor failure, never infer success
        # Do not print exception text: a connection error may contain credentials.
        final = {**final, "status": "MONITOR_ERROR", "error_type": type(exc).__name__}
        save("report.json", final)
        print(f"모니터 조회 실패 ({type(exc).__name__}). 완료로 판정하지 않습니다.", flush=True)
    finally:
        if factory is not None:
            factory.kw["bind"].dispose()
        print(f"결과: {final['status']} | 보고서: {target / 'report.json'}", flush=True)
    return {"ANALYSIS_COMPLETE": 0, "RUNNING": 0, "FAILED": 2,
            "STALLED": 3, "OBSERVATION_LIMIT": 4, "MONITOR_INTERRUPTED": 130}.get(final["status"], 1)


if __name__ == "__main__":
    raise SystemExit(main())
