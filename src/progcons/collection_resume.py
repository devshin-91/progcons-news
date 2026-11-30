"""Explicit replay of pre-analysis collection in an interrupted current window.

No cycle rows, requests or analysis jobs are deleted/re-keyed. Once any analysis
job/publication exists, collection replay is refused to protect frozen inputs.
"""
from __future__ import annotations

import json
import subprocess
import uuid
import zipfile
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from .cycle_timing import aware, cycle_policy
from .db import advisory_lock, build_session_factory, session_scope
from .models import AnalysisJob, CategoryAgentRun, ManagerCycle, Topic, TopicPublication


def inspect_collection_resume(session, settings, cycle, request, *, now=None, stopped_owner_verified=False):
    from .category_agents import CATEGORIES, CycleWindow
    actual = aware(now or datetime.now(UTC))
    if cycle is None or cycle.id != request['cycle_id']:
        raise ValueError('selected_cycle_not_in_current_window')
    from .manager_runtime import owner_stopped
    orphan = stopped_owner_verified and owner_stopped(cycle)
    if cycle.status not in {'interrupted', 'failed', 'timeout', 'deferred'} and not orphan:
        raise ValueError('only_interrupted_preanalysis_cycles_can_resume_collection')
    current = CycleWindow.at(actual, settings.feed_timezone, settings.manager_cycle_hours,
        fixed_briefing=settings.manager_fixed_briefing_schedule and settings.manager_cycle_hours == 6)
    if cycle.window_key != current.start.isoformat() or aware(cycle.window_end) != aware(current.end):
        raise ValueError('collection_resume_requires_current_window')
    report = json.loads(cycle.report_json or '{}')
    saved = report.get('window', {})
    window = (CycleWindow(aware(saved['start']), aware(saved['end']), aware(saved['source_start']),
                aware(saved['main_scheduled_at']) if saved.get('main_scheduled_at') else None)
              if all(saved.get(k) for k in ('start', 'end', 'source_start')) else current)
    agents = list(session.scalars(select(CategoryAgentRun).where(CategoryAgentRun.cycle_id == cycle.id)))
    if stopped_owner_verified:
        from .api_limits import _alive
        if any(agent.pid and _alive(agent.pid) for agent in agents if agent.status in {'waiting', 'running'}):
            raise ValueError('collection_resume_agent_still_running')
    if {agent.category for agent in agents} != set(CATEGORIES):
        raise ValueError('incomplete_category_owner_records')
    releases = []
    for agent in agents:
        detail = json.loads(agent.report_json or '{}')
        rid = detail.get('release_id') or (detail.get('publishing') or {}).get('release_id')
        if isinstance(rid, int):
            releases.append(rid)
    # Also detect jobs whose release link was not checkpointed by the old Manager.
    topic_ids = select(Topic.id).where(Topic.snapshot_at == window.start.astimezone(UTC))
    from sqlalchemy import or_
    frozen = session.scalar(select(AnalysisJob.id).where(or_(
        AnalysisJob.release_id.in_(releases), AnalysisJob.topic_id.in_(topic_ids))).limit(1))
    published = session.scalar(select(TopicPublication.id).where(or_(
        TopicPublication.release_id.in_(releases), TopicPublication.topic_id.in_(topic_ids))).limit(1))
    if frozen is not None or published is not None:
        raise ValueError('analysis_inputs_already_frozen_use_analysis_resume')
    policy = report.get('execution', {}).get('timing_policy') or cycle_policy(settings)
    natural = min(aware(cycle.started_at) + timedelta(seconds=policy['work_budget_seconds']),
                  aware(cycle.window_end) - timedelta(seconds=policy['reserve_seconds']))
    until = min(natural, aware(request['work_until']))
    if actual >= until:
        raise ValueError('collection_resume_budget_expired')
    return {'window': window, 'timing_policy': policy, 'previous_report': report,
            'remaining_seconds': (until-actual).total_seconds(),
            'elapsed_seconds': (actual-aware(cycle.started_at)).total_seconds(),
            'receipt': {'request_id': request['id'], 'cycle_id': cycle.id,
                'kind': 'resume_collection', 'resumed_at': actual.isoformat(), 'work_until': until.isoformat(),
                'original_started_at': aware(cycle.started_at).isoformat(),
                'evidence': request.get('evidence'), 'previous_status': cycle.status,
                'stopped_owner_verified': bool(orphan or request.get('stopped_owner_verified'))}}


def claim_collection_resume(session, settings, cycle, request, *, now=None):
    seed = inspect_collection_resume(session, settings, cycle, request, now=now)
    from .llm_state import RouterState
    # Persist the new, shorter dispatch bound before resuming PG ownership.
    state = RouterState(settings)
    state.set('dispatch_window:' + str(cycle.id), {'until': aware(seed['receipt']['work_until']).timestamp(),
                                                 'request_id': request['id']})
    state.set('dispatch_policy_v21', {})
    cycle.status, cycle.phase, cycle.finished_at = 'running', 'resuming_collection', None
    # Original started_at, window, immutable artifacts and queue records stay intact.
    return seed


def capture_cycle_evidence(root, settings, factory, cycle_id):
    from .control_requests import save
    from .runtime_logs import RuntimeLog, runtime_log_path
    actual = datetime.now(UTC)
    folder = Path(root)/'logs/cycle-evidence'/f'{actual:%Y%m%dT%H%M%S%fZ}-cycle-{cycle_id}'
    folder.mkdir(parents=True, mode=0o700)
    redactor = RuntimeLog(settings, 'manager')
    with session_scope(factory) as session:
        cycle = session.get(ManagerCycle, cycle_id)
        if cycle is None:
            raise ValueError('cycle_not_found')
        agents = list(session.scalars(select(CategoryAgentRun).where(CategoryAgentRun.cycle_id==cycle_id)))
        from .api_limits import _alive
        from .manager_runtime import owner_stopped
        owner = json.loads(cycle.report_json or '{}').get('runtime', {}).get('manager_pid')
        payload = {'effective_status': 'interrupted' if owner_stopped(cycle) else cycle.status,
            'manager_pid': owner, 'manager_pid_alive': _alive(owner) if owner else None,
            'cycle_id': cycle.id, 'status': cycle.status, 'phase': cycle.phase,
            'started_at': cycle.started_at, 'finished_at': cycle.finished_at,
            'window_key': cycle.window_key, 'report': json.loads(cycle.report_json or '{}'),
            'agents': [{'category':a.category,'status':a.status,'phase':a.phase,'pid':a.pid,
                'started_at':a.started_at,'finished_at':a.finished_at,'updated_at':a.updated_at,
                'report':json.loads(a.report_json or '{}')} for a in agents]}
        since = aware(cycle.started_at)-timedelta(minutes=2)
        # Manager completion is not publication completion. Include recovery/pump logs too.
        end = min(actual, aware(cycle.window_end)+timedelta(minutes=10))
    save(folder/'cycle-before.json', redactor._redact(payload))
    # Keep bounded, whitelisted controller/apply receipts: a pre-install ZIP alone
    # cannot reveal whether a later recovery request was accepted or rejected.
    from .control_requests import directory
    receipts = []
    keys = {'id', 'kind', 'status', 'cycle_id', 'requested_at', 'started_at', 'finished_at',
            'expires_at', 'work_until', 'window_key', 'reason', 'result', 'stopped_owner_verified'}
    for source in sorted(directory(root).glob('*.receipt'), key=lambda p: p.stat().st_mtime, reverse=True)[:20]:
        try:
            if source.stat().st_size > 100_000:
                continue
            value = json.loads(source.read_text())
            receipts.append({k:v for k,v in value.items() if k in keys})
        except (OSError, ValueError, TypeError):
            continue
    reports = []
    for version in (22, 23):
        candidates = (Path(root)/f'logs/provider-v{version}').glob('*/apply-report.json')
        for source in sorted(candidates, reverse=True)[:3]:
            try:
                if source.stat().st_size > 100_000:
                    continue
                value = json.loads(source.read_text())
                reports.append({'version': version, **{k:value[k] for k in
                    ('status','completed','error_type','failed_step','workers_restarted','observed_cycle',
                     'collection_recovery_requested') if k in value}})
            except (OSError, ValueError, TypeError):
                continue
    save(folder/'control.json', redactor._redact({'receipts': receipts, 'apply_reports': reports}))

    command = ['journalctl','-u','progcons-cloud-schedule.service','--no-pager','--utc',
               '--since',since.strftime('%Y-%m-%d %H:%M:%S UTC'),
               '--until',end.strftime('%Y-%m-%d %H:%M:%S UTC'),'-o','short-iso','--lines','5000']
    try:
        result = subprocess.run(command,capture_output=True,text=True,timeout=25,check=False)
        journal = {'returncode':result.returncode,'stdout':result.stdout[-8_000_000:],
                   'stderr':result.stderr[-2000:]}
    except (OSError,subprocess.TimeoutExpired) as exc:
        journal = {'error_type':type(exc).__name__}
    save(folder/'journal.json',redactor._redact(journal))
    # Observe service restarts and kernel OOM evidence before an installer stops the unit.
    probes = {
        'service': ['systemctl', 'show', 'progcons-cloud-schedule.service', '--no-pager',
            '--property=ActiveState,SubState,MainPID,Result,ExecMainCode,ExecMainStatus,NRestarts,OOMPolicy,MemoryCurrent,MemoryPeak'],
        'kernel': ['journalctl', '-k', '--no-pager', '--utc', '--since',
            since.strftime('%Y-%m-%d %H:%M:%S UTC'), '--until', end.strftime('%Y-%m-%d %H:%M:%S UTC'),
            '-o', 'short-iso', '--lines', '2000']}
    for name, probe in probes.items():
        try:
            value = subprocess.run(probe, capture_output=True, text=True, timeout=15, check=False)
            text = value.stdout
            if name == 'kernel':
                text = '\n'.join(line for line in text.splitlines() if any(term in line.lower()
                    for term in ('out of memory', 'oom', 'killed process', 'memory cgroup', 'segfault')))
            result = {'returncode': value.returncode, 'stdout': text[-100_000:], 'stderr': value.stderr[-2000:]}
        except (OSError, subprocess.TimeoutExpired) as exc:
            result = {'error_type': type(exc).__name__}
        save(folder/(name+'.json'), redactor._redact(result))
    for role, category in [('manager',None),*[('agent',a['category']) for a in payload['agents']]]:
        source=runtime_log_path(settings,role,category=category,cycle_id=cycle_id)
        if source.is_file():
            # Append-only operation logs; bound evidence size and redact configured credentials.
            with source.open('rb') as stream:
                stream.seek(max(0, source.stat().st_size-2_000_000))
                text=stream.read().decode('utf-8',errors='replace')
            save(folder/(category or 'manager'),{'log':redactor._redact(text)})
    from .pipeline_status import pipeline_snapshot
    try:
        save(folder/'pipeline-current.json', pipeline_snapshot(settings, factory))
    except Exception as exc:  # noqa: BLE001 - diagnostics must retain the other evidence
        save(folder/'pipeline-current.json', {'error_type': type(exc).__name__})
    archive = folder.with_suffix('.zip')
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as output:
        for source in sorted(folder.iterdir()):
            if source.is_file():
                output.write(source, source.name)
    archive.chmod(0o600)
    return str(folder)


@contextmanager
def _idle_manager(factory):
    """Use the Manager's actual locks; never stop or rewrite a live owner."""
    from .category_agents import MANAGER_MUTEX
    if not MANAGER_MUTEX.acquire(blocking=False):
        raise ValueError('collection_resume_manager_still_running')
    try:
        with advisory_lock(factory, 'progcons-category-manager') as acquired:
            if not acquired:
                raise ValueError('collection_resume_manager_still_running')
            yield
    finally:
        MANAGER_MUTEX.release()


def enqueue_collection_resume(root, settings, cycle_id, minutes, *, factory=None, now=None):
    from .control_requests import directory, save
    if not 1 <= minutes <= 60:
        raise ValueError('resume_minutes_must_be_1_to_60')
    actual=aware(now or datetime.now(UTC))
    owned=factory is None
    factory=factory or build_session_factory(settings.database_url,create_schema=False)
    path=directory(root);path.mkdir(parents=True,mode=0o700,exist_ok=True)
    try:
        for receipt in path.glob('*.receipt'):
            try:
                saved=json.loads(receipt.read_text())
                if (saved.get('kind')=='resume_collection' and saved.get('cycle_id')==cycle_id and
                        saved.get('status') in {'queued','running'} and aware(saved['work_until'])>actual):
                    return saved
            except (OSError,ValueError,KeyError,TypeError):
                continue
        request={'id':uuid.uuid4().hex,'kind':'resume_collection','status':'queued','cycle_id':cycle_id,
            'requested_at':actual.isoformat(),'expires_at':(actual+timedelta(minutes=5)).isoformat(),
            'work_until':(actual+timedelta(minutes=minutes)).isoformat()}
        with _idle_manager(factory):
            with session_scope(factory) as session:
                cycle=session.get(ManagerCycle,cycle_id)
                seed=inspect_collection_resume(session,settings,cycle,request,now=actual,
                                               stopped_owner_verified=True)
                request['window_key']=seed['window'].start.isoformat()
                request['stopped_owner_verified']=seed['receipt']['stopped_owner_verified']
            request['evidence']=capture_cycle_evidence(root,settings,factory,cycle_id)
            request['evidence_zip']=request['evidence']+'.zip'
            save(path/(request['id']+'.receipt'),request)
            save(path/(request['id']+'.json'),request)
            return request
    finally:
        if owned:
            factory.kw['bind'].dispose()
