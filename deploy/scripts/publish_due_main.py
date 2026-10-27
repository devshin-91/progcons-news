#!/usr/bin/env python3
"""Publish only already-ready main-edition results; never call inference or resume analysis."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'diagnostics'))
from batchcheck.common import Report, error_details, load_environment, write_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    report, factory = Report(root, 'publish-due-main'), None
    try:
        from check_scheduler_exclusive import main as ensure_idle
        from install_provider_patch import ensure_paused
        ensure_paused()
        ensure_idle()
        settings = load_environment(root, require_openai=False)
        from sqlalchemy import select

        from progcons.db import build_session_factory, session_scope
        from progcons.models import MainEditionSnapshot
        from progcons.scheduler import _scheduled_main_publication
        factory = build_session_factory(settings.database_url, create_schema=False)
        with session_scope(factory) as session:
            before = [{'id': s.id, 'scheduled_at': s.scheduled_at.isoformat(),
                       'updated_at': s.updated_at.isoformat(), 'rows_json': s.rows_json,
                       'summary': s.summary, 'partial': s.partial, 'cycle_id': s.cycle_id}
                      for s in session.scalars(select(MainEditionSnapshot))]
        write_json(report.path / 'snapshots-before.json', before)
        result = _scheduled_main_publication(settings, factory) if args.apply else {'mode': 'plan'}
        report.save('PASS', applied=args.apply, provider_inference_calls=0, result=result)
        report.event('ready_publication_finished', applied=args.apply, result=result,
                     report=str(report.path / 'report.json'))
    except Exception as exc:  # noqa: BLE001 - persist safe metadata without credentials
        report.save('FAIL', error=error_details(exc))
        report.event('ready_publication_failed', error=error_details(exc))
        return 1
    finally:
        if factory:
            factory.kw['bind'].dispose()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
