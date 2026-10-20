"""Restart-safe Luna Batch submission/harvesting and optional paid emergency backups."""
from __future__ import annotations

import json
import os
import time
import uuid
from datetime import UTC, datetime

from .llm_state import RouterState
from .paid_llm_backup import (
    PaidBackupWorker,
    availability_error,
    configured,
    outage_active,
    unavailable,
)
from .runtime_logs import log_runtime_event
from .usage_audit import _append_lock, write_usage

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

    def pump(self):
        """Run one tick: OpenAI uses Batch; emergency backups use direct paid APIs."""
        lockpath = self.state.path.with_suffix('.worker.lock')
        fd = os.open(lockpath, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            with _append_lock(fd):
                return self._pump_locked()
        finally:
            os.close(fd)

    def _pump_locked(self):
        report = {'submitted': 0, 'completed': 0, 'failed': 0, 'errors': []}
        with self.state.db() as db:
            # A free caller killed before enqueueing leaves a leased request.
            # Retry the free route first; a crash does not prove free exhaustion.
            db.execute("UPDATE llm_requests SET status='free_retry',updated=? "
                       "WHERE status='free_running' AND lease<?", (time.time(), time.time()))
        with self.state.db() as db:
            groups = [dict(r) for r in db.execute(
                "SELECT * FROM llm_batches WHERE status NOT IN ('completed','failed','expired','cancelled')")]
        for group in groups:
            try:
                if not group['batch_id']:
                    if time.time() - group['updated'] < self.settings.llm_batch_poll_seconds:
                        continue
                    # A process may have died AFTER create succeeded remotely.
                    # Never blindly resubmit an ambiguous paid request.
                    self._reconcile(group)
                    continue
                if time.time() - group['updated'] < self.settings.llm_batch_poll_seconds:
                    continue
                batch = self.client.batches.retrieve(group['batch_id'])
                status = _field(batch, 'status')
                if status in TERMINAL:
                    counts = self._harvest(group, batch)
                    report['completed'] += counts['completed']
                    report['failed'] += counts['failed']
                with self.state.db() as db:
                    db.execute('UPDATE llm_batches SET status=?,updated=? WHERE id=?',
                               (status, time.time(), group['id']))
            except Exception as exc:  # noqa: BLE001 - preserve recoverable external submission state
                if availability_error(None, getattr(exc, 'status_code', None)):
                    unavailable(self.state, self.settings)
                # Deliberately record type only: provider error bodies can echo prompts.
                report['errors'].append({'group': group['id'], 'type': type(exc).__name__})
        with self.state.db() as db:
            cutoff = time.time() - self.settings.llm_queued_input_retention_hours * 3600
            db.execute("UPDATE llm_requests SET status='failed',error='queued_input_expired',options=NULL,updated=? "
                       "WHERE status='queued' AND created<?", (time.time(), cutoff))
        with self.state.db() as db:
            queued = [dict(r) for r in db.execute(
                "SELECT * FROM llm_requests WHERE status='queued' ORDER BY created LIMIT ?",
                (self.settings.llm_batch_size,))]
        if queued and configured(self.settings) and outage_active(self.state, self.settings):
            for row in queued:
                self.state.backup(row['key'], 'luna_outage_circuit_open')
            queued = []
        if queued:
            group_id = uuid.uuid4().hex
            with self.state.db() as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('INSERT INTO llm_batches (id,status,updated) VALUES (?,\'submitting\',?)',
                           (group_id, time.time()))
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
        if configured(self.settings):
            backup = PaidBackupWorker(self.settings)
            try:
                report['paid_backup'] = backup.pump()
            finally:
                backup.close()
        # Clean only terminal payloads; queued work must survive past retention.
        cutoff = time.time() - self.settings.llm_result_retention_days * 86400
        with self.state.db() as db:
            db.execute("DELETE FROM llm_requests WHERE status IN ('completed','failed') AND updated<?", (cutoff,))
        log_runtime_event('llm_batch_tick', **report)
        return report

    def _fail_request(self, key, code, status=None):
        if configured(self.settings) and availability_error(code, status):
            self.state.backup(key, code)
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
                    self.state.result(key, body)
                    counts['completed'] += 1
                else:
                    code = (row.get('error') or body.get('error') or {}).get('code', 'batch_request_failed')
                    self._fail_request(key, code, response.get('status_code'))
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
            self._fail_request(key, code or 'batch_' + _field(batch, 'status', 'missing_output'))
            counts['failed'] += 1
        return counts


def tick(settings):
    worker = LunaBatchWorker(settings)
    try:
        return worker.pump()
    finally:
        worker.close()


def resume_waiting_releases(settings, factory, *, progress=None):
    """Resume only jobs whose exact pending request now has a terminal result."""
    from sqlalchemy import select, update

    from .db import session_scope
    from .models import AnalysisJob
    from .publishing import run_release_jobs
    state = RouterState(settings)
    releases = set()
    with session_scope(factory) as session:
        jobs = list(session.scalars(select(AnalysisJob).where(AnalysisJob.status == 'waiting_batch')))
        for job in jobs:
            key = (job.error or '').removeprefix('batch_pending:')
            request = state.request(key)
            if request and request['status'] in {'completed', 'failed', 'free_retry'}:
                session.execute(update(AnalysisJob).where(AnalysisJob.id == job.id,
                    AnalysisJob.status == 'waiting_batch').values(status='queued', error=None,
                        worker_id=None, started_at=None, finished_at=None))
                releases.add(job.release_id)
    deadline = time.monotonic() + settings.llm_batch_resume_seconds
    results = []
    for release_id in sorted(releases):
        results.append(run_release_jobs(factory, settings, release_id, deadline=deadline,
                                       progress=progress, generate_overviews=False))
    return results


def resume_waiting_research(settings, factory, *, progress=None):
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
