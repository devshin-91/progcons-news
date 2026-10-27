"""Wait for saved dependencies rather than replaying an unchanged aggregate."""
from __future__ import annotations

import time


def resolve_key(db, key):
    seen = set()
    while key and key not in seen:
        seen.add(key)
        row = db.execute('SELECT target_key FROM llm_request_recoveries WHERE source_key=?', (key,)).fetchone()
        if not row:
            return key
        key = row[0]
    if key:
        raise ValueError('request_recovery_cycle')
    return key


def resolved_request(state, key):
    with state.db() as db:
        resolved = resolve_key(db, key)
    return state.request(resolved) if resolved else None


def field(job, name):
    return job.get(name) if isinstance(job, dict) else getattr(job, name, None)


def frontier_keys(saved, job):
    if not isinstance(saved, dict):
        return []
    expected = {k: field(job, k) for k in ('release_id', 'topic_id', 'input_hash')}
    expected['job_id'] = field(job, 'job_id') or field(job, 'id')
    if any(v is None for v in expected.values()) or not expected['input_hash'] or saved.get('scope') != expected:
        return []
    keys = saved.get('keys')
    return list(dict.fromkeys(keys)) if isinstance(keys, list) and all(isinstance(k, str) for k in keys) else []


def dependencies(state, job):
    saved = state.get(f"comment_frontier_v32:{field(job, 'release_id')}:{field(job, 'topic_id')}")
    return [(key, resolved_request(state, key)) for key in frontier_keys(saved, job)]


def unknown_dependency(state, job):
    if field(job, 'status') != 'waiting_batch':
        return False
    key = (field(job, 'error') or '').removeprefix('batch_pending:')
    if (resolved_request(state, key) or {}).get('status') == 'backup_unknown':
        return True
    return any((row or {}).get('status') == 'backup_unknown' for _key, row in dependencies(state, job))


def completed_frontier(state, job):
    rows = dependencies(state, job)
    return bool(rows) and all((row or {}).get('status') == 'completed' for _key, row in rows)


def ready(settings, state, job, request):
    """No inference, request resets, or completed-result changes in an admission check."""
    if unknown_dependency(state, job):
        return False, 'unknown_dependency_review'
    if request['status'] in {'completed', 'failed'}:
        return True, 'representative_terminal'
    rows = dependencies(state, job)
    if rows:
        statuses = [(row or {}).get('status') for _key, row in rows]
        if all(status in {'completed', 'failed'} for status in statuses):
            return True, 'dependencies_terminal'
        if all(status in {'completed', 'failed', 'backup_queued', 'queued', 'submitted',
                          'in_progress', 'validating', 'submission_unknown'} for status in statuses):
            return False, 'dependencies_pending'
    elif request['status'] not in {'free_retry', 'free_running'}:
        return False, 'representative_pending'
    # Free retries may need wall-clock budget/cooldown expiry checks. Keep a
    # bounded probe so an unchanged checkpoint cannot strand unfinished work.
    name = f"resume_probe_v41:{field(job, 'id') or field(job, 'job_id')}:{field(job, 'input_hash')}"
    now = time.time()
    previous = state.get(name)
    interval = max(10, min(30, settings.llm_free_total_seconds))
    if isinstance(previous, (int, float)) and 0 <= now - previous < interval:
        return False, 'free_probe_backoff'
    state.set(name, now)
    return True, 'free_probe_due'


def note(settings, state, job, reason):
    marker = f"resume_hold_v41:{field(job, 'id') or field(job, 'job_id')}:{field(job, 'input_hash')}"
    if state.get(marker) == reason:
        return
    state.set(marker, reason)
    from .analysis_live import append
    append(settings, 'analysis_resume_held', job_id=field(job, 'id') or field(job, 'job_id'),
        release_id=field(job, 'release_id'), topic_id=field(job, 'topic_id'), reason=reason)
