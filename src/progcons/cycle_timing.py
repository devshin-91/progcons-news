"""Cycle-wide soft target and grace, independent of remote Batch wait budgets.

Grace bounds foreground ownership. Pending durable requests are carried forward;
expiration never cancels a remote request or invalidates a completed result.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta


def aware(value):
    if isinstance(value, (float, int)):
        return datetime.fromtimestamp(value, UTC)
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def cycle_policy(settings):
    target = settings.category_agent_timeout_minutes * 60
    grace = settings.manager_cycle_grace_minutes * 60
    reserve = settings.manager_cycle_reserve_minutes * 60
    interval = settings.manager_cycle_hours * 3600
    budget = min(target + grace, interval - reserve)
    return {"target_seconds": target, "grace_seconds": grace,
            "reserve_seconds": reserve, "interval_seconds": interval,
            "work_budget_seconds": budget, "expiry_action": "checkpoint_and_carry_over",
            "remote_requests_cancelled_on_cycle_expiry": False}


def manager_budget(settings, window_end, *, now=None):
    now = aware(now or datetime.now(UTC))
    policy = cycle_policy(settings)
    # A delayed/manual start cannot claim a fresh 5.5h across the next boundary.
    before_boundary = max(0, (aware(window_end) - now).total_seconds() - policy['reserve_seconds'])
    return {**policy, 'work_budget_seconds': min(policy['work_budget_seconds'], before_boundary)}


def cycle_timing(settings, cycle, *, now=None, editorial=()):
    now = aware(now or datetime.now(UTC))
    if not cycle.get('started_at'):
        return {}
    start = aware(cycle['started_at'])
    stored = (cycle.get('report') or {}).get('execution', {}).get('timing_policy')
    policy = stored or cycle_policy(settings)
    jobs = [job for agent in cycle.get('agents', []) for job in agent.get('pipeline', {}).get('jobs', [])]
    waiting = sum(job['status'] in {'queued', 'running', 'waiting_batch'} for job in jobs)
    pending_editing = sum(task['status'] in {'queued', 'waiting', 'result_ready'} for task in editorial)
    errors = (cycle.get('report') or {}).get('errors', [])
    # Old BatchPending editorial errors may not yet have a durable task linked.
    legacy_waiting = not editorial and any('Batch' in str(error) and ('대기' in str(error) or 'Pending' in str(error))
                                          for error in errors)
    running = cycle.get('status') in {'running', 'waiting'}
    stopped = cycle.get('status') in {'interrupted', 'failed', 'timeout', 'deferred'}
    unfinished_agents = not stopped and any(agent.get('status') in {'running', 'waiting'} for agent in cycle.get('agents', []))
    terminal = not (running or unfinished_agents or waiting or pending_editing or legacy_waiting)
    candidates = [cycle.get('finished_at'), *[job.get('finished_at') for job in jobs],
                  *[task.get('updated') for task in editorial]]
    completed_at = max((aware(t) for t in candidates if t is not None), default=None) if terminal else None
    terminal = terminal and completed_at is not None
    elapsed = max(0, ((completed_at if terminal else now) - start).total_seconds())
    failed = (any(job['status'] == 'failed' for job in jobs) or any(t['status'] == 'failed' for t in editorial)
              or any(a.get('status') in {'failed', 'interrupted', 'timeout', 'deferred'}
                     for a in cycle.get('agents', [])))
    state = ('terminal_with_errors' if failed or errors else 'completed') if terminal else (
        'within_target' if elapsed < policy['target_seconds'] and elapsed < policy['work_budget_seconds'] else
        'grace' if elapsed < policy['work_budget_seconds'] else 'carry_over')
    if stopped:
        state = 'interrupted' if cycle.get('status') == 'interrupted' else 'terminal_with_errors'
    manager_finished = cycle.get('finished_at')
    return {**policy, 'policy_source': 'recorded_at_start' if stored else 'current_settings_for_legacy_cycle',
            'state': state, 'wall_elapsed_seconds': round(elapsed, 3),
            'manager_elapsed_seconds': round((aware(manager_finished) - start).total_seconds(), 3) if manager_finished else None,
            'target_at': (start + timedelta(seconds=policy['target_seconds'])).isoformat(),
            'grace_until': (start + timedelta(seconds=policy['work_budget_seconds'])).isoformat(),
            'remaining_seconds': max(0, round(policy['work_budget_seconds'] - elapsed, 3)),
            'pending_analysis_jobs': waiting, 'pending_editorial_tasks': pending_editing,
            'legacy_editorial_waiting': bool(legacy_waiting), 'all_work_terminal': bool(terminal),
            'all_analysis_complete': bool(terminal and not stopped and not failed),
            'completed_at': completed_at.isoformat() if terminal else None,
            'elapsed_includes_service_downtime': True}
