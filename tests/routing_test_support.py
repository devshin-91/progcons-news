"""Explicit policy fixtures; each caller supplies an isolated temporary state file."""
import json
import time
import uuid

from progcons.llm_state import RouterState
from progcons.model_routing_policy import KEY, make_policy


def experiment(settings):
    RouterState(settings).set(KEY, make_policy('experiment', free_enabled=True,
                                              paid_fallbacks=['anthropic', 'gemini_paid']))
    return settings


def fallbacks(settings):
    # A configured fallback is exercised only when the primary is unavailable.
    settings.openai_api_key = None
    RouterState(settings).set(KEY, make_policy('operations',
                                              paid_fallbacks=['anthropic', 'gemini_paid']))
    return settings


def historical_batch(worker, *, keys=None, remote_id=None):
    """Seed a pre-existing remote submission, then exercise the real harvester.

    The supplied client must be an in-memory test double. New production work
    follows Luna direct; this helper never enables the retired submission path.
    """
    if not (type(worker.client).__module__.startswith('test_')
            or type(worker.client).__module__ == 'types'):
        raise AssertionError('historical_batch_requires_in_memory_client')
    group = uuid.uuid4().hex
    with worker.state.db() as db:
        rows = [dict(r) for r in db.execute("SELECT * FROM llm_requests WHERE status='queued' ORDER BY created")]
    if keys is not None:
        rows = [r for r in rows if r['key'] in keys]
    if not rows:
        return 0
    lines = [{'custom_id': r['key'], 'method': 'POST', 'url': '/v1/responses',
              'body': json.loads(r['options'])} for r in rows]
    content = '\n'.join(json.dumps(r) for r in lines).encode()
    uploaded = worker.client.files.create(file=('historical.jsonl', content, 'application/jsonl'), purpose='batch')
    batch = None
    try:
        batch = worker.client.batches.create(input_file_id=uploaded.id, endpoint='/v1/responses',
            completion_window='24h', metadata={'progcons_group': group})
    except TimeoutError:
        pass  # Reconciliation of a known ambiguous historical submission.
    status = getattr(batch, 'status', 'submission_unknown')
    if status in {'completed','failed','expired','cancelled'}:
        status = 'finalizing'
    with worker.state.db() as db:
        db.execute('INSERT INTO llm_batches(id,status,batch_id,file_id,updated,submitted_at) VALUES (?,?,?,?,?,?)',
                   (group, status, remote_id or getattr(batch, 'id', None), uploaded.id, 0, time.time()))
        for r in rows:
            db.execute("UPDATE llm_requests SET status='submitted',group_id=? WHERE key=?", (group,r['key']))
    return len(rows)
