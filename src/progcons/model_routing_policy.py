"""Luna-first operations; free inference requires an explicit experiment opt-in."""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
from pathlib import Path

# Existing atomic admission checks continue to read the same policy row.
KEY = 'model_routing_policy_v48'
MODES = ('operations', 'experiment')
FALLBACKS = ('anthropic', 'gemini_paid')


def make_policy(mode='operations', *, free_enabled=False, paid_fallbacks=(),
                cycle_limit=None, issue_limit=None):
    # Compatibility for older programmatic callers, not public CLI modes.
    if mode in {'paid_only', 'free_first', 'luna_only'}:
        free_enabled = mode == 'free_first'
        paid_fallbacks = FALLBACKS if mode != 'luna_only' else ()
        mode = 'experiment' if free_enabled else 'operations'
    if (mode not in MODES or type(free_enabled) is not bool
            or mode != 'experiment' and free_enabled
            or not isinstance(paid_fallbacks, (list, tuple))
            or any(p not in FALLBACKS for p in paid_fallbacks)
            or len(set(paid_fallbacks)) != len(paid_fallbacks)
            or any(n is not None and (type(n) is not int or n < 1)
                   for n in (cycle_limit, issue_limit))):
        raise ValueError('invalid_model_routing_policy')
    return {'version':50, 'mode':mode, 'free_enabled':free_enabled,
            'paid_fallbacks':[p for p in FALLBACKS if p in paid_fallbacks],
            'cycle_limit':cycle_limit, 'issue_limit':issue_limit}


def stored(settings=None, *, db=None):
    if db is None:
        path = getattr(settings, 'llm_state_file', None)
        if path is None or not Path(path).is_file():
            return None
        with sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True, timeout=5) as conn:
            return stored(db=conn)
    row = db.execute('SELECT value FROM routing_state WHERE key=?', (KEY,)).fetchone()
    return json.loads(row[0]) if row else None


def normalize(value):
    if (not isinstance(value, dict) or type(value.get('version')) is not int
            or not {'mode','cycle_limit','issue_limit'}.issubset(value)):
        raise ValueError('invalid_model_routing_policy')
    if value['version'] == 48 and value['mode'] in {'free_first','paid_only','luna_only'}:
        return make_policy(value['mode'], cycle_limit=value['cycle_limit'], issue_limit=value['issue_limit'])
    if (value['version'] != 50 or value['mode'] not in MODES
            or not {'free_enabled','paid_fallbacks'}.issubset(value)):
        raise ValueError('invalid_model_routing_policy')
    return make_policy(value['mode'], free_enabled=value['free_enabled'], paid_fallbacks=value['paid_fallbacks'],
                       cycle_limit=value['cycle_limit'], issue_limit=value['issue_limit'])


def current(settings=None, *, db=None):
    value = stored(settings, db=db)
    return normalize(value) if value is not None else None


def effective(settings=None, *, db=None):
    return current(settings, db=db) or make_policy()


def free_enabled(settings):
    value = effective(settings)
    return value['mode'] == 'experiment' and value['free_enabled']


def cycle_limit(settings, legacy, *, db=None):
    value = current(settings, db=db)
    return value['cycle_limit'] if value else legacy


def providers(settings):
    return ('openai_direct', *effective(settings)['paid_fallbacks'])


def paid_tick_wall_seconds(settings, remaining):
    from .operations_policy import current as operations_current
    policy = operations_current(settings)
    soft = (min(settings.llm_paid_backup_tick_seconds, policy['paid_tick_seconds'])
            if policy else settings.llm_paid_backup_tick_seconds)
    return max(0.001, min(remaining, soft + settings.llm_paid_backup_timeout_seconds + 10))


def change(settings, *, mode, free_enabled=False, paid_fallbacks=(), cycle_limit=None, issue_limit=None, apply=False):
    value = make_policy(mode, free_enabled=free_enabled, paid_fallbacks=paid_fallbacks,
                        cycle_limit=cycle_limit, issue_limit=issue_limit)
    result = {'policy':value, 'new_model_calls':0, 'scheduler_started':False,
              'unknown_requests_reissued':False, 'historical_limits_rewritten':False}
    if not apply:
        return {'status':'plan', **result}
    with sqlite3.connect(Path(settings.llm_state_file).resolve().as_uri()+'?mode=rw', uri=True, timeout=5) as db:
        db.execute('BEGIN IMMEDIATE')
        old = stored(db=db)
        if old is not None:
            normalize(old)
        if old != value:
            db.execute('INSERT OR REPLACE INTO routing_state VALUES (?,?)', (KEY,json.dumps(value)))
            db.execute('INSERT INTO llm_events(request_key,kind,at,details) VALUES (?,?,?,?)',
                       (None,'model_routing_policy_changed',time.time(),json.dumps(value)))
        from .paid_budget_policy import KEY as DAILY_KEY
        from .paid_budget_policy import unlimited
        daily_changed = not unlimited(db)
        if daily_changed:
            db.execute('INSERT OR REPLACE INTO routing_state VALUES (?,?)',
                (DAILY_KEY,json.dumps({'version':1,'mode':'unlimited','changed_at':time.time(),
                                      'reason':'explicit_v50_policy'})))
    return {'status':'applied' if old != value or daily_changed else 'unchanged', **result}


def migrate(settings, *, apply=False):
    old = stored(settings)
    value = normalize(old) if old is not None else make_policy()
    # An upgrade follows the new operations default. Reapplying v50 preserves
    # explicitly selected v50 experiments and fallback options.
    if old is not None and old.get('version') == 48:
        value.update(mode='operations',free_enabled=False)
    return change(settings, **{k:v for k,v in value.items() if k != 'version'}, apply=apply)


def status(settings):
    value = effective(settings)
    raw = stored(settings)
    result = {'policy':value, 'primary':'gpt-6-luna', 'provider_order':list(providers(settings)),
              'free_path_active':free_enabled(settings), 'new_model_calls':0,
              'stored_version':raw.get('version') if raw else None, 'providers':[]}
    path = Path(settings.llm_state_file).resolve()
    db = sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=5) if path.is_file() else None
    try:
        from .llm_state import digest
        for provider,credential,model in (
            ('openai_direct',settings.openai_api_key,'gpt-6-luna'),
            ('anthropic',settings.anthropic_api_key,settings.llm_anthropic_backup_model),
            ('gemini_paid',settings.gemini_paid_api_key,settings.llm_gemini_paid_backup_model)):
            if provider == 'gemini_paid' and db:
                row = db.execute('SELECT value FROM routing_state WHERE key=?',('paid_gemini_model_v37',)).fetchone()
                saved = json.loads(row[0]) if row else {}
                from .paid_model_gate import allowed
                if (saved.get('version') == 1 and allowed(saved.get('model'))
                        and saved.get('credential_digest') == digest(credential or '')):
                    model = saved['model']
            enabled = provider in result['provider_order']
            excluded = db.execute('SELECT reason FROM llm_model_exclusions WHERE provider=? AND model=?',
                ({'openai_direct':'openai','gemini_paid':'gemini'}.get(provider,provider),model)).fetchone() if db else None
            row = db.execute('SELECT value FROM routing_state WHERE key=?',
                ('cool:paid:'+provider+':'+digest(credential or '')[:16],)).fetchone() if db else None
            cooldown = float(json.loads(row[0])) if row else 0
            reason = ('disabled_by_policy' if not enabled else 'api_key_missing' if not credential else
                      'model_excluded' if excluded else 'availability_cooldown' if cooldown > time.time() else 'ready_to_attempt')
            result['providers'].append({'provider':provider,'model':model,'enabled':enabled,
                'credential_configured':bool(credential),'reason':reason,
                'exclusion_reason':excluded[0] if excluded else None,
                'cooldown_remaining_seconds':max(0,round(cooldown-time.time()))})
    finally:
        if db:
            db.close()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path.cwd())
    parser.add_argument('--mode',choices=MODES)
    parser.add_argument('--free',action='store_true',dest='free_enabled')
    parser.add_argument('--claude',action='store_true')
    parser.add_argument('--gemini',action='store_true')
    parser.add_argument('--cycle-limit',type=int)
    parser.add_argument('--issue-limit',type=int)
    parser.add_argument('--apply',action='store_true')
    args = parser.parse_args()
    options = {
        'free_enabled': args.free_enabled,
        'paid_fallbacks': [p for p, enabled in (('anthropic', args.claude), ('gemini_paid', args.gemini)) if enabled],
        'cycle_limit': args.cycle_limit,
        'issue_limit': args.issue_limit,
    }
    if args.mode is None and (args.apply or args.free_enabled or args.claude or args.gemini
                             or args.cycle_limit is not None or args.issue_limit is not None):
        parser.error('policy options require --mode')
    if args.mode is not None:
        try:
            make_policy(args.mode,**options)
        except ValueError:
            parser.error('--free requires --mode experiment; limits must be positive')
    from .pipeline_control import bootstrap, operation_lock
    root,settings = bootstrap(args.root)
    if args.mode is None:
        print(json.dumps(status(settings),ensure_ascii=False,indent=2))
        return
    if args.apply:
        from .policy_checkpoint import stopped_owners
        with operation_lock(root),stopped_owners(root,settings):
            result = change(settings,mode=args.mode,**options,apply=True)
    else:
        result = change(settings,mode=args.mode,**options)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__ == '__main__':
    main()
