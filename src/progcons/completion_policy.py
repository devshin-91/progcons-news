"""Complete an issue before spreading budget; report why pending work is held."""
from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar

_cached_replay = ContextVar('completed_results_only_v28', default=False)


def enabled(settings):
    return (getattr(settings, 'llm_completion_first_enabled', False)
            and settings.llm_routing_mode == 'free_first_batch')


@contextmanager
def cached_replay(active):
    token = _cached_replay.set(active)
    try:
        yield
    finally:
        _cached_replay.reset(token)


def replay_only():
    return _cached_replay.get()


def focus_job(jobs, *, state=None):
    active = [j for j in jobs if j.status in {'queued', 'running', 'waiting_batch'}]
    if state is not None:
        # An unknown billable outcome needs operator review. Keep that job and
        # every response intact, while letting independent queued topics run.
        from .resume_checkpoint import unknown_dependency
        active = [j for j in active if not unknown_dependency(state, j)]
    return min(active, key=lambda j: (j.status != 'running', -j.attempts, j.id), default=None)


def paid_budget(settings, state, *, now=None):
    from .paid_budget_policy import describe
    with state.db() as db:
        return describe(settings, db, now=now)


def pending_reason(settings, state, key):
    from .llm_state import RouterState
    if not enabled(settings):
        return 'Luna Batch 결과를 기다립니다. 스케줄러가 완료 후 이어서 처리합니다.'
    state = state or RouterState(settings)
    row = state.request(key) or {}
    status = row.get('status')
    if status == 'backup_unknown':
        return '유료 호출 결과 확인 필요: 자동 재전송하지 않습니다.'
    if status == 'backup_queued':
        budget = paid_budget(settings, state)
        if budget['blocked']:
            return f"유료 호출 일일 한도 도달: {budget['used']}/{budget['limit']}회 · 재설정 {budget['resets_at']}"
        return '유료 직접 호출 백업 대기: 원격 Batch 제출 대기가 아닙니다.'
    if row.get('group_id'):
        return '원격 Batch 결과 대기: 기존 원격 요청을 보존합니다.'
    if status in {'free_retry', 'free_running'}:
        return '무료 호출 처리 재개 대기: 완료된 응답을 재사용합니다.'
    return '저장된 비동기 분석 결과를 이어서 처리합니다.'


def repair_known_invalid(settings, cycle_ids):
    """One alternate route for selected, proven failed JSON outputs; never unknowns."""
    from .llm_state import RouterState
    state = RouterState(settings)
    repaired = []
    with state.db() as db:
        rows = db.execute("SELECT r.key,m.context FROM llm_requests r JOIN llm_request_meta m ON m.key=r.key "
            "JOIN llm_paid_attempts a ON a.request_key=r.key WHERE r.status='backup_queued' AND r.result IS NULL "
            "AND r.group_id IS NULL AND a.provider='openai_direct' AND a.status='failed' "
            "AND a.error IN ('JSONDecodeError','invalid_json','missing_output')").fetchall()
        for row in rows:
            if json.loads(row['context']).get('cycle_id') not in cycle_ids:
                continue
            ambiguous = db.execute("SELECT 1 FROM llm_paid_attempts WHERE request_key=? AND status IN ('running','unknown')", (row['key'],)).fetchone()
            if ambiguous:
                continue
            db.execute("UPDATE llm_requests SET status='failed',error='invalid_paid_output' "
                       "WHERE key=? AND status='backup_queued' AND result IS NULL", (row['key'],))
            repaired.append(row['key'])
    return sorted(set(repaired))
