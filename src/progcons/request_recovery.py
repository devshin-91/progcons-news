"""Explicit, idempotent forks of known failed requests. No provider calls."""
from __future__ import annotations

import json
import re
import time

from .llm_state import digest

RECOVERABLE = {'refusal', 'policy_blocked', 'content_filter', 'invalid_saved_output',
               'max_output_tokens', 'paid_backups_unavailable', 'batch_wait_limit',
               'batch_cancelled', 'batch_expired', 'batch_failed', 'batch_request_failed',
               'invalid_json', 'missing_output', 'comment_id_mismatch'}


def fork_failed(state, keys, *, apply=False):
    """All-or-nothing local transaction. Paid ledgers and failed rows stay immutable."""
    keys = sorted(set(keys))
    if not keys or any(not re.fullmatch('[a-f0-9]{64}', key) for key in keys):
        raise ValueError('explicit_request_keys_required')
    plan = []
    with state.db() as db:
        db.execute('BEGIN IMMEDIATE')
        for key in keys:
            row = db.execute('SELECT * FROM llm_requests WHERE key=?', (key,)).fetchone()
            if not row or row['status'] != 'failed' or row['error'] not in RECOVERABLE:
                raise ValueError('request_is_not_a_recoverable_known_failure:' + key)
            if db.execute("SELECT 1 FROM llm_paid_attempts WHERE request_key=? "
                          "AND status IN ('running','unknown','completed')", (key,)).fetchone():
                raise ValueError('paid_outcome_not_safe_for_recovery:' + key)
            group = db.execute('SELECT status FROM llm_batches WHERE id=?', (row['group_id'],)).fetchone()
            if group and group[0] not in {'completed', 'failed', 'expired', 'cancelled'}:
                raise ValueError('remote_batch_not_terminal:' + key)
            target = digest({'failed_request_recovery': 1, 'parent': key})
            existing = db.execute('SELECT target_key FROM llm_request_recoveries WHERE source_key=?', (key,)).fetchone()
            if existing and existing[0] != target:
                raise ValueError('conflicting_recovery')
            item = {'source_key': key, 'target_key': target, 'reason': row['error'],
                    'already_recovered': existing is not None}
            plan.append(item)
            if apply and not existing:
                now = time.time()
                db.execute('INSERT INTO llm_request_recoveries VALUES (?,?,?)', (key, target, now))
                db.execute("INSERT INTO llm_requests(key,status,options,created,updated) "
                           "VALUES (?,'free_retry',?,?,?)", (target, row['options'], now, now))
                meta = db.execute('SELECT * FROM llm_request_meta WHERE key=?', (key,)).fetchone()
                if meta:
                    db.execute('INSERT INTO llm_request_meta VALUES (?,?,?,?)',
                               (target, meta['schema_name'], meta['model'], meta['context']))
                db.execute("INSERT INTO llm_events(request_key,kind,at,details) VALUES (?,'failure_recovery_forked',?,?)",
                           (key, now, json.dumps({'target_key': target, 'reason': row['error']})))
    return plan
