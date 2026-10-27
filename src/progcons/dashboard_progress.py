"""Sanitized worker observations. No router access from the web account."""
from __future__ import annotations

import json
from collections import Counter


def selected_ids(mode):
    if not isinstance(mode, dict) or mode.get('enabled') is not True:
        return []
    ids = mode.get('cycle_ids', [])
    return [v for v in ids if type(v) is int and v > 0][:100] if isinstance(ids, list) else []


def wait_kind(job, item, *, budget_blocked=False):
    if job.get('status') in {'ready', 'excluded', 'failed'}:
        return job['status']
    status = item.get('status')
    if status == 'backup_unknown':
        return 'outcome_unknown'
    if status == 'backup_queued':
        return 'paid_daily_limit' if budget_blocked else 'paid_direct_wait'
    if item.get('group_id') and status != 'completed':
        return 'remote_batch_wait'
    if status == 'completed':
        return 'checkpoint_resume'
    if job.get('hold_reason') == 'cached_response_missing':
        return 'response_missing'
    return 'analysis_running' if job.get('status') == 'running' else 'analysis_wait'


def enrich(report, db, requests):
    """Read from the worker's existing RO connection; never change a job or request."""
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    observations = {}
    if 'llm_events' in tables:
        for at, raw in db.execute("SELECT at,details FROM llm_events WHERE kind='comment_checkpoint_v32' ORDER BY id DESC"):
            try:
                value = json.loads(raw)
                topic = value['topic_id']
                if topic not in observations:
                    observations[topic] = {'observed_at': at, 'total_comments': value['total'],
                        'completed_comments': value['completed'], 'remaining_comments': value['waiting'],
                        'excluded_comments': value.get('excluded', 0), 'scope': 'latest_topic_checkpoint'}
            except (ValueError, KeyError, TypeError):
                continue
    counts = Counter()
    paid_running = {r[0] for r in db.execute("SELECT request_key FROM llm_paid_attempts WHERE status='running'")} if 'llm_paid_attempts' in tables else set()
    selected_jobs = []
    chosen = set(selected_ids(report.get('recovery_only_mode')))
    budget_blocked = report['llm'].get('paid_budget', {}).get('blocked', False)
    for cycle in report['cycles']:
        for agent in cycle['agents']:
            for job in agent.get('pipeline', {}).get('jobs', []):
                from .resume_checkpoint import resolve_key
                item = requests.get(resolve_key(db, job.get('request_key'))) or {}
                # A representative request may complete while the job waits on another dependency.
                kind = wait_kind(job, item, budget_blocked=budget_blocked)
                if item.get('status') == 'backup_queued' and job.get('request_key') in paid_running:
                    kind = 'paid_direct_running'
                if job.get('status') in {'waiting_batch', 'queued'}:
                    from .resume_checkpoint import frontier_keys
                    row = db.execute('SELECT value FROM routing_state WHERE key=?',
                        (f"comment_frontier_v32:{agent['pipeline'].get('release_id')}:{job['topic_id']}",)).fetchone()
                    try:
                        keys = frontier_keys(json.loads(row[0]) if row else None,
                            {**job, 'release_id': agent['pipeline'].get('release_id')})
                    except (TypeError, ValueError):
                        keys = []
                    if any((requests.get(resolve_key(db, k)) or {}).get('status') == 'backup_unknown' for k in keys):
                        kind = 'outcome_unknown'
                point = observations.get(job['topic_id'])
                job['analysis_progress'] = {'wait_kind': kind, 'request_updated_at': item.get('updated'),
                    'snapshot_at': report['observed_at'], 'comment_checkpoint': point,
                    'checkpoint_is_topic_history': True}
                if chosen and cycle['cycle_id'] not in chosen:
                    continue
                counts[kind] += 1
                selected_jobs.append({'cycle_id': cycle['cycle_id'], 'release_id': agent['pipeline'].get('release_id'),
                    **{k: job.get(k) for k in ('job_id', 'topic_id', 'status', 'request_key', 'analysis_progress')}})
    report['llm']['selected_job_states'] = dict(counts)
    report['llm']['selected_jobs'] = selected_jobs
    # Include direct paid attempts with their owners rather than showing only remote Batch history.
    for attempt in report['llm'].get('paid_attempts', []):
        request = requests.get(attempt.get('request_key')) or {}
        context = request.get('context') or {}
        attempt['context'] = {k: context.get(k) for k in ('cycle_id', 'release_id', 'topic_id', 'job_id')}
    report['llm']['dashboard_version'] = 45


def bounded_budget(db, tables, timezone):
    """Project the existing V44 permit; never authorize, renew or expose raw keys."""
    if 'routing_state' not in tables:
        return {'state': 'not_started'}
    from .bounded_recovery import GRANT, budget_status
    row = db.execute('SELECT value FROM routing_state WHERE key=?', (GRANT,)).fetchone()
    if row is None:
        return {'state': 'not_started'}
    try:
        grant = json.loads(row[0])
        maximum, used = grant['maximum_calls'], grant['reserved_calls']
        if type(maximum) is not int or type(used) is not int or not 0 <= used <= maximum <= 100:
            raise ValueError('invalid_bounded_counts')
        result = budget_status(grant, timezone)
        # Both conditions may hold after a finished pass. Show exhaustion even
        # after expiry rather than replacing the useful reason with "expired".
        exhausted = used >= maximum
        return {**result, 'state': 'call_limit' if exhausted else result['state'],
            'maximum_calls': maximum, 'exhausted': exhausted,
            'expired': result['remaining_seconds'] <= 0,
            'source': 'existing_v44_permit', 'automatic_regular_resume': False}
    except (ValueError, TypeError, KeyError, OSError, OverflowError):
        return {'state': 'unavailable'}
