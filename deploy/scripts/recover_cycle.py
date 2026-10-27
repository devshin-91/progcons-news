#!/usr/bin/env python3
"""Preview/apply recovery of one existing Manager cycle; no remote API calls."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'diagnostics'))
from batchcheck.common import Report, error_details, load_environment


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cycle', type=int, required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    if args.cycle < 1:
        parser.error('--cycle must be positive')
    from check_scheduler_exclusive import main as ensure_idle
    from install_provider_patch import ensure_paused
    ensure_paused()
    ensure_idle()
    root = Path(__file__).resolve().parents[2]
    settings = load_environment(root, require_openai=False)
    from progcons.cycle_recovery import recover_cycle
    from progcons.db import build_session_factory
    factory = build_session_factory(settings.database_url, create_schema=False)
    report = Report(root, f'recover-cycle-{args.cycle}')
    try:
        result = recover_cycle(settings, factory, args.cycle, apply=args.apply)
        report.save('PASS', **result)
        report.event('cycle_recovery_finished', **result, report=str(report.path/'report.json'))
    except Exception as exc:  # noqa: BLE001 - stop with a redacted diagnostic and keep workers paused
        report.save('FAIL', error=error_details(exc))
        report.event('cycle_recovery_failed', report=str(report.path/'report.json'))
        return 1
    finally:
        factory.kw['bind'].dispose()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
