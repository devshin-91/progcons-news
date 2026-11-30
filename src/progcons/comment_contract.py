"""Preserve comment identity across provider transports and one proven repair."""
from __future__ import annotations

import copy
import json
import re
from collections import Counter

from .gpt_client import StructuredResponseError
from .output_budget import COMMENT_SCHEMAS, ambiguous, comment_rows

ID_FIELDS = {'expected_ids', 'returned_ids', 'missing_ids', 'unexpected_ids', 'duplicate_ids'}


def input_ids(options):
    if options.get('text', {}).get('format', {}).get('name') not in COMMENT_SCHEMAS:
        return None
    rows = comment_rows(options)
    if rows is None:
        raise StructuredResponseError('invalid_input_comment_ids', {})
    ids = [r.get('comment_id') if isinstance(r, dict) else None for r in rows]
    if not ids or any(type(i) is not int for i in ids):
        raise StructuredResponseError('invalid_input_comment_ids', {})
    if len(set(ids)) != len(ids):
        raise StructuredResponseError('duplicate_input_comment_ids', {'expected_ids':ids[:100]})
    return ids


def transport(options, *, enums=True):
    """Constrain wire data only. Canonical prompts, schemas and request keys stay intact."""
    ids = input_ids(options)
    if ids is None:
        return options
    wire = copy.deepcopy(options)
    wire['input'][0]['content'] += ('\nReturn exactly one result for each of these comment_id values: '
        +json.dumps(ids)+'. Copy IDs exactly; never renumber, omit, duplicate, or invent IDs.')
    schema = wire['text']['format']['schema']
    def constrain(value):
        if isinstance(value, dict):
            props = value.get('properties')
            if enums and isinstance(props, dict) and isinstance(props.get('comment_id'), dict):
                props['comment_id']['enum'] = ids
            for child in value.values():
                constrain(child)
        elif isinstance(value, list):
            for child in value:
                constrain(child)
    constrain(schema)
    # Claude's existing compatibility transform describes unsupported array
    # cardinality constraints. Local validation below enforces exact coverage.
    results = schema.get('properties', {}).get('results')
    if isinstance(results, dict):
        results.update(minItems=len(ids), maxItems=len(ids))
    return wire


def validate(response, options):
    expected = input_ids(options)
    if expected is None:
        return
    value = json.loads(response['output_text'])
    returned = [r['comment_id'] for r in value['results']]
    if len(returned) != len(expected) or set(returned) != set(expected):
        counts = Counter(returned)
        raise StructuredResponseError('comment_id_mismatch', {
            'expected_ids':expected[:100], 'returned_ids':returned[:100],
            'missing_ids':sorted(set(expected)-set(returned))[:100],
            'unexpected_ids':sorted(set(returned)-set(expected))[:100],
            'duplicate_ids':sorted(k for k,v in counts.items() if v>1)[:100]})


def proven(state, key):
    if ambiguous(state, key):
        return False
    row = state.request(key)
    if not row or row['status'] != 'failed' or row.get('result') is not None:
        return False
    with state.db() as db:
        attempts = db.execute('SELECT status,error FROM llm_paid_attempts WHERE request_key=?', (key,)).fetchall()
    if any(a['error'] in {'refusal','policy_blocked','content_filter'} for a in attempts):
        return False
    return any(a['status']=='failed' and a['error']=='comment_id_mismatch' for a in attempts)


def resume_failed_jobs(settings, factory):
    """Wake selected proven ID failures once per frozen input; never refresh source data."""
    from sqlalchemy import select

    from .completion_policy import enabled
    from .db import session_scope
    from .dispatch_policy import DispatchPolicy
    from .frozen_inputs import load
    from .llm_state import RouterState
    from .models import AnalysisJob
    from .recovery_mode import current
    if not enabled(settings) or not settings.analysis_frozen_inputs_enabled:
        return []
    mode = current(settings)
    if not mode or not mode.get('enabled') or mode.get('unknown'):
        return []
    state = RouterState(settings)
    policy = DispatchPolicy(settings, state, factory=factory)
    changed = []
    with session_scope(factory) as db:
        jobs = list(db.scalars(select(AnalysisJob).where(AnalysisJob.status=='failed',
            AnalysisJob.release_id.in_(mode.get('release_ids', []))).with_for_update()))
        for job in jobs:
            error = job.error or ''
            if not error.startswith(('BatchFailed:', 'StructuredResponseError:')):
                continue
            match = re.search(r'\b[0-9a-f]{64}\b', error)
            if not match:
                continue
            key = match.group()
            marker = f'comment_job_retry_v37:{job.id}:{job.input_hash}'
            if state.get(marker) is not None or not proven(state, key):
                continue
            if not policy.decision({'release_id':job.release_id,'topic_id':job.topic_id})['allowed']:
                continue
            metadata = policy.metadata(key)
            if (metadata.get('release_id')!=job.release_id or metadata.get('topic_id')!=job.topic_id
                    or metadata.get('job_id')!=job.id or metadata.get('input_hash')!=job.input_hash):
                continue
            row = state.request(key)
            options = json.loads(row['options'] or '{}')
            if options.get('text', {}).get('format', {}).get('name') != 'CommentBatchAnalysisOutput':
                continue
            try:
                input_ids(options)
                inputs = load(settings, job.input_hash)
            except (ValueError,OSError,StructuredResponseError):
                continue
            if inputs is None or inputs[0].id!=job.topic_id:
                continue
            value = {'job_id':job.id,'release_id':job.release_id,'topic_id':job.topic_id,
                     'input_hash':job.input_hash,'request_key':key,'phase':'prepared'}
            state.set(marker,value)
            state.set('batch_resume_releases', sorted(set(state.get('batch_resume_releases', []))|{job.release_id}))
            job.status='queued'
            job.error=job.worker_id=job.started_at=job.finished_at=None
            changed.append((marker,value))
    for marker,value in changed:
        state.set(marker,{**value,'phase':'applied'})
        state.event('comment_job_requeued',key=value['request_key'],job_id=value['job_id'],
            release_id=value['release_id'],topic_id=value['topic_id'],reason='comment_id_mismatch')
    return [v for _,v in changed]
