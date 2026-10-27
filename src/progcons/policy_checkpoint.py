"""Serialize stopped-worker policy edits with all existing inference owners."""
from __future__ import annotations

import os
from contextlib import ExitStack, contextmanager
from pathlib import Path


@contextmanager
def stopped_owners(root, settings, *, allow_waiting_nonce=None):
    import fcntl

    from .db import advisory_lock, build_session_factory
    from .fresh_policy import read
    from .fresh_run import alive
    from .pipeline_control import helper, service_state
    from .scheduler import _schedule_lock
    if service_state()['state'] not in {'inactive', 'failed'}:
        raise ValueError('scheduler_must_be_stopped')
    value = read(settings)
    waiting_retry = bool(value and value.get('phase') == 'waiting'
                         and value.get('nonce') == allow_waiting_nonce
                         and allow_waiting_nonce is not None)
    if value and (value.get('invalid') or alive(value)
                  or value.get('phase') == 'running'
                  or value.get('phase') == 'waiting' and not waiting_retry):
        raise ValueError('fresh_worker_must_be_finished_or_stopped')
    inspector = helper(root, 'pause_cloud_workers')
    if any(inspector.alive(row) and row['job'] != 'monitor_cloud_pipeline'
           for row in inspector.local_workers(root).values()):
        raise ValueError('local_worker_must_be_stopped')
    factory = build_session_factory(settings.database_url, create_schema=False)
    try:
        with ExitStack() as stack:
            if not stack.enter_context(advisory_lock(factory, 'progcons-category-manager')):
                raise ValueError('manager_owner_busy')
            if not stack.enter_context(_schedule_lock(factory)):
                raise ValueError('analysis_owner_busy')
            for suffix in ('.worker.lock', '.paid-worker.lock', '.fresh-worker.lock'):
                fd = os.open(Path(settings.llm_state_file).with_suffix(suffix), os.O_CREAT | os.O_RDWR, 0o600)
                stack.callback(os.close, fd)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise ValueError('inference_owner_busy') from None
            yield
    finally:
        factory.kw['bind'].dispose()
