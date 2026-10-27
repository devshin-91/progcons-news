"""Fresh bounded probes followed by selective, backed-up routing-state repair."""
from __future__ import annotations

import json
import re
import time

from .common import Report, readonly_state, write_json
from .harvest import backup_state, worker_lock
from .providers import check_providers
from .resume import ensure_batch_paused


def routing_snapshot(path):
    with readonly_state(path) as db:
        return {row['key']: row['value'] for row in db.execute('SELECT key,value FROM routing_state')}


def proposed_changes(settings, verified, before):
    from progcons.free_provider_limits import cooldown_decision, merge_quota
    from progcons.llm_state import digest
    now, changes = time.time(), {}
    for provider in verified['providers']:
        name = provider['provider']
        key = getattr(settings, name+'_api_key')
        if not key:
            continue
        scope = name + ':' + digest(key)[:16]
        checks = provider['checks']
        success = [c for c in checks if c['state'] == 'CALLABLE_FOR_SMALL_STRUCTURED_REQUEST']
        remaining = provider.get('key_quota', {}).get('free_model_daily_requests', {}).get('remaining')
        if name == 'openrouter' and success and remaining is not None and remaining > 0:
            changes['cool:' + scope] = None
        for check in checks:
            model, status = check['model'], check['state']
            health_key = 'health:' + scope + ':' + model
            health = json.loads(before.get(health_key, '{}'))
            if status == 'CALLABLE_FOR_SMALL_STRUCTURED_REQUEST':
                health.update(status='available', last_success_at=now, unavailable_until=0)
                changes[health_key] = json.dumps(health)
                changes['cool:' + scope + ':' + model] = None
                quota_key = 'quota:' + scope + ':' + model
                quota = json.loads(before.get(quota_key, '{}'))
                if name == 'groq':
                    changes[quota_key] = json.dumps(merge_quota(quota, check.get('evidence', {}), now=now))
            elif status == 'MODEL_OR_ENDPOINT_UNAVAILABLE_FOR_THIS_KEY':
                until = now+settings.llm_model_unavailable_retry_seconds
                health.update(status='unavailable', classification=status, unavailable_until=until,
                              evidence=check.get('evidence', {}), last_error_at=now)
                changes[health_key] = json.dumps(health)
                changes['cool:' + scope + ':' + model] = json.dumps(until)
            elif status == 'PROVIDER_SERVER_OR_CAPACITY_ERROR':
                evidence = check.get('evidence', {})
                _target, delay, classification = cooldown_decision(name, evidence, None, settings)
                health.update(last_error_at=now, classification=classification, evidence=evidence)
                changes[health_key] = json.dumps(health)
                cool_key = 'cool:' + scope + ':' + model
                changes[cool_key] = json.dumps(max(json.loads(before.get(cool_key, '0')), now+delay))
    return {key: value for key, value in changes.items() if before.get(key) != value}


def repair_providers(settings, report, *, apply=False, probe=None):
    from progcons.llm_state import RouterState

    probe = probe or check_providers
    ensure_batch_paused()
    path = settings.llm_state_file.resolve()
    with worker_lock(path):
        before = routing_snapshot(path)
        child = Report(report.path, 'providers', parent=report.path / 'steps')
        probe(settings, child, probe_limit=12)
        ensure_batch_paused()
        changes = proposed_changes(settings, child.data, before)
        report.save('RUNNING', mode='apply' if apply else 'plan', probe_report=str(child.path),
                    provider_checks=child.data['providers'], proposed_keys=len(changes),
                    actions=[{'field': key.split(':', 3)[0], 'provider': key.split(':', 3)[1],
                              'model': key.split(':', 3)[3] if len(key.split(':', 3)) == 4 else None,
                              'operation': 'remove' if value is None else 'update'} for key, value in changes.items()],
                    scope='selective_provider_routing_state_only_no_resume_or_publish')
        # Only opaque state-key suffixes are logged. Never dump values/prompts.
        report.event('provider_repair_plan', changes=len(changes),
                     provider_cooldown_removals=sum(value is None and len(key.split(':', 3)) == 3
                                                    for key, value in changes.items()), apply=apply)
        if not apply:
            report.save('PASS', applied=False)
            return 'PASS'
        backup = report.path / 'router-before.sqlite3'
        backup_state(path, backup)
        write_json(report.path / 'routing-repair.json', {
            'version': 1, 'changes': {key: {'before': before.get(key), 'after': value}
                                     for key, value in changes.items()}})
        state = RouterState(settings)
        with state.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for key in changes:
                row = db.execute('SELECT value FROM routing_state WHERE key=?', (key,)).fetchone()
                if (row[0] if row else None) != before.get(key):
                    raise RuntimeError('routing_state_changed_during_probe_no_repair_applied')
            for key, value in changes.items():
                if value is None:
                    db.execute('DELETE FROM routing_state WHERE key=?', (key,))
                else:
                    db.execute('INSERT OR REPLACE INTO routing_state VALUES (?,?)', (key, value))
        state.event('provider_state_repaired', count=len(changes))
        report.save('PASS', applied=True, changed_keys=len(changes), backup=str(backup))
        report.event('provider_repair_finished', status='PASS', changed_keys=len(changes), backup=str(backup))
        return 'PASS'


def undo_repair(settings, report, directory, *, apply=False):
    from progcons.llm_state import RouterState

    ensure_batch_paused()
    plan = json.loads((directory / 'routing-repair.json').read_text())
    if plan.get('version') != 1 or not isinstance(plan.get('changes'), dict):
        raise RuntimeError('invalid_provider_repair_file')
    changes = plan['changes']
    if not all(re.fullmatch(r'(?:cool|health|quota):(?:openrouter|groq|gemini):[0-9a-f]{16}(?::[\w./:\-]+)?', key)
               and isinstance(value, dict) and set(value) == {'before', 'after'}
               and all(v is None or isinstance(v, str) for v in value.values()) for key, value in changes.items()):
        raise RuntimeError('invalid_provider_repair_keys_or_values')
    with worker_lock(settings.llm_state_file.resolve()):
        current = routing_snapshot(settings.llm_state_file)
        if any(current.get(key) not in {value['before'], value['after']} for key, value in changes.items()):
            raise RuntimeError('routing_state_changed_since_repair_no_rollback_applied')
        report.save('RUNNING', mode='apply' if apply else 'plan', changed_keys=len(changes),
                    scope='restore_only_provider_repair_keys_preserve_requests_and_results')
        if apply:
            backup_state(settings.llm_state_file, report.path / 'router-before.sqlite3')
            state = RouterState(settings)
            with state.db() as db:
                db.execute('BEGIN IMMEDIATE')
                for key, value in changes.items():
                    row = db.execute('SELECT value FROM routing_state WHERE key=?', (key,)).fetchone()
                    if (row[0] if row else None) not in {value['before'], value['after']}:
                        raise RuntimeError('routing_state_changed_since_repair_no_rollback_applied')
                for key, value in changes.items():
                    if value['before'] is None:
                        db.execute('DELETE FROM routing_state WHERE key=?', (key,))
                    else:
                        db.execute('INSERT OR REPLACE INTO routing_state VALUES (?,?)', (key, value['before']))
            state.event('provider_state_repair_undone', count=len(changes))
        report.save('PASS', applied=apply)
        report.event('provider_repair_undo_finished', status='PASS', applied=apply, changed_keys=len(changes))
        return 'PASS'
