#!/usr/bin/env python3
"""Requeue only failed jobs whose retained response proves an output token limit."""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'diagnostics'))
from batchcheck.common import Report, error_details, load_environment, readonly_state, write_json


def recover(settings, factory, report, *, apply=False):
    from sqlalchemy import select

    from progcons.db import advisory_lock, session_scope
    from progcons.llm_state import RouterState
    from progcons.models import AnalysisJob
    from progcons.output_recovery import output_limit_response
    from progcons.scheduler import _schedule_lock

    eligible = {}
    with readonly_state(settings.llm_state_file) as db:
        for row in db.execute("SELECT key,status,error,result FROM llm_requests WHERE status='failed' "
                              "AND error IN ('invalid_saved_output','max_output_tokens')"):
            if output_limit_response(dict(row)):
                eligible[row['key']] = row['error']
    before = []
    with _schedule_lock(factory) as schedule, advisory_lock(factory, 'progcons-category-manager') as manager:
        if not schedule or not manager:
            raise RuntimeError('active_worker_lock_recovery_refused')
        with session_scope(factory) as session:
            jobs = []
            for job in session.scalars(select(AnalysisJob).where(AnalysisJob.status == 'failed').with_for_update()):
                match = re.fullmatch(r'BatchFailed: (?:Luna Batch 실패: )?([a-f0-9]{64}) '
                                     r'\((?:invalid_saved_output|max_output_tokens)\)', job.error or '')
                if match is None or match[1] not in eligible:
                    continue
                jobs.append(job)
                before.append({'id': job.id, 'topic_id': job.topic_id, 'release_id': job.release_id,
                               'status': job.status, 'attempts': job.attempts, 'error': job.error,
                               'request_key': match[1], 'verified_reason': 'max_output_tokens'})
            write_json(report.path / 'jobs-before.json', before)
            if apply and jobs:
                state = RouterState(settings)
                # Record wake-up intent first; successful analyses and request rows stay intact.
                state.set('batch_resume_releases', sorted(set(state.get('batch_resume_releases', []))
                                                        | {job.release_id for job in jobs}))
                for job in jobs:
                    job.status, job.error, job.worker_id = 'queued', None, None
                    job.started_at = job.finished_at = None
    return {'applied': apply, 'eligible_jobs': before, 'requeued': len(before) if apply else 0,
            'provider_calls': 0, 'successful_results': 'preserved', 'request_rows': 'preserved'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    from check_scheduler_exclusive import main as ensure_idle
    from install_provider_patch import ensure_paused
    ensure_paused()
    ensure_idle()
    settings = load_environment(root, require_openai=False)
    from progcons.db import build_session_factory
    factory = build_session_factory(settings.database_url, create_schema=False)
    report = Report(root, 'recover-output-failures')
    try:
        result = recover(settings, factory, report, apply=args.apply)
        report.save('PASS', **result)
        report.event('recovery_finished', **result, report=str(report.path / 'report.json'))
    except Exception as exc:  # noqa: BLE001 - retain safe diagnostic metadata and leave workers stopped
        report.save('FAIL', error=error_details(exc))
        return 1
    finally:
        factory.kw['bind'].dispose()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
