"""Durable fence for retired cycles and one explicitly scoped fresh canary."""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

KEY = 'fresh_canary_v47'
_manager = ContextVar('fresh_manager_nonce', default=None)
_inputs = ContextVar('fresh_input_cycle', default=None)
TERMINAL = {'finished', 'interrupted', 'expired', 'blocked'}


def read(settings, state=None):
    if state is not None:
        value = state.get(KEY)
    else:
        configured = getattr(settings, 'llm_state_file', None)
        if configured is None:
            return None
        path = Path(configured)
        if not path.is_file():
            return None
        try:
            with sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=5) as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name='routing_state'").fetchone():
                    return None
                row = db.execute('SELECT value FROM routing_state WHERE key=?', (KEY,)).fetchone()
                value = json.loads(row[0]) if row else None
        except (OSError, sqlite3.Error, ValueError):
            return {'phase': 'blocked', 'invalid': True}
    if value is not None and (not isinstance(value, dict) or value.get('version') != 47
            or not isinstance(value.get('retired_cycles'), list) or not isinstance(value.get('retired_releases'), list)):
        return {'phase': 'blocked', 'invalid': True}
    return value


def expired(value, *, now=None):
    if (time.time() if now is None else now) >= value['deadline']:
        return True
    if value.get('boot_id'):
        from .bounded_recovery import boot_id
        if value['boot_id'] != boot_id():
            return True
    return value.get('deadline_monotonic') is not None and time.monotonic() >= value['deadline_monotonic']


def gate_value(value, context, *, now=None):
    if value is None:
        return None
    if value.get('invalid'):
        return False, 'fresh_state_unavailable'
    if (context.get('cycle_id') in value['retired_cycles']
            or context.get('release_id') in value['retired_releases']
            or type(context.get('cycle_id')) is int and context['cycle_id'] <= value.get('cycle_watermark', -1)
            or type(context.get('release_id')) is int and context['release_id'] <= value.get('release_watermark', -1)):
        return False, 'retired_cycle_no_new_calls'
    if value['phase'] == 'promoted':
        return None
    if value['phase'] != 'running':
        return False, 'fresh_canary_not_running'
    if expired(value, now=now):
        return False, 'fresh_canary_expired'
    if context.get('cycle_id') != value.get('cycle_id') or value.get('cycle_id') is None:
        return False, 'fresh_canary_other_scope'
    return True, 'fresh_canary_scope'


def scope(settings, context, state=None):
    return gate_value(read(settings, state), context)


def hold_manager(settings):
    value = read(settings)
    if value is None or value.get('phase') == 'promoted':
        return None
    # Only the manually launched Manager child can create the single new cycle.
    return not (not value.get('invalid') and value['phase'] == 'waiting'
        and value.get('nonce') == _manager.get() and not expired(value))


@contextmanager
def manager_permit(nonce):
    token = _manager.set(nonce)
    try:
        yield
    finally:
        _manager.reset(token)


def manager_window(settings, now=None):
    """Explicit one-off window, visible only inside the permitted Manager child."""
    value = read(settings)
    if not value or not value.get('manual_start'):
        return None
    if (value.get('invalid') or value.get('nonce') != _manager.get()
            or value.get('phase') != 'waiting' or expired(value)):
        return None
    from datetime import UTC, datetime

    from .category_agents import CycleWindow
    return CycleWindow(datetime.fromisoformat(value['window_key']),
        datetime.fromtimestamp(value['window_end'], UTC),
        datetime.fromtimestamp(value['source_start'], UTC),
        datetime.fromtimestamp(value['start_at'], UTC))


def operational_cycle(settings, cycle_id):
    value = read(settings)
    return bool(value and not value.get('invalid') and type(cycle_id) is int
        and cycle_id > value.get('cycle_watermark', -1)
        and (value['phase'] == 'promoted' or value.get('cycle_id') == cycle_id and value['phase'] == 'running'))


@contextmanager
def input_scope(settings, cycle_id):
    allowed = operational_cycle(settings, cycle_id)
    token = _inputs.set(cycle_id if allowed else None)
    try:
        yield
    finally:
        _inputs.reset(token)


def new_input(settings):
    return _inputs.get() is not None


def bind_cycle(settings, cycle_id, window_key):
    nonce = _manager.get()
    if nonce is None:
        return
    from .llm_state import RouterState
    state = RouterState(settings)
    with state.db() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT value FROM routing_state WHERE key=?', (KEY,)).fetchone()
        value = json.loads(row[0]) if row else None
        if (not value or value.get('nonce') != nonce or value['phase'] != 'waiting'
                or value['window_key'] != window_key or value.get('cycle_id') is not None
                or cycle_id <= value['cycle_watermark'] or expired(value)):
            raise ValueError('fresh_cycle_binding_refused')
        value.update(phase='running', cycle_id=cycle_id, started_at=time.time())
        mode = json.loads(db.execute("SELECT value FROM routing_state WHERE key='recovery_only_v31'").fetchone()[0])
        mode.update(cycle_ids=[cycle_id], release_ids=[], reason='fresh_canary_only', automatic_regular_resume=False)
        db.execute('UPDATE routing_state SET value=? WHERE key=?', (json.dumps(value), KEY))
        db.execute("UPDATE routing_state SET value=? WHERE key='recovery_only_v31'", (json.dumps(mode),))


def bind_release(settings, cycle_id, release_id):
    from .llm_state import RouterState
    value = read(settings)
    if not value or value.get('invalid') or value.get('cycle_id') != cycle_id or value['phase'] != 'running':
        return
    state = RouterState(settings)
    with state.db() as db:
        db.execute('BEGIN IMMEDIATE')
        value = json.loads(db.execute('SELECT value FROM routing_state WHERE key=?', (KEY,)).fetchone()[0])
        if value.get('cycle_id') != cycle_id or value['phase'] != 'running' or release_id <= value.get('release_watermark', -1):
            raise ValueError('fresh_release_binding_refused')
        mode = json.loads(db.execute("SELECT value FROM routing_state WHERE key='recovery_only_v31'").fetchone()[0])
        value['release_ids'] = sorted(set(value.get('release_ids', [])) | {release_id})
        mode['release_ids'] = value['release_ids']
        db.execute('UPDATE routing_state SET value=? WHERE key=?', (json.dumps(value), KEY))
        db.execute("UPDATE routing_state SET value=? WHERE key='recovery_only_v31'", (json.dumps(mode),))


def reserve_paid(db, context):
    """Called inside the existing paid-attempt BEGIN IMMEDIATE, immediately before INSERT."""
    row = db.execute('SELECT value FROM routing_state WHERE key=?', (KEY,)).fetchone()
    if not row:
        return True
    value = json.loads(row[0])
    decision = gate_value(value, context)
    if decision is not None and not decision[0]:
        return False
    if value['phase'] == 'promoted':
        return True
    from .model_routing_policy import cycle_limit
    limit = cycle_limit(None, value['maximum_paid_attempts'], db=db)
    if limit is not None and value['paid_reserved'] >= limit:
        return False
    value['paid_reserved'] += 1
    db.execute('UPDATE routing_state SET value=? WHERE key=?', (json.dumps(value), KEY))
    return True


def summary(value):
    if not value:
        return None
    keys = ('version', 'phase', 'cycle_id', 'release_ids', 'start_at', 'deadline', 'paid_reserved',
            'maximum_paid_attempts', 'finished_at', 'stop_reason', 'pid', 'process_start', 'report_file', 'retired_cycles',
            'transition_version', 'previous_cycle_id', 'operator_closed_cycles')
    from datetime import datetime
    from zoneinfo import ZoneInfo
    result = {k: value.get(k) for k in keys}
    for key in ('start_at', 'deadline'):
        result[key+'_local'] = datetime.fromtimestamp(value[key], ZoneInfo('Asia/Seoul')).isoformat() if value.get(key) else None
    return result


def request_filter(value):
    """SQL predicate for maintenance, keeping retired request rows untouched."""
    if value is None:
        return '', ()
    if value.get('invalid'):
        return ' AND 0', ()
    cycles, releases = value['retired_cycles'], value['retired_releases']
    terms = ["coalesce(json_extract(context,'$.cycle_id'),-1) NOT IN ("+','.join('?' for _ in cycles)+')',
        "coalesce(json_extract(context,'$.release_id'),-1) NOT IN ("+','.join('?' for _ in releases)+')']
    args = [*cycles, *releases]
    terms.extend(["coalesce(json_extract(context,'$.cycle_id'),?)>?",
        "coalesce(json_extract(context,'$.release_id'),?)>?"])
    ceiling = value.get('cycle_watermark', -1)
    release_ceiling = value.get('release_watermark', -1)
    args.extend([ceiling+1, ceiling, release_ceiling+1, release_ceiling])
    if value['phase'] != 'promoted':
        terms.append("json_extract(context,'$.cycle_id')=?")
        args.append(value.get('cycle_id') or -1)
    return ' AND key IN (SELECT key FROM llm_request_meta WHERE '+' AND '.join(terms)+')', tuple(args)


def annotate_cycles(report, value):
    if not value or value.get('phase') in {'preparing', 'blocked'}:
        return
    for cycle in report.get('cycles', []):
        jobs = [j for a in cycle.get('agents', []) for j in a.get('pipeline', {}).get('jobs', [])]
        if cycle['cycle_id'] in value.get('operator_closed_cycles', []):
            cycle['status'], cycle['phase'] = 'archived', 'stopped'
            cycle['operator_closed'] = True
            cycle['operator_closed_reason'] = 'incomplete_preserved_for_next_cycle'
            cycle['operator_closed_pending_jobs'] = sum(j['status'] not in {'ready', 'excluded'} for j in jobs)
            if cycle.get('timing'):
                cycle['timing'].update(state='operator_closed', all_analysis_complete=False)
            continue
        if (cycle['cycle_id'] in value.get('retired_cycles', []) and jobs
                and all(j['status'] in {'ready', 'excluded'} for j in jobs)):
            cycle['status'], cycle['phase'] = 'archived', 'stopped'
            cycle['operator_closed'] = True
            if cycle.get('timing'):
                cycle['timing'].update(state='operator_closed', all_analysis_complete=False)
