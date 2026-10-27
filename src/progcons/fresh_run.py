"""Close legacy recovery and launch one detached, bounded fresh-news cycle."""
from __future__ import annotations

import argparse
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
import uuid
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select

from .fresh_policy import KEY, read, summary
from .llm_state import RouterState, digest


def update(settings, **fields):
    state = RouterState(settings)
    with state.db() as db:
        db.execute('BEGIN IMMEDIATE')
        value = json.loads(db.execute('SELECT value FROM routing_state WHERE key=?', (KEY,)).fetchone()[0])
        value.update(fields)
        db.execute('UPDATE routing_state SET value=? WHERE key=?', (json.dumps(value), KEY))
    return value


def process_start(pid):
    try:
        path = Path('/proc/self/stat') if pid == os.getpid() else Path(f'/proc/{pid}/stat')
        fields = path.read_text().rsplit(')', 1)[1].split()
        return None if fields[0] == 'Z' else fields[19]
    except (OSError, IndexError):
        return None


def alive(value):
    pid = value.get('pid') if value else None
    return bool(type(pid) is int and pid > 1 and value.get('process_start')
        and process_start(pid) == value['process_start'])


def window_plan(settings, factory, *, now=None):
    from .category_agents import CycleWindow
    from .cycle_timing import manager_budget
    from .db import session_scope
    from .models import ManagerCycle
    now = now or datetime.now(UTC)
    candidate = now
    with session_scope(factory) as db:
        for _ in range(4):
            window = CycleWindow.at(candidate, settings.feed_timezone, settings.manager_cycle_hours,
                fixed_briefing=settings.manager_fixed_briefing_schedule and settings.manager_cycle_hours == 6)
            start = max(now, window.start)
            budget = manager_budget(settings, window.end, now=start)
            exists = db.scalar(select(ManagerCycle.id).where(ManagerCycle.window_key == window.start.isoformat()))
            if not exists and budget['work_budget_seconds'] >= PLAN['minimum_run_seconds']:
                return {'window_key': window.start.isoformat(), 'start_at': start.timestamp(),
                    'deadline': start.timestamp()+budget['work_budget_seconds'],
                    'window_end': window.end.timestamp()}
            candidate = window.end
    raise ValueError('no_fresh_window_available')


def archive(settings, factory, *, apply=False):
    """One PostgreSQL transaction; immutable results and publication links are untouched."""
    from .backlog_cleanup import image, update_releases
    from .models import (
        AnalysisJob,
        CategoryAgentRun,
        FeedRelease,
        IssueDecision,
        ManagerCycle,
    )
    from .recovery_mode import current
    mode = current(settings)
    if not mode or mode.get('enabled') is not True or mode.get('unknown'):
        raise ValueError('verified_recovery_only_mode_required')
    if not set(PLAN['release_ids']).issubset(mode.get('release_ids') or []):
        raise ValueError('legacy_release_scope_changed')
    with factory.begin() as db:
        query = select(AnalysisJob).where(AnalysisJob.release_id.in_(PLAN['release_ids'])).order_by(AnalysisJob.id)
        if apply:
            query = query.with_for_update()
        if db.scalar(select(ManagerCycle.id).where(ManagerCycle.status == 'running',
                ManagerCycle.id.not_in(PLAN['cycle_ids'])).limit(1)):
            raise ValueError('unselected_manager_claim_requires_review')
        jobs = list(db.scalars(query))
        expected = {j['job_id']: j for j in PLAN['jobs']}
        if {j.id for j in jobs} != set(expected):
            raise ValueError('legacy_job_inventory_changed')
        owners = defaultdict(set)
        for agent in db.scalars(select(CategoryAgentRun)):
            report = json.loads(agent.report_json or '{}')
            rid = report.get('release_id') or (report.get('publishing') or {}).get('release_id')
            if type(rid) is int:
                owners[rid].add(agent.cycle_id)
        changed, receipts = [], []
        now = datetime.now(UTC)
        for job in jobs:
            wanted = expected[job.id]
            if any(getattr(job, k) != wanted[k] for k in ('release_id', 'topic_id', 'input_hash')):
                raise ValueError('legacy_job_identity_changed')
            if owners[job.release_id] != {wanted['cycle_id']}:
                raise ValueError('legacy_cycle_owner_changed')
            if job.status in {'ready', 'excluded'}:
                continue
            if job.status == 'running' or job.worker_id is not None:
                raise ValueError('legacy_job_owner_not_checkpointed')
            if job.status not in {'queued', 'waiting_batch', 'failed'}:
                raise ValueError('legacy_status_unrecognized')
            before = image(job)
            changed.append(job.id)
            if apply:
                job.status, job.error, job.worker_id, job.finished_at = 'excluded', None, None, now
                receipt = {'plan_hash': digest(PLAN), 'before': before, 'after': image(job),
                    'cycle_id': wanted['cycle_id'], 'applied_at': now.isoformat()}
                receipts.append(receipt)
                db.add(IssueDecision(entity_type='analysis_job', entity_key=str(job.id), topic_id=job.topic_id,
                    stage='operator_fresh_archive', decision='exclude', reason_code='legacy_recovery_closed',
                    reason_detail=json.dumps(receipt), title='Legacy recovery closed', normalized_title='legacy recovery closed',
                    title_fingerprint=digest(['fresh_archive', job.id]), input_hash=job.input_hash,
                    decision_version='v47', blocks_analysis=False, blocks_collection=False, terminal=False))
        if apply:
            db.flush()
            update_releases(db, {expected[j]['release_id'] for j in changed})
            receipts = [json.loads(a.reason_detail) for a in db.scalars(select(IssueDecision).where(
                IssueDecision.stage == 'operator_fresh_archive', IssueDecision.decision_version == 'v47',
                IssueDecision.entity_key.in_([str(j) for j in expected])))]
        watermark = db.scalar(select(func.max(AnalysisJob.id))) or 0
        cycle_watermark = db.scalar(select(func.max(ManagerCycle.id))) or 0
        release_watermark = db.scalar(select(func.max(FeedRelease.id))) or 0
    return {'changed_jobs': changed, 'audit_records': receipts, 'job_watermark': watermark,
        'cycle_watermark': cycle_watermark, 'release_watermark': release_watermark, 'new_model_calls': 0}


def prepare(root, settings, factory, *, apply=False):
    from .operations_policy import current as operations
    if (settings.llm_routing_mode != 'free_first_batch' or not operations(settings)
            or not settings.analysis_dispatch_cutoff_enabled or not settings.analysis_frozen_inputs_enabled):
        raise ValueError('fresh_operational_router_and_frozen_inputs_required')
    existing = read(settings)
    if existing and existing.get('phase') != 'preparing':
        return existing
    planned = existing or {'version': 47, 'nonce': uuid.uuid4().hex, 'phase': 'preparing',
        'retired_cycles': PLAN['cycle_ids'], 'retired_releases': PLAN['release_ids'],
        'maximum_paid_attempts': PLAN['maximum_paid_attempts'], 'paid_reserved': 0,
        'cycle_id': None, 'release_ids': [], **window_plan(settings, factory)}
    from .bounded_recovery import boot_id
    if existing is None:
        planned.update(boot_id=boot_id(), deadline_monotonic=time.monotonic()+max(0, planned['deadline']-time.time()))
    before = archive(settings, factory)
    if not apply:
        return {**planned, 'archive': before, 'status': 'plan', 'new_model_calls': 0}
    if existing and existing.get('invalid'):
        raise ValueError('fresh_state_invalid')
    state = RouterState(settings)
    folder = Path(root)/'logs/fresh-v47'/planned['nonce']
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    if existing is None:
        with state.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT value FROM routing_state WHERE key=?', (KEY,)).fetchone()
            if row:
                raise ValueError('fresh_preparation_already_claimed')
            db.execute('INSERT INTO routing_state VALUES (?,?)', (KEY, json.dumps(planned)))
    # The fence is durable before closing jobs. On any failure it remains closed;
    # reapplying finishes preparation, never authorizes another inference budget.
    after = archive(settings, factory, apply=True)
    from .control_requests import save
    folder = Path(root)/'logs/fresh-v47'/planned['nonce']
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    save(folder/'archive.json', after)
    return update(settings, phase='waiting', job_watermark=after['job_watermark'],
        cycle_watermark=after['cycle_watermark'], release_watermark=after['release_watermark'], archive_file=str(folder/'archive.json'))


def metrics(settings, factory, value):
    from .cycle_timing import aware
    from .db import session_scope
    from .models import AnalysisJob, TopicPublication
    releases = value.get('release_ids') or []
    with session_scope(factory) as db:
        jobs = list(db.scalars(select(AnalysisJob).where(AnalysisJob.release_id.in_(releases))))
        published = db.scalar(select(func.count()).select_from(TopicPublication).where(
            TopicPublication.release_id.in_(releases))) or 0
        first = db.scalar(select(func.min(TopicPublication.published_at)).where(TopicPublication.release_id.in_(releases)))
    unknown = 0
    path = Path(settings.llm_state_file).resolve()
    with sqlite3.connect(path.as_uri()+'?mode=ro', uri=True) as db:
        from .resume_checkpoint import resolve_key
        for key, raw in db.execute('SELECT key,context FROM llm_request_meta'):
            context = json.loads(raw or '{}')
            if value.get('cycle_id') is not None and context.get('cycle_id') == value.get('cycle_id'):
                row = db.execute('SELECT status FROM llm_requests WHERE key=?', (resolve_key(db, key),)).fetchone()
                if row and row[0] == 'backup_unknown':
                    unknown += 1
    counts = dict(Counter(j.status for j in jobs))
    ready = counts.get('ready', 0)
    used = value.get('paid_reserved', 0)
    pending = sum(counts.get(k, 0) for k in ('queued', 'waiting_batch', 'running', 'failed'))
    return {'counts': counts, 'published': published, 'unknown': unknown,
        'paid_reserved': used, 'paid_per_full_ready': round(used/ready, 2) if ready else None,
        'first_publication_at': first.isoformat() if first else None,
        'first_publication_seconds': max(0, (aware(first).timestamp()-value['started_at']))
            if first and value.get('started_at') else None,
        'eligible_to_promote': bool(value.get('phase') == 'finished' and ready and published
            and not pending and not unknown and used/ready <= 40)}


def launch(root, settings):
    value = read(settings)
    if value.get('phase') != 'waiting' or alive(value):
        return value
    log = Path(root)/'logs/fresh-v47'/value['nonce']/'schedule.log'
    log.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        child = subprocess.Popen([sys.executable, '-u', '-m', 'progcons.fresh_run',
            '--root', str(root), '--worker', value['nonce']], cwd=root,
            env={**os.environ, 'PROGCONS_PROJECT_ROOT': str(root)}, stdin=subprocess.DEVNULL,
            stdout=fd, stderr=subprocess.STDOUT, start_new_session=True)
    finally:
        os.close(fd)
    # The worker claims its own PID under the durable worker lock.
    for _ in range(30):
        current = read(settings)
        if current.get('pid') == child.pid or child.poll() is not None:
            return current
        time.sleep(.1)
    return read(settings)


def stop(root, settings):
    value = read(settings)
    if not alive(value):
        return {'status': 'not_running', **summary(value)}
    if os.getpgid(value['pid']) != value['pid']:
        raise ValueError('fresh_process_group_mismatch')
    os.killpg(value['pid'], signal.SIGINT)
    for _ in range(45):
        if not alive(value):
            break
        time.sleep(1)
    return {'status': 'stopping' if alive(value) else 'stopped', **summary(read(settings))}


def worker(root, settings, factory, nonce):
    import fcntl

    from .admin_status import update_admin_status
    from .control_requests import save
    from .llm_batch import run_analysis_recovery, run_batch_cycle, run_paid_backups
    from .pipeline_control import service_state
    value = read(settings)
    if not value or value.get('nonce') != nonce or value['phase'] != 'waiting':
        return
    path = Path(settings.llm_state_file).with_suffix('.fresh-worker.lock')
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    manager = None
    reason = 'interrupted'
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return
    try:
        if service_state()['state'] not in {'inactive', 'failed'}:
            raise ValueError('fresh_scheduler_must_remain_stopped')
        value = update(settings, pid=os.getpid(), process_start=process_start(os.getpid()))
        print(json.dumps({'timestamp': datetime.now(UTC).isoformat(), 'event': 'fresh_start' if value.get('manual_start') else 'fresh_wait', **summary(value)}, ensure_ascii=False), flush=True)
        from .fresh_policy import expired
        while time.time() < value['start_at'] and not expired(value):
            update_admin_status(settings, factory)
            time.sleep(min(10, value['start_at']-time.time()))
        if expired(value):
            reason = 'expired_before_start'
            return
        manager = subprocess.Popen([sys.executable, '-u', '-m', 'progcons.fresh_run',
            '--root', str(root), '--manager', nonce], cwd=root,
            env={**os.environ, 'PROGCONS_PROJECT_ROOT': str(root)}, start_new_session=True)
        update(settings, manager_pid=manager.pid, manager_start=process_start(manager.pid))
        while not expired(value):
            # Existing ownership locks and job claims serialize all continuation.
            run_batch_cycle(settings, factory, resume=False, lightweight=True)
            from .bounded_recovery import wall_timeout
            from .model_routing_policy import paid_tick_wall_seconds
            with wall_timeout(paid_tick_wall_seconds(settings, value['deadline']-time.time())):
                run_paid_backups(settings)
            run_analysis_recovery(settings, factory)
            value = read(settings)
            point = metrics(settings, factory, value)
            print(json.dumps({'timestamp': datetime.now(UTC).isoformat(), 'event': 'fresh_progress', **summary(value), **point}, ensure_ascii=False), flush=True)
            if manager.poll() is not None:
                if manager.returncode:
                    reason = 'manager_failed'
                    break
                if not sum(point['counts'].get(k, 0) for k in ('queued', 'waiting_batch', 'running')):
                    reason = 'completed'
                    break
                from .model_routing_policy import cycle_limit
                limit = cycle_limit(settings, value['maximum_paid_attempts'])
                if limit is not None and value['paid_reserved'] >= limit:
                    reason = 'paid_budget_exhausted'
                    break
            time.sleep(2)
        else:
            reason = 'time_limit'
    except KeyboardInterrupt:
        reason = 'operator_stopped'
    except Exception as exc:  # noqa: BLE001 - record type only, no provider response bodies
        reason = 'worker_error_' + type(exc).__name__
        print(json.dumps({'event': 'fresh_error', 'error_type': type(exc).__name__}), flush=True)
    finally:
        if manager is not None and manager.poll() is None:
            os.killpg(manager.pid, signal.SIGINT)
            try:
                manager.wait(timeout=30)
            except subprocess.TimeoutExpired:
                os.killpg(manager.pid, signal.SIGTERM)
                manager.wait(timeout=10)
        if manager is not None:
            # Harvest only already-saved results after the Manager exits. No
            # fresh inference is permitted by this finite final pass.
            value = read(settings)
            if value.get('cycle_id') and value.get('release_ids'):
                from .cached_recovery import run
                try:
                    run(root, settings, factory, [value['cycle_id']], apply=True,
                        seconds=max(1, min(60, int(value['deadline']-time.time()))))
                except Exception as exc:  # noqa: BLE001 - keep saved responses for diagnosis
                    print(json.dumps({'event': 'fresh_cached_cleanup_error', 'error_type': type(exc).__name__}), flush=True)
        value = update(settings, phase='finished' if reason != 'operator_stopped' else 'interrupted',
            finished_at=time.time(), stop_reason=reason)
        report = {'observed_at': datetime.now(UTC).isoformat(), **summary(value), 'metrics': metrics(settings, factory, value),
            'regular_schedule_resumed': False}
        file = Path(root)/'logs/fresh-v47'/nonce/'result.json'
        save(file, report)
        update(settings, report_file=str(file))
        update_admin_status(settings, factory)
        print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
        os.close(fd)


def manager_child(root, settings, factory, nonce):
    from .fresh_policy import manager_permit
    from .scheduler import _scheduled_cycle
    value = read(settings)
    if not value or value.get('nonce') != nonce or value['phase'] != 'waiting':
        raise ValueError('fresh_manager_scope_refused')
    scoped = settings.model_copy(update={'manager_shared_discovery_enabled': True,
        'auto_dedupe_published_topics': False})
    with manager_permit(nonce):
        result = _scheduled_cycle(scoped, factory,
            expected_window=datetime.fromisoformat(value['window_key']),
            request_expires_at=datetime.fromtimestamp(value['deadline'], UTC))
    if result.get('status') in {'held', 'expired', 'skipped'}:
        raise ValueError('fresh_manager_not_started')


def request_immediate(root, settings, factory):
    """Retarget an unused waiting permit; never renew its nonce, budget or expiry."""
    from .bounded_recovery import boot_id
    from .cycle_timing import cycle_policy
    from .db import session_scope
    from .fresh_policy import expired
    from .models import ManagerCycle
    value = read(settings)
    if not value or value.get('invalid'):
        raise ValueError('verified_fresh_state_required')
    if value.get('cycle_id') is not None or value.get('phase') == 'running':
        return value
    if value.get('manual_start') and value.get('phase') == 'waiting':
        return value
    if (value.get('phase') != 'interrupted' or value.get('stop_reason') != 'operator_stopped'
            or not value.get('immediate_handoff_requested_at') or alive(value)
            or value.get('release_ids') or value.get('paid_reserved') != 0):
        raise ValueError('unused_waiting_worker_checkpoint_required')
    if expired(value) or value.get('boot_id') != boot_id():
        raise ValueError('original_fresh_permit_expired')
    with session_scope(factory) as db:
        if db.scalar(select(ManagerCycle.id).where(ManagerCycle.id > value['cycle_watermark']).limit(1)):
            raise ValueError('new_cycle_exists_no_retarget')
    wall, mono = time.time(), time.monotonic()
    seconds = min(cycle_policy(settings)['work_budget_seconds'],
        value['deadline']-wall, value['deadline_monotonic']-mono)
    if seconds <= 0:
        raise ValueError('original_fresh_permit_expired')
    start = datetime.fromtimestamp(wall, UTC)
    if value.get('report_file'):
        previous = Path(value['report_file'])
        expected = Path(root)/'logs/fresh-v47'/value['nonce']/'result.json'
        if previous.resolve() != expected.resolve():
            raise ValueError('unexpected_report_path')
        if previous.is_file():
            archive = previous.with_name('pre-start-interruption.json')
            if not archive.exists():
                os.replace(previous, archive)
    state = RouterState(settings)
    with state.db() as db:
        db.execute('BEGIN IMMEDIATE')
        current = json.loads(db.execute('SELECT value FROM routing_state WHERE key=?', (KEY,)).fetchone()[0])
        if current != value:
            raise ValueError('fresh_state_changed_no_retarget')
        current.update(phase='waiting', manual_start=True,
            previous_window={k: value.get(k) for k in ('window_key', 'start_at', 'window_end', 'deadline')},
            window_key=start.isoformat(), start_at=wall,
            window_end=wall+seconds+cycle_policy(settings)['reserve_seconds'],
            source_start=wall-settings.manager_cycle_hours*3600,
            deadline=wall+seconds, deadline_monotonic=mono+seconds,
            finished_at=None, stop_reason=None, report_file=None, pid=None, process_start=None,
            manager_pid=None, manager_start=None)
        db.execute('UPDATE routing_state SET value=? WHERE key=?', (json.dumps(current), KEY))
    return current


def command(root, argv):
    parser = argparse.ArgumentParser(prog='background fresh schedule', description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--apply', action='store_true')
    actions.add_argument('--start-now', action='store_true')
    actions.add_argument('--stop', action='store_true')
    actions.add_argument('--promote', action='store_true')
    parser.add_argument('--brief', action='store_true')
    args = parser.parse_args(argv)
    from .cached_recovery import stopped_owner
    from .db import build_session_factory
    from .pipeline_control import bootstrap
    root, settings = bootstrap(root)
    from sqlalchemy.engine import make_url
    if make_url(settings.database_url).get_backend_name() != 'postgresql':
        raise ValueError('expected_deployed_postgresql')
    factory = build_session_factory(settings.database_url, create_schema=False)
    try:
        if args.start_now:
            if os.geteuid() == 0:
                raise ValueError('run_as_ubuntu_without_sudo')
            existing = read(settings)
            if existing and existing.get('cycle_id') is not None:
                report = {**summary(existing), 'process_alive': alive(existing),
                    'metrics': metrics(settings, factory, existing), 'launch_status': 'existing_cycle_preserved'}
            else:
                with stopped_owner(root, settings, factory):
                    request_immediate(root, settings, factory)
                launch(root, settings)
                for _ in range(50):
                    value = read(settings)
                    if value.get('cycle_id') is not None or not alive(value):
                        break
                    time.sleep(.1)
                report = {**summary(value), 'process_alive': alive(value),
                    'metrics': metrics(settings, factory, value), 'launch_status': 'immediate_launch_requested'}
        elif args.stop:
            report = stop(root, settings)
        elif args.promote:
            value = read(settings)
            if not value or not metrics(settings, factory, value)['eligible_to_promote']:
                raise ValueError('fresh_canary_validation_not_passed')
            with stopped_owner(root, settings, factory):
                from .recovery_mode import set_mode
                set_mode(root, RouterState(settings), enabled=False)
                report = update(settings, phase='promoted', promoted_at=time.time())
            from .pipeline_control import operate
            report = {'fresh': summary(report), 'schedule': operate(root, 'start')}
        elif args.apply:
            if os.geteuid() == 0:
                raise ValueError('run_as_ubuntu_without_sudo')
            existing = read(settings)
            if existing and existing.get('phase') not in {'preparing', 'waiting'}:
                report = {**summary(existing), 'process_alive': alive(existing), 'metrics': metrics(settings, factory, existing)}
            else:
                with stopped_owner(root, settings, factory):
                    prepare(root, settings, factory, apply=True)
                value = launch(root, settings)
                report = {**summary(value), 'process_alive': alive(value), 'new_model_calls_in_launcher': 0}
        else:
            value = read(settings)
            report = ({**summary(value), 'process_alive': alive(value), 'metrics': metrics(settings, factory, value)}
                if value else prepare(root, settings, factory))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except ValueError as exc:
        print(json.dumps({'status': 'blocked', 'reason': str(exc)}, ensure_ascii=False))
        return 1
    finally:
        factory.kw['bind'].dispose()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--worker')
    group.add_argument('--manager')
    args = parser.parse_args()
    from .db import build_session_factory
    from .pipeline_control import bootstrap
    root, settings = bootstrap(args.root)
    factory = build_session_factory(settings.database_url, create_schema=False)
    try:
        if args.worker:
            worker(root, settings, factory, args.worker)
        else:
            manager_child(root, settings, factory, args.manager)
    finally:
        factory.kw['bind'].dispose()


PLAN = json.loads('{"version": 47, "cycle_ids": [10, 11, 12, 13], "release_ids": [44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 60, 61, 62, 63], "jobs": [{"cycle_id": 13, "release_id": 60, "job_id": 377, "topic_id": 763, "input_hash": "b580a46b175f104678022b0860e4d23b101ad046b444b236e3a5f97a09e3258b"}, {"cycle_id": 13, "release_id": 60, "job_id": 378, "topic_id": 764, "input_hash": "bd5d9e29f4d96cc84ef5f8c752fbd19e4b753223fb7e1056602920509f807697"}, {"cycle_id": 13, "release_id": 60, "job_id": 379, "topic_id": 766, "input_hash": "7f8c9f10d60d77d0ba8c791827b63e58035ecdbfb8ce2bdc5fc958e25303d0d5"}, {"cycle_id": 13, "release_id": 60, "job_id": 380, "topic_id": 768, "input_hash": "9e3067b78c7c17b7328d0cc781db625e50db023bc1bf5f2b4f351c220fc1c9e5"}, {"cycle_id": 13, "release_id": 60, "job_id": 381, "topic_id": 769, "input_hash": "09cf8e766ac5b4b357ed0a1b5fd74a7d616279ac9fbad8ec3609d950a4da135d"}, {"cycle_id": 13, "release_id": 61, "job_id": 382, "topic_id": 711, "input_hash": "5ecbf4ee66af7910a290cb87abb52301b1628a55bd282c23471661c2b3741012"}, {"cycle_id": 13, "release_id": 62, "job_id": 383, "topic_id": 731, "input_hash": "ec61c8e22dbcc737ad9816dbd28e894f5f59a1f6253f9feb90cef1079cd735ff"}, {"cycle_id": 13, "release_id": 62, "job_id": 384, "topic_id": 734, "input_hash": "107cbfcd9f972cfe25479337385a304e803d2e65f1a9dbe93d4b05e8f1b9597f"}, {"cycle_id": 13, "release_id": 62, "job_id": 385, "topic_id": 735, "input_hash": "b1a6a122a1147c2ffddcc7effc60018619b13a027352409b64602c4b007aaa96"}, {"cycle_id": 13, "release_id": 62, "job_id": 386, "topic_id": 736, "input_hash": "ec01065284f99b415cb8bb2e9dc97a8f8b7b8773cab109d5c2593b335bf0235e"}, {"cycle_id": 13, "release_id": 62, "job_id": 387, "topic_id": 738, "input_hash": "80d6732c865aad66dfeaf94c6abd8243c82cae2ee697d5c50a540b5a7813ae49"}, {"cycle_id": 13, "release_id": 63, "job_id": 388, "topic_id": 722, "input_hash": "1c84538346e8674090a357622b25f8c97e7c9ac4f087a0be4bfde9737618555f"}, {"cycle_id": 13, "release_id": 63, "job_id": 389, "topic_id": 723, "input_hash": "59635c359e85a80d45d2a908ff33ba53bef5ca755e5b25295258b4a53ff179fa"}, {"cycle_id": 12, "release_id": 54, "job_id": 343, "topic_id": 653, "input_hash": "c9ea99739f35db72911213c5c3d3ab974c00e103bc2fb4a92c9f8a7e34029c09"}, {"cycle_id": 12, "release_id": 54, "job_id": 344, "topic_id": 654, "input_hash": "deaefe1fdfd6351e0a5e11be0d4bbd56c8eaa476251fabc46ca960143ef433bb"}, {"cycle_id": 12, "release_id": 54, "job_id": 345, "topic_id": 656, "input_hash": "8c83ace2a0d9b8059d458fd5a8b6f81f64952ec07d0632374b8c7247b2b8322d"}, {"cycle_id": 12, "release_id": 55, "job_id": 346, "topic_id": 691, "input_hash": "fece6e71d232cb43dcf9889bff5e8c0f5b49c20c205a83f1743c0fddffeffc14"}, {"cycle_id": 12, "release_id": 56, "job_id": 347, "topic_id": 671, "input_hash": "c58d3d63fe47bcdd23d95ed9cfc43075fdb4eafcaa66462f7c48dc3935f5cebf"}, {"cycle_id": 12, "release_id": 56, "job_id": 348, "topic_id": 674, "input_hash": "8d9052ce8950f976e6210ae2883943f1dd849e55065e18c4e61b6788057fc676"}, {"cycle_id": 12, "release_id": 56, "job_id": 349, "topic_id": 675, "input_hash": "a73415a7e0a3601f5e6b6323a299db4a52f43e545a028ea4f22f5b2c3a4480fb"}, {"cycle_id": 12, "release_id": 56, "job_id": 350, "topic_id": 676, "input_hash": "82106f1f491e752305383b8f0f2b2d7ec12922fac1dd178571c8eb68c5725741"}, {"cycle_id": 12, "release_id": 56, "job_id": 351, "topic_id": 678, "input_hash": "f752b6eced4db4e6d7a9b7271a6364f735f1e1146bc311d3f578c543cbf06c26"}, {"cycle_id": 12, "release_id": 56, "job_id": 352, "topic_id": 679, "input_hash": "76f9da15e86ec9547c3774c52e7cded3ca8e363bc9afb152e1c045434b83fe50"}, {"cycle_id": 12, "release_id": 56, "job_id": 353, "topic_id": 680, "input_hash": "d48565933ec5a79cbfe3cb65d9a63fa03d1f9839556cd4d9b76b01c12a90d627"}, {"cycle_id": 12, "release_id": 57, "job_id": 354, "topic_id": 661, "input_hash": "620fca295ab1f29e6c8bcdaf59ab2e007ae2a4c7170b0d659be89facc677d066"}, {"cycle_id": 12, "release_id": 57, "job_id": 355, "topic_id": 662, "input_hash": "1936ed5c73c4f200143df5145d152ebf7d4653512ab46c2504e82532a2b9bb2f"}, {"cycle_id": 12, "release_id": 58, "job_id": 356, "topic_id": 632, "input_hash": "2248532f0e40cae674d6baac2f94cbcab40b7c112049ca0d73a398063e9699b6"}, {"cycle_id": 12, "release_id": 58, "job_id": 357, "topic_id": 634, "input_hash": "8767c9fec1d95c7f8e2afdc7afa18b2e61864271f40a44cc0441a7ae1f9550ea"}, {"cycle_id": 12, "release_id": 59, "job_id": 358, "topic_id": 641, "input_hash": "27de7ee6ccfb29b9960cea7f6905e33e0ad7a3eaa34b266cad62431f68261e9c"}, {"cycle_id": 12, "release_id": 59, "job_id": 359, "topic_id": 642, "input_hash": "3f0fbebdf9fafa92270b3de8dd9d8e39af7706c2263b96e0cc684c7eaa1f6d69"}, {"cycle_id": 11, "release_id": 49, "job_id": 303, "topic_id": 603, "input_hash": "781fd305fa0eb3b62211ce1d48e1535689642e6d7f47cc022d7706c534732b3e"}, {"cycle_id": 11, "release_id": 49, "job_id": 304, "topic_id": 604, "input_hash": "8af62b88f68d51f9b0d39a24cf5835bac2b2a714d13a15a0530496a5e1e36557"}, {"cycle_id": 11, "release_id": 49, "job_id": 305, "topic_id": 605, "input_hash": "54fce844474d0740ebb8487827d5e9fe735923984c3e85c2484a589092b432de"}, {"cycle_id": 11, "release_id": 49, "job_id": 306, "topic_id": 606, "input_hash": "6a638b98bdcf87a5f3f551ce6d69155196e88785fbd6965793e853384bc246d2"}, {"cycle_id": 11, "release_id": 49, "job_id": 307, "topic_id": 607, "input_hash": "1ca6beb9bff1dbed8c17b2e52ed6d44457aceb789ce174ab907e2848c120d4b3"}, {"cycle_id": 11, "release_id": 49, "job_id": 308, "topic_id": 609, "input_hash": "77fd210081dd8d316b7621c0dd83e45f687cbcdb2c88882d04da50612a0a5dbd"}, {"cycle_id": 11, "release_id": 50, "job_id": 309, "topic_id": 621, "input_hash": "9c99f8d75062e24a48710f11bd8dff41f33fe5919ff13ef74c53139ae86cc8dc"}, {"cycle_id": 11, "release_id": 50, "job_id": 310, "topic_id": 623, "input_hash": "94d0de49d354e463e1cc96a7b8d05511452207d799f7ed3d15fb73d824565fa8"}, {"cycle_id": 11, "release_id": 50, "job_id": 311, "topic_id": 624, "input_hash": "f46d8654c25ba229f9c902624c1c05a4fb130580089e6b02eff39a6d292bbfcd"}, {"cycle_id": 11, "release_id": 50, "job_id": 312, "topic_id": 626, "input_hash": "e98258894ba62f8e6bbb1b358412dd092a8b29c5f13a9ebc342bd03d28700ba4"}, {"cycle_id": 11, "release_id": 50, "job_id": 313, "topic_id": 627, "input_hash": "9145cc3f461c85b74609fe0e6e9f77272f4be9268795e48818e5132a68b4a75d"}, {"cycle_id": 11, "release_id": 50, "job_id": 314, "topic_id": 628, "input_hash": "78db7c721cc1661b93b6e599fcb0930d090df46c62f4e0e8abc36304df6d7e61"}, {"cycle_id": 11, "release_id": 50, "job_id": 315, "topic_id": 629, "input_hash": "4ca4cfd5bca0abc0408ef8bd12d466dababc194a9d0e0253113420ad9358b50c"}, {"cycle_id": 11, "release_id": 50, "job_id": 316, "topic_id": 630, "input_hash": "01608994056d34f3ba93db27f67c459b855d119ba83f712f811c93eb6db751ab"}, {"cycle_id": 11, "release_id": 51, "job_id": 317, "topic_id": 561, "input_hash": "4d79e7cce7d040dc8c31d532cd67854d8a60d8e5e1137fd3472d2f1be4131762"}, {"cycle_id": 11, "release_id": 51, "job_id": 318, "topic_id": 563, "input_hash": "6f00f2828208fe4b83f437750c2f617afd55953fd443e5d5d8bfd39bb9927daf"}, {"cycle_id": 11, "release_id": 52, "job_id": 319, "topic_id": 612, "input_hash": "f4704bb72a46114fb5a61c16a9b3ceb749ce1123103fc87468576ed159daa801"}, {"cycle_id": 11, "release_id": 52, "job_id": 320, "topic_id": 613, "input_hash": "3c1e90e59c2985a5d62b03ca17491a9319ab4d86235121bc1b3bab39f1c80785"}, {"cycle_id": 11, "release_id": 53, "job_id": 321, "topic_id": 591, "input_hash": "c46c2a6e829e4bce416e94067f9a0949b393b8beb9b5e56fb1612af3507485b6"}, {"cycle_id": 11, "release_id": 53, "job_id": 322, "topic_id": 592, "input_hash": "d44ff8561ee1dd336124e51d574957c82fb7ed538d314e94ea08e9ef19da0b35"}, {"cycle_id": 10, "release_id": 44, "job_id": 273, "topic_id": 523, "input_hash": "223add423dbd88c0629de1d1c17a2feccb49ca5908f1d38fa4fc8781fe31ca03"}, {"cycle_id": 10, "release_id": 44, "job_id": 274, "topic_id": 524, "input_hash": "97df6740a1e9328cf9c10adf70a3df07ee28c7958e823d5313fe4d0fa0bf8bad"}, {"cycle_id": 10, "release_id": 44, "job_id": 275, "topic_id": 526, "input_hash": "98935cde9d520eec92b0b8d3095a7094c591b17e25e33279f89ce39979d5c25c"}, {"cycle_id": 10, "release_id": 44, "job_id": 276, "topic_id": 528, "input_hash": "3e9a710b13fec07a2ba5ea1f6934e912f54d1321ec82ceec39548afecd1e7e1c"}, {"cycle_id": 10, "release_id": 44, "job_id": 277, "topic_id": 529, "input_hash": "b6ed5360a83771ad3bcf247e5a337cef0f23dd0aa18fbd32481299a476d94cc1"}, {"cycle_id": 10, "release_id": 45, "job_id": 278, "topic_id": 511, "input_hash": "6c0f7380b264d7a503361ce7fb26f5b689fc065698d737f139fdd1b17484599b"}, {"cycle_id": 10, "release_id": 45, "job_id": 279, "topic_id": 515, "input_hash": "948f12099c48fb28c53a9190e7a845a65f64b2c14e6f8f304ffe1841aa71f4ef"}, {"cycle_id": 10, "release_id": 45, "job_id": 280, "topic_id": 516, "input_hash": "9ea41aa705c58962dfedab4830d02ece852a18bda5b11a5d786c6410c8cc02f1"}, {"cycle_id": 10, "release_id": 45, "job_id": 281, "topic_id": 518, "input_hash": "565b0a8f9d1063987873a83561fb3631391a8d60da979122a7faf683664f56dd"}, {"cycle_id": 10, "release_id": 45, "job_id": 282, "topic_id": 519, "input_hash": "844e6ef0dc0ebf7c987d87cff7c76582d9dd3b70bdd9089d0908a4449c50d856"}, {"cycle_id": 10, "release_id": 46, "job_id": 283, "topic_id": 552, "input_hash": "13f50c223c78f803476745acba53103993f1c0b4d6b5a24787174fd95efd7b28"}, {"cycle_id": 10, "release_id": 47, "job_id": 284, "topic_id": 531, "input_hash": "ab68cdc05bdc4302f644bfb74b4e7862be46bd1f20ae488aeeca4263bbcb3ddf"}, {"cycle_id": 10, "release_id": 47, "job_id": 285, "topic_id": 532, "input_hash": "0e87c2d82c8777808ed03bd5277762bc23e00bd3480108467d942fdb011f2cbd"}, {"cycle_id": 10, "release_id": 48, "job_id": 286, "topic_id": 541, "input_hash": "cdc51eae516500926382046127bafde9653d50113bc3e622f273722c1d608330"}, {"cycle_id": 10, "release_id": 48, "job_id": 287, "topic_id": 542, "input_hash": "986036ae0f45633ba2040330ca85d0156ec6fc848b6e122f577538416865a788"}], "maximum_paid_attempts": 200, "minimum_run_seconds": 3600, "comment_sample_size": 50, "automatic_regular_resume": false}')


if __name__ == '__main__':
    os.umask(0o077)
    main()
