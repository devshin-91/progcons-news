import importlib.util
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_batch_fanout as fanout
from sqlalchemy import select

from progcons import admin_status, llm_batch, scheduler
from progcons.db import session_scope
from progcons.llm_state import RouterState
from progcons.models import AnalysisJob, MainEditionSnapshot

environment = fanout.environment
ROOT = Path(__file__).resolve().parents[1]


def module(relative):
    spec = importlib.util.spec_from_file_location(Path(relative).stem, ROOT / relative)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


def test_long_analysis_cannot_block_remote_poll_or_due_publication(environment, monkeypatch):
    settings, factory, *_ = environment
    entered, release = threading.Event(), threading.Event()
    failures, calls = [], []
    def slow(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return []
    monkeypatch.setattr(llm_batch, 'resume_waiting_releases', slow)
    monkeypatch.setattr(llm_batch, 'resume_waiting_research', lambda *a, **k: None)
    monkeypatch.setattr(admin_status, 'update_admin_status', lambda *a: {})
    monkeypatch.setattr(llm_batch, 'tick', lambda *a, **kw: calls.append(kw) or {})
    monkeypatch.setattr('progcons.main_publication.refresh_main_snapshots',
                        lambda *a: calls.append('publication') or {'updated_cycles': [1]})
    monkeypatch.setattr('progcons.feed_cache.refresh_feed_cache', lambda *a: {})
    def recovery():
        try:
            llm_batch.run_analysis_recovery(settings, factory)
        except Exception as exc:  # noqa: BLE001 - propagate thread failure to the test assertion
            failures.append(exc)
    thread = threading.Thread(target=recovery)
    thread.start()
    try:
        assert entered.wait(5)
        llm_batch.run_batch_cycle(settings, factory, resume=False, lightweight=True)
        scheduler._scheduled_main_publication(settings, factory)
        assert calls == [{'include_paid_backup': False}, 'publication']
    finally:
        release.set()
        thread.join(5)
    assert not failures and not thread.is_alive()


def test_recovery_rotates_release_after_budget_exhaustion(environment, monkeypatch):
    settings, factory, *_ = environment
    state = fanout.seed_waiting_jobs(environment)
    with state.db() as db:
        db.execute("UPDATE llm_requests SET status='completed'")
    clock, calls = [0], []
    monkeypatch.setattr(llm_batch.time, 'monotonic', lambda: clock[0])
    def run(*args, **kwargs):
        calls.append(args[2])
        clock[0] += settings.llm_batch_resume_seconds + 1
        return {}
    monkeypatch.setattr('progcons.publishing.run_release_jobs', run)
    llm_batch.resume_waiting_releases(settings, factory)
    llm_batch.resume_waiting_releases(settings, factory)
    assert calls == [1,2]


def test_stop_recovery_preserves_failed_and_waiting_jobs_and_never_infers(environment, tmp_path):
    settings, factory, *_ = environment
    fanout.seed_waiting_jobs(environment)
    recover = module('deploy/scripts/recover_stopped_analysis.py')
    with session_scope(factory) as session:
        jobs = list(session.scalars(select(AnalysisJob).order_by(AnalysisJob.id)))
        jobs[0].status, jobs[0].worker_id = 'running', 'stopped-worker'
        jobs[1].status, jobs[1].error = 'failed', 'existing_failure'
    from batchcheck.common import Report
    report = Report(tmp_path, 'recovery-test')
    plan = recover.recover(settings, factory, report)
    assert not plan['applied']
    with session_scope(factory) as session:
        assert session.get(AnalysisJob, 1).status == 'running'
    result = recover.recover(settings, factory, report, apply=True)
    assert result['running_requeued'] == 1 and result['failed_jobs_retried'] == 0
    with session_scope(factory) as session:
        assert session.get(AnalysisJob, 1).status == 'queued'
        assert session.get(AnalysisJob, 2).error == 'existing_failure'
    assert RouterState(settings).get('batch_resume_releases') == [1]


def test_read_only_report_includes_failed_request_reason_without_prompts_or_keys(environment):
    settings, factory, *_ = environment
    router = RouterState(settings)
    router.enqueue('bad', {'input': [{'content': 'PRIVATE_PROMPT'}],
                           'text': {'format': {'name': 'VerificationOutput'}}})
    router.result('bad', {'status':'completed', 'output_text':'{"unexpected":"PRIVATE_OUTPUT"}'})
    router.fail('bad', 'invalid_saved_output', invalid_saved=True)
    diagnostics = module('deploy/diagnostics/cloud_pipeline_report.py')
    result = diagnostics.collect(settings, factory)
    text = json.dumps(result)
    assert result['llm']['failed_requests'][0]['error'] == 'invalid_saved_output'
    assert result['llm']['failed_requests'][0]['local_validation']['reason'] == 'invalid_json'
    assert 'PRIVATE_PROMPT' not in text and 'PRIVATE_OUTPUT' not in text
    assert not result['policy']['three_hour_completion_guaranteed']


def test_update_pipeline_stops_on_failure_and_never_starts_partial_install(tmp_path, monkeypatch):
    installer = module('deploy/scripts/apply_cloud_pipeline_update.py')
    calls = []
    def run(args, **kwargs):
        calls.append(args[0])
        return SimpleNamespace(returncode=1 if args[0]=='install' else 0,
                               stdout='private-key', stderr='')
    monkeypatch.setattr(installer.subprocess, 'run', run)
    from batchcheck.common import Report
    report = Report(tmp_path, 'update-test')
    with pytest.raises(RuntimeError, match='install'):
        installer.apply_steps([('stop', ['stop']), ('install', ['install']), ('start', ['start'])],
                              report, lambda text: text.replace('private-key', '[REDACTED]'))
    assert calls == ['stop', 'install']
    assert report.data['failed_step'] == 'install'
    assert 'private-key' not in (report.path / 'install.log').read_text()


def test_schema_upgrade_adds_only_publication_table_and_preserves_existing_rows(environment, tmp_path):
    settings, factory, *_ = environment
    fanout.seed_waiting_jobs(environment)
    with session_scope(factory) as session:
        before = [(j.id,j.status) for j in session.scalars(select(AnalysisJob))]
    engine = factory.kw['bind']
    MainEditionSnapshot.__table__.drop(engine)
    (tmp_path/'.env').write_text('DATABASE_URL='+settings.database_url+'\n')
    upgrade = module('deploy/scripts/upgrade_main_publication.py')
    assert upgrade.upgrade(settings, factory, tmp_path)['existing_data'] == 'preserved'
    upgrade.upgrade(settings, factory, tmp_path)
    with session_scope(factory) as session:
        assert [(j.id,j.status) for j in session.scalars(select(AnalysisJob))] == before
        assert list(session.scalars(select(MainEditionSnapshot))) == []
