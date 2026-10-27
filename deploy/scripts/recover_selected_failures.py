#!/usr/bin/env python3
"""Preview/apply selected failed analysis jobs and their proven request failures."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'diagnostics'))
from batchcheck.common import Report, error_details, load_environment, write_json


def recover(settings, factory, report, *, request_keys, job_ids, apply=False):
    from progcons.db import advisory_lock, session_scope
    from progcons.llm_state import RouterState
    from progcons.models import AnalysisJob
    from progcons.request_recovery import fork_failed
    from progcons.scheduler import _schedule_lock
    from sqlalchemy import select

    if not request_keys or not job_ids:
        raise ValueError('both_request_keys_and_job_ids_are_required')
    state = RouterState(settings)
    with _schedule_lock(factory) as schedule, advisory_lock(factory, 'progcons-category-manager') as manager:
        if not schedule or not manager:
            raise RuntimeError('active_worker_lock_recovery_refused')
        with session_scope(factory) as session:
            jobs = list(session.scalars(select(AnalysisJob).where(AnalysisJob.id.in_(job_ids)).with_for_update()))
            if {j.id for j in jobs} != set(job_ids):
                raise ValueError('every_selected_job_must_exist_and_be_failed')
            matched = set()
            selected_links = set()
            for job in jobs:
                # v16 BatchFailed errors retain a key; older structured failures
                # require metadata linking this exact topic and release/cycle.
                embedded = set(re.findall(r'\b[a-f0-9]{64}\b', job.error or ''))
                for key in request_keys:
                    with state.db() as db:
                        meta = db.execute('SELECT context FROM llm_request_meta WHERE key=?', (key,)).fetchone()
                    context = json.loads(meta[0]) if meta else {}
                    linked = key in embedded or (context.get('topic_id') == job.topic_id and
                        context.get('release_id') == job.release_id)
                    with state.db() as db:
                        previous = db.execute('SELECT 1 FROM llm_recovery_jobs WHERE source_key=? AND job_id=?',
                                              (key, job.id)).fetchone()
                    linked = linked or previous is not None
                    if linked:
                        if job.status != 'failed' and not previous:
                            raise ValueError('selected_job_is_not_failed_or_previously_recovered')
                        matched.add(key)
                        selected_links.add((key, job.id, job.release_id))
                if not any(link[1] == job.id for link in selected_links):
                    raise ValueError('selected_job_has_no_verified_request_link')
            if matched != set(request_keys):
                raise ValueError('selected_request_has_no_verified_job_link')
            before = [{'id': j.id, 'release_id': j.release_id, 'topic_id': j.topic_id,
                       'status': j.status, 'attempts': j.attempts, 'error': j.error} for j in jobs]
            write_json(report.path / 'selected-jobs-before.json', before)
            plan = fork_failed(state, request_keys, apply=False)
            write_json(report.path / 'request-recovery-plan.json', plan)
            if apply:
                # SQLite fork first, then wake-up intent, then SQL job transition.
                # Repeating after a crash safely completes either remaining step.
                fork_failed(state, request_keys, apply=True)
                with state.db() as db:
                    db.executemany('INSERT OR IGNORE INTO llm_recovery_jobs VALUES (?,?,?)', sorted(selected_links))
                state.set('batch_resume_releases', sorted(set(state.get('batch_resume_releases', [])) |
                                                        {j.release_id for j in jobs}))
                for job in jobs:
                    if job.status != 'failed':
                        continue
                    job.status, job.error, job.worker_id = 'queued', None, None
                    job.started_at = job.finished_at = None
    return {'applied': apply, 'jobs': before, 'requests': plan, 'provider_calls': 0,
            'requeued': sum(j['status'] == 'failed' for j in before) if apply else 0, 'completed_results': 'preserved'}


def list_failures(settings, factory):
    from progcons.db import session_scope
    from progcons.llm_state import RouterState
    from progcons.models import AnalysisJob
    from progcons.request_recovery import RECOVERABLE
    from sqlalchemy import select
    state = RouterState(settings)
    with state.db() as db:
        rows = [dict(r) for r in db.execute("SELECT r.key,r.error,m.context FROM llm_requests r "
            "LEFT JOIN llm_request_meta m ON m.key=r.key WHERE r.status='failed'")]
    output = []
    with session_scope(factory) as session:
        for job in session.scalars(select(AnalysisJob).where(AnalysisJob.status == 'failed')):
            keys = set(re.findall(r'\b[a-f0-9]{64}\b', job.error or ''))
            for row in rows:
                context = json.loads(row['context'] or '{}')
                if row['error'] in RECOVERABLE and (row['key'] in keys or
                    (context.get('topic_id') == job.topic_id and context.get('release_id') == job.release_id)):
                    output.append({'job_id': job.id, 'release_id': job.release_id, 'topic_id': job.topic_id,
                                   'request_key': row['key'], 'reason': row['error']})
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--request-key', action='append', default=[])
    parser.add_argument('--job-id', type=int, action='append', default=[])
    parser.add_argument('--list', action='store_true', help='show candidate job/request pairs')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    from check_scheduler_exclusive import main as ensure_idle
    from install_provider_patch import ensure_paused
    ensure_paused()
    ensure_idle()
    root = Path(__file__).resolve().parents[2]
    settings = load_environment(root, require_openai=False)
    from progcons.db import build_session_factory
    factory = build_session_factory(settings.database_url, create_schema=False)
    report = Report(root, 'recover-selected-failures')
    try:
        if args.list:
            if args.apply or args.job_id or args.request_key:
                raise ValueError('list_cannot_be_combined_with_recovery_arguments')
            print(json.dumps(list_failures(settings, factory), ensure_ascii=False, indent=2))
            return 0
        result = recover(settings, factory, report, request_keys=args.request_key,
                         job_ids=args.job_id, apply=args.apply)
        report.save('PASS', **result)
        report.event('selected_recovery_finished', **result)
    except Exception as exc:  # noqa: BLE001 - stop and persist safe diagnostics
        report.save('FAIL', error=error_details(exc))
        return 1
    finally:
        factory.kw['bind'].dispose()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
