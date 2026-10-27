"""Carry free-provider attempt progress across bounded worker time slices."""
from __future__ import annotations

import time

from .llm_state import FreeBudgetDeferred, RouterState

MINIMUM_WINDOW_SECONDS = 3


def save_progress(state, key, provider_index, attempted, *, truncated=False):
    state.set('free_budget:' + key, {'provider_index': provider_index,
                                   'attempted_models': sorted(attempted), 'truncated': truncated})


def clear_progress(state, key):
    with state.db() as db:
        db.execute('DELETE FROM routing_state WHERE key=?', ('free_budget:' + key,))


def defer(state, key):
    with state.db() as db:
        db.execute("UPDATE llm_requests SET status='free_retry',lease=0,updated=? "
                   "WHERE key=? AND status='free_running'", (time.time(), key))
    state.event('free_budget_deferred', key=key, reason='deadline', remote_batch_created=False)
    raise FreeBudgetDeferred(key)


def wake_release(settings, release_id):
    state = RouterState(settings)
    state.set('batch_resume_releases', sorted(set(state.get('batch_resume_releases', [])) | {release_id}))
