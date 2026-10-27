"""Finite recovery of selected jobs from saved responses, with all HTTP blocked."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import time
import uuid
from collections import Counter
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import select, update

from .db import session_scope
from .models import (
    AnalysisJob,
    CategoryAgentRun,
    TopicAnalysisArtifact,
    TopicPublication,
)


def inspect(settings, factory, cycle_ids):
    from .completion_policy import enabled
    from .recovery_mode import current
    chosen = sorted(set(cycle_ids))
    mode = current(settings)
    if not chosen or any(type(c) is not int or c < 1 for c in chosen):
        raise ValueError('explicit_positive_cycles_required')
    if (not mode or not mode.get('enabled') or mode.get('unknown')
            or not set(chosen).issubset(mode.get('cycle_ids', []))):
        raise ValueError('verified_recovery_only_scope_required')
    if not enabled(settings) or not settings.analysis_frozen_inputs_enabled or not settings.analysis_dispatch_cutoff_enabled:
        raise ValueError('completion_router_and_frozen_inputs_required')
    releases = set()
    with session_scope(factory) as db:
        for agent in db.scalars(select(CategoryAgentRun).where(CategoryAgentRun.cycle_id.in_(chosen))):
            report = json.loads(agent.report_json or '{}')
            rid = report.get('release_id') or (report.get('publishing') or {}).get('release_id')
            if type(rid) is int:
                releases.add(rid)
        if not releases or not releases.issubset(mode.get('release_ids', [])):
            raise ValueError('selected_release_ownership_unverified')
        # A release cannot also belong to an unselected cycle.
        for agent in db.scalars(select(CategoryAgentRun).where(CategoryAgentRun.cycle_id.not_in(chosen))):
            report = json.loads(agent.report_json or '{}')
            rid = report.get('release_id') or (report.get('publishing') or {}).get('release_id')
            if rid in releases:
                raise ValueError('release_has_other_cycle_owner')
        jobs = [{k: getattr(job, k) for k in ('id', 'release_id', 'topic_id', 'input_hash', 'status', 'error', 'attempts')}
            for job in db.scalars(select(AnalysisJob).where(AnalysisJob.release_id.in_(releases)).order_by(AnalysisJob.id))]
        publications = list(db.execute(select(TopicPublication.id, TopicAnalysisArtifact.status).join(
            TopicAnalysisArtifact, TopicAnalysisArtifact.id == TopicPublication.artifact_id).where(
            TopicPublication.release_id.in_(releases))))
    return {'cycles': chosen, 'release_ids': sorted(releases), 'counts': dict(Counter(j['status'] for j in jobs)),
        'published': len(publications), 'publication_states': dict(Counter(r.status for r in publications)), 'jobs': jobs}


def paid_attempts(settings):
    source = Path(settings.llm_state_file).resolve()
    with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True) as db:
        return db.execute('SELECT count(*) FROM llm_paid_attempts').fetchone()[0]


@contextmanager
def stopped_owner(root, settings, factory):
    import fcntl

    from .db import advisory_lock
    from .pipeline_control import helper, operation_lock, service_state
    from .scheduler import _schedule_lock
    with ExitStack() as stack:
        stack.enter_context(operation_lock(root))
        if service_state()['state'] not in {'inactive', 'failed'}:
            raise ValueError('stopped_scheduler_required_no_changes')
        if not stack.enter_context(advisory_lock(factory, 'progcons-category-manager')):
            raise ValueError('manager_owner_busy_no_changes')
        if not stack.enter_context(_schedule_lock(factory)):
            raise ValueError('analysis_owner_busy_no_changes')
        for suffix in ('.worker.lock', '.paid-worker.lock'):
            fd = os.open(Path(settings.llm_state_file).with_suffix(suffix), os.O_CREAT | os.O_RDWR, 0o600)
            stack.callback(os.close, fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError('inference_owner_busy_no_changes') from None
        inspector = helper(root, 'pause_cloud_workers')
        if any(inspector.alive(r) and r['job'] != 'monitor_cloud_pipeline'
                for r in inspector.local_workers(root).values()):
            raise ValueError('local_worker_alive_no_changes')
        yield


@contextmanager
def no_http():
    """Process-local guard, including SDK retries, catalogs and remote Batch polling."""
    stats = {'http_attempts_blocked': 0}
    def blocked(*args, **kwargs):
        stats['http_attempts_blocked'] += 1
        from .llm_state import FreeBudgetDeferred
        raise FreeBudgetDeferred('http_blocked_cached_recovery_v43')
    async def async_blocked(*args, **kwargs):
        return blocked(*args, **kwargs)
    with patch('httpx.Client.send', blocked), patch('httpx.AsyncClient.send', async_blocked):
        yield stats


def safe_reason(exc):
    return str(exc) if isinstance(exc, ValueError) and re.fullmatch('[a-z0-9_]{1,120}', str(exc)) else type(exc).__name__


def one(settings, factory, original, worker, deadline):
    from . import frozen_inputs
    from .publishing import run_release_jobs
    with session_scope(factory) as db:
        job = db.get(AnalysisJob, original['id'])
        if not job or any(getattr(job, k) != original[k] for k in ('release_id', 'topic_id', 'input_hash', 'status', 'error')):
            return {'status': 'held_job_changed'}
        if job.status not in {'queued', 'waiting_batch'}:
            return {'status': 'preserved_' + job.status}
        inputs = frozen_inputs.load(settings, job.input_hash)
        if inputs is None or inputs[0].id != job.topic_id:
            return {'status': 'held_retained_input_unavailable'}
        changed = db.execute(update(AnalysisJob).where(AnalysisJob.id == job.id,
            AnalysisJob.status == original['status'], AnalysisJob.input_hash == original['input_hash'],
            AnalysisJob.error == original['error']).values(status='queued', error=None,
                worker_id=None, started_at=None, finished_at=None))
        if changed.rowcount != 1:
            return {'status': 'held_job_changed'}
    try:
        report = run_release_jobs(factory, settings, original['release_id'], worker_id=worker,
            job_id=original['id'], cached_only=True, generate_overviews=False, deadline=deadline)
    finally:
        # Ctrl+C or a process-level exception must not leave our claim running.
        # READY, artifacts, partial publications and completed responses are never reverted.
        with session_scope(factory) as db:
            db.execute(update(AnalysisJob).where(AnalysisJob.id == original['id'],
                AnalysisJob.status == 'running', AnalysisJob.worker_id == worker,
                AnalysisJob.input_hash == original['input_hash']).values(status=original['status'],
                    error=original['error'], worker_id=None, started_at=None, finished_at=None))
            db.execute(update(AnalysisJob).where(AnalysisJob.id == original['id'],
                AnalysisJob.status == 'queued', AnalysisJob.worker_id.is_(None), AnalysisJob.error.is_(None),
                AnalysisJob.attempts == original['attempts'], AnalysisJob.input_hash == original['input_hash']).values(
                    status=original['status'], error=original['error']))
    with session_scope(factory) as db:
        job = db.get(AnalysisJob, original['id'])
        pending = (job.error or '').removeprefix('batch_pending:').removeprefix('cached_response_missing:')
        return {'status': job.status, 'pending_key': pending if re.fullmatch('[a-f0-9]{64}', pending) else None,
            'hold_reason': 'cached_response_missing' if (job.error or '').startswith('cached_response_missing:') else None,
            'ready': report['ready'], 'excluded': report['excluded'],
            'error_types': [v.split(':', 1)[0] for v in report['errors'].values()]}


def save_report(root, report):
    directory = root/'logs/cached-recovery-v43'/datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')
    directory.mkdir(mode=0o700, parents=True)
    path = directory/'result.json'
    report['report_file'] = str(path)
    fd, name = tempfile.mkstemp(dir=directory)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
        os.chmod(name, 0o600)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def run(root, settings, factory, cycle_ids, *, apply=False, max_jobs=100, seconds=300):
    if apply and os.geteuid() == 0:
        raise ValueError('run_as_ubuntu_without_sudo')
    if not 1 <= max_jobs <= 100 or not 1 <= seconds <= 900:
        raise ValueError('cached_recovery_bounds_invalid')
    before = inspect(settings, factory, cycle_ids)
    pending = [j for j in before['jobs'] if j['status'] in {'queued', 'waiting_batch'}]
    result = {'version': 43, 'status': 'plan', 'cached_only': True, 'cycle_ids': before['cycles'],
        'release_ids': before['release_ids'], 'before': {k: v for k, v in before.items() if k != 'jobs'},
        'eligible_jobs': len(pending), 'maximum_jobs': max_jobs, 'maximum_seconds': seconds,
        'scheduler_started': False, 'paid_recovery_renewed': False, 'inputs_refreshed': False,
        'new_model_calls': 0, 'http_attempts_blocked': 0, 'results': []}
    if not apply:
        return result
    with stopped_owner(root, settings, factory):
        verified = inspect(settings, factory, cycle_ids)
        if verified != before:
            raise ValueError('selected_state_changed_no_changes')
        if any(j['status'] == 'running' for j in before['jobs']):
            raise ValueError('selected_running_claim_requires_review')
        start_paid = paid_attempts(settings)
        deadline = time.monotonic() + seconds
        worker = 'cached-v43-' + uuid.uuid4().hex
        interrupted = False
        with no_http() as network:
            try:
                for job in pending[:max_jobs]:
                    if time.monotonic() >= deadline or network['http_attempts_blocked']:
                        break
                    try:
                        value = one(settings, factory, job, worker, deadline)
                    except Exception as exc:  # noqa: BLE001 - retain other independent jobs, sanitize errors
                        value = {'status': 'held_' + safe_reason(exc)}
                    item = {'job_id': job['id'], 'topic_id': job['topic_id'], 'release_id': job['release_id'], **value}
                    result['results'].append(item)
                    from .analysis_live import append
                    append(settings, 'cached_recovery_status', job_id=job['id'], topic_id=job['topic_id'],
                        release_id=job['release_id'], reason=value['status'], stage='checked_jobs',
                        completed=len(result['results']), total=len(pending))
                    from .admin_status import update_admin_status
                    update_admin_status(settings, factory)
                    print(json.dumps({'event': 'cached_recovery_v43', **item}, ensure_ascii=False), flush=True)
                from .editorial_queue import resume_editorial_tasks
                result['editorial'] = {}
                for cid in before['cycles']:
                    if time.monotonic() >= deadline or network['http_attempts_blocked']:
                        break
                    result['editorial'][str(cid)] = resume_editorial_tasks(settings, factory,
                        cycle_id=cid, cached_only=True, manager_owned=True)
            except KeyboardInterrupt:
                interrupted = True
            finally:
                result['http_attempts_blocked'] = network['http_attempts_blocked']
        result['paid_attempts_added'] = paid_attempts(settings) - start_paid
        after = inspect(settings, factory, cycle_ids)
        result['after'] = {k: v for k, v in after.items() if k != 'jobs'}
        result['ready_delta'] = after['counts'].get('ready', 0) - before['counts'].get('ready', 0)
        result['published_delta'] = after['published'] - before['published']
        result['jobs_attempted'] = len(result['results'])
        result['status'] = ('interrupted' if interrupted else 'network_guard_held' if network['http_attempts_blocked']
            else 'ledger_changed_review' if result['paid_attempts_added'] else
            'cached_pass_completed')
        from .admin_status import update_admin_status
        from .analysis_live import snapshot
        result['admin_snapshot'] = update_admin_status(settings, factory)
        snapshot(settings, factory)
        save_report(Path(root), result)
    return result
