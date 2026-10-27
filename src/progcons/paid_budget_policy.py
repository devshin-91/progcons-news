"""Explicit daily-call cap control; preserve usage and every request identity."""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

KEY = 'paid_daily_limit_v35'


def unlimited(db):
    row = db.execute('SELECT value FROM routing_state WHERE key=?', (KEY,)).fetchone()
    try:
        value = json.loads(row[0]) if row else None
    except (ValueError, TypeError):
        return False
    return (isinstance(value, dict) and type(value.get('version')) is int
            and value['version'] == 1 and value.get('mode') == 'unlimited')


def describe(settings, db, *, now=None):
    actual = now or datetime.now(UTC)
    start = actual.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    used = db.execute('SELECT count(*) FROM llm_paid_attempts WHERE started>=?',
                      (start.timestamp(),)).fetchone()[0]
    uncapped = unlimited(db)
    limit = None if uncapped else settings.llm_paid_backup_daily_request_limit
    resets = start + timedelta(days=1)
    return {'used': used, 'limit': limit,
            'configured_limit': settings.llm_paid_backup_daily_request_limit,
            'remaining': None if uncapped else max(0, limit-used),
            'unlimited': uncapped, 'blocked': not uncapped and used >= limit,
            'resets_at': resets.isoformat(),
            'resets_at_local': resets.astimezone(ZoneInfo(settings.feed_timezone)).isoformat(),
            'day_timezone': 'UTC'}


def status(settings):
    path = Path(settings.llm_state_file).resolve()
    if not path.is_file():
        raise ValueError('routing_ledger_missing')
    with sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=5) as db:
        return describe(settings, db)


def change(settings, *, disable, apply=False):
    current = status(settings)
    if not apply:
        return {'status': 'plan', 'current': current, 'requested_unlimited': disable,
                'new_model_calls': 0, 'service_restarted': False}
    # Use the existing ledger, not a new RouterState/schema. BEGIN IMMEDIATE
    # serializes policy changes with the worker's durable paid reservation.
    path = Path(settings.llm_state_file).resolve()
    with sqlite3.connect(path.as_uri()+'?mode=rw', uri=True, timeout=5) as db:
        db.execute('BEGIN IMMEDIATE')
        if unlimited(db) == disable:
            result = 'unchanged'
        else:
            record = {'version': 1, 'mode': 'unlimited' if disable else 'configured',
                      'id': uuid.uuid4().hex, 'changed_at': datetime.now(UTC).isoformat()}
            db.execute('INSERT OR REPLACE INTO routing_state(key,value) VALUES (?,?)',
                       (KEY, json.dumps(record)))
            db.execute('INSERT INTO llm_events(request_key,kind,at,details) VALUES (?,?,?,?)',
                       (None, 'paid_budget_policy_changed', time.time(), json.dumps(record)))
            result = 'applied'
        effective = describe(settings, db)
    from .analysis_live import append
    append(settings, 'paid_budget_policy', paid_used=effective['used'],
           paid_limit=effective['limit'], paid_remaining=effective['remaining'],
           paid_unlimited=effective['unlimited'], reason='daily_cap_disabled' if disable else 'daily_cap_enabled')
    return {'status': result, 'paid_budget': effective, 'new_model_calls': 0,
            'service_restarted': False, 'completed_results_reset': False,
            'usage_history_reset': False, 'recovery_expiry_extended': False}


def command(root, args):
    from .pipeline_control import bootstrap
    parser = argparse.ArgumentParser(prog='background budget schedule')
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--disable', action='store_true', help='Remove the daily paid-call cap')
    action.add_argument('--enable', action='store_true', help='Restore the configured daily cap')
    parser.add_argument('--apply', action='store_true')
    parsed = parser.parse_args(args)
    if parsed.apply and not (parsed.disable or parsed.enable):
        parser.error('--apply requires --disable or --enable')
    settings = bootstrap(root)[1]
    result = (change(settings, disable=parsed.disable, apply=parsed.apply)
              if parsed.disable or parsed.enable else {'status': 'status', 'paid_budget': status(settings)})
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
