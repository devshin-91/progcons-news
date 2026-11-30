"""Separate the worker's soft start budget from a paid request's hard window."""
from __future__ import annotations

import signal
import time

MARGIN_SECONDS = 2.0


def timeout(settings,decision,*,tick_deadline=None):
    if not decision.get('allowed'):
        return None,decision.get('reason','dispatch_held')
    if tick_deadline is not None and time.monotonic()+MARGIN_SECONDS>=tick_deadline:
        return None,'worker_start_window_closed'
    seconds=float(settings.llm_paid_backup_timeout_seconds)
    # An enclosing wall timer can otherwise interrupt a newly admitted request
    # after only 4 seconds, even though its HTTP timeout is 35 seconds.
    if hasattr(signal, 'getitimer'):
        remaining = signal.getitimer(signal.ITIMER_REAL)[0]
        if remaining and remaining < seconds + MARGIN_SECONDS:
            return None,'parent_wall_window_too_short'
    until=decision.get('until')
    if until is not None and float(until)-time.time()<seconds+MARGIN_SECONDS:
        return None,'dispatch_window_too_short'
    return seconds,None


def note(settings,state,key,reason):
    marker='paid_admission_hold_v39:'+key
    if state.get(marker)==reason:
        return
    state.set(marker,reason)
    from .analysis_live import append, owner
    append(settings,'paid_call_deferred',**owner(settings,key),request_key=key,reason=reason)
