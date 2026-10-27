"""Persistent free-inference budgets and resumable, stable comment partitions."""
from __future__ import annotations

import json
import time

from .llm_state import BatchPending, FreeBudgetDeferred


def enabled(settings):
    return getattr(settings, 'llm_latency_policy_enabled', False)


def route_paid(router, key):
    from .paid_llm_backup import configured
    if configured(router.settings):
        router.state.backup(key, 'free_latency_budget')
    else:
        row = router.state.request(key)
        router.state.enqueue(key, json.loads(row['options']))
    router.state.event('free_latency_exhausted', key=key, reason='persistent_free_budget')
    raise BatchPending(key)


def prepare(router, key, deadline):
    """Wall-clock budget is tied to request identity, never renewed by resume."""
    state = router.state
    name = 'free_latency_v26:' + key
    saved = state.get(name)
    if saved is None:
        with state.db() as db:
            first = db.execute('SELECT min(at) FROM llm_events WHERE request_key=? AND kind=\'free_started\'',
                               (key,)).fetchone()[0]
            attempts = db.execute('SELECT count(*) FROM llm_events WHERE request_key=? AND kind=\'free_attempt\'',
                                  (key,)).fetchone()[0]
        saved = {'start': first if first is not None else time.time(), 'attempts': attempts}
        state.set(name, saved)
    left = saved['start'] + router.settings.llm_free_total_seconds - time.time()
    if left <= 0 or saved['attempts'] >= router.settings.llm_free_total_attempts:
        route_paid(router, key)
    return min(deadline, time.monotonic() + left)


def before_attempt(router, key):
    prepare(router, key, time.monotonic() + router.settings.llm_free_total_seconds)
    marker = 'free_latency_v26:' + key
    saved = router.state.get(marker)
    saved['attempts'] += 1
    router.state.set(marker, saved)


def parts(router, key, options):
    """Partition by conservative serialized input+schema+output size, not word count."""
    shape = options.get('text', {}).get('format', {})
    if shape.get('name') not in {'CommentBatchAnalysisOutput', 'ResearchCommentBatchAnalysisOutput'}:
        return None
    try:
        payload = json.loads(options['input'][1]['content'])
    except (KeyError, ValueError, TypeError, IndexError):
        return None
    comments = payload.get('comments') if isinstance(payload, dict) else None
    if not isinstance(comments, list) or len(comments) <= 1:
        return None
    maximum = router.settings.llm_comment_part_size
    token_limit = router.settings.llm_comment_part_token_budget
    marker = 'comment_parts_v26:' + key
    lengths = router.state.get(marker)
    from .llm_state import current_context
    from .operations_policy import request_policy
    operations = request_policy(router.settings, router.state, current_context())
    if operations:
        # Only newly frozen operational inputs use this grouping. Existing
        # parent/child options and their saved partitions remain unchanged.
        maximum = min(operations['part_size'],
            max(1, (router.settings.llm_paid_backup_max_output_tokens-1500)//750))
        token_limit = operations['token_budget']
    base = len(json.dumps({**options, 'input': [options['input'][0],
                    {'role': 'user', 'content': json.dumps({**payload, 'comments': []}, ensure_ascii=False)}]},
                    ensure_ascii=False).encode('utf-8'))
    # A UTF-8-byte bound deliberately overestimates input tokens. Reserve output too.
    groups, current, cost = [], [], base
    for comment in comments:
        size = len(json.dumps(comment, ensure_ascii=False).encode('utf-8')) + 512
        if current and (len(current) >= maximum or cost + size > token_limit):
            groups.append(current)
            current, cost = [], base
        current.append(comment)
        cost += size
    if current:
        groups.append(current)
    if len(groups) <= 1 and lengths is None:
        return None
    # Persist index ranges so configuration changes cannot reshuffle existing children.
    if lengths is None:
        lengths = [len(group) for group in groups]
        router.state.set(marker, lengths)
    if sum(lengths) != len(comments) or any(n <= 0 for n in lengths):
        raise ValueError('invalid_saved_comment_partition')
    children, start = [], 0
    for length in lengths:
        part = comments[start:start + length]
        start += length
        child = {**options, 'input': [options['input'][0], {'role': 'user',
                  'content': json.dumps({**payload, 'comments': part}, ensure_ascii=False)}],
                 'max_output_tokens': min(options['max_output_tokens'], max(1000, 512 * length))}
        children.append(child)
    return children


def run_parts(router, key, children, schema, deadline, options):
    from .completion_frontier import record, scope
    from .gpt_client import StructuredResponseError
    pipelined = scope(router.settings) is not None
    results, pending = [], []
    try:
        for child in children:
            try:
                try:
                    value = router.request(schema=schema, options=child, deadline=deadline)
                except StructuredResponseError as exc:
                    from .output_budget import split_failed
                    value = split_failed(router, exc, schema, child, deadline)
                results.extend(value.results)
            except BatchPending as exc:
                pending.append(exc)
                from .completion_policy import enabled
                if (enabled(router.settings) and not pipelined) or isinstance(exc, FreeBudgetDeferred):
                    break
        if pending:
            pending[0].diagnostics['dependency_keys_v33'] = list(dict.fromkeys(
                k for exc in pending for k in exc.diagnostics.get('dependency_keys_v33', [exc.key])))
            raise pending[0]
        payload = {'results': [r.model_dump(mode='json') if hasattr(r, 'model_dump') else r for r in results]}
        parsed = schema.model_validate(payload)
        expected = [r['comment_id'] for r in json.loads(options['input'][1]['content'])['comments']]
        actual = [r.comment_id for r in parsed.results]
        if len(actual) != len(expected) or len(set(actual)) != len(actual) or set(actual) != set(expected):
            raise StructuredResponseError('comment_id_mismatch', {'request_key': key})
        router.state.result(key, {'status': 'completed', 'output_text': json.dumps(payload, ensure_ascii=False),
                                 'usage': {}, 'id': 'local-merged-' + key[:16]})
        return parsed
    finally:
        if pipelined:
            record(router, key, [k for exc in pending
                   for k in exc.diagnostics.get('dependency_keys_v33', [exc.key])])
        # A parent is a local aggregate, never an extra inference to send or pay for.
        with router.state.db() as db:
            db.execute("UPDATE llm_requests SET status='free_retry',lease=0 WHERE key=? AND status='free_running'", (key,))


def deadline_post(client, url, **kwargs):
    """Stop slow trickle bodies from extending a free request indefinitely."""
    import httpx
    timeout = float(kwargs['timeout'])
    end = time.monotonic() + timeout
    chunks = []
    with client.stream('POST', url, **kwargs) as response:
        for chunk in response.iter_bytes():
            if time.monotonic() >= end:
                raise httpx.ReadTimeout('free_request_wall_budget', request=response.request)
            chunks.append(chunk)
        if time.monotonic() >= end:
            raise httpx.ReadTimeout('free_request_wall_budget', request=response.request)
        headers = {k: v for k, v in response.headers.items()
                   if k not in {'content-encoding', 'content-length', 'transfer-encoding'}}
        return httpx.Response(response.status_code, headers=headers,
                              content=b''.join(chunks), request=response.request)
