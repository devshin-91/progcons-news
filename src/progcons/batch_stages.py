"""Collect independent Batch dependencies before yielding a publication job."""
from __future__ import annotations

import time

from .llm_state import FreeBudgetDeferred, RouterState
from .progress import emit


def stage_budget_exhausted(gpt, pending):
    deadline = getattr(gpt, 'deadline', None)
    # Preserve an existing wake-up request instead of starting more free calls
    # after the caller's cycle/resume budget has expired.
    return bool(pending and deadline is not None and time.monotonic() >= deadline)


def defer_stage(settings, pending, *, stage, topic_id, total, completed, excluded=0, progress=None):
    if not pending:
        return
    # Continue local free work on the next slice even if an independent remote
    # request is still pending. Completed dependencies remain checkpointed.
    pending = sorted(pending, key=lambda exc: not isinstance(exc, FreeBudgetDeferred))
    keys = list(dict.fromkeys(exc.key for exc in pending))
    details = {'stage': stage, 'topic_id': topic_id, 'total': total,
               'completed': completed, 'waiting': len(pending), 'excluded': excluded,
               'deferred': max(0, total-completed-len(pending)-excluded)}
    RouterState(settings).event('batch_stage_waiting', key=keys[0], **details)
    emit(progress, 'batch_stage_waiting', **details,
         request_key=keys[0], pending_request_count=len(keys))
    # The existing job protocol stores one representative key. Replays reuse
    # every completed request and discover any remaining pending dependencies.
    pending[0].diagnostics.update(stage=stage, topic_id=topic_id, pending_request_count=len(keys))
    raise pending[0]
