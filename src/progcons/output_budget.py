"""Bounded transport budgets and recovery for proven truncated structured outputs."""
from __future__ import annotations

import json

COMMENT_SCHEMAS = {'CommentBatchAnalysisOutput', 'ResearchCommentBatchAnalysisOutput'}
RECOVERY = 'output_budget_recovery_v33:'
BUDGET = 'paid_output_budget_v33:'


def comment_rows(options):
    if options.get('text', {}).get('format', {}).get('name') not in COMMENT_SCHEMAS:
        return None
    try:
        value = json.loads(options['input'][1]['content']).get('comments')
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return None
    return value if isinstance(value, list) else None


def limit(settings, options, *, recovery=False):
    """Do not change canonical options or the operator's configured hard ceilings."""
    ceiling = min(settings.openai_max_output_tokens, settings.llm_paid_backup_max_output_tokens)
    requested = int(options['max_output_tokens'])
    rows = comment_rows(options)
    target = max(requested, 1500 + 750 * len(rows)) if rows is not None else requested
    if recovery:
        target = max(target * 2, target + 2000)
    return min(ceiling, target)


def bind(state, key, provider, settings, options):
    recovery = bool(state.get(RECOVERY + key))
    value = {'requested':options['max_output_tokens'],
             'effective':limit(settings, options, recovery=recovery), 'recovery':recovery}
    name = BUDGET + key + ':' + provider
    with state.db() as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('INSERT OR IGNORE INTO routing_state VALUES (?,?)', (name, json.dumps(value)))
        saved = json.loads(db.execute('SELECT value FROM routing_state WHERE key=?', (name,)).fetchone()[0])
    # A later operator reduction is always respected; an old request is never enlarged twice.
    effective = min(saved['effective'], settings.openai_max_output_tokens,
                    settings.llm_paid_backup_max_output_tokens)
    return {**options, 'max_output_tokens':effective}


def ambiguous(state, key):
    with state.db() as db:
        return db.execute("SELECT 1 FROM llm_paid_attempts WHERE request_key=? AND status IN ('running','unknown')",
                          (key,)).fetchone() is not None


def proven(state, key, row):
    from .output_recovery import output_limit_response
    if ambiguous(state, key):
        return False
    if output_limit_response(row):
        return True
    with state.db() as db:
        return db.execute("SELECT 1 FROM llm_paid_attempts WHERE request_key=? "
            "AND status='failed' AND error='max_output_tokens'", (key,)).fetchone() is not None


def split_failed(router, error, schema, options, deadline):
    """Split only the proven failed dependency, keeping successful siblings and their keys."""
    key = (getattr(error, 'diagnostics', None) or {}).get('request_key')
    rows = comment_rows(options)
    if error.reason != 'max_output_tokens' or not key or not rows or len(rows) <= 1:
        raise error
    if ambiguous(router.state, key):
        from .llm_state import BatchPending
        raise BatchPending(key)
    row = router.state.request(key)
    if not row or row['status'] != 'failed' or not proven(router.state, key, row):
        raise error
    marker = 'truncated_parts_v33:' + key
    lengths = router.state.get(marker)
    if lengths is None:
        lengths = [len(rows)//2, len(rows)-len(rows)//2]
        router.state.set(marker, lengths)
        router.state.event('output_limit_split', key=key, reason='max_output_tokens', count=len(rows))
    if sum(lengths) != len(rows) or any(n <= 0 or n >= len(rows) for n in lengths):
        raise ValueError('invalid_saved_output_limit_partition')
    payload = json.loads(options['input'][1]['content'])
    children, start = [], 0
    for length in lengths:
        child = {**options, 'input':[options['input'][0], {'role':'user',
            'content':json.dumps({**payload, 'comments':rows[start:start+length]}, ensure_ascii=False)}],
            'max_output_tokens':min(options['max_output_tokens'], max(1000, 512*length))}
        children.append(child)
        start += length
    from .latency_policy import run_parts
    return run_parts(router, key, children, schema, deadline, options)


def resume_failed_jobs(settings, factory):
    """Retry proven token failures once per frozen input, only in the operator's selected scope."""
    from sqlalchemy import select

    from .completion_policy import enabled
    from .db import session_scope
    from .dispatch_policy import DispatchPolicy
    from .frozen_inputs import load
    from .llm_state import RouterState
    from .models import AnalysisJob
    from .recovery_mode import current
    if not enabled(settings):
        return []
    mode = current(settings)
    if not mode or not mode.get('enabled') or mode.get('unknown'):
        return []
    state = RouterState(settings)
    policy = DispatchPolicy(settings, state, factory=factory)
    changed = []
    with session_scope(factory) as db:
        jobs = list(db.scalars(select(AnalysisJob).where(AnalysisJob.status == 'failed',
            AnalysisJob.release_id.in_(mode.get('release_ids', []))).with_for_update()))
        for job in jobs:
            if not (job.error or '').startswith('StructuredResponseError:'):
                continue
            try:
                detail = json.loads(job.error[job.error.index('{'):])
            except (ValueError, TypeError):
                continue
            if detail.get('reason') != 'max_output_tokens' or not detail.get('request_key'):
                continue
            key = detail['request_key']
            name = f'token_job_retry_v33:{job.id}:{job.input_hash}'
            if (state.get(name) or {}).get('phase') == 'applied':
                continue
            if not policy.decision({'release_id':job.release_id, 'topic_id':job.topic_id})['allowed']:
                continue
            row = state.request(key)
            if not row or row['status'] != 'failed' or not proven(state, key, row):
                continue
            metadata = policy.metadata(key)
            if (metadata.get('release_id') != job.release_id or metadata.get('topic_id') != job.topic_id
                    or metadata.get('job_id') not in {None, job.id}):
                continue
            try:
                inputs = load(settings, job.input_hash)
            except (ValueError, OSError):
                continue
            if inputs is None or inputs[0].id != job.topic_id:
                continue
            value = {'job_id':job.id, 'release_id':job.release_id, 'topic_id':job.topic_id,
                     'input_hash':job.input_hash, 'request_key':key, 'phase':'prepared'}
            state.set(name, value)
            releases = set(state.get('batch_resume_releases', []))
            state.set('batch_resume_releases', sorted(releases | {job.release_id}))
            job.status = 'queued'
            job.error = job.worker_id = job.started_at = job.finished_at = None
            changed.append((name, value))
    for name, value in changed:
        state.set(name, {**value, 'phase':'applied'})
        state.event('token_job_requeued', key=value['request_key'], reason='max_output_tokens',
                    job_id=value['job_id'], release_id=value['release_id'], topic_id=value['topic_id'])
    return [value for _, value in changed]
