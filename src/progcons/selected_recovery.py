"""Explicit, expiring recovery of selected cycles under the unchanged paid cap."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from collections import Counter
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .cycle_timing import aware

PROFILE_KEY = 'selected_recovery_v30'
HOLD_PREFIX = 'input_revalidate_v30:'


def read_state(settings):
    """Status and plans never create/migrate the routing ledger."""
    path = Path(settings.llm_state_file).resolve()
    if not path.is_file():
        raise ValueError('routing_ledger_missing')
    return sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)


def budget(settings, *, now=None):
    from .paid_budget_policy import describe
    with read_state(settings) as db:
        return describe(settings, db, now=aware(now) if now else None)


def profile(settings):
    with read_state(settings) as db:
        row = db.execute('SELECT value FROM routing_state WHERE key=?', (PROFILE_KEY,)).fetchone()
    return json.loads(row[0]) if row else None


def recovery_until(settings, state, context, actual):
    saved = state.get(PROFILE_KEY)
    if not saved or not saved.get('enabled') or context.get('cycle_id') not in saved['cycle_ids']:
        return None
    if context.get('release_id') is not None and context['release_id'] not in saved['release_ids']:
        return None
    actual = datetime.fromtimestamp(actual, UTC)
    if actual >= aware(saved['expires_at']) or budget(settings, now=actual)['blocked']:
        return None
    from .category_agents import CycleWindow
    from .cycle_timing import cycle_policy
    window = CycleWindow.at(actual, settings.feed_timezone, settings.manager_cycle_hours,
        fixed_briefing=settings.manager_fixed_briefing_schedule and settings.manager_cycle_hours == 6)
    policy = cycle_policy(settings)
    until = min(aware(saved['expires_at']), aware(window.end)-timedelta(seconds=policy['reserve_seconds']),
                aware(window.start)+timedelta(seconds=policy['work_budget_seconds']))
    return until.timestamp() if until > actual else None


def revalidate(state, key, context):
    """Only a replay using the newly validated job input may release its old key."""
    marker = state.get(HOLD_PREFIX + key)
    if marker and context.get('job_id') == marker['job_id'] and context.get('input_hash') == marker['input_hash']:
        with state.db() as db:
            db.execute('DELETE FROM routing_state WHERE key=?', (HOLD_PREFIX + key,))


def describe(settings, factory, cycle_ids, *, hours=24):
    from sqlalchemy import select

    from .db import session_scope
    from .input_recovery import refresh
    from .models import AnalysisJob, CategoryAgentRun, ManagerCycle
    from .recovery_mode import current as current_mode
    chosen = sorted(set(cycle_ids))
    if not chosen or any(cid < 1 for cid in chosen) or not 1 <= hours <= 24:
        raise ValueError('explicit_cycles_and_hours_1_to_24_required')
    if not settings.analysis_frozen_inputs_enabled or not settings.analysis_dispatch_cutoff_enabled:
        raise ValueError('v29_frozen_inputs_and_dispatch_policy_required')
    rows, releases, running, unfinished_topics = [], set(), False, set()
    with session_scope(factory) as db:
        for cid in chosen:
            cycle = db.get(ManagerCycle, cid)
            if cycle is None:
                raise ValueError('selected_cycle_missing')
            retention = min(settings.llm_queued_input_retention_hours, settings.source_cache_retention_hours)
            if aware(cycle.window_end)+timedelta(hours=retention) <= datetime.now(UTC):
                raise ValueError('selected_cycle_outside_input_retention')
            owned = set()
            for agent in db.scalars(select(CategoryAgentRun).where(CategoryAgentRun.cycle_id == cid)):
                report = json.loads(agent.report_json or '{}')
                rid = report.get('release_id') or (report.get('publishing') or {}).get('release_id')
                if isinstance(rid, int):
                    owned.add(rid)
            jobs = list(db.scalars(select(AnalysisJob).where(AnalysisJob.release_id.in_(owned))))
            running = running or any(job.status == 'running' for job in jobs)
            unfinished_topics.update(job.topic_id for job in jobs if job.status in {'queued', 'running', 'waiting_batch'})
            releases.update(owned)
            rows.append({'cycle_id': cid, 'counts': dict(Counter(job.status for job in jobs)),
                         'release_ids': sorted(owned)})
    root = Path(settings.llm_state_file).resolve().parent
    inputs = ({'changed': [], 'skipped': [], 'blocked_reason': 'running_analysis_retry_after_checkpoint'}
              if running else refresh(root, settings, factory, sorted(releases)) if releases else
              {'changed': [], 'skipped': []})
    from .completion_frontier import progress
    return {'cycle_ids': chosen, 'release_ids': sorted(releases), 'cycles': rows,
            'comment_progress': progress(settings, unfinished_topics),
            'input_refresh': inputs, 'paid_budget': budget(settings), 'current_recovery': profile(settings),
            'hours': hours, 'recovery_only_mode': current_mode(settings),
            'paid_limit_changed': False, 'new_model_calls': 0}


@contextmanager
def quiescent(settings, factory):
    """Hold existing owners before any service stop. Busy workers refuse immediately."""
    import fcntl

    from sqlalchemy import select

    from .category_agents import CycleWindow
    from .db import advisory_lock, session_scope
    from .models import AnalysisJob, ManagerCycle
    from .scheduler import _schedule_lock
    actual = datetime.now(UTC)
    window = CycleWindow.at(actual, settings.feed_timezone, settings.manager_cycle_hours,
        fixed_briefing=settings.manager_fixed_briefing_schedule and settings.manager_cycle_hours == 6)
    if min(abs((aware(window.start)-actual).total_seconds()),
           abs((aware(window.end)-actual).total_seconds())) < 120:
        raise ValueError('cycle_boundary_too_close_no_service_stop')
    with ExitStack() as stack:
        if not stack.enter_context(advisory_lock(factory, 'progcons-category-manager')):
            raise ValueError('manager_busy_no_service_stop')
        if not stack.enter_context(_schedule_lock(factory)):
            raise ValueError('analysis_busy_no_service_stop')
        with session_scope(factory) as db:
            if db.scalar(select(ManagerCycle.id).where(ManagerCycle.status == 'running').limit(1)):
                raise ValueError('manager_running_no_service_stop')
            if db.scalar(select(AnalysisJob.id).where(AnalysisJob.status == 'running').limit(1)):
                raise ValueError('analysis_running_no_service_stop')
        for suffix in ('.worker.lock', '.paid-worker.lock'):
            fd = os.open(Path(settings.llm_state_file).with_suffix(suffix), os.O_CREAT | os.O_RDWR, 0o600)
            stack.callback(os.close, fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError('inference_worker_busy_no_service_stop') from exc
        yield


def mark_previous_inputs(state, changed):
    """Keep every row/result/attempt; hold obsolete pending payloads until validated."""
    by_job = {row['job_id']: row for row in changed}
    by_topic = {(row['release_id'], row['topic_id']): row for row in changed}
    marked = []
    with state.db() as db:
        db.execute('BEGIN IMMEDIATE')
        for key, raw in db.execute('SELECT key,context FROM llm_request_meta').fetchall():
            ctx = json.loads(raw or '{}')
            job = by_job.get(ctx.get('job_id')) or by_topic.get((ctx.get('release_id'), ctx.get('topic_id')))
            if not job:
                continue
            row = db.execute('SELECT status,result,lease,group_id FROM llm_requests WHERE key=?', (key,)).fetchone()
            if not row or row['result'] is not None or row['status'] not in {'queued','free_retry','backup_queued'}:
                continue
            if row['lease'] > time.time():
                continue
            ambiguous = db.execute("SELECT 1 FROM llm_paid_attempts WHERE request_key=? AND status IN ('running','unknown')", (key,)).fetchone()
            group = db.execute('SELECT status FROM llm_batches WHERE id=?', (row['group_id'],)).fetchone()
            if ambiguous or row['group_id'] and (not group or group[0] not in {'completed','failed','expired','cancelled'}):
                continue
            value = {'job_id': job['job_id'], 'input_hash': job['input_hash']}
            db.execute('INSERT OR REPLACE INTO routing_state VALUES (?,?)', (HOLD_PREFIX+key, json.dumps(value)))
            marked.append(key)
    return marked


def register_stopped(root, settings, factory, cycle_ids, *, hours=24, recovery_only=False):
    from .control_requests import save
    from .free_budget import wake_release
    from .input_recovery import refresh
    from .llm_state import RouterState
    from .pipeline_control import operation_lock, service_state
    if service_state()['state'] not in {'inactive','failed'}:
        raise ValueError('stopped_scheduler_required_for_registration')
    plan = describe(settings, factory, cycle_ids, hours=hours)
    if plan['input_refresh'].get('blocked_reason'):
        raise ValueError(plan['input_refresh']['blocked_reason'])
    if recovery_only:
        from .recovery_mode import set_mode
        with operation_lock(root):
            set_mode(root, RouterState(settings), enabled=True, cycle_ids=plan['cycle_ids'], release_ids=plan['release_ids'])
    current = plan['current_recovery']
    if (current and current.get('enabled') and current['cycle_ids'] == plan['cycle_ids']
            and aware(current['expires_at']) > datetime.now(UTC) and not plan['input_refresh']['changed']):
        from .recovery_mode import current as current_mode
        return {**plan, 'status': 'already_registered', 'recovery': current,
                'recovery_only_mode': current_mode(settings)}
    state = RouterState(settings)
    # Fail closed throughout a refresh and across a crash before final registration.
    if current:
        state.set(PROFILE_KEY, {**current, 'enabled': False, 'reason': 'input_refresh_in_progress'})
    # Hold old payloads BEFORE the PostgreSQL commit. A crash between the two
    # stores must not send a stale request when the scheduler is restarted.
    with operation_lock(root):
        if service_state()['state'] not in {'inactive','failed'}:
            raise ValueError('scheduler_restarted_before_input_refresh')
        mark_previous_inputs(state, plan['input_refresh']['changed'])
    result = refresh(root, settings, factory, plan['release_ids'], apply=True)
    with operation_lock(root):
        if service_state()['state'] not in {'inactive','failed'}:
            raise ValueError('scheduler_restarted_during_registration')
        marked = mark_previous_inputs(state, result['changed'])
        from .completion_policy import repair_known_invalid
        known_invalid = repair_known_invalid(settings, plan['cycle_ids'])
        now = datetime.now(UTC)
        expires = now+timedelta(hours=hours)
        if current and current['cycle_ids'] == plan['cycle_ids'] and aware(current['expires_at']) > now:
            expires = min(expires, aware(current['expires_at']))
        record = {'id': uuid.uuid4().hex, 'enabled': True, 'cycle_ids': plan['cycle_ids'],
                  'release_ids': plan['release_ids'], 'requested_at': now.isoformat(),
                  'expires_at': expires.isoformat(), 'reason': 'explicit_selected_recovery',
                  'paid_limit_changed': False, 'completed_results_reset': False,
                  'inputs_refreshed': result, 'known_invalid_output_recoveries': known_invalid, 'pending_keys_require_revalidation': marked}
        folder = Path(root)/'logs/selected-recovery-v30'
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        save(folder/(record['id']+'.json'), record)
        # Wake-up hints precede activation. A crash cannot authorize without wake-ups.
        for rid in plan['release_ids']:
            wake_release(settings, rid)
        state.set('dispatch_policy_v21', {})
        state.set(PROFILE_KEY, record)
    from .recovery_mode import current as current_mode
    return {**plan, 'status': 'registered', 'recovery': record, 'recovery_only_mode': current_mode(settings)}


def apply(root, settings, factory, cycle_ids, *, hours=24, recovery_only=False):
    from .pipeline_control import operate, service_state
    plan = describe(settings, factory, cycle_ids, hours=hours)
    current = plan['current_recovery']
    mode = plan.get('recovery_only_mode') or {}
    mode_ready = not recovery_only or (mode.get('enabled') and mode.get('cycle_ids') == sorted(set(cycle_ids))
            and mode.get('release_ids') == plan['release_ids'])
    if (current and current.get('enabled') and current['cycle_ids'] == plan['cycle_ids']
            and aware(current['expires_at']) > datetime.now(UTC) and not plan['input_refresh']['changed'] and mode_ready):
        return {**plan, 'status': 'already_registered', 'recovery': current}
    active, stopped = False, False
    try:
        with quiescent(settings, factory):
            active = service_state()['state'] == 'active'
            if active:
                stopped = True
                operate(root, 'stop')
        return register_stopped(root, settings, factory, cycle_ids, hours=hours, recovery_only=recovery_only)
    finally:
        if active and stopped:
            operate(root, 'start')


def command(root, argv):
    import argparse

    from .db import build_session_factory
    from .pipeline_control import bootstrap
    parser = argparse.ArgumentParser(prog='background recover schedule')
    parser.add_argument('--cycles', required=True, help='Explicit cycle IDs separated by commas')
    parser.add_argument('--hours', type=int, default=24, choices=range(1,25))
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--recovery-only', action='store_true', help='Hold new regular work until explicitly resumed')
    parser.add_argument('--brief', action='store_true', help='Show counts, paid budget and recovery expiry')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--cached-only', action='store_true', help='Consume saved responses only; no HTTP or model calls')
    modes.add_argument('--bounded-paid', action='store_true', help='Approved 35 jobs; 100 new paid attempts; 15 minutes; no scheduler')
    parser.add_argument('--max-jobs', type=int, default=100, choices=range(1,101), metavar='1..100')
    parser.add_argument('--seconds', type=int, default=None, choices=range(1,901), metavar='1..900')
    args = parser.parse_args(argv)
    factory = None
    try:
        chosen = [int(value) for value in args.cycles.split(',')]
        root, settings = bootstrap(root)
        factory = build_session_factory(settings.database_url, create_schema=False)
        if args.bounded_paid:
            from .bounded_recovery import run
            result = run(root, settings, factory, chosen, apply=args.apply, seconds=args.seconds or 900,
                max_jobs=args.max_jobs)
            print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
            return 0
        if args.cached_only:
            from .cached_recovery import run
            result = run(root, settings, factory, chosen, apply=args.apply,
                max_jobs=args.max_jobs, seconds=args.seconds or 300)
            print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
            return 0
        result = apply(root, settings, factory, chosen, hours=args.hours, recovery_only=args.recovery_only) if args.apply else describe(
            settings, factory, chosen, hours=args.hours)
        if args.brief:
            status = result.get('status', 'plan')
            if args.apply:
                result = describe(settings, factory, chosen, hours=args.hours)
            retained = result.get('current_recovery') or {}
            inputs = result['input_refresh']
            result = {'status': status, 'cycles': result['cycles'], 'paid_budget': result['paid_budget'],
                'comment_progress': result.get('comment_progress', []),
                'recovery_only_mode': result.get('recovery_only_mode'),
                'input_repair': {'candidates': len(inputs['changed']), 'skipped': len(inputs['skipped']),
                                 'blocked_reason': inputs.get('blocked_reason')},
                'recovery': {k: retained[k] for k in ('id','enabled','cycle_ids','expires_at') if k in retained},
                'paid_limit_changed': False, 'new_model_calls': 0}
            if retained:
                active = retained.get('enabled') and aware(retained['expires_at']) > datetime.now(UTC)
                result['recovery']['active'] = bool(active)
                result['recovery']['expires_at_local'] = aware(retained['expires_at']).astimezone(
                    ZoneInfo(settings.feed_timezone)).isoformat()
                result['recovery']['state'] = ('expired_or_disabled' if not active else
                    'waiting_for_paid_budget' if result['paid_budget']['blocked'] else
                    'eligible_subject_to_dispatch_policy')
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 0
    except Exception as exc:  # noqa: BLE001 - no credential-bearing provider/DB messages
        import re
        reason = str(exc) if isinstance(exc, ValueError) and re.fullmatch('[a-z0-9_]+', str(exc)) else type(exc).__name__
        print('SELECTED RECOVERY: '+reason)
        return 1
    finally:
        if factory:
            factory.kw['bind'].dispose()
