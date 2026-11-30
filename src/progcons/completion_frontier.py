"""Prioritize existing dependencies of one comment batch without changing identities."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from .completion_policy import enabled
from .llm_state import current_context

PREFIX = 'comment_frontier_v32:'


def scope(settings, context=None):
    context = current_context() if context is None else context
    if not enabled(settings) or any(context.get(k) for k in ('research_job_id', 'research_run_id')):
        return None
    fields = ('release_id', 'topic_id', 'job_id', 'input_hash')
    if any(context.get(k) is None for k in fields) or not context['input_hash']:
        return None
    return {k: context[k] for k in fields}


def marker(context):
    return PREFIX + str(context['release_id']) + ':' + str(context['topic_id'])


def record(router, parent, pending):
    context = scope(router.settings)
    if context is not None:
        router.state.set(marker(context), {'scope': context, 'parent_key': parent,
            'keys': list(dict.fromkeys(pending)), 'at': time.time()})


def priority_keys(settings, state, rows, metadata):
    """Only the exact owning job/input may influence ordering; never authorizes dispatch."""
    selected, loaded = set(), {}
    for row in rows:
        context = scope(settings, metadata(row['key']))
        if context is None:
            continue
        name = marker(context)
        if name not in loaded:
            loaded[name] = state.get(name) or {}
        saved = loaded[name]
        if saved.get('scope') == context and row['key'] in saved.get('keys', []):
            selected.add(row['key'])
    return selected


def progress(settings, topic_ids):
    """Read cumulative comment checkpoints without initializing or migrating control state."""
    path = Path(settings.llm_state_file)
    if not path.is_file() or not topic_ids:
        return []
    found = {}
    try:
        with sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5) as db:
            rows = db.execute("SELECT at,details FROM llm_events WHERE kind='comment_checkpoint_v32' ORDER BY id DESC")
            for at, raw in rows:
                value = json.loads(raw)
                topic_id = value.get('topic_id')
                if topic_id in topic_ids and topic_id not in found:
                    found[topic_id] = {'topic_id':topic_id, 'observed_at':at,
                        'total_comments':value['total'], 'completed_comments':value['completed'],
                        'excluded_comments':value['excluded'], 'remaining_comments':value['waiting']}
                if len(found) == len(topic_ids):
                    break
    except (sqlite3.Error, ValueError, TypeError):
        return []
    return [found[k] for k in sorted(found)]
