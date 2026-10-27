#!/usr/bin/env python3
"""Requeue interrupted/queued work only after all local workers are confirmed stopped."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'diagnostics'))
from batchcheck.common import Report, load_environment, write_json


def recover(settings, factory, report, *, apply=False):
    from sqlalchemy import select, update

    from progcons.db import advisory_lock, session_scope
    from progcons.llm_state import RouterState
    from progcons.models import AnalysisJob
    from progcons.scheduler import _schedule_lock

    with _schedule_lock(factory) as schedule, advisory_lock(factory, 'progcons-category-manager') as manager:
        if not schedule or not manager:
            raise RuntimeError('active_worker_lock_recovery_refused')
        with session_scope(factory) as session:
            jobs = list(session.scalars(select(AnalysisJob).where(
                AnalysisJob.status.in_({'running', 'queued'})).with_for_update()))
            before = [{'id': j.id, 'release_id': j.release_id, 'topic_id': j.topic_id,
                       'status': j.status, 'worker_id': j.worker_id, 'attempts': j.attempts,
                       'error': j.error} for j in jobs]
            write_json(report.path / 'jobs-before.json', before)
            if apply and jobs:
                state = RouterState(settings)
                # Wake-up intent precedes PG transitions; a crash cannot strand a queued job.
                releases = sorted(set(state.get('batch_resume_releases', [])) | {j.release_id for j in jobs})
                state.set('batch_resume_releases', releases)
                session.execute(update(AnalysisJob).where(
                    AnalysisJob.id.in_([j.id for j in jobs]), AnalysisJob.status == 'running').values(
                        status='queued', worker_id=None, started_at=None, finished_at=None, error=None))
        return {'applied': apply, 'running_requeued': sum(j['status']=='running' for j in before) if apply else 0,
                'queued_jobs': len(before), 'failed_jobs_retried': 0, 'provider_calls': 0}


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
    report = Report(root, 'recover-stopped-analysis')
    try:
        result = recover(settings, factory, report, apply=args.apply)
        report.save('PASS', **result)
        report.event('recovery_finished', **result, report=str(report.path / 'report.json'))
    finally:
        factory.kw['bind'].dispose()


if __name__ == '__main__':
    main()
