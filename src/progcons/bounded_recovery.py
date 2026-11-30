"""One approved, durable 100-attempt/15-minute recovery; no scheduler or free inference."""
from __future__ import annotations

import json
import os
import re
import signal
import sqlite3
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from .llm_state import (
    FreeBudgetDeferred,
    RouterState,
    current_context,
    digest,
)

GRANT = 'bounded_paid_recovery_v44'
_active = ContextVar('bounded_paid_recovery_v44', default=None)

# APPROVED_PLAN is embedded below from the operator's V43 result and unchanged input hashes.


def active():
    return _active.get()


def boot_id():
    return Path('/proc/sys/kernel/random/boot_id').read_text().strip()


def remaining(grant):
    if grant.get('boot_id') != boot_id():
        return 0
    return min(grant['expires_at']-time.time(), grant['expires_monotonic']-time.monotonic())


@contextmanager
def wall_timeout(seconds):
    """Linux foreground execution: a trickle body cannot renew the wall-clock budget."""
    if signal.getitimer(signal.ITIMER_REAL)[0]:
        raise ValueError('existing_wall_timer_refused')
    previous = signal.getsignal(signal.SIGALRM)
    def expired(*args):
        raise httpx.ReadTimeout('bounded_paid_wall_timeout')
    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


class Controller:
    def __init__(self, settings, factory, plan, *, worker=None):
        from .paid_llm_backup import PaidBackupWorker
        if (not 1 <= plan['maximum_calls'] <= 100 or not 1 <= plan['seconds'] <= 900
                or not 1 <= plan['per_job_calls'] <= 100 or not 1 <= len(plan['jobs']) <= 35
                or len({j['id'] for j in plan['jobs']}) != len(plan['jobs']) or plan['provider'] != 'anthropic'):
            raise ValueError('bounded_plan_invalid')
        self.settings, self.factory, self.plan = settings, factory, plan
        self.state = RouterState(settings)
        self.worker = worker or PaidBackupWorker(settings)
        self.plan_hash = digest(plan)
        self.grant = None
        self.job = None
        self.last_key = self.last_reason = None
        self.new_calls = 0
        self.provider_held = False
        self.last_snapshot = 0

    def close(self):
        self.worker.close()

    def authorize(self):
        saved = self.state.get(GRANT)
        if saved:
            if saved.get('plan_hash') != self.plan_hash:
                raise ValueError('existing_bounded_grant_scope_differs')
            self.grant = saved
            return saved
        now = time.time()
        # Manual recovery owns the stopped scheduler/manager/inference locks.
        # Its explicit 15-minute permit is independent of regular cycle boundaries.
        end = now + self.plan['seconds']
        if end-now < self.settings.llm_paid_backup_timeout_seconds+2:
            raise ValueError('current_window_closed_no_grant_created')
        api_key, model = self.worker._credentials('anthropic')
        if not self.settings.llm_paid_backup_enabled or not api_key or self.state.model_excluded('anthropic', model):
            raise ValueError('approved_haiku_unavailable_no_grant_created')
        value = {'id': uuid.uuid4().hex, 'version': 44, 'plan_hash': self.plan_hash,
            'created_at': now, 'expires_at': end, 'maximum_calls': self.plan['maximum_calls'],
            'boot_id': boot_id(), 'expires_monotonic': time.monotonic()+self.plan['seconds'],
            'per_job_calls': self.plan['per_job_calls'], 'provider': 'anthropic', 'model': model,
            'reserved_calls': 0, 'by_job': {}, 'request_keys': [], 'scheduler_started': False}
        with self.state.db() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT value FROM routing_state WHERE key=?', (GRANT,)).fetchone()
            if old:
                value = json.loads(old[0])
                if value['plan_hash'] != self.plan_hash:
                    raise ValueError('existing_bounded_grant_scope_differs')
            else:
                db.execute('INSERT INTO routing_state VALUES (?,?)', (GRANT, json.dumps(value)))
        self.grant = value
        return value

    @contextmanager
    def use(self, job):
        if job not in self.plan['jobs']:
            raise ValueError('job_outside_approved_bounded_plan')
        previous = self.job
        self.job = job
        token = _active.set(self)
        try:
            yield
        finally:
            _active.reset(token)
            self.job = previous

    def matches(self, context):
        if not self.job or context.get('release_id') != self.job['release_id'] or any(context.get(k) is not None and context[k] != self.job[k]
                for k in ('release_id', 'topic_id', 'input_hash')):
            return False
        return context.get('job_id', self.job['id']) == self.job['id']

    def decision(self, context):
        if not self.matches(context):
            return None
        if not self.grant or remaining(self.grant) <= 0:
            return {'allowed': False, 'reason': 'cycle_grace_expired', 'until': self.grant['expires_at'] if self.grant else 0}
        return {'allowed': True, 'reason': 'bounded_paid_recovery_v44', 'until': self.grant['expires_at'],
            'cycle_id': context.get('cycle_id')}

    def verify(self, options=None):
        from .cached_recovery import inspect
        from .frozen_inputs import load
        from .models import AnalysisJob
        current = current_context()
        if not self.matches(current) or current.get('input_hash') != self.job['input_hash']:
            raise ValueError('bounded_request_owner_mismatch')
        # Re-read selected mode and actual release ownership before every generation.
        inspect(self.settings, self.factory, self.plan['cycles'])
        from .dispatch_policy import DispatchPolicy
        owner = DispatchPolicy(self.settings, self.state, factory=self.factory).context({'release_id': self.job['release_id']})
        if current.get('cycle_id') is not None and current['cycle_id'] != owner.get('cycle_id'):
            raise ValueError('bounded_cycle_owner_mismatch')
        with self.factory() as db:
            job = db.get(AnalysisJob, self.job['id'])
            if not job or any(getattr(job, k) != self.job[k] for k in ('release_id', 'topic_id', 'input_hash')):
                raise ValueError('bounded_job_input_changed')
            if job.status in {'ready', 'excluded'}:
                raise ValueError('bounded_finished_job_preserved')
            inputs = load(self.settings, job.input_hash)
            if inputs is None or inputs[0].id != job.topic_id:
                raise ValueError('bounded_retained_input_unavailable')
        if options:
            from .output_budget import comment_rows
            comments = comment_rows(options)
            if comments is not None and not {r['comment_id'] for r in comments}.issubset({r.id for r in inputs[2]}):
                raise ValueError('bounded_comment_outside_frozen_input')
            if options.get('text', {}).get('format', {}).get('name') == 'ArticleAnalysisOutput':
                article = re.search(r'^article_id:\s*(\d+)', options['input'][1]['content'], re.MULTILINE)
                if not article or int(article[1]) not in {r.id for r in inputs[1]}:
                    raise ValueError('bounded_article_outside_frozen_input')
        return inputs

    def hold(self, key, reason):
        self.last_key, self.last_reason = key, reason
        raise FreeBudgetDeferred(key)

    def seconds(self, deadline):
        timeout = self.settings.llm_paid_backup_timeout_seconds
        return timeout if min(remaining(self.grant), deadline-time.monotonic()) >= timeout+2 else None

    def reserve(self, key, options):
        """The budget counter and one durable attempt are committed before sending."""
        from .paid_budget_policy import unlimited
        now = time.time()
        day = datetime.fromtimestamp(now, UTC).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self.state.db() as db:
            db.execute('BEGIN IMMEDIATE')
            grant = json.loads(db.execute('SELECT value FROM routing_state WHERE key=?', (GRANT,)).fetchone()[0])
            if grant['plan_hash'] != self.plan_hash or remaining(grant) <= 0:
                return 'bounded_grant_expired'
            if grant['reserved_calls'] >= self.plan['maximum_calls']:
                return 'bounded_100_call_limit'
            job_used = grant['by_job'].get(str(self.job['id']), 0)
            if job_used >= self.plan['per_job_calls']:
                return 'bounded_per_job_limit'
            if db.execute('SELECT 1 FROM llm_paid_attempts WHERE request_key=?', (key,)).fetchone():
                return 'previous_paid_attempt_preserved'
            meta = db.execute('SELECT context FROM llm_request_meta WHERE key=?', (key,)).fetchone()
            owner = json.loads(meta[0]) if meta else {}
            if any(owner.get(k) != self.job['id' if k == 'job_id' else k]
                    for k in ('job_id','release_id','topic_id','input_hash')):
                return 'bounded_request_metadata_owner_mismatch'
            row = db.execute('SELECT status,result,options,created,group_id FROM llm_requests WHERE key=?', (key,)).fetchone()
            if not row or row['status'] != 'backup_queued' or row['result'] is not None or row['group_id']:
                return 'bounded_request_state_changed'
            if digest(json.loads(row['options'])) != digest(options):
                return 'bounded_saved_options_changed'
            if now-row['created'] >= min(self.settings.source_cache_retention_hours,
                    self.settings.llm_queued_input_retention_hours)*3600:
                return 'bounded_request_retention_expired'
            count = db.execute('SELECT count(*) FROM llm_paid_attempts WHERE started>=?', (day,)).fetchone()[0]
            if not unlimited(db) and count >= self.settings.llm_paid_backup_daily_request_limit:
                return 'operator_daily_budget_held'
            grant['reserved_calls'] += 1
            grant['by_job'][str(self.job['id'])] = job_used+1
            grant['request_keys'].append(key)
            db.execute('UPDATE routing_state SET value=? WHERE key=?', (json.dumps(grant), GRANT))
            db.execute("INSERT INTO llm_paid_attempts VALUES (?,?,?,'running',?,NULL,NULL)",
                (key, 'anthropic', grant['model'], now))
            self.grant = grant
        return None

    def request(self, *, schema, options, deadline, allow_batch=True, _output_parent=None):
        from .llm_state import request_context
        self.verify(options)
        with request_context(job_id=self.job['id'], topic_id=self.job['topic_id'],
                release_id=self.job['release_id'], input_hash=self.job['input_hash']):
            return self._request(schema=schema, options=options, deadline=deadline,
                allow_batch=allow_batch, _output_parent=_output_parent)

    def _request(self, *, schema, options, deadline, allow_batch=True, _output_parent=None):
        from .comment_contract import input_ids
        from .completion_policy import replay_only
        from .free_llm_router import FreeFirstRouter, request_identity
        from .gpt_client import StructuredResponseError
        input_ids(options)
        if options.get('text', {}).get('format', {}).get('name') != schema.__name__:
            raise ValueError('bounded_schema_identity_changed')
        if not allow_batch or options.get('tools') or schema.__name__.startswith('Research'):
            raise ValueError('bounded_discovery_tools_or_research_refused')
        key, canonical = request_identity(self.state, options, allow_batch=True, output_parent=_output_parent)
        self.last_key, self.last_reason = key, None
        self.state.remember(key, canonical)
        row = self.state.request(key)
        if row and row['status'] == 'completed':
            # Never demote or replace a completed cache on a validation error.
            return FreeFirstRouter._validate(json.loads(row['result']), schema, options, {})
        with self.state.db() as db:
            attempts = list(db.execute('SELECT status FROM llm_paid_attempts WHERE request_key=?', (key,)))
        if row and row['status'] == 'backup_unknown' or any(r[0] in {'running', 'unknown'} for r in attempts):
            self.hold(key, 'paid_outcome_unknown_no_retry')
        if row and row['group_id']:
            self.hold(key, 'existing_remote_batch_preserved')
        if row and row['status'] == 'failed':
            raise StructuredResponseError(row['error'] or 'bounded_saved_failure', {'request_key': key})
        from .latency_policy import parts, run_parts
        children = parts(self, key, options)
        if children:
            if row is None:
                self.state.claim_free(key, canonical, 0)
            return run_parts(self, key, children, schema, deadline, options)
        if replay_only():
            self.hold(key, 'cached_response_missing')
        if self.seconds(deadline) is None:
            self.hold(key, 'bounded_dispatch_window_closed')
        if not self.settings.llm_paid_backup_enabled:
            self.hold(key, 'paid_backup_disabled')
        if self.provider_held:
            self.hold(key, 'haiku_unavailable_this_run')
        api_key, model = self.worker._credentials('anthropic')
        if (not api_key or model != self.grant['model'] or self.state.model_excluded('anthropic', model)):
            self.hold(key, 'approved_haiku_unavailable')
        if attempts:
            self.hold(key, 'previous_paid_attempt_preserved')
        with self.state.db() as db:
            meta = db.execute('SELECT context FROM llm_request_meta WHERE key=?', (key,)).fetchone()
        owner = json.loads(meta[0]) if meta else {}
        if any(owner.get(k) != self.job['id' if k == 'job_id' else k]
                for k in ('job_id','release_id','topic_id','input_hash')):
            self.hold(key, 'bounded_request_metadata_owner_mismatch')
        # Admission checks before metadata HTTP; the transaction repeats them before POST.
        saved = self.state.get(GRANT)
        if saved['reserved_calls'] >= self.plan['maximum_calls']:
            self.hold(key, 'bounded_100_call_limit')
        if saved['by_job'].get(str(self.job['id']), 0) >= self.plan['per_job_calls']:
            self.hold(key, 'bounded_per_job_limit')
        timeout = self.seconds(deadline)
        if timeout is None:
            self.hold(key, 'bounded_dispatch_window_closed')
        try:
            with wall_timeout(timeout):
                self.worker._preflight('anthropic', model, timeout)
        except (httpx.HTTPError, ValueError, TypeError):
            self.provider_held = True
            self.hold(key, 'haiku_preflight_unavailable')
        self.verify(options)
        if self.seconds(deadline) is None:
            self.hold(key, 'bounded_dispatch_window_closed')
        if row is None:
            self.state.claim_free(key, canonical, 0)
        self.state.backup(key, 'operator_bounded_recovery_v44')
        from .output_budget import bind, comment_rows
        call_options = bind(self.state, key, 'anthropic', self.settings, canonical)
        reason = self.reserve(key, canonical)
        if reason:
            self.hold(key, reason)
        from .analysis_live import call
        from .paid_llm_backup import validate_result
        from .usage_audit import write_usage
        info = {'call_id': uuid.uuid4().hex, 'api_called': False, 'provider': 'anthropic', 'model': model,
            'billing_mode': 'paid_backup', 'workflow': 'bounded_recovery_v44', 'workload': 'operations',
            'schema': schema.__name__, 'request_key': key, **{k: current_context().get(k) for k in
                ('cycle_id', 'release_id', 'topic_id', 'job_id', 'input_hash')},
            'started_at': datetime.now(UTC).isoformat(), 'output_limit': call_options['max_output_tokens'],
            'comment_count': len(comment_rows(options) or [])}
        started, success, failure = time.monotonic(), False, None
        try:
            seconds = self.seconds(deadline)
            if seconds is None:
                self.hold(key, 'window_closed_after_reservation_no_post')
            info['api_called'] = True
            self.new_calls += 1
            call(self.settings, 'paid_started', key, provider='anthropic', model=model,
                output_limit=info['output_limit'], comment_count=info['comment_count'])
            with wall_timeout(seconds):
                response = self.worker._call('anthropic', model, call_options, seconds)
            usage = response.get('usage') or {}
            info['usage'] = {'input': usage.get('input_tokens'), 'output': usage.get('output_tokens'),
                'total': usage.get('total_tokens')}
            validate_result(response, canonical)
            parsed = FreeFirstRouter._validate(response, schema, options, {})
            if not self.state.result(key, response):
                raise ValueError('bounded_result_not_saved')
            self.worker._attempt_done(key, 'anthropic', 'completed')
            success = True
            return parsed
        except BaseException as exc:
            failure = getattr(exc, 'reason', type(exc).__name__)
            if (self.state.request(key) or {}).get('status') != 'completed':
                unknown = isinstance(exc, (httpx.TransportError, KeyboardInterrupt, SystemExit))
                self.worker._attempt_done(key, 'anthropic', 'unknown' if unknown else 'failed', failure)
                if unknown:
                    with self.state.db() as db:
                        db.execute("UPDATE llm_requests SET status='backup_unknown',error='paid_outcome_unknown' WHERE key=?", (key,))
                else:
                    self.state.fail(key, failure)
                denied = failure in {'refusal', 'policy_blocked', 'content_filter'}
                if isinstance(exc, httpx.HTTPStatusError):
                    try:
                        detail = exc.response.json().get('error') or {}
                        denied = denied or str(detail.get('type') or detail.get('code') or '').lower() in {
                            'content_policy_violation', 'content_filter', 'safety', 'policy_blocked'}
                    except (ValueError, AttributeError):
                        pass
                    if exc.response.status_code in {401,402,403,404,429,500,502,503,504,529}:
                        self.provider_held = True
                if denied:
                    self.state.exclude_model('anthropic', model, failure)
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            if isinstance(exc, httpx.TransportError):
                self.hold(key, 'paid_outcome_unknown_no_retry')
            if isinstance(exc, StructuredResponseError):
                raise StructuredResponseError(exc.reason, {**exc.diagnostics, 'request_key': key}) from None
            raise
        finally:
            info.update(success=success, reason=failure, finished_at=datetime.now(UTC).isoformat(),
                duration_seconds=round(time.monotonic()-started, 6))
            write_usage(self.settings, info, success=success)
            if info['api_called']:
                call(self.settings, 'paid_result', key, provider='anthropic', model=model,
                    success=success, reason=failure, duration_seconds=info['duration_seconds'])
                if time.monotonic()-self.last_snapshot >= 10:
                    self.last_snapshot = time.monotonic()
                    from .admin_status import update_admin_status
                    update_admin_status(self.settings, self.factory)


def saved_grant(settings):
    with sqlite3.connect(Path(settings.llm_state_file).resolve().as_uri()+'?mode=ro', uri=True) as db:
        row = db.execute('SELECT value FROM routing_state WHERE key=?', (GRANT,)).fetchone()
    return json.loads(row[0]) if row else None


def budget_status(grant, timezone, maximum=100):
    if grant is None:
        return {'state':'not_started','reserved_calls':0,'remaining_calls':maximum,'expires_at_local':None}
    left = max(0, remaining(grant))
    calls = max(0, grant['maximum_calls']-grant['reserved_calls'])
    return {'state':'expired' if not left else 'call_limit' if not calls else 'eligible',
        'reserved_calls':grant['reserved_calls'],'remaining_calls':calls,'remaining_seconds':round(left,1),
        'expires_at_local':datetime.fromtimestamp(grant['expires_at'],ZoneInfo(timezone)).isoformat()}


def run(root, settings, factory, cycles, *, apply=False, seconds=900, max_jobs=100, plan=None):
    from . import frozen_inputs
    from .cached_recovery import inspect, paid_attempts, safe_reason, stopped_owner
    from .db import session_scope
    from .models import AnalysisJob, Topic
    from .publishing import run_release_jobs
    plan = plan or APPROVED_PLAN
    if sorted(set(cycles)) != plan['cycles'] or not 1 <= seconds <= 900 or not 1 <= max_jobs <= 100:
        raise ValueError('bounded_selected_scope_or_bounds_invalid')
    if apply and os.geteuid() == 0:
        raise ValueError('run_as_ubuntu_without_sudo')
    before = inspect(settings, factory, cycles)
    jobs = {j['id']: j for j in before['jobs']}
    selected = []
    for expected in plan['jobs']:
        actual = jobs.get(expected['id'])
        if not actual or any(actual[k] != expected[k] for k in ('release_id', 'topic_id', 'input_hash')):
            raise ValueError('approved_bounded_job_input_changed')
        if actual['status'] in {'queued', 'waiting_batch'}:
            selected.append(expected)
    result = {'version': 44, 'status': 'plan', 'cycle_ids': cycles, 'selected_jobs': len(selected),
        'maximum_calls': plan['maximum_calls'], 'maximum_seconds': plan['seconds'],
        'per_job_calls': plan['per_job_calls'], 'grant': saved_grant(settings),
        'before': {k: v for k, v in before.items() if k != 'jobs'}, 'results': [],
        'new_model_calls': 0, 'scheduler_started': False, 'regular_schedule_resumed': False,
        'paid_daily_limit_changed': False, 'old_recovery_profile_renewed': False}
    result['budget_status'] = budget_status(result['grant'], settings.feed_timezone, plan['maximum_calls'])
    if not apply:
        return result
    if not selected:
        result.update(status='nothing_to_process', after=result['before'], ready_delta=0,
            published_delta=0, paid_attempts_added=0, stop_reason='no_selected_pending')
        save(root, result)
        return result
    controller = None
    started = time.monotonic()
    with stopped_owner(root, settings, factory):
        if inspect(settings, factory, cycles) != before:
            raise ValueError('bounded_state_changed_no_calls')
        if before['counts'].get('running'):
            raise ValueError('bounded_running_claim_requires_review')
        start_paid = paid_attempts(settings)
        controller = Controller(settings, factory, plan)
        try:
            controller.authorize()
            deadline = time.monotonic()+max(0, min(remaining(controller.grant), seconds))
            # Prefer primary categories and smaller retained workloads; no new sample or partition.
            ranked = []
            for job in selected:
                try:
                    inputs = frozen_inputs.load(settings, job['input_hash'])
                    count = len(inputs[2]) if inputs else 10**9
                    with factory() as db:
                        category = db.get(Topic, job['topic_id']).category
                    ranked.append((category not in {'politics','society','economy','international'}, count, job['id'], job))
                except (ValueError, OSError, AttributeError):
                    ranked.append((True, 10**9, job['id'], job))
            interrupted = False
            result['stop_reason'] = 'pass_completed'
            for _secondary, _comments, _id, expected in sorted(ranked)[:max_jobs]:
                if time.monotonic() >= deadline or controller.state.get(GRANT)['reserved_calls'] >= plan['maximum_calls']:
                    result['stop_reason'] = ('call_limit' if controller.state.get(GRANT)['reserved_calls'] >= plan['maximum_calls']
                        else 'grant_expired_or_time_budget')
                    break
                original = jobs[expected['id']]
                worker_id = 'bounded-v44-'+uuid.uuid4().hex
                controller.last_key = controller.last_reason = None
                try:
                    with session_scope(factory) as db:
                        job = db.get(AnalysisJob, expected['id'])
                        if job.status not in {'queued','waiting_batch'} or job.input_hash != expected['input_hash']:
                            continue
                        inputs = frozen_inputs.load(settings, job.input_hash)
                        if inputs is None or inputs[0].id != job.topic_id:
                            raise ValueError('bounded_retained_input_unavailable')
                        job.status, job.error, job.worker_id, job.started_at, job.finished_at = 'queued', None, None, None, None
                    with controller.use(expected):
                        run_release_jobs(factory, settings, expected['release_id'], worker_id=worker_id,
                            job_id=expected['id'], generate_overviews=False, deadline=deadline)
                    with factory() as db:
                        job = db.get(AnalysisJob, expected['id'])
                        outcome = {'status': job.status, 'pending_key': controller.last_key,
                            'held_reason': controller.last_reason}
                except KeyboardInterrupt:
                    interrupted = True
                    outcome = {'status': 'interrupted', 'pending_key': controller.last_key}
                except Exception as exc:  # noqa: BLE001 - safe per-job evidence
                    outcome = {'status': 'held_'+safe_reason(exc), 'pending_key': controller.last_key}
                finally:
                    with session_scope(factory) as db:
                        job = db.get(AnalysisJob, expected['id'])
                        if job and job.status == 'running' and job.worker_id == worker_id:
                            job.status, job.error, job.worker_id = original['status'], original['error'], None
                            job.started_at = job.finished_at = None
                        elif job and job.status == 'queued' and job.error is None and job.attempts == original['attempts']:
                            job.status, job.error = original['status'], original['error']
                result['results'].append({**expected, **outcome})
                from .admin_status import update_admin_status
                from .analysis_live import append
                update_admin_status(settings, factory)
                grant = controller.state.get(GRANT)
                append(settings, 'bounded_recovery_status', job_id=expected['id'], topic_id=expected['topic_id'],
                    reason=outcome['status'], stage='checked_jobs', completed=len(result['results']), total=len(selected),
                    paid_used=grant['reserved_calls'], paid_limit=plan['maximum_calls'])
                print(json.dumps({'event':'bounded_recovery_v44', **result['results'][-1]}, ensure_ascii=False), flush=True)
                if interrupted:
                    result['stop_reason'] = 'interrupted'
                    break
            result['status'] = 'interrupted' if interrupted else 'bounded_pass_completed'
            result['cached_cleanup'] = []
            if not interrupted:
                from .cached_recovery import one as consume_cached
                for expected in plan['jobs']:
                    if time.monotonic() >= deadline:
                        break
                    fresh = inspect(settings, factory, cycles)
                    current = next(j for j in fresh['jobs'] if j['id'] == expected['id'])
                    if current['status'] not in {'queued','waiting_batch'}:
                        continue
                    try:
                        with controller.use(expected):
                            cleaned = consume_cached(settings, factory, current, 'bounded-cache-v44-'+uuid.uuid4().hex, deadline)
                    except KeyboardInterrupt:
                        result['status'] = result['stop_reason'] = 'interrupted'
                        break
                    except Exception as exc:  # noqa: BLE001 - never charge in the cleanup pass
                        cleaned = {'status':'held_'+safe_reason(exc)}
                    result['cached_cleanup'].append({'job_id':expected['id'], **cleaned})
            result['grant'] = controller.state.get(GRANT)
            result['new_model_calls'] = controller.new_calls
        except KeyboardInterrupt:
            result.update(status='interrupted', stop_reason='interrupted',
                grant=controller.state.get(GRANT), new_model_calls=controller.new_calls)
        finally:
            if controller:
                controller.close()
        after = inspect(settings, factory, cycles)
        final_jobs = {j['id']:j['status'] for j in after['jobs']}
        for entry in result['results']:
            entry['final_status'] = final_jobs[entry['id']]
        result['after'] = {k:v for k,v in after.items() if k != 'jobs'}
        result['ready_delta'] = after['counts'].get('ready',0)-before['counts'].get('ready',0)
        result['published_delta'] = after['published']-before['published']
        result['paid_attempts_added'] = paid_attempts(settings)-start_paid
        result['duration_seconds'] = round(time.monotonic()-started,3)
        result['expires_at_local'] = (datetime.fromtimestamp(result['grant']['expires_at'], ZoneInfo(settings.feed_timezone)).isoformat()
            if result['grant'] else None)
        result['budget_status'] = budget_status(result['grant'], settings.feed_timezone, plan['maximum_calls'])
        from .admin_status import update_admin_status
        from .analysis_live import snapshot
        result['admin_snapshot'] = update_admin_status(settings, factory)
        snapshot(settings, factory)
        save(root, result)
    return result


def save(root, report):
    import tempfile
    directory = Path(root)/'logs/bounded-recovery-v44'/datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')
    directory.mkdir(mode=0o700, parents=True)
    path = directory/'result.json'
    report['report_file'] = str(path)
    fd, name = tempfile.mkstemp(dir=directory)
    try:
        with os.fdopen(fd,'w') as stream:
            json.dump(report,stream,ensure_ascii=False,indent=2)
        os.chmod(name,0o600)
        os.replace(name,path)
    finally:
        Path(name).unlink(missing_ok=True)


APPROVED_PLAN = {'version': 44,
 'maximum_calls': 100,
 'seconds': 900,
 'per_job_calls': 80,
 'provider': 'anthropic',
 'cycles': [10, 11, 12, 13],
 'jobs': [{'id': 273,
           'topic_id': 523,
           'release_id': 44,
           'input_hash': '223add423dbd88c0629de1d1c17a2feccb49ca5908f1d38fa4fc8781fe31ca03'},
          {'id': 274,
           'topic_id': 524,
           'release_id': 44,
           'input_hash': '97df6740a1e9328cf9c10adf70a3df07ee28c7958e823d5313fe4d0fa0bf8bad'},
          {'id': 275,
           'topic_id': 526,
           'release_id': 44,
           'input_hash': '98935cde9d520eec92b0b8d3095a7094c591b17e25e33279f89ce39979d5c25c'},
          {'id': 276,
           'topic_id': 528,
           'release_id': 44,
           'input_hash': '3e9a710b13fec07a2ba5ea1f6934e912f54d1321ec82ceec39548afecd1e7e1c'},
          {'id': 277,
           'topic_id': 529,
           'release_id': 44,
           'input_hash': 'b6ed5360a83771ad3bcf247e5a337cef0f23dd0aa18fbd32481299a476d94cc1'},
          {'id': 279,
           'topic_id': 515,
           'release_id': 45,
           'input_hash': '948f12099c48fb28c53a9190e7a845a65f64b2c14e6f8f304ffe1841aa71f4ef'},
          {'id': 280,
           'topic_id': 516,
           'release_id': 45,
           'input_hash': '9ea41aa705c58962dfedab4830d02ece852a18bda5b11a5d786c6410c8cc02f1'},
          {'id': 281,
           'topic_id': 518,
           'release_id': 45,
           'input_hash': '565b0a8f9d1063987873a83561fb3631391a8d60da979122a7faf683664f56dd'},
          {'id': 282,
           'topic_id': 519,
           'release_id': 45,
           'input_hash': '844e6ef0dc0ebf7c987d87cff7c76582d9dd3b70bdd9089d0908a4449c50d856'},
          {'id': 284,
           'topic_id': 531,
           'release_id': 47,
           'input_hash': 'ab68cdc05bdc4302f644bfb74b4e7862be46bd1f20ae488aeeca4263bbcb3ddf'},
          {'id': 285,
           'topic_id': 532,
           'release_id': 47,
           'input_hash': '0e87c2d82c8777808ed03bd5277762bc23e00bd3480108467d942fdb011f2cbd'},
          {'id': 286,
           'topic_id': 541,
           'release_id': 48,
           'input_hash': 'cdc51eae516500926382046127bafde9653d50113bc3e622f273722c1d608330'},
          {'id': 287,
           'topic_id': 542,
           'release_id': 48,
           'input_hash': '986036ae0f45633ba2040330ca85d0156ec6fc848b6e122f577538416865a788'},
          {'id': 304,
           'topic_id': 604,
           'release_id': 49,
           'input_hash': '8af62b88f68d51f9b0d39a24cf5835bac2b2a714d13a15a0530496a5e1e36557'},
          {'id': 306,
           'topic_id': 606,
           'release_id': 49,
           'input_hash': '6a638b98bdcf87a5f3f551ce6d69155196e88785fbd6965793e853384bc246d2'},
          {'id': 307,
           'topic_id': 607,
           'release_id': 49,
           'input_hash': '1ca6beb9bff1dbed8c17b2e52ed6d44457aceb789ce174ab907e2848c120d4b3'},
          {'id': 308,
           'topic_id': 609,
           'release_id': 49,
           'input_hash': '77fd210081dd8d316b7621c0dd83e45f687cbcdb2c88882d04da50612a0a5dbd'},
          {'id': 310,
           'topic_id': 623,
           'release_id': 50,
           'input_hash': '94d0de49d354e463e1cc96a7b8d05511452207d799f7ed3d15fb73d824565fa8'},
          {'id': 311,
           'topic_id': 624,
           'release_id': 50,
           'input_hash': 'f46d8654c25ba229f9c902624c1c05a4fb130580089e6b02eff39a6d292bbfcd'},
          {'id': 312,
           'topic_id': 626,
           'release_id': 50,
           'input_hash': 'e98258894ba62f8e6bbb1b358412dd092a8b29c5f13a9ebc342bd03d28700ba4'},
          {'id': 313,
           'topic_id': 627,
           'release_id': 50,
           'input_hash': '9145cc3f461c85b74609fe0e6e9f77272f4be9268795e48818e5132a68b4a75d'},
          {'id': 314,
           'topic_id': 628,
           'release_id': 50,
           'input_hash': '78db7c721cc1661b93b6e599fcb0930d090df46c62f4e0e8abc36304df6d7e61'},
          {'id': 316,
           'topic_id': 630,
           'release_id': 50,
           'input_hash': '01608994056d34f3ba93db27f67c459b855d119ba83f712f811c93eb6db751ab'},
          {'id': 317,
           'topic_id': 561,
           'release_id': 51,
           'input_hash': '4d79e7cce7d040dc8c31d532cd67854d8a60d8e5e1137fd3472d2f1be4131762'},
          {'id': 318,
           'topic_id': 563,
           'release_id': 51,
           'input_hash': '6f00f2828208fe4b83f437750c2f617afd55953fd443e5d5d8bfd39bb9927daf'},
          {'id': 320,
           'topic_id': 613,
           'release_id': 52,
           'input_hash': '3c1e90e59c2985a5d62b03ca17491a9319ab4d86235121bc1b3bab39f1c80785'},
          {'id': 321,
           'topic_id': 591,
           'release_id': 53,
           'input_hash': 'c46c2a6e829e4bce416e94067f9a0949b393b8beb9b5e56fb1612af3507485b6'},
          {'id': 350,
           'topic_id': 676,
           'release_id': 56,
           'input_hash': '82106f1f491e752305383b8f0f2b2d7ec12922fac1dd178571c8eb68c5725741'},
          {'id': 354,
           'topic_id': 661,
           'release_id': 57,
           'input_hash': '620fca295ab1f29e6c8bcdaf59ab2e007ae2a4c7170b0d659be89facc677d066'},
          {'id': 355,
           'topic_id': 662,
           'release_id': 57,
           'input_hash': '1936ed5c73c4f200143df5145d152ebf7d4653512ab46c2504e82532a2b9bb2f'},
          {'id': 356,
           'topic_id': 632,
           'release_id': 58,
           'input_hash': '2248532f0e40cae674d6baac2f94cbcab40b7c112049ca0d73a398063e9699b6'},
          {'id': 357,
           'topic_id': 634,
           'release_id': 58,
           'input_hash': '8767c9fec1d95c7f8e2afdc7afa18b2e61864271f40a44cc0441a7ae1f9550ea'},
          {'id': 359,
           'topic_id': 642,
           'release_id': 59,
           'input_hash': '3f0fbebdf9fafa92270b3de8dd9d8e39af7706c2263b96e0cc684c7eaa1f6d69'},
          {'id': 388,
           'topic_id': 722,
           'release_id': 63,
           'input_hash': '1c84538346e8674090a357622b25f8c97e7c9ac4f087a0be4bfde9737618555f'},
          {'id': 389,
           'topic_id': 723,
           'release_id': 63,
           'input_hash': '59635c359e85a80d45d2a908ff33ba53bef5ca755e5b25295258b4a53ff179fa'}]}
