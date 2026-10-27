"""Run with the worker account/venv. Never expose worker state through the public API."""
import argparse
import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

root = Path(__file__).resolve().parents[2]
os.chdir(root)
os.environ['PROGCONS_PROJECT_ROOT'] = str(root)
credentials = root / '.env.worker'
if not credentials.is_file() or credentials.stat().st_mode & 0o077:
    raise SystemExit('.env.worker 파일과 권한 600을 확인하세요.')
load_dotenv(credentials, override=True)

from progcons.config import Settings
from progcons.db import build_session_factory
from progcons.pipeline_status import pipeline_snapshot, render_pipeline

parser = argparse.ArgumentParser(description='실시간 분석·Batch·오류 상태 (유료 호출 없음)')
parser.add_argument('--once', action='store_true')
parser.add_argument('--json', action='store_true')
parser.add_argument('--interval', type=int, default=30)
args = parser.parse_args()
if args.interval < 5:
    parser.error('--interval은 5초 이상이어야 합니다.')
settings = Settings()
factory = build_session_factory(settings.database_url, create_schema=False)
try:
    while True:
        try:
            report = pipeline_snapshot(settings, factory)
            if sys.stdout.isatty() and not args.once and not args.json:
                print('\033[2J\033[H', end='')
            print(json.dumps(report, ensure_ascii=False, indent=2, default=str) if args.json
                  else render_pipeline(report, settings.feed_timezone), flush=True)
        except Exception as exc:  # noqa: BLE001 - print a diagnosis and retain continuous monitoring
            from progcons.runtime_logs import RuntimeLog
            output = RuntimeLog(settings, 'manager')
            output.exception('pipeline_monitor_failed', exc)
            print('모니터 조회 실패: ' + type(exc).__name__ + ': ' + output._redact(str(exc)),
                  file=sys.stderr, flush=True)
            print('전체 traceback: ' + str(output.path), file=sys.stderr, flush=True)
            if args.once:
                raise SystemExit(1) from None
        if args.once:
            break
        time.sleep(args.interval)
except KeyboardInterrupt:
    pass
finally:
    factory.kw['bind'].dispose()
