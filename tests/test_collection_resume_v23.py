"""Reproduce the operator's raw-running / dashboard-interrupted disagreement."""
import json
import os
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from test_collection_resume_v22 import NOW, request
from test_collection_resume_v22 import env as recovery_env

from progcons.category_agents import MANAGER_MUTEX, manager_dashboard, run_manager_cycle
from progcons.collection_resume import (
    enqueue_collection_resume,
    inspect_collection_resume,
)
from progcons.control_requests import directory, save
from progcons.db import session_scope
from progcons.models import AnalysisJob, ManagerCycle

env = recovery_env

DEAD_PID = 999_999_991


def orphan(factory, owner=DEAD_PID):
    with session_scope(factory) as db:
        cycle = db.get(ManagerCycle, 7)
        report = json.loads(cycle.report_json)
        report['runtime'] = {'manager_pid': owner}
        cycle.report_json = json.dumps(report)
        cycle.status, cycle.phase, cycle.finished_at = 'running', 'parallel_collection_and_discovery', None


def evidence_stub(monkeypatch):
    calls = []
    monkeypatch.setattr('progcons.collection_resume.capture_cycle_evidence',
                        lambda *a: calls.append(a) or 'evidence-seven')
    return calls


def test_orphan_running_can_queue_without_rewriting_raw_cycle(env, monkeypatch):
    root, settings, factory, window = env
    orphan(factory)
    assert manager_dashboard(factory)['cycles'][0]['status'] == 'interrupted'
    with session_scope(factory) as db:
        before = db.get(ManagerCycle, 7)
        original = (before.status, before.report_json, before.started_at)
        # v22's direct inspection rejected exactly this observed state.
        with pytest.raises(ValueError, match='only_interrupted'):
            inspect_collection_resume(db, settings, before, request(window), now=NOW)
    evidence_stub(monkeypatch)
    first = enqueue_collection_resume(root, settings, 7, 30, factory=factory, now=NOW)
    assert first['stopped_owner_verified'] is True and first['cycle_id'] == 7
    with session_scope(factory) as db:
        after = db.get(ManagerCycle, 7)
        assert (after.status, after.report_json, after.started_at) == original
        assert not list(db.scalars(select(AnalysisJob)))
    second = enqueue_collection_resume(root, settings, 7, 60, factory=factory, now=NOW+timedelta(seconds=1))
    assert first == second
    assert len(list(directory(root).glob('*.json'))) == 1


def test_live_manager_pid_cannot_queue_even_when_advisory_lock_is_free(env, monkeypatch):
    root, settings, factory, _ = env
    orphan(factory, os.getpid())
    evidence_stub(monkeypatch)
    with pytest.raises(ValueError, match='only_interrupted'):
        enqueue_collection_resume(root, settings, 7, 30, factory=factory, now=NOW)
    assert not list(directory(root).glob('*.json'))
    with session_scope(factory) as db:
        assert db.get(ManagerCycle, 7).status == 'running'


def test_running_owner_without_recorded_pid_is_not_assumed_dead(env, monkeypatch):
    root, settings, factory, _ = env
    orphan(factory, None)
    evidence_stub(monkeypatch)
    with pytest.raises(ValueError, match='only_interrupted'):
        enqueue_collection_resume(root, settings, 7, 30, factory=factory, now=NOW)
    assert not list(directory(root).glob('*.json'))


def test_live_child_after_parent_exit_blocks_replay(env, monkeypatch):
    from progcons.models import CategoryAgentRun
    root, settings, factory, _ = env
    orphan(factory)
    with session_scope(factory) as db:
        agent = db.scalar(select(CategoryAgentRun).where(CategoryAgentRun.category == 'politics'))
        agent.status, agent.pid = 'running', os.getpid()
    evidence_stub(monkeypatch)
    with pytest.raises(ValueError, match='agent_still_running'):
        enqueue_collection_resume(root, settings, 7, 30, factory=factory, now=NOW)
    assert not list(directory(root).glob('*.json'))


@pytest.mark.parametrize('kind', ['local', 'database'])
def test_actual_manager_lock_owner_blocks_request(env, monkeypatch, kind):
    root, settings, factory, _ = env
    orphan(factory)
    calls = evidence_stub(monkeypatch)
    @contextmanager
    def busy(*args, **kwargs):
        yield False
    if kind == 'database':
        monkeypatch.setattr('progcons.collection_resume.advisory_lock', busy)
    else:
        assert MANAGER_MUTEX.acquire(blocking=False)
    try:
        with pytest.raises(ValueError, match='manager_still_running'):
            enqueue_collection_resume(root, settings, 7, 30, factory=factory, now=NOW)
    finally:
        if kind == 'local':
            MANAGER_MUTEX.release()
    assert not calls and not list(directory(root).glob('*.json'))


def test_enqueue_failure_releases_manager_mutex(env, monkeypatch):
    root, settings, factory, _ = env
    orphan(factory)
    def fail(*args):
        raise OSError('evidence disk failure')
    monkeypatch.setattr('progcons.collection_resume.capture_cycle_evidence', fail)
    with pytest.raises(OSError):
        enqueue_collection_resume(root, settings, 7, 30, factory=factory, now=NOW)
    assert MANAGER_MUTEX.acquire(blocking=False)
    MANAGER_MUTEX.release()
    assert not list(directory(root).glob('*.json'))


def test_orphan_after_original_grace_is_not_reopened(env, monkeypatch):
    root, settings, factory, _ = env
    orphan(factory)
    evidence_stub(monkeypatch)
    with pytest.raises(ValueError, match='budget_expired'):
        enqueue_collection_resume(root, settings, 7, 30, factory=factory, now=NOW.replace(hour=20, minute=30))
    with session_scope(factory) as db:
        assert db.get(ManagerCycle, 7).status == 'running'
    assert not list(directory(root).glob('*.json'))


def test_orphan_with_completed_response_or_queued_job_keeps_frozen_inputs(env, monkeypatch):
    from test_collection_resume_v22 import add_topic

    from progcons.models import FeedRelease
    root, settings, factory, window = env
    orphan(factory)
    with session_scope(factory) as db:
        add_topic(db, window)
        db.add(FeedRelease(id=70, snapshot_at=window.start, release_hash='keep-release', status='building'))
        db.flush()
        db.add(AnalysisJob(release_id=70, topic_id=70, input_hash='immutable-input',
                           article_set_hash='a', comment_set_hash='c', status='ready'))
    evidence_stub(monkeypatch)
    with pytest.raises(ValueError, match='already_frozen'):
        enqueue_collection_resume(root, settings, 7, 30, factory=factory, now=NOW)
    with session_scope(factory) as db:
        job = db.scalar(select(AnalysisJob))
        assert job.input_hash == 'immutable-input' and job.status == 'ready'
        assert db.get(ManagerCycle, 7).status == 'running'
    assert not list(directory(root).glob('*.json'))


@pytest.mark.process_integration
def test_raw_running_recovery_reaches_same_cycle_with_real_seven_child_processes(env, monkeypatch):
    root, settings, factory, window = env
    orphan(factory)
    settings.analysis_dispatch_cutoff_enabled = False
    evidence_stub(monkeypatch)
    queued = enqueue_collection_resume(root, settings, 7, 30, factory=factory, now=NOW)
    result = run_manager_cycle(settings, factory, now=NOW, resume_collection=queued)
    assert result['cycle_id'] == 7 and result['status'] in {'completed', 'completed_with_errors'}
    with session_scope(factory) as db:
        rows = list(db.scalars(select(ManagerCycle)))
        assert len(rows) == 1 and rows[0].started_at == window.start.astimezone(rows[0].started_at.tzinfo)
        report = json.loads(rows[0].report_json)
        assert report['collection_recovery']['request_id'] == queued['id']
        assert report['collection_recovery']['stopped_owner_verified'] is True
        assert len(report['recovery_history']) == 1
    # A second execution cannot reopen the completed cycle or replay inference.
    with session_scope(factory) as db, pytest.raises(ValueError, match='only_interrupted'):
        inspect_collection_resume(db, settings, db.get(ManagerCycle, 7), queued, now=NOW)


def test_evidence_explains_raw_and_effective_state_and_includes_safe_control_receipts(env, monkeypatch):
    from types import SimpleNamespace

    from progcons.collection_resume import capture_cycle_evidence
    root, settings, factory, _ = env
    orphan(factory)
    path = directory(root); path.mkdir(parents=True)
    save(path/'rejected.receipt', {'id':'rejected', 'kind':'resume_collection', 'cycle_id':7,
         'status':'failed', 'reason':'only_interrupted_preanalysis_cycles_can_resume_collection'})
    report = root/'logs/provider-v22/example/apply-report.json';report.parent.mkdir(parents=True)
    save(report, {'status':'failed','completed':['start_schedule'],'error_type':'CalledProcessError',
                  'unexpected_secret_field':'omit-this'})
    monkeypatch.setattr('progcons.collection_resume.subprocess.run',
                        lambda *a,**kw:SimpleNamespace(returncode=0,stdout='',stderr=''))
    target = Path(capture_cycle_evidence(root, settings, factory, 7))
    snapshot = json.loads((target/'cycle-before.json').read_text())
    assert snapshot['status'] == 'running' and snapshot['effective_status'] == 'interrupted'
    assert snapshot['manager_pid'] == DEAD_PID and snapshot['manager_pid_alive'] is False
    diagnostic = json.loads((target/'control.json').read_text())
    assert diagnostic['receipts'][0]['reason'].startswith('only_interrupted')
    assert diagnostic['apply_reports'][0]['status'] == 'failed'
    assert 'omit-this' not in (target/'control.json').read_text()
