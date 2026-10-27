"""Persist recovery-only operation independently of the scheduler process lifetime."""
from __future__ import annotations

import argparse
import json
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path

KEY = 'recovery_only_v31'


def current(settings, state=None):
    if state is not None:
        return state.get(KEY)
    path = getattr(settings, 'llm_state_file', None)
    if path is None or not Path(path).is_file():
        return None
    try:
        with sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True, timeout=5) as db:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='routing_state'").fetchone()
            if not exists:
                return None
            row = db.execute('SELECT value FROM routing_state WHERE key=?', (KEY,)).fetchone()
        value = json.loads(row[0]) if row else None
        if value is not None and (not isinstance(value,dict) or not isinstance(value.get('enabled'),bool)):
            raise ValueError('invalid_recovery_mode')
        return value
    except (OSError, ValueError, sqlite3.Error):
        return {'enabled': True, 'unknown': True, 'cycle_ids': [], 'release_ids': [],
                'reason': 'recovery_mode_state_unavailable'}


def scope_allowed(settings, context, state=None):
    from .fresh_policy import scope
    fresh = scope(settings, context, state)
    if fresh is not None:
        return fresh[0]
    mode = current(settings,state)
    if not mode or not mode.get('enabled'):
        return True
    if (context.get('research_run_id') is not None or context.get('research_job_id') is not None
            or context.get('role') == 'research'):
        return False
    return (context.get('cycle_id') in mode.get('cycle_ids', []) and
            (context.get('release_id') is None or context['release_id'] in mode.get('release_ids', [])))


def hold_new_work(settings, status=None, *, job='news-cycle'):
    from .fresh_policy import hold_manager
    fresh = hold_manager(settings)
    if fresh is False:
        return None
    if fresh:
        return {'status': 'held', 'reason': 'fresh_canary_single_cycle'}
    mode = current(settings)
    if not mode or not mode.get('enabled'):
        return None
    reason = mode.get('reason') if mode.get('unknown') else 'recovery_only_mode'
    if status is not None:
        status({'event':'schedule_job_skipped','job':job,'reason':reason})
    return {'status':'held','reason':reason,'selected_cycles':mode.get('cycle_ids',[])}


def set_mode(root, state, *, enabled, cycle_ids=(), release_ids=()):
    from .control_requests import save
    previous = state.get(KEY) or {}
    cycles, releases = sorted(set(cycle_ids)), sorted(set(release_ids))
    if enabled and (not cycles or not releases or any(i<1 for i in [*cycles,*releases])):
        raise ValueError('recovery_mode_requires_explicit_cycles_and_releases')
    if previous.get('enabled') == enabled and (not enabled or
            previous.get('cycle_ids') == cycles and previous.get('release_ids') == releases):
        return previous
    value = {'id':uuid.uuid4().hex,'enabled':enabled,'cycle_ids':cycles if enabled else previous.get('cycle_ids',[]),
             'release_ids':releases if enabled else previous.get('release_ids',[]),
             'changed_at':datetime.now(UTC).isoformat(),
             'reason':'operator_selected_recovery_only' if enabled else 'operator_resumed_regular_schedule',
             'automatic_regular_resume':False,'missed_cycles_replayed':False}
    folder = Path(root)/'logs/recovery-mode-v31'
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    save(folder/(value['id']+'.json'),value)
    state.set(KEY,value)
    return value


def change(root, settings, factory, *, enabled, cycle_ids=(), apply=False):
    from .selected_recovery import describe
    selected = describe(settings,factory,cycle_ids) if enabled else None
    result = {'status':'plan','current_mode':current(settings),'enable_recovery_only':enabled,
              'selected_cycles':list(cycle_ids),'scheduler_stopped':False,'new_model_calls':0}
    if not apply:
        return result
    from sqlalchemy import select

    from .db import advisory_lock, session_scope
    from .llm_state import RouterState
    from .models import ManagerCycle
    from .pipeline_control import operation_lock
    from .scheduler import _schedule_lock
    with operation_lock(root), advisory_lock(factory,'progcons-category-manager') as manager, \
            _schedule_lock(factory) as schedule:
        if not manager or not schedule:
            raise ValueError('active_owner_retry_after_checkpoint_no_service_stop')
        with session_scope(factory) as db:
            if db.scalar(select(ManagerCycle.id).where(ManagerCycle.status=='running').limit(1)):
                raise ValueError('manager_running_retry_after_completion_no_service_stop')
        result['current_mode'] = set_mode(root,RouterState(settings),enabled=enabled,
            cycle_ids=cycle_ids,release_ids=selected['release_ids'] if selected else [])
    result['status'] = 'applied'
    return result


def command(root, action, argv):
    from .db import build_session_factory
    from .pipeline_control import bootstrap
    parser = argparse.ArgumentParser(prog='background '+action+' schedule')
    parser.add_argument('--cycles', help='Comma-separated cycles; required for pause')
    parser.add_argument('--apply',action='store_true')
    args = parser.parse_args(argv)
    factory = None
    try:
        cycles = [int(x)for x in args.cycles.split(',')] if args.cycles else []
        if action == 'pause' and not cycles:
            raise ValueError('pause_requires_explicit_cycles')
        root,settings = bootstrap(root)
        factory = build_session_factory(settings.database_url,create_schema=False)
        print(json.dumps(change(root,settings,factory,enabled=action=='pause',cycle_ids=cycles,apply=args.apply),
                         ensure_ascii=False,indent=2))
        return 0
    except Exception as exc:  # noqa: BLE001 - private settings stay private
        import re
        reason = str(exc) if isinstance(exc,ValueError) and re.fullmatch('[a-z0-9_]+',str(exc)) else type(exc).__name__
        print('SCHEDULE MODE: '+reason)
        return 1
    finally:
        if factory:
            factory.kw['bind'].dispose()
