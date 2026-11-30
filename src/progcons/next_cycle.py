"""One explicit handoff: preserve cycle 15 and run the 2026-10-26 21:00 window."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from .fresh_policy import KEY as FRESH_KEY
from .fresh_policy import expired, read, summary
from .fresh_run import alive, launch
from .llm_state import RouterState, digest

TARGET = '2026-10-26T21:00:00+09:00'
GRANT_KEY = 'next_cycle_v49:' + TARGET
SOURCE_CYCLE = 15
MODE_KEY = 'recovery_only_v31'
MINIMUM_SECONDS = 3600


def saved_grant(settings):
    with sqlite3.connect(Path(settings.llm_state_file).resolve().as_uri()+'?mode=ro', uri=True) as db:
        row = db.execute('SELECT value FROM routing_state WHERE key=?', (GRANT_KEY,)).fetchone()
    return json.loads(row[0]) if row else None


def timing(settings, *, now=None):
    from .cycle_timing import cycle_policy
    if (settings.feed_timezone != 'Asia/Seoul' or settings.manager_cycle_hours != 6
            or not settings.manager_fixed_briefing_schedule):
        raise ValueError('expected_korea_fixed_six_hour_schedule')
    wall = time.time() if now is None else now
    start = datetime.fromisoformat(TARGET)
    end = start + timedelta(hours=6)
    budget = cycle_policy(settings)
    deadline = min(start.timestamp()+budget['work_budget_seconds'],
                   end.timestamp()-budget['reserve_seconds'])
    if deadline - max(wall, start.timestamp()) < MINIMUM_SECONDS:
        raise ValueError('target_window_has_less_than_one_hour_no_new_permit')
    return {'window_key': TARGET, 'start_at': start.timestamp(), 'deadline': deadline,
            'window_end': end.timestamp(), 'start_at_local': TARGET,
            'deadline_local': datetime.fromtimestamp(deadline, ZoneInfo('Asia/Seoul')).isoformat(),
            'late_start': wall > start.timestamp()}


def inventory(factory, evidence):
    from .models import AnalysisJob, FeedRelease, ManagerCycle, TopicPublication
    with factory() as db:
        cycle_max = db.scalar(select(func.max(ManagerCycle.id))) or 0
        if cycle_max != SOURCE_CYCLE:
            raise ValueError('cycle_inventory_changed_no_new_permit')
        if db.scalar(select(ManagerCycle.id).where(ManagerCycle.status == 'running').limit(1)):
            raise ValueError('manager_still_running')
        source = db.get(ManagerCycle, SOURCE_CYCLE)
        if source is None or source.finished_at is None:
            raise ValueError('source_cycle_not_checkpointed')
        expected = {r['job_id']: r for r in evidence['jobs']}
        releases = sorted({r['release_id'] for r in expected.values()})
        jobs = list(db.scalars(select(AnalysisJob).where(AnalysisJob.release_id.in_(releases))))
        if {j.id for j in jobs} != set(expected):
            raise ValueError('source_job_inventory_changed')
        for job in jobs:
            if any(getattr(job, k) != expected[job.id][k] for k in ('topic_id','release_id','input_hash')):
                raise ValueError('source_job_identity_changed')
            # Publishing intentionally retains worker_id on completed rows as
            # history. It is a live claim only for a nonterminal job. Real
            # process/worker locks are checked separately before applying.
            if job.status == 'running' or job.status not in {'ready','excluded'} and job.worker_id is not None:
                raise ValueError(f'source_job_owner_not_checkpointed:job_id={job.id},status={job.status}')
        published = db.scalar(select(func.count()).select_from(TopicPublication).where(
            TopicPublication.release_id.in_(releases))) or 0
        return {'cycle_watermark': cycle_max,
                'release_watermark': db.scalar(select(func.max(FeedRelease.id))) or 0,
                'job_watermark': db.scalar(select(func.max(AnalysisJob.id))) or 0,
                'source_releases': releases, 'source_jobs': [j.id for j in jobs],
                'source_status_counts': {s: sum(j.status == s for j in jobs) for s in {j.status for j in jobs}},
                'source_publications_preserved': published}


def prepare(root, settings, factory, evidence, *, apply=False):
    """Caller owns operation, Manager, analysis and inference locks when applying."""
    prior = saved_grant(settings)
    value = read(settings)
    if prior:
        if not value or value.get('nonce') != prior['target_nonce']:
            raise ValueError('handoff_grant_does_not_match_current_state')
        return prior  # Never renew the start, deadline, counters, nonce or permit.
    if (not value or value.get('invalid') or value.get('cycle_id') != SOURCE_CYCLE
            or value.get('phase') not in {'finished','interrupted','expired','blocked'} or alive(value)):
        raise ValueError('finished_cycle15_required')
    from .model_routing_policy import current
    policy = current(settings)
    if apply and (not policy or policy['mode'] != 'paid_only'
                  or policy['cycle_limit'] is not None or policy['issue_limit'] is not None):
        raise ValueError('paid_only_unlimited_policy_required')
    from .recovery_mode import current as recovery_current
    mode = recovery_current(settings)
    if not mode or not mode.get('enabled') or mode.get('unknown') or mode.get('cycle_ids') != [SOURCE_CYCLE]:
        raise ValueError('verified_cycle15_recovery_scope_required')
    if not (settings.llm_routing_mode == 'free_first_batch' and settings.analysis_dispatch_cutoff_enabled
            and getattr(settings, 'analysis_frozen_inputs_enabled', False)):
        raise ValueError('operational_router_and_frozen_inputs_required')
    plan = timing(settings)
    before = inventory(factory, evidence)
    result = {'version': 49, 'target_window': TARGET, 'source_cycle_id': SOURCE_CYCLE,
        'source_nonce': value['nonce'], 'source_state_hash': digest(value), **before, **plan,
        'publication_database_writes': 0, 'source_requests_reissued': False,
        'source_usage_counters_reset': False, 'automatic_regular_resume': False}
    if not apply:
        return {'status': 'plan', **result}
    from .bounded_recovery import boot_id
    now = time.time()
    nonce = uuid.uuid4().hex
    next_value = {'version': 47, 'transition_version': 49, 'nonce': nonce, 'phase': 'waiting',
        'retired_cycles': sorted(set(value['retired_cycles']) | {SOURCE_CYCLE}),
        'retired_releases': sorted(set(value['retired_releases']) | set(before['source_releases'])),
        'operator_closed_cycles': sorted(set(value.get('operator_closed_cycles', [])) | {SOURCE_CYCLE}),
        'maximum_paid_attempts': None, 'paid_reserved': 0, 'cycle_id': None, 'release_ids': [],
        **{k: plan[k] for k in ('window_key','start_at','deadline','window_end')},
        **{k: before[k] for k in ('cycle_watermark','release_watermark','job_watermark')},
        'boot_id': boot_id(), 'deadline_monotonic': time.monotonic()+max(0,plan['deadline']-now),
        'previous_nonce': value['nonce'], 'previous_cycle_id': SOURCE_CYCLE,
        'pid': None, 'process_start': None, 'report_file': None,
        'finished_at': None, 'stop_reason': None, 'handoff_key': GRANT_KEY}
    result.update(target_nonce=nonce, requested_at=now, previous_fresh_state=value,
                  previous_recovery_mode=mode, status='armed')
    waiting_mode = {**mode, 'id': nonce, 'cycle_ids': [], 'release_ids': [],
                    'reason': 'next_single_cycle_waiting', 'automatic_regular_resume': False}
    state = RouterState(settings)
    with state.db() as db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute('SELECT 1 FROM routing_state WHERE key=?', (GRANT_KEY,)).fetchone():
            raise ValueError('handoff_claim_changed_retry_same_command')
        row = db.execute('SELECT value FROM routing_state WHERE key=?', (FRESH_KEY,)).fetchone()
        other = db.execute('SELECT value FROM routing_state WHERE key=?', (MODE_KEY,)).fetchone()
        if not row or json.loads(row[0]) != value or not other or json.loads(other[0]) != mode:
            raise ValueError('source_control_state_changed_no_handoff')
        db.execute('INSERT INTO routing_state VALUES (?,?)', (GRANT_KEY,json.dumps(result)))
        db.execute('UPDATE routing_state SET value=? WHERE key=?', (json.dumps(next_value),FRESH_KEY))
        db.execute('UPDATE routing_state SET value=? WHERE key=?', (json.dumps(waiting_mode),MODE_KEY))
        db.execute('INSERT INTO llm_events(request_key,kind,at,details) VALUES (?,?,?,?)',
            (None,'cycle15_preserved_next_cycle_armed',now,json.dumps({k:result[k] for k in
                ('target_nonce','source_cycle_id','source_nonce','target_window','deadline')})))
    return result


def execute(root, settings, factory, evidence):
    from .pipeline_control import operation_lock
    from .policy_checkpoint import stopped_owners
    with operation_lock(root):
        prior, value = saved_grant(settings), read(settings)
        if prior and (not value or value.get('nonce') != prior['target_nonce']):
            raise ValueError('handoff_grant_does_not_match_current_state')
        if prior and alive(value):
            return status(settings, prior)
        if prior and value.get('phase') != 'waiting':
            return status(settings, prior)  # A completed/stopped test is never relaunched.
        allowed = prior['target_nonce'] if prior else None
        with stopped_owners(root, settings, allow_waiting_nonce=allowed):
            record = prepare(root, settings, factory, evidence, apply=True)
            value = read(settings)
            if expired(value):
                raise ValueError('handoff_permit_expired_no_replacement_created')
            from .control_requests import save
            folder = Path(root)/'logs/next-cycle-v49'/record['target_nonce']
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            save(folder/'handoff.json', record)
        # Release fresh/Manager locks BEFORE the child tries to acquire them.
        launch(root, settings)
        value = read(settings)
        if value.get('phase') == 'waiting' and not alive(value):
            raise ValueError('handoff_saved_worker_not_alive_retry_same_command')
        return status(settings, record)


def status(settings, record=None):
    value = read(settings)
    record = record or saved_grant(settings)
    return {'version':49, 'fresh':summary(value), 'process_alive':alive(value),
        'handoff': {k:record.get(k) for k in ('status','source_cycle_id','source_publications_preserved',
            'source_status_counts','target_window','deadline_local','target_nonce')} if record else None,
        'new_model_calls_in_launcher':0,'regular_scheduler_started':False,
        'source_cycle15_resumed':False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path.cwd())
    parser.add_argument('--evidence',type=Path)
    group=parser.add_mutually_exclusive_group()
    group.add_argument('--apply',action='store_true')
    group.add_argument('--status',action='store_true')
    args=parser.parse_args()
    from .db import build_session_factory
    from .pipeline_control import bootstrap
    root,settings=bootstrap(args.root)
    if args.status:
        print(json.dumps(status(settings),ensure_ascii=False,indent=2));return
    if not args.evidence:
        parser.error('--evidence is required for plan/apply')
    if args.apply and os.geteuid()==0:
        raise ValueError('run_as_ubuntu_without_sudo')
    if args.apply and not settings.database_url.startswith(('postgresql:','postgresql+')):
        raise ValueError('expected_deployed_postgresql')
    evidence=json.loads(args.evidence.read_text())
    if evidence.get('cycle_id')!=SOURCE_CYCLE:
        raise ValueError('expected_cycle15_evidence')
    factory=build_session_factory(settings.database_url,create_schema=False)
    try:
        result=(execute(root,settings,factory,evidence) if args.apply else
                prepare(root,settings,factory,evidence))
        print(json.dumps(result,ensure_ascii=False,indent=2))
    finally:
        factory.kw['bind'].dispose()


if __name__=='__main__':
    os.umask(0o077)
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - CLI boundary reports failure with a nonzero exit
        print('V49 HANDOFF FAILED: '+(str(exc) if isinstance(exc,ValueError) else type(exc).__name__),flush=True)
        raise SystemExit(1) from None
