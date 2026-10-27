#!/usr/bin/env python3
"""Resume only an interrupted pre-analysis current cycle at its original deadline.

Run from the activated project venv. Default: inspect; --apply queues a request
for the existing scheduler. Never starts/stops a service or calls an LLM here.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo


def queue_resume(root, settings, factory, cycle_id, *, apply=False, now=None):
    from progcons import collection_resume as recovery
    from progcons.category_agents import CycleWindow
    from progcons.control_requests import directory, save
    from progcons.cycle_timing import aware, cycle_policy
    from progcons.db import session_scope
    from progcons.models import ManagerCycle
    from progcons.pipeline_control import operation_lock, service_state

    clock = (lambda: aware(now)) if now is not None else (lambda: datetime.now(UTC))

    def service_ready():
        state = service_state()
        if state['state'] != 'active' or not state.get('pid'):
            raise ValueError('scheduler_must_be_active_use_control_status')

    def validate_time(session, actual):
        cycle = session.get(ManagerCycle, cycle_id)
        current = CycleWindow.at(actual, settings.feed_timezone, settings.manager_cycle_hours,
            fixed_briefing=settings.manager_fixed_briefing_schedule and settings.manager_cycle_hours == 6)
        if (cycle is None or cycle.window_key != current.start.isoformat()
                or aware(cycle.window_end) != aware(current.end)):
            raise ValueError('collection_resume_requires_current_window')
        report = json.loads(cycle.report_json or '{}')
        policy = report.get('execution', {}).get('timing_policy') or cycle_policy(settings)
        deadline = min(aware(cycle.started_at) + timedelta(seconds=policy['work_budget_seconds']),
                       aware(cycle.window_end) - timedelta(seconds=policy['reserve_seconds']))
        if actual >= deadline:
            raise ValueError('original_cycle_deadline_expired_no_reopen')
        return cycle, deadline

    with operation_lock(root):
        service_ready()
        actual = clock()
        with session_scope(factory) as session:
            cycle, deadline = validate_time(session, actual)
            window_key = cycle.window_key
        path = directory(root)
        # A claimed request is ambiguous until the scheduler records its result.
        # Reuse it; never create a second request or extend a shorter live request.
        for receipt in path.glob('*.receipt'):
            try:
                saved = json.loads(receipt.read_text())
            except (OSError, ValueError):
                continue
            if (saved.get('kind') == 'resume_collection' and saved.get('cycle_id') == cycle_id
                    and saved.get('status') in {'queued', 'running'}):
                if (saved.get('window_key') != window_key
                        or aware(saved['work_until']) != deadline):
                    raise ValueError('existing_resume_has_different_deadline_check_control_status')
                if saved['status'] == 'queued' and actual >= aware(saved['expires_at']):
                    raise ValueError('queued_resume_expired_check_control_status_before_retry')
                return {**saved, 'reused': True, 'original_deadline': deadline.isoformat()}
        request = {'id': uuid.uuid4().hex, 'kind': 'resume_collection', 'status': 'queued',
            'cycle_id': cycle_id, 'requested_at': actual.isoformat(),
            'expires_at': (actual + timedelta(minutes=5)).isoformat(),
            'work_until': deadline.isoformat(), 'deadline_mode': 'original_cycle_deadline'}
        # Same Manager mutex and PostgreSQL advisory lock as the existing CLI.
        with recovery._idle_manager(factory):
            def inspect():
                with session_scope(factory) as session:
                    cycle, fresh_deadline = validate_time(session, clock())
                    if fresh_deadline != deadline:
                        raise ValueError('cycle_deadline_changed_retry_after_status')
                    return recovery.inspect_collection_resume(session, settings, cycle, request,
                        now=clock(), stopped_owner_verified=True)
            seed = inspect()
            if not apply:
                return {'status': 'eligible', 'cycle_id': cycle_id,
                    'original_deadline': deadline.isoformat(),
                    'remaining_seconds': seed['remaining_seconds'], 'request_queued': False}
            request['evidence'] = recovery.capture_cycle_evidence(root, settings, factory, cycle_id)
            request['evidence_zip'] = request['evidence'] + '.zip'
            service_ready()
            seed = inspect()  # Evidence capture must not consume the last remaining budget.
            actual = clock()
            request.update(requested_at=actual.isoformat(),
                expires_at=(actual + timedelta(minutes=5)).isoformat(),
                window_key=seed['window'].start.isoformat(),
                stopped_owner_verified=seed['receipt']['stopped_owner_verified'])
            save(path / (request['id'] + '.receipt'), request)
            save(path / (request['id'] + '.json'), request)
            return {**request, 'original_deadline': deadline.isoformat(), 'reused': False}


def observe(root, factory, request, *, seconds=30):
    from progcons.api_limits import _alive
    from progcons.control_requests import directory
    from progcons.db import session_scope
    from progcons.models import ManagerCycle
    end = time.monotonic() + seconds
    while True:
        receipt = directory(root) / (request['id'] + '.receipt')
        value = json.loads(receipt.read_text())
        with session_scope(factory) as session:
            cycle = session.get(ManagerCycle, request['cycle_id'])
            report = json.loads(cycle.report_json or '{}') if cycle else {}
        claimed = report.get('collection_recovery', {}).get('request_id') == request['id']
        owner = report.get('runtime', {}).get('manager_pid')
        if claimed and owner and _alive(owner):
            return {'status': 'resumed', 'manager_pid': owner,
                    'all_analysis_complete': False, 'receipt_status': value['status']}
        if value['status'] not in {'queued', 'running'}:
            return {'status': value['status'], 'reason': value.get('reason'),
                    'same_cycle_claim_recorded': claimed, 'all_analysis_complete': False}
        if time.monotonic() >= end:
            return {'status': value['status'], 'same_cycle_claim_recorded': claimed,
                    'note': 'Request retained; check control status. Do not start another Manager.'}
        time.sleep(min(1, max(0, end - time.monotonic())))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path.cwd())
    parser.add_argument('--cycle', type=int, required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--wait-seconds', type=int, default=30, choices=range(61), metavar='0..60')
    args = parser.parse_args()
    root = args.root.resolve()
    if not (root / 'src/progcons/pipeline_control.py').is_file():
        parser.error('Run from /home/ubuntu/progcons-news-cloud or provide --root.')
    sys.path.insert(0, str(root / 'src'))
    from progcons.db import build_session_factory
    from progcons.pipeline_control import bootstrap
    root, settings = bootstrap(root)
    factory = build_session_factory(settings.database_url, create_schema=False)
    try:
        result = queue_resume(root, settings, factory, args.cycle, apply=args.apply)
        deadline = datetime.fromisoformat(result['original_deadline'])
        result['original_deadline_kst'] = deadline.astimezone(ZoneInfo('Asia/Seoul')).isoformat()
        if args.apply:
            result['observation'] = observe(root, factory, result, seconds=args.wait_seconds)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.apply and result['observation']['status'] not in {'queued', 'running', 'resumed', 'manager_finished'}:
            return 1
        return 0
    finally:
        factory.kw['bind'].dispose()


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001 - sanitize all diagnostics
        # Never echo connection strings or provider response bodies.
        reason = str(exc) if re.fullmatch(r'[a-z_]{1,160}', str(exc)) else type(exc).__name__
        print(json.dumps({'status': 'refused_or_failed', 'reason': reason}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1) from None
