"""Explicit 43-key recovery, one durable paid attempt each, without starting a scheduler."""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from .llm_state import RouterState, digest
from .paid_llm_backup import PaidBackupWorker, validate_result

PLAN_SHA256 = '87e1a2adb2611dfed87cd7446477a38cd1d247bce871c476068062b2c5f9ce63'
GRANT = 'operator_unknown_recovery_v42'
MAXIMUM = 43
POLICY_ERRORS = {'refusal', 'content_filter', 'policy_blocked'}


def load_plan(path):
    value = json.loads(Path(path).read_bytes())
    if digest(value) != PLAN_SHA256:
        raise ValueError('approved_43_key_plan_mismatch')
    return value


def target_key(source):
    return digest({'operator_unknown_recovery': 42, 'source': source})


def current_window_end(settings, now=None):
    from .category_agents import CycleWindow
    from .cycle_timing import cycle_policy
    actual = datetime.fromtimestamp(time.time() if now is None else now, UTC)
    window = CycleWindow.at(actual, settings.feed_timezone, settings.manager_cycle_hours,
        fixed_briefing=settings.manager_fixed_briefing_schedule and settings.manager_cycle_hours == 6)
    policy = cycle_policy(settings)
    return min(window.start + timedelta(seconds=policy['work_budget_seconds']),
        window.end - timedelta(seconds=policy['reserve_seconds'])).timestamp()


class Recovery:
    def __init__(self, settings, factory, plan, *, worker=None):
        candidates = plan['candidates']
        if (plan.get('version') != 42 or plan.get('maximum_calls') != MAXIMUM
                or not 1 <= len(candidates) <= MAXIMUM
                or len({c['request_key'] for c in candidates}) != len(candidates)
                or plan.get('provider') != 'anthropic'):
            raise ValueError('bounded_recovery_plan_invalid')
        self.settings, self.factory, self.plan = settings, factory, plan
        self.state = RouterState(settings)
        self.worker = worker or PaidBackupWorker(settings)
        self.targets = [target_key(c['request_key']) for c in candidates]
        self.plan_hash = digest(plan)
        self.new_calls = 0

    def close(self):
        self.worker.close()

    def grant(self):
        saved = self.state.get(GRANT)
        if saved:
            if saved.get('plan_hash') != self.plan_hash:
                raise ValueError('existing_recovery_grant_scope_differs')
            return saved
        now = time.time()
        end = now + 7200
        if min(end, current_window_end(self.settings, now)) - now < self.settings.llm_paid_backup_timeout_seconds + 2:
            raise ValueError('current_dispatch_window_too_short_no_grant_created')
        _key, model = self.worker._credentials('anthropic')
        value = {'version': 42, 'plan_hash': self.plan_hash, 'created_at': now, 'expires_at': end,
            'maximum_calls': MAXIMUM, 'provider': 'anthropic', 'model': model,
            'cycle_ids': self.plan['cycles'], 'scheduler_start': False, 'ordinary_continuation': False}
        # Caller holds the operation + manager + schedule + paid-worker locks.
        with self.state.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT value FROM routing_state WHERE key=?', (GRANT,)).fetchone()
            if row:
                prior = json.loads(row[0])
                if prior.get('plan_hash') != self.plan_hash:
                    raise ValueError('existing_recovery_grant_scope_differs')
                return prior
            db.execute('INSERT INTO routing_state VALUES (?,?)', (GRANT, json.dumps(value)))
        return value

    def timeout(self, grant):
        seconds = float(self.settings.llm_paid_backup_timeout_seconds)
        until = min(grant['expires_at'], current_window_end(self.settings))
        return seconds if until - time.time() >= seconds + 2 else None

    def retained_inputs(self, session, job, source_created):
        """Adopt a missing legacy snapshot only when the existing fingerprint matches."""
        from .frozen_inputs import current, load, save, state
        inputs = load(self.settings, job.input_hash)
        if inputs is not None:
            return inputs
        inputs = current(session, self.settings, job.topic_id)
        observed = state(self.settings, inputs)
        if observed.input_hash != job.input_hash:
            raise ValueError('missing_snapshot_current_input_changed')
        # Anchor capture to the original request, never a new retention window.
        save(self.settings, job.input_hash, inputs, now=min(time.time(), source_created))
        inputs = load(self.settings, job.input_hash)
        if inputs is None:
            raise ValueError('same_input_snapshot_not_saved')
        self.state.set('unknown_recovery_input_v42:' + job.input_hash, {
            'job_id': job.id, 'topic_id': job.topic_id, 'input_hash': job.input_hash,
            'original_request_created': source_created, 'restored_at': time.time(),
            'input_hash_changed': False, 'expiry_extended': False})
        from .analysis_live import append
        append(self.settings, 'unknown_recovery_input_restored', job_id=job.id,
            topic_id=job.topic_id, release_id=job.release_id, reason='same_input_hash_snapshot_restored')
        return inputs

    def validate(self, candidate):
        """Verify the approved owner and retained input; never refresh an input."""
        from sqlalchemy import select

        from .models import AnalysisJob, ManagerCycle
        from .recovery_mode import current
        mode = current(self.settings)
        if (not mode or not mode.get('enabled') or mode.get('unknown')
                or mode.get('cycle_ids') != self.plan['cycles']):
            raise ValueError('verified_selected_recovery_mode_required')
        if candidate.get('release_id') is not None and candidate['release_id'] not in mode.get('release_ids', []):
            raise ValueError('source_release_outside_recovery_mode')
        key = candidate['request_key']
        row = self.state.request(key)
        if not row:
            raise ValueError('source_request_missing')
        if row['status'] == 'completed' or row.get('result') is not None:
            return None, 'source_result_already_present'
        if row['status'] not in {'backup_unknown', 'backup_queued'}:
            raise ValueError('source_not_ambiguous')
        with self.state.db() as db:
            raw = db.execute('SELECT schema_name,context FROM llm_request_meta WHERE key=?', (key,)).fetchone()
            attempts = list(db.execute('SELECT status,error FROM llm_paid_attempts WHERE request_key=?', (key,)))
        if not raw or raw[0] != candidate['schema']:
            raise ValueError('source_schema_changed')
        context = json.loads(raw[1])
        if any(context.get(k) != candidate.get(k) for k in ('cycle_id', 'release_id', 'topic_id', 'job_id', 'input_hash')):
            raise ValueError('source_owner_changed')
        if any(a['error'] in POLICY_ERRORS for a in attempts):
            raise ValueError('policy_denial_never_reissued')
        if not any(a['status'] in {'running', 'unknown'} for a in attempts):
            raise ValueError('no_ambiguous_paid_attempt')
        if time.time() >= row['created'] + min(self.settings.source_cache_retention_hours,
                self.settings.llm_queued_input_retention_hours) * 3600:
            raise ValueError('source_request_retention_expired')
        options = json.loads(row.get('options') or '{}')
        if options.get('text', {}).get('format', {}).get('name') != candidate['schema'] or options.get('tools'):
            raise ValueError('source_options_unavailable_or_changed')
        owner = {k: context.get(k) for k in ('cycle_id', 'release_id', 'topic_id', 'job_id', 'article_id')}
        with self.factory() as session:
            if candidate.get('job_id') is not None:
                job = session.get(AnalysisJob, candidate['job_id'])
                if not job or any(getattr(job, k) != candidate[k] for k in ('release_id', 'topic_id')):
                    raise ValueError('current_job_owner_changed')
                if job.status in {'ready', 'excluded'}:
                    return None, 'completed_job_preserved'
                if job.input_hash != candidate['expected_input_hash']:
                    raise ValueError('current_job_input_changed')
                inputs = self.retained_inputs(session, job, row['created'])
                if inputs is None or inputs[0].id != job.topic_id:
                    raise ValueError('retained_input_unavailable')
                if candidate.get('article_id') is not None and candidate['article_id'] not in {a.id for a in inputs[1]}:
                    raise ValueError('article_outside_current_frozen_input')
                from .output_budget import comment_rows
                comments = comment_rows(options)
                if comments is not None and not {c['comment_id'] for c in comments}.issubset({c.id for c in inputs[2]}):
                    raise ValueError('comments_outside_current_frozen_input')
                owner['input_hash'] = job.input_hash
            else:
                if candidate['schema'] not in {'EditionBriefing', 'MainSelection'}:
                    raise ValueError('unscoped_request_refused')
                if session.scalar(select(ManagerCycle.id).where(ManagerCycle.id == candidate['cycle_id'])) is None:
                    raise ValueError('editorial_cycle_missing')
                with self.state.db() as db:
                    task = db.execute('SELECT status FROM llm_editorial_tasks WHERE request_key=? AND cycle_id=?',
                        (key, candidate['cycle_id'])).fetchall()
                if not task:
                    raise ValueError('editorial_task_missing')
                if all(t[0] == 'completed' for t in task):
                    return None, 'completed_editorial_preserved'
        return {'row': row, 'options': options, 'owner': owner, 'options_hash': digest(options)}, None

    def reserve(self, candidate, verified, grant):
        """Reserve once, globally bounded; repeated invocations cannot add attempts."""
        target = target_key(candidate['request_key'])
        if self.timeout(grant) is None:
            return False, 'recovery_window_closed'
        from .paid_budget_policy import unlimited
        now = time.time()
        day = datetime.fromtimestamp(now, UTC).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self.state.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if self.timeout(grant) is None:
                return False, 'recovery_window_closed'
            source = db.execute('SELECT status,result,options FROM llm_requests WHERE key=?', (candidate['request_key'],)).fetchone()
            if (not source or source['status'] not in {'backup_unknown', 'backup_queued'} or source['result'] is not None
                    or digest(json.loads(source['options'] or '{}')) != verified['options_hash']):
                return False, 'source_changed_before_reservation'
            if db.execute('SELECT 1 FROM llm_paid_attempts WHERE request_key=?', (target,)).fetchone():
                return False, 'replacement_attempt_already_reserved'
            placeholders = ','.join('?' for _ in self.targets)
            used = db.execute(f'SELECT count(*) FROM llm_paid_attempts WHERE request_key IN ({placeholders})', self.targets).fetchone()[0]
            if used >= MAXIMUM:
                return False, 'authorized_43_call_limit'
            today = db.execute('SELECT count(*) FROM llm_paid_attempts WHERE started>=?', (day,)).fetchone()[0]
            if not unlimited(db) and today >= self.settings.llm_paid_backup_daily_request_limit:
                return False, 'operator_daily_budget_held'
            existing = db.execute('SELECT 1 FROM llm_requests WHERE key=?', (target,)).fetchone()
            if existing:
                return False, 'replacement_row_already_exists'
            db.execute("INSERT INTO llm_requests(key,status,options,created,updated) VALUES (?,'backup_queued',?,?,?)",
                (target, json.dumps(verified['options']), now, now))
            db.execute('INSERT INTO llm_request_meta VALUES (?,?,?,?)',
                (target, candidate['schema'], grant['model'], json.dumps(verified['owner'])))
            db.execute("INSERT INTO llm_paid_attempts(request_key,provider,model,status,started) VALUES (?,'anthropic',?,'running',?)",
                (target, grant['model'], now))
        return True, 'reserved'

    def link(self, candidate):
        """Expose a validated saved result via an alias; never overwrite the original."""
        verified, skipped = self.validate(candidate)
        if skipped:
            return skipped
        target = target_key(candidate['request_key'])
        row = self.state.request(target)
        if not row or row['status'] != 'completed' or not row.get('result'):
            raise ValueError('replacement_not_completed')
        validate_result(json.loads(row['result']), verified['options'])
        with self.state.db() as db:
            db.execute('BEGIN IMMEDIATE')
            prior = db.execute('SELECT target_key FROM llm_request_recoveries WHERE source_key=?', (candidate['request_key'],)).fetchone()
            if prior and prior[0] != target:
                raise ValueError('existing_recovery_mapping_preserved')
            db.execute('INSERT OR IGNORE INTO llm_request_recoveries VALUES (?,?,?)',
                (candidate['request_key'], target, time.time()))
            db.execute("UPDATE llm_paid_attempts SET status='completed',finished=COALESCE(finished,?) WHERE request_key=?",
                (time.time(), target))
        return 'completed_linked'

    def one(self, candidate, grant):
        source, target = candidate['request_key'], target_key(candidate['request_key'])
        with self.state.db() as db:
            prior = db.execute('SELECT target_key FROM llm_request_recoveries WHERE source_key=?', (source,)).fetchone()
        if prior and prior[0] != target:
            return 'existing_recovery_mapping_preserved'
        saved = self.state.request(target)
        if prior and saved and saved['status'] == 'completed':
            return 'completed_linked'
        if saved is None and self.timeout(grant) is None:
            return 'recovery_window_closed'
        verified, skipped = self.validate(candidate)
        if skipped:
            return skipped
        if saved:
            if saved['status'] == 'completed':
                return self.link(candidate)
            # A process may have died after sending. Its durable reservation is final.
            return 'replacement_already_attempted_no_retry'
        if not self.settings.llm_paid_backup_enabled:
            return 'paid_backup_disabled'
        key, model = self.worker._credentials('anthropic')
        if not key or model != grant['model'] or self.state.model_excluded('anthropic', model):
            return 'approved_provider_unavailable'
        seconds = self.timeout(grant)
        if seconds is None:
            return 'recovery_window_closed'
        fingerprint = verified['options_hash']
        self.worker._preflight('anthropic', model, seconds)
        verified, skipped = self.validate(candidate)
        if skipped:
            return skipped
        if verified['options_hash'] != fingerprint:
            raise ValueError('source_options_changed_during_preflight')
        from .output_budget import bind, comment_rows
        options = bind(self.state, target, 'anthropic', self.settings, verified['options'])
        reserved, reason = self.reserve(candidate, verified, grant)
        if not reserved:
            return reason
        from .analysis_live import call
        from .usage_audit import write_usage
        diagnostics = {'call_id': uuid.uuid4().hex, 'api_called': False, 'provider': 'anthropic', 'model': model,
            'billing_mode': 'paid_backup', 'schema': candidate['schema'], 'request_key': target,
            **verified['owner'], 'workflow': 'unknown_recovery_v42', 'workload': 'operations',
            'started_at': datetime.now(UTC).isoformat(), 'comment_count': len(comment_rows(options) or []),
            'output_limit': options['max_output_tokens']}
        started = time.monotonic()
        success, reason = False, None
        try:
            seconds = self.timeout(grant)
            if seconds is None:
                raise ValueError('window_closed_after_reservation_no_http')
            diagnostics['api_called'] = True
            self.new_calls += 1
            call(self.settings, 'paid_started', target, provider='anthropic', model=model,
                comment_count=diagnostics['comment_count'], output_limit=diagnostics['output_limit'])
            response = self.worker._call('anthropic', model, options, seconds)
            validate_result(response, verified['options'])
            usage = response.get('usage') or {}
            diagnostics['usage'] = {'input': usage.get('input_tokens'), 'output': usage.get('output_tokens'),
                'total': usage.get('total_tokens')}
            if not self.state.result(target, response):
                raise ValueError('replacement_result_not_saved')
            self.worker._attempt_done(target, 'anthropic', 'completed')
            success = True
            return self.link(candidate)
        except BaseException as exc:
            reason = getattr(exc, 'reason', type(exc).__name__)
            diagnostics['http_status'] = getattr(getattr(exc, 'response', None), 'status_code', None)
            # Persisted valid results survive a crash before alias publication.
            if (self.state.request(target) or {}).get('status') != 'completed':
                ambiguous = isinstance(exc, (httpx.TransportError, KeyboardInterrupt, SystemExit))
                status = 'unknown' if ambiguous else 'failed'
                self.worker._attempt_done(target, 'anthropic', status, reason)
                with self.state.db() as db:
                    db.execute('UPDATE llm_requests SET status=?,error=?,updated=? WHERE key=? AND status!=\'completed\'',
                        ('backup_unknown' if ambiguous else 'failed', reason, time.time(), target))
                if reason in POLICY_ERRORS:
                    self.state.exclude_model('anthropic', model, reason)
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            return 'replacement_outcome_unknown_no_retry' if isinstance(exc, httpx.TransportError) else 'replacement_failed_no_retry'
        finally:
            diagnostics.update(success=success, reason=reason, finished_at=datetime.now(UTC).isoformat(),
                duration_seconds=round(time.monotonic()-started, 6))
            write_usage(self.settings, diagnostics, success=success)
            if diagnostics['api_called']:
                call(self.settings, 'paid_result', target, provider='anthropic', model=model,
                    success=success, reason=reason, duration_seconds=diagnostics['duration_seconds'])

    def run(self, *, apply=False):
        if not apply:
            return {'status': 'plan', 'maximum_new_calls': MAXIMUM, 'selected_requests': len(self.targets),
                'scheduler_started': False, 'ordinary_continuation': False, 'new_model_calls': 0}
        grant = self.grant()
        before_calls = self.new_calls
        results = []
        for candidate in self.plan['candidates']:
            try:
                result = self.one(candidate, grant)
            except Exception as exc:  # noqa: BLE001 - safe per-key status; never print prompt-bearing exceptions
                reason = str(exc) if isinstance(exc, ValueError) and re.fullmatch('[a-z0-9_]{1,120}', str(exc)) else type(exc).__name__
                result = 'blocked_' + reason
            row = {'source_key': candidate['request_key'], 'target_key': target_key(candidate['request_key']),
                'job_id': candidate.get('job_id'), 'topic_id': candidate.get('topic_id'), 'status': result}
            results.append(row)
            self.state.set('unknown_recovery_result_v42:' + candidate['request_key'], {**row, 'at': time.time()})
            print(json.dumps({'event': 'unknown_recovery_v42', 'processed': len(results), 'total': len(self.targets), **row}), flush=True)
            from .analysis_live import append
            append(self.settings, 'unknown_recovery_status', topic_id=candidate.get('topic_id'),
                job_id=candidate.get('job_id'), request_key=target_key(candidate['request_key']),
                completed=sum(r['status'] == 'completed_linked' for r in results), total=len(self.targets), reason=result)
            from .admin_status import update_admin_status
            update_admin_status(self.settings, self.factory)
        with self.state.db() as db:
            placeholders = ','.join('?' for _ in self.targets)
            calls = db.execute(f'SELECT count(*) FROM llm_paid_attempts WHERE request_key IN ({placeholders})', self.targets).fetchone()[0]
        successful = {'completed_linked', 'completed_job_preserved', 'completed_editorial_preserved', 'source_result_already_present'}
        return {'status': 'completed' if all(r['status'] in successful for r in results) else 'partial',
            'completed_linked': sum(r['status'] == 'completed_linked' for r in results),
            'blocked_or_failed': sum(r['status'] not in successful for r in results),
            'authorized_maximum': MAXIMUM, 'reserved_calls_total': calls,
            'new_model_calls': self.new_calls - before_calls,
            'expires_at': grant['expires_at'],
            'expires_at_local': datetime.fromtimestamp(grant['expires_at'], ZoneInfo(self.settings.feed_timezone)).isoformat(),
            'results': results, 'scheduler_started': False,
            'ordinary_continuation': False, 'original_results_reset': False}


def command(root, plan_path, *, apply=False, checkpoint=None):
    from contextlib import nullcontext

    if apply and checkpoint is None:
        raise ValueError('guarded_checkpoint_required')
    from .pipeline_control import bootstrap
    root, settings = bootstrap(root)
    from sqlalchemy.engine import make_url
    if apply and make_url(settings.database_url).get_backend_name() != 'postgresql':
        raise ValueError('expected_deployed_postgresql_no_paid_calls')
    from .db import build_session_factory
    factory = build_session_factory(settings.database_url, create_schema=False)
    runner = None
    try:
        with checkpoint(root, settings, factory) if checkpoint else nullcontext():
            runner = Recovery(settings, factory, load_plan(plan_path))
            return runner.run(apply=apply)
    finally:
        if runner:
            runner.close()
        factory.kw['bind'].dispose()


def status(settings, plan):
    """Live, read-only monitoring while the foreground recovery owns its locks."""
    path = Path(settings.llm_state_file).resolve()
    with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5) as db:
        db.row_factory = sqlite3.Row
        grant = db.execute('SELECT value FROM routing_state WHERE key=?', (GRANT,)).fetchone()
        rows = []
        for candidate in plan['candidates']:
            source = candidate['request_key']
            target = target_key(source)
            attempt = db.execute('SELECT status,error,started,finished FROM llm_paid_attempts WHERE request_key=?', (target,)).fetchone()
            link = db.execute('SELECT target_key FROM llm_request_recoveries WHERE source_key=?', (source,)).fetchone()
            target_row = db.execute('SELECT status FROM llm_requests WHERE key=?', (target,)).fetchone()
            result = db.execute('SELECT value FROM routing_state WHERE key=?', ('unknown_recovery_result_v42:' + source,)).fetchone()
            rows.append({'source_key': source, 'target_key': target, 'job_id': candidate.get('job_id'),
                'topic_id': candidate.get('topic_id'), 'attempt': dict(attempt) if attempt else None,
                'linked': bool(link and link[0] == target and target_row and target_row[0] == 'completed'),
                'last_result': json.loads(result[0]) if result else None})
    saved = json.loads(grant[0]) if grant else None
    return {'version': 42, 'maximum_calls': MAXIMUM, 'selected_requests': len(rows),
        'reserved_calls_total': sum(r['attempt'] is not None for r in rows),
        'completed_linked': sum(r['linked'] for r in rows),
        'grant': saved, 'requests': rows,
        'expires_at_local': datetime.fromtimestamp(saved['expires_at'], ZoneInfo(settings.feed_timezone)).isoformat() if saved else None,
        'new_model_calls': 0, 'scheduler_started': False, 'ordinary_continuation': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    if args.apply:
        raise ValueError('use_guarded_recover_v42_launcher_for_apply')
    print(json.dumps(command(args.root.resolve(), args.plan.resolve()), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
