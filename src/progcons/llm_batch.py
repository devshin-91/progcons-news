"""Restart-safe Luna Batch submission/harvesting and optional paid emergency backups."""
from __future__ import annotations

import json
import os
import time
import uuid
from datetime import UTC, datetime

from .llm_state import RouterState, error_identity
from .paid_llm_backup import (
    PaidBackupWorker,
    availability_error,
    configured,
    outage_active,
    unavailable,
)
from .runtime_logs import log_runtime_event
from .usage_audit import _append_lock, write_usage

REFUSALS = {'refusal', 'policy_blocked', 'content_filter', 'content_policy_violation',
            'safety', 'prohibited_content'}

TERMINAL = {'completed', 'failed', 'expired', 'cancelled'}


def _field(value, key, default=None):
    return value.get(key, default) if isinstance(value, dict) else getattr(value, key, default)


class LunaBatchWorker:
    def __init__(self, settings, *, client=None):
        self.settings = settings
        self.state = RouterState(settings)
        self._owns_client = client is None
        if client is None:
            from openai import OpenAI
            client = OpenAI(api_key=settings.openai_api_key,
                            timeout=settings.openai_request_timeout_seconds, max_retries=0)
        self.client = client

    def close(self):
        if self._owns_client:
            self.client.close()

    def pump(self, *, include_paid_backup=True):
        """Run one tick: OpenAI uses Batch; emergency backups use direct paid APIs."""
        lockpath = self.state.path.with_suffix('.worker.lock')
        fd = os.open(lockpath, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            with _append_lock(fd):
                return self._pump_locked(include_paid_backup=include_paid_backup)
        finally:
            os.close(fd)

    def _pump_locked(self, *, include_paid_backup=True):
        report = {'submitted': 0, 'completed': 0, 'failed': 0, 'errors': []}
        from .fresh_policy import read as fresh_state
        from .fresh_policy import request_filter
        fresh = fresh_state(self.settings, self.state)
        suffix, scope_args = request_filter(fresh)
        with self.state.db() as db:
            # A free caller killed before enqueueing leaves a leased request.
            # Retry the free route first; a crash does not prove free exhaustion.
            db.execute("UPDATE llm_requests SET status='free_retry',updated=? "
                       "WHERE status='free_running' AND lease<?"+suffix, (time.time(), time.time(), *scope_args))
        with self.state.db() as db:
            groups = [dict(r) for r in db.execute(
                "SELECT * FROM llm_batches WHERE status NOT IN ('completed','failed','expired','cancelled')")]
        if fresh:
            with self.state.db() as db:
                groups = [group for group in groups if db.execute(
                    'SELECT 1 FROM llm_requests WHERE group_id=?'+suffix+' LIMIT 1',
                    (group['id'], *scope_args)).fetchone()]
        for group in groups:
            try:
                if not group['batch_id']:
                    if time.time() - group['updated'] < self.settings.llm_batch_poll_seconds:
                        continue
                    # A process may have died AFTER create succeeded remotely.
                    # Never blindly resubmit an ambiguous paid request.
                    self._reconcile(group)
                    continue
                overdue = time.time() - (group['submitted_at'] or group['updated']) >= self.settings.llm_batch_max_wait_seconds
                if time.time() - group['updated'] < self.settings.llm_batch_poll_seconds:
                    continue
                batch = self.client.batches.retrieve(group['batch_id'])
                status = _field(batch, 'status')
                counts = _field(batch, 'request_counts', {}) or {}
                progress = {'status': status, 'batch_id': group['batch_id'],
                            'created_at': _field(batch, 'created_at'),
                            'expires_at': _field(batch, 'expires_at'),
                            **{k: _field(counts, k) for k in ('total', 'completed', 'failed')}}
                self.state.set('batch_progress:' + group['id'], {**progress, 'polled_at': time.time()})
                self.state.event('batch_polled', group_id=group['id'], **progress)
                if status in TERMINAL:
                    counts = self._harvest(group, batch)
                    report['completed'] += counts['completed']
                    report['failed'] += counts['failed']
                elif overdue and status != 'cancelling':
                    # Cancellation is asynchronous. Never run another paid provider
                    # until terminal evidence and all partial outputs are harvested.
                    self.client.batches.cancel(group['batch_id'])
                    self.state.set('batch_wait_limit:' + group['id'], True)
                    self.state.event('batch_wait_limit_cancel_requested', group_id=group['id'],
                                     batch_id=group['batch_id'], reason='batch_wait_limit')
                with self.state.db() as db:
                    db.execute('UPDATE llm_batches SET status=?,updated=?,error=NULL WHERE id=?',
                               (status, time.time(), group['id']))
            except Exception as exc:  # noqa: BLE001 - preserve recoverable external submission state
                if availability_error(None, getattr(exc, 'status_code', None)):
                    unavailable(self.state, self.settings)
                # Deliberately record type only: provider error bodies can echo prompts.
                report['errors'].append({'group': group['id'], 'type': type(exc).__name__})
                status_code = getattr(exc, 'status_code', None)
                code = type(exc).__name__ + (f':HTTP_{status_code}' if status_code else '')
                self.state.event('batch_poll_error', group_id=group['id'], batch_id=group['batch_id'],
                                 **error_identity(exc))
                with self.state.db() as db:
                    db.execute('UPDATE llm_batches SET error=?,updated=? WHERE id=?',
                               (code, time.time(), group['id']))
        with self.state.db() as db:
            cutoff = time.time() - self.settings.llm_queued_input_retention_hours * 3600
            db.execute("UPDATE llm_requests SET status='failed',error='queued_input_expired',options=NULL,updated=? "
                       "WHERE status='queued' AND created<?"+suffix, (time.time(), cutoff, *scope_args))
        with self.state.db() as db:
            queued = [dict(r) for r in db.execute(
                "SELECT * FROM llm_requests WHERE status='queued' ORDER BY created")]
        # Filter before LIMIT so held historical requests cannot starve this cycle.
        from .dispatch_policy import DispatchPolicy
        policy = DispatchPolicy(self.settings, self.state)
        queued = policy.select(queued)
        from .model_routing_policy import effective as routing_policy
        direct_policy = routing_policy(self.settings)
        if direct_policy or fresh and fresh.get('phase') != 'promoted':
            for row in queued:
                self.state.backup(row['key'], 'explicit_luna_direct_policy' if direct_policy else 'fresh_canary_direct_backup')
            queued = []
        retained = []
        for row in queued:
            excluded = self.state.model_excluded('openai', 'gpt-6-luna')
            overdue = time.time() - (row['queued_at'] or row['created']) >= self.settings.llm_batch_max_wait_seconds
            if excluded or overdue:
                if configured(self.settings):
                    self.state.backup(row['key'], 'luna_model_excluded' if excluded else 'batch_queue_wait_limit')
                else:
                    self.state.fail(row['key'], 'luna_model_excluded' if excluded else 'batch_wait_limit')
            else:
                retained.append(row)
        queued = retained[:self.settings.llm_batch_size]
        if queued and configured(self.settings) and outage_active(self.state, self.settings):
            for row in queued:
                self.state.backup(row['key'], 'luna_outage_circuit_open')
            queued = []
        queued = policy.select(queued)
        if queued:
            group_id = uuid.uuid4().hex
            with self.state.db() as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('INSERT INTO llm_batches (id,status,updated,submitted_at) VALUES (?,\'submitting\',?,?)',
                           (group_id, time.time(), time.time()))
                db.executemany("UPDATE llm_requests SET status='submitted',group_id=?,updated=? WHERE key=?",
                               [(group_id, time.time(), row['key']) for row in queued])
            rows = []
            for row in queued:
                options = json.loads(row['options'])
                if options.get('model') != 'gpt-6-luna' or options.get('tools'):
                    self.state.fail(row['key'], 'invalid_batch_options')
                    continue
                rows.append({'custom_id': row['key'], 'method': 'POST',
                             'url': '/v1/responses', 'body': options})
            if not rows:
                with self.state.db() as db:
                    db.execute("UPDATE llm_batches SET status='failed',error='invalid_batch_options' WHERE id=?", (group_id,))
            if rows:
                create_started = False
                try:
                    content = ('\n'.join(json.dumps(r, ensure_ascii=False) for r in rows) + '\n').encode()
                    upload = self.client.files.create(file=('luna-batch.jsonl', content, 'application/jsonl'),
                                                      purpose='batch')
                    with self.state.db() as db:
                        db.execute('UPDATE llm_batches SET file_id=? WHERE id=?',
                                   (_field(upload, 'id'), group_id))
                    # Uploading a file can cross grace; it is not permission to create inference.
                    if len(policy.select(queued)) != len(queued):
                        from .dispatch_policy import DispatchDeferred
                        raise DispatchDeferred(group_id)
                    create_started = True
                    batch = self.client.batches.create(input_file_id=_field(upload, 'id'),
                        endpoint='/v1/responses', completion_window='24h',
                        metadata={'progcons_group': group_id})
                    initial_status = _field(batch, 'status')
                    with self.state.db() as db:
                        # Even an immediately failed batch must pass through harvesting.
                        db.execute('UPDATE llm_batches SET batch_id=?,status=?,updated=? WHERE id=?',
                                   (_field(batch, 'id'), 'finalizing' if initial_status in TERMINAL else initial_status,
                                    0 if initial_status in TERMINAL else time.time(), group_id))
                    report['submitted'] = len(rows)
                    self.state.event('batch_submitted', group_id=group_id, batch_id=_field(batch, 'id'),
                                     status=initial_status, total=len(rows))
                except Exception as exc:  # noqa: BLE001 - preserve recoverable external submission state
                    code = type(exc).__name__
                    status = getattr(exc, 'status_code', None)
                    body = getattr(exc, 'body', {}) or {}
                    error = body.get('error', body) if isinstance(body, dict) else {}
                    provider_code = error.get('code') if isinstance(error, dict) else None
                    network = type(exc).__name__ in {'APIConnectionError', 'APITimeoutError', 'TimeoutError'}
                    available_failure = availability_error(provider_code, status) or network
                    if available_failure:
                        unavailable(self.state, self.settings)
                    rejected = create_started and status in {400, 401, 402, 403, 404, 422, 429}
                    with self.state.db() as db:
                        db.execute('UPDATE llm_batches SET status=?,error=?,updated=? WHERE id=?',
                                   ('failed' if rejected else 'submission_unknown' if create_started else 'upload_failed',
                                    code, time.time(), group_id))
                        if not create_started:
                            # Files upload cannot start inference; safe to retry upload.
                            db.execute("UPDATE llm_requests SET status='queued',group_id=NULL WHERE group_id=?",
                                       (group_id,))
                            db.execute("UPDATE llm_batches SET status='failed' WHERE id=?", (group_id,))
                    if rejected:
                        for row in queued:
                            self._fail_request(row['key'], provider_code or 'batch_create_http_' + str(status), status)
                    elif not create_started and available_failure and configured(self.settings):
                        # Files upload cannot launch inference: another provider is safe here.
                        for row in queued:
                            self.state.backup(row['key'], 'luna_upload_unavailable')
                    report['errors'].append({'group': group_id, 'type': code})
                    self.state.event('batch_submit_error', group_id=group_id, **error_identity(exc))
        if include_paid_backup and configured(self.settings):
            report['paid_backup'] = run_paid_backups(self.settings)
        # Clean only terminal payloads; queued work must survive past retention.
        cutoff = time.time() - self.settings.llm_result_retention_days * 86400
        with self.state.db() as db:
            # Keep completed results and terminal identities: deleting them replays
            # billable calls on a late resume. Only failed source inputs expire.
            db.execute("UPDATE llm_requests SET options=NULL WHERE status='failed' AND updated<?", (cutoff,))
        log_runtime_event('llm_batch_tick', **report)
        return report

    def _fail_request(self, key, code, status=None, *, terminal_batch=False):
        refused = str(code).lower() in REFUSALS
        if refused:
            self.state.exclude_model('openai', 'gpt-6-luna', code)
        wait_limit = code == 'batch_wait_limit'
        if configured(self.settings) and (availability_error(code, status) or refused or wait_limit):
            self.state.backup(key, code, terminal_batch=terminal_batch)
            if not refused and not wait_limit:
                unavailable(self.state, self.settings)
        else:
            self.state.fail(key, code)

    def _reconcile(self, group):
        page = self.client.batches.list(limit=100)
        # SDK cursor pagination prevents older outstanding submissions being missed.
        for _ in range(100):
            for batch in _field(page, 'data', []):
                if (_field(batch, 'metadata', {}) or {}).get('progcons_group') == group['id']:
                    with self.state.db() as db:
                        db.execute('UPDATE llm_batches SET batch_id=?,status=?,updated=? WHERE id=?',
                                   (_field(batch, 'id'), 'finalizing' if _field(batch, 'status') in TERMINAL else _field(batch, 'status'),
                                    0, group['id']))
                    return
            if not hasattr(page, 'has_next_page') or not page.has_next_page():
                break
            page = page.get_next_page()
        with self.state.db() as db:
            db.execute("UPDATE llm_batches SET status='submission_unknown',updated=? WHERE id=?",
                       (time.time(), group['id']))

    def _harvest(self, group, batch):
        counts = {'completed': 0, 'failed': 0}
        with self.state.db() as db:
            pending = {r['key'] for r in db.execute(
                "SELECT key FROM llm_requests WHERE group_id=? AND status='submitted'", (group['id'],))}
        # Partial outputs from expired/cancelled batches are valuable and billable.
        for name in ('output_file_id', 'error_file_id'):
            file_id = _field(batch, name)
            if not file_id:
                continue
            content = self.client.files.content(file_id)
            raw = _field(content, 'text', '')
            if callable(raw):
                raw = raw()
            for line in raw.splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                key = row.get('custom_id')
                if key not in pending:
                    continue
                pending.remove(key)
                response = row.get('response') or {}
                body = response.get('body') or {}
                ok = response.get('status_code') == 200 and not row.get('error')
                original = self.state.request(key)
                original_options = json.loads(original['options']) if original and original['options'] else {}
                schema_name = ((original_options.get('text') or {}).get('format') or {}).get('name', 'structured')
                if ok:
                    from pydantic import RootModel

                    from .gpt_client import StructuredResponseError, _response_result
                    from .paid_llm_backup import validate_result
                    try:
                        # Parse Responses output/refusal/incomplete, then enforce the
                        # exact original schema and comment IDs before committing.
                        parsed = _response_result(body, RootModel[dict], {})
                        normalized = {**body, 'output_text': json.dumps(parsed.root)}
                        validate_result(normalized, original_options)
                    except (StructuredResponseError, ValueError, KeyError, TypeError) as exc:
                        ok = False
                        code = getattr(exc, 'reason', 'invalid_saved_output')
                        if code in REFUSALS:
                            self._fail_request(key, code, terminal_batch=True)
                        else:
                            self.state.reject_output(key, body, code)
                        counts['failed'] += 1
                    except Exception as exc:
                        from jsonschema import ValidationError
                        if not isinstance(exc, ValidationError):
                            raise
                        ok = False
                        self.state.reject_output(key, body, 'invalid_saved_output')
                        counts['failed'] += 1
                    else:
                        if self.state.result(key, body):
                            counts['completed'] += 1
                else:
                    code = (row.get('error') or body.get('error') or {}).get('code', 'batch_request_failed')
                    self._fail_request(key, code, response.get('status_code'), terminal_batch=True)
                    counts['failed'] += 1
                usage = body.get('usage') or {}
                write_usage(self.settings, {'api_called': True, 'call_id': 'batch:' + key,
                    'model': 'gpt-6-luna', 'provider': 'openai', 'billing_mode': 'batch',
                    'batch_id': group['batch_id'], 'response_id': body.get('id'),
                    'schema': schema_name,
                    'finished_at': datetime.now(UTC).isoformat(), 'reasoning_effort': 'none',
                    'usage': {'input': usage.get('input_tokens'), 'output': usage.get('output_tokens'),
                              'total': usage.get('total_tokens'),
                              'reasoning': (usage.get('output_tokens_details') or {}).get('reasoning_tokens'),
                              'cached_input': (usage.get('input_tokens_details') or {}).get('cached_tokens')}}, success=ok)
        for key in pending:
            errors = _field(_field(batch, 'errors', {}), 'data', []) or []
            code = _field(errors[0], 'code') if errors else None
            if not code and self.state.get('batch_wait_limit:' + group['id']):
                code = 'batch_wait_limit'
            self._fail_request(key, code or 'batch_' + _field(batch, 'status', 'missing_output'), terminal_batch=True)
            counts['failed'] += 1
        return counts


def tick(settings, *, include_paid_backup=True):
    worker = LunaBatchWorker(settings)
    try:
        return worker.pump(include_paid_backup=include_paid_backup)
    finally:
        worker.close()


def run_paid_backups(settings):
    """Serialize emergency inference separately from remote Batch polling."""
    if not configured(settings):
        return {'status': 'disabled'}
    state = RouterState(settings)
    fd = os.open(state.path.with_suffix('.paid-worker.lock'), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        with _append_lock(fd):
            backup = PaidBackupWorker(settings)
            try:
                return backup.pump()
            finally:
                backup.close()
    finally:
        os.close(fd)


def run_batch_cycle(settings, factory, *, progress=None, resume=True, prefetch=False, lightweight=False):
    """One common submit/harvest/resume/status path for scheduler and CLI timer."""
    from .admin_status import update_admin_status
    from .scheduler import _schedule_lock

    report = {}
    try:
        report.update(tick(settings, include_paid_backup=False) if lightweight else tick(settings))
        if resume:
            with _schedule_lock(factory) as acquired:
                report['resume_status'] = 'processed' if acquired else 'busy'
                report['prefetch'] = prefetch
                callbacks = {'progress': progress} if progress is not None else {}
                report['resumed'] = resume_waiting_releases(settings, factory, prefetch=prefetch, **callbacks) if acquired else []
                report['research'] = resume_waiting_research(settings, factory, **callbacks) if acquired else None
            if report.get('resume_status') == 'processed':
                from .editorial_queue import (
                    continue_published_editing,
                    resume_editorial_tasks,
                )
                ready_releases = {r['release_id'] for r in report.get('resumed', []) if r.get('ready')}
                report['editorial_refresh'] = continue_published_editing(settings, factory, ready_releases)
                report['editorial_resume'] = resume_editorial_tasks(settings, factory)
        return report
    finally:
        report['admin_snapshot'] = update_admin_status(settings, factory)


def run_analysis_recovery(settings, factory, *, progress=None):
    """Analysis continuation has its own scheduler job, independent of remote polling."""
    from .admin_status import update_admin_status
    from .scheduler import _schedule_lock

    report = {}
    try:
        with _schedule_lock(factory) as acquired:
            report['resume_status'] = 'processed' if acquired else 'busy'
            callbacks = {'progress': progress} if progress is not None else {}
            if acquired:
                from .output_budget import resume_failed_jobs
                report['token_requeued'] = resume_failed_jobs(settings, factory)
                from .comment_contract import resume_failed_jobs as resume_comment_jobs
                report['comment_requeued'] = resume_comment_jobs(settings, factory)
                report['resumed'] = resume_waiting_releases(settings, factory, **callbacks)
                report['research'] = resume_waiting_research(settings, factory, **callbacks)
        from .editorial_queue import continue_published_editing, resume_editorial_tasks
        ready_releases = {r['release_id'] for r in report.get('resumed', []) if r.get('ready')}
        report['editorial_refresh'] = continue_published_editing(settings, factory, ready_releases)
        report['editorial_resume'] = resume_editorial_tasks(settings, factory)
        return report
    finally:
        try:
            report['admin_snapshot'] = update_admin_status(settings, factory)
        finally:
            from .analysis_live import snapshot
            snapshot(settings, factory)


def resume_waiting_releases(settings, factory, *, progress=None, prefetch=False):
    """Resume ready dependencies, or explicitly fill independent requests behind an old wait."""
    from sqlalchemy import select, update

    from .db import session_scope
    from .models import AnalysisJob
    from .publishing import run_release_jobs
    state = RouterState(settings)
    from .dispatch_policy import DispatchPolicy
    policy = DispatchPolicy(settings, state, factory=factory)
    releases = set(state.get('batch_resume_releases', []))
    resumed_jobs = []
    with session_scope(factory) as session:
        jobs = list(session.scalars(select(AnalysisJob).where(AnalysisJob.status == 'waiting_batch')))
        for job in jobs:
            decision = policy.decision({'release_id': job.release_id})
            from .completion_policy import enabled
            replay = enabled(settings) and decision['reason'] == 'cycle_grace_expired'
            if not decision['allowed'] and not replay:
                continue
            key = (job.error or '').removeprefix('batch_pending:')
            from .resume_checkpoint import completed_frontier, resolved_request
            request = resolved_request(state, key)
            aggregate_complete = (request and request['status'] == 'free_retry' and completed_frontier(state, job))
            if request and ((not replay and (request['status'] in {'completed', 'failed', 'free_retry'} or prefetch))
                            or (replay and (request['status'] == 'completed' or aggregate_complete))):
                if enabled(settings):
                    from .resume_checkpoint import note, ready
                    admitted, reason = ready(settings, state, job, request)
                    if not admitted:
                        note(settings, state, job, reason)
                        continue
                releases.add(job.release_id)
                # Persist before the PostgreSQL transition: a crash or exhausted
                # resume budget must not strand queued work without a wake-up key.
                state.set('batch_resume_releases', sorted(releases))
                session.execute(update(AnalysisJob).where(AnalysisJob.id == job.id,
                    AnalysisJob.status == 'waiting_batch').values(status='queued', error=None,
                        worker_id=None, started_at=None, finished_at=None))
                resumed_jobs.append((key, job.release_id, job.topic_id, request['status']))
    for key, release_id, topic_id, status in resumed_jobs:
        state.event('analysis_resumed', key=key, release_id=release_id, topic_id=topic_id, status=status)
    deadline = time.monotonic() + settings.llm_batch_resume_seconds
    results = []
    cursor = state.get('batch_resume_cursor', 0)
    ordered = sorted(releases)
    ordered = [r for r in ordered if r > cursor] + [r for r in ordered if r <= cursor]
    ordered = sorted(ordered, key=lambda rid: policy.priority({'release_id': rid}))
    for release_id in ordered:
        decision = policy.decision({'release_id': release_id})
        from .completion_policy import enabled
        if not decision['allowed'] and not (enabled(settings) and decision['reason'] == 'cycle_grace_expired'):
            continue
        if time.monotonic() >= deadline:
            break
        if enabled(settings):
            from .completion_policy import focus_job
            with session_scope(factory) as session:
                focus = focus_job(list(session.scalars(select(AnalysisJob).where(
                    AnalysisJob.release_id == release_id))), state=state)
                runnable = focus is not None and focus.status == 'queued'
            if not runnable:
                # Preserve wake-up hints. Completed dependencies are handled
                # above on the next tick; an empty replay cannot advance work.
                continue
        state.set('batch_resume_cursor', release_id)
        release_deadline = min(deadline, time.monotonic() + 30) if getattr(settings, 'llm_latency_policy_enabled', False) else deadline
        results.append(run_release_jobs(factory, settings, release_id, deadline=release_deadline,
                                       progress=progress, generate_overviews=False))
        with session_scope(factory) as session:
            unfinished = session.scalar(select(AnalysisJob.id).where(
                AnalysisJob.release_id == release_id, AnalysisJob.status.in_({'queued', 'running'})).limit(1))
        if unfinished is None:
            releases.discard(release_id)
        state.set('batch_resume_releases', sorted(releases))
    return results


def resume_waiting_research(settings, factory, *, progress=None):
    from .operations_policy import current
    if current(settings):
        return {'status':'held','reason':'operations_research_disabled'}
    from .recovery_mode import current
    mode = current(settings)
    if mode and mode.get('enabled'):
        return {'status': 'held', 'reason': 'recovery_only_mode'}
    from sqlalchemy import select

    from .db import session_scope
    from .models import ResearchAnalysisJob
    from .research_worker import run_research_worker
    state = RouterState(settings)
    with session_scope(factory) as session:
        keys = [error.removeprefix('batch_pending:') for error in session.scalars(
            select(ResearchAnalysisJob.error).where(ResearchAnalysisJob.status == 'queued',
                ResearchAnalysisJob.error.like('batch_pending:%')))]
    if not any((state.request(k) or {}).get('status') in {'completed', 'failed', 'free_retry'} for k in keys):
        return None
    bounded = settings.model_copy(update={'research_max_runtime_minutes': 2})
    return run_research_worker(bounded, factory, progress=progress)
