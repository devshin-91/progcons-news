"""Durable, single-use requests for the managed scheduler to start a cycle now."""
from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path


def directory(root):
    return Path(root) / 'logs/pipeline-control'


def save(path, value):
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, default=str)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def enqueue(root, settings, *, now=None):
    from .category_agents import CycleWindow

    now = now or datetime.now(UTC)
    window = CycleWindow.at(now, settings.feed_timezone, settings.manager_cycle_hours,
        fixed_briefing=settings.manager_fixed_briefing_schedule and settings.manager_cycle_hours == 6)
    path = directory(root)
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    # Lifecycle commands hold the controller operation lock. Repeated clicks
    # for the same live window reuse an existing request instead of queuing more.
    for receipt in path.glob('*.receipt'):
        try:
            retained = json.loads(receipt.read_text())
            if (retained.get('kind') == 'run_now' and retained.get('window_key') == window.start.isoformat()
                    and retained.get('status') in {'queued', 'running'}
                    and datetime.fromisoformat(retained['expires_at']) > now):
                return retained
        except (OSError, ValueError, KeyError, TypeError):
            continue
    request = {'id': uuid.uuid4().hex, 'kind': 'run_now', 'status': 'queued',
               'requested_at': now.isoformat(), 'expires_at': (now+timedelta(minutes=5)).isoformat(),
               'window_key': window.start.isoformat()}
    save(path / (request['id']+'.receipt'), request)
    save(path / (request['id']+'.json'), request)
    return request


def cancel_pending(root, reason='cancelled_by_stop'):
    path = directory(root)
    if not path.exists():
        return
    for pattern in ('*.json', '*.running'):
        for source in path.glob(pattern):
            try:
                request = json.loads(source.read_text())
            except (OSError, ValueError):
                request = {'id': source.stem}
            request.update(status=reason, finished_at=datetime.now(UTC).isoformat())
            save(source.with_suffix('.receipt'), request)
            source.unlink(missing_ok=True)


def consume(settings, factory, *, root=None, progress=None, now=None):
    from .config import PROJECT_ROOT
    from .scheduler import _scheduled_cycle

    path = directory(root or PROJECT_ROOT)
    if not path.exists():
        return {'status': 'idle'}
    actual = now or datetime.now(UTC)
    for source in sorted(path.glob('*.json'), key=lambda p: p.stat().st_mtime):
        claimed = source.with_suffix('.running')
        try:
            source.rename(claimed)
        except FileNotFoundError:
            continue  # Another scheduler already claimed this exact request.
        receipt = source.with_suffix('.receipt')
        try:
            request = json.loads(claimed.read_text())
            expires = datetime.fromisoformat(request['expires_at'])
            window = datetime.fromisoformat(request['window_key'])
            if request['kind'] not in {'run_now', 'resume_collection'} or expires.tzinfo is None or window.tzinfo is None:
                raise ValueError('invalid_control_request')
            if actual >= expires:
                request.update(status='expired')
            else:
                request.update(status='running', started_at=actual.isoformat())
                save(receipt, request)
                kwargs = {'resume_collection': request} if request['kind'] == 'resume_collection' else {}
                result = _scheduled_cycle(settings, factory, progress=progress,
                    expected_window=window, request_expires_at=expires, **kwargs)
                request.update(status='manager_finished' if result['status'] in
                    {'completed', 'completed_with_errors'} else result['status'],
                    result={k: result[k] for k in ('status', 'reason', 'cycle_id', 'main_visible_at') if k in result})
                # Manager completion is explicitly different from full analysis completion.
                request['all_analysis_complete'] = False
            request['finished_at'] = datetime.now(UTC).isoformat()
            save(receipt, request)
            return request
        except Exception as exc:  # noqa: BLE001 - safe receipt; never replay an ambiguous execution
            import re
            code = str(exc) if re.fullmatch(r'[a-z_]{1,120}', str(exc)) else type(exc).__name__
            if progress is not None:
                progress({'event': 'manager_progress', 'message': '제어 요청 실패: ' + code})
            failed = {'id': source.stem, 'status': 'failed', 'error_type': type(exc).__name__, 'reason': code,
                      'finished_at': datetime.now(UTC).isoformat()}
            save(receipt, failed)
            return failed
        finally:
            claimed.unlink(missing_ok=True)
    return {'status': 'idle'}
