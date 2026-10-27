from routing_test_support import fallbacks, historical_batch

"""No live APIs: restart, concurrency, terminal evidence and scoped recovery."""
import importlib.util
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from test_free_llm_router import Answer, FakeBatchClient, options, response
from test_free_llm_router import settings as settings_fixture

from progcons.free_llm_router import FreeFirstRouter
from progcons.gpt_client import StructuredResponseError
from progcons.llm_batch import LunaBatchWorker
from progcons.llm_state import BatchPending, RouterState, digest, request_context
from progcons.paid_llm_backup import PaidBackupWorker
from progcons.request_recovery import fork_failed

settings = settings_fixture


def request(router):
    return router.request(schema=Answer, options=options(), deadline=time.monotonic() + 30)


def router_for(settings, monkeypatch, models=('bad:free', 'good:free')):
    router = FreeFirstRouter(settings)
    monkeypatch.setattr(router, 'catalog', lambda p: list(models) if p == 'openrouter' else [])
    monkeypatch.setattr(router.state, 'reserve', lambda *args: True)
    return router


def test_refusal_exclusion_survives_restart_credentials_and_new_cycle(settings, monkeypatch):
    calls = []
    router = router_for(settings, monkeypatch)
    def call(provider, model, *args):
        calls.append(model)
        if model == 'bad:free':
            raise StructuredResponseError('refusal', {'refusal_signal': 'message_refusal'})
        return response()
    monkeypatch.setattr(router, '_call', call)
    with request_context(cycle_id=11):
        assert request(router).value == 'ok'
        assert request(router).value == 'ok'
    router.close()
    settings.openrouter_api_key = 'rotated-key'
    restarted = router_for(settings, monkeypatch)
    monkeypatch.setattr(restarted, '_call', call)
    with request_context(cycle_id=12):
        assert request(restarted).value == 'ok'
    restarted.close()
    assert calls == ['bad:free', 'good:free', 'good:free']
    assert RouterState(settings).model_excluded('openrouter', 'bad:free')


def test_excluded_catalog_entries_do_not_consume_attempt_slots(settings, monkeypatch):
    settings.llm_free_max_attempts = 1
    router = router_for(settings, monkeypatch)
    router.state.exclude_model('openrouter', 'bad:free', 'refusal')
    calls = []
    monkeypatch.setattr(router, '_call', lambda p, m, *a: calls.append(m) or response())
    assert request(router).value == 'ok'
    assert calls == ['good:free']
    router.close()


def test_release_identity_stays_stable_across_runtime_cycles(settings, monkeypatch):
    router = router_for(settings, monkeypatch, ('good:free',))
    calls = []
    monkeypatch.setattr(router, '_call', lambda *a: calls.append(a) or response())
    for cycle, release in [(1, 10), (2, 10), (2, 20)]:
        with request_context(cycle_id=cycle, release_id=release):
            assert request(router).value == 'ok'
    assert len(calls) == 2
    with router.state.db() as db:
        assert db.execute('SELECT count(*) FROM llm_requests').fetchone()[0] == 2
        assert {json.loads(r[0])['release_id'] for r in db.execute('SELECT context FROM llm_request_meta')} == {10, 20}
    router.close()


def test_v16_pending_row_is_adopted_only_by_its_release(settings, monkeypatch):
    state = RouterState(settings)
    canonical = {**options(), 'model': 'gpt-6-luna', 'reasoning': {'effort': 'none'}}
    legacy = digest({'routing_version': 1, 'options': canonical})
    with request_context(release_id=10):
        state.remember(legacy, canonical)
    state.enqueue(legacy, canonical)
    router = router_for(settings, monkeypatch, ())
    with request_context(release_id=10):
        with pytest.raises(BatchPending) as pending:
            request(router)
        assert pending.value.key == legacy
    with request_context(release_id=20):
        with pytest.raises(BatchPending) as other:
            request(router)
        assert other.value.key != legacy
    assert state.request(legacy)['status'] == 'queued'
    router.close()


def test_completed_result_wins_over_late_success_failure_enqueue_and_backup(settings):
    state = RouterState(settings)
    assert state.result('same', response('first'))
    before = state.request('same')
    assert not state.result('same', response('late'))
    state.fail('same', 'late_failure')
    state.enqueue('same', options())
    state.backup('same', 'late_failure')
    state.reject_output('same', {'private': 'invalid'}, 'invalid_saved_output')
    assert state.request('same') == before


def test_only_one_concurrent_claim_and_first_result_is_immutable(settings):
    RouterState(settings)
    def claim(_):
        return RouterState(settings).claim_free('concurrent', options(), 60)
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(pool.map(claim, range(16)))
    assert sum(c is None for c in claims) == 1
    def finish(index):
        return RouterState(settings).result('concurrent', response(str(index)))
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(finish, range(16))) == 1


def failed(state, key, reason='refusal'):
    state.enqueue(key, options())
    state.fail(key, reason)


def test_selected_recovery_is_previewable_idempotent_and_preserves_history(settings, monkeypatch):
    state = RouterState(settings)
    one, two, done = '1'*64, '2'*64, '3'*64
    failed(state, one)
    failed(state, two)
    state.result(done, response('saved'))
    before = {k: state.request(k) for k in (one, two, done)}
    preview = fork_failed(state, [one])
    assert state.request(preview[0]['target_key']) is None
    plan = fork_failed(state, [one], apply=True)
    assert not plan[0]['already_recovered']
    assert fork_failed(state, [one], apply=True)[0]['already_recovered']
    assert {k: state.request(k) for k in before} == before
    assert state.request_key(one) == plan[0]['target_key']
    assert state.request_key(two) == two
    # v16 can have options=NULL. The original invocation regenerates the child.
    with state.db() as db:
        db.execute('UPDATE llm_requests SET options=NULL WHERE key=?', (plan[0]['target_key'],))
    assert state.claim_free(plan[0]['target_key'], options(), 60) is None
    assert json.loads(state.request(plan[0]['target_key'])['options']) == options()


@pytest.mark.parametrize('status', ['completed', 'backup_unknown', 'submitted', 'free_running', 'queued'])
def test_recovery_never_reopens_nonfailed_work(settings, status):
    state = RouterState(settings)
    key = 'a'*64
    failed(state, key)
    with state.db() as db:
        db.execute('UPDATE llm_requests SET status=? WHERE key=?', (status, key))
    with pytest.raises(ValueError):
        fork_failed(state, [key], apply=True)
    with state.db() as db:
        assert db.execute('SELECT count(*) FROM llm_request_recoveries').fetchone()[0] == 0


@pytest.mark.parametrize('attempt_status', ['running', 'unknown', 'completed'])
def test_recovery_blocks_uncertain_or_completed_paid_attempts(settings, attempt_status):
    state = RouterState(settings)
    key = 'a'*64
    failed(state, key)
    with state.db() as db:
        db.execute('INSERT INTO llm_paid_attempts(request_key,provider,model,status,started) VALUES (?,?,?,?,?)',
                   (key, 'anthropic', 'model', attempt_status, time.time()))
    with pytest.raises(ValueError, match='paid_outcome'):
        fork_failed(state, [key], apply=True)


def test_recovery_is_atomic_when_one_selection_is_invalid(settings):
    state = RouterState(settings)
    failed(state, 'a'*64)
    state.result('b'*64, response())
    with pytest.raises(ValueError):
        fork_failed(state, ['a'*64, 'b'*64], apply=True)
    assert state.request_key('a'*64) == 'a'*64


def batch_setup(settings, *, keys=('one', 'two')):
    settings.llm_paid_backup_enabled = True
    settings.anthropic_api_key = 'paid-test'
    settings.llm_batch_max_wait_seconds = 60
    fake = FakeBatchClient()
    worker = LunaBatchWorker(settings, client=fake)
    for key in keys:
        worker.state.enqueue(key, {**options(), 'model': 'gpt-6-luna'})
    assert historical_batch(worker) == len(keys)
    with worker.state.db() as db:
        db.execute('UPDATE llm_batches SET submitted_at=?,updated=0', (time.time()-120,))
        group = dict(db.execute('SELECT * FROM llm_batches').fetchone())
    cancels = []
    fake.batches.cancel = lambda id: cancels.append(id)
    return worker, fake, group, cancels


def poll_again(worker):
    with worker.state.db() as db:
        db.execute('UPDATE llm_batches SET updated=0')
    return worker.pump(include_paid_backup=False)


def test_wait_limit_cancels_then_harvests_partial_before_backing_up(settings, monkeypatch):
    worker, fake, group, cancels = batch_setup(settings)
    assert worker.pump(include_paid_backup=False)['errors'] == []
    assert cancels == ['batch-1']
    assert worker.state.request('one')['status'] == 'submitted'
    worker.state.backup('one', 'manual_timeout')
    assert worker.state.request('one')['status'] == 'submitted'
    # Cancelling is not terminal and cannot open the backup gate.
    fake.batch.status = 'cancelling'
    poll_again(worker)
    assert worker.state.request('two')['status'] == 'submitted'
    fake.batch.status = 'cancelled'
    fake.batch.output_file_id = 'partial'
    fake.body = [{'custom_id': 'one', 'response': {'status_code': 200, 'body': response('partial')}}]
    report = poll_again(worker)
    assert report['completed'] == 1
    assert worker.state.request('one')['status'] == 'completed'
    assert worker.state.request('two')['status'] == 'backup_queued'
    paid = PaidBackupWorker(settings)
    calls = []
    monkeypatch.setattr(paid, '_preflight', lambda *a: None)
    monkeypatch.setattr(paid, '_call', lambda *a: calls.append(a) or response('backup'))
    assert paid.pump()['completed'] == 1
    assert paid.pump()['completed'] == 0
    assert len(calls) == 1
    assert json.loads(worker.state.request('one')['result'])['output_text'] == response('partial')['output_text']
    # A late/replayed output cannot overwrite a completed backup.
    fake.body = [{'custom_id': 'two', 'response': {'status_code': 200, 'body': response('late')}}]
    assert worker._harvest(group, fake.batch)['completed'] == 0
    assert json.loads(worker.state.request('two')['result'])['output_text'] == response('backup')['output_text']
    paid.close()


def test_cancel_timeout_never_launches_backup_or_resubmits(settings):
    worker, fake, _group, _cancels = batch_setup(settings, keys=('one',))
    def cancel(_):
        raise httpx.ReadTimeout('unknown cancellation outcome')
    fake.batches.cancel = cancel
    assert worker.pump(include_paid_backup=False)['errors']
    assert worker.state.request('one')['status'] == 'submitted'
    assert len(fake.creates) == 1


def test_unknown_batch_submission_never_fails_over_on_age(settings):
    worker, fake, _group, cancels = batch_setup(settings, keys=('one',))
    with worker.state.db() as db:
        db.execute("UPDATE llm_batches SET batch_id=NULL,status='submission_unknown',updated=0")
    fake.batches.list = lambda **kw: SimpleNamespace(data=[])
    worker.pump(include_paid_backup=False)
    assert worker.state.request('one')['status'] == 'submitted'
    assert not cancels
    assert len(fake.creates) == 1


def test_completed_results_outlive_retention_without_rebilling(settings):
    worker = LunaBatchWorker(settings, client=FakeBatchClient())
    worker.state.result('old', response('saved'))
    with worker.state.db() as db:
        db.execute('UPDATE llm_requests SET updated=?', (time.time()-90*86400,))
    worker.pump(include_paid_backup=False)
    assert worker.state.request('old')['status'] == 'completed'
    assert not worker.client.creates


@pytest.mark.parametrize('body,reason', [
    ({'status': 'incomplete', 'incomplete_details': {'reason': 'max_output_tokens'}}, 'max_output_tokens'),
    ({'status': 'completed', 'output_text': '{"wrong": 1}'}, 'invalid_saved_output'),
    ({'status': 'completed', 'output_text': 'not-json'}, 'invalid_json'),
])
def test_invalid_batch_outputs_are_retained_as_failed_not_completed(settings, body, reason):
    worker, fake, _group, _ = batch_setup(settings, keys=('one',))
    fake.batch.status, fake.batch.output_file_id = 'completed', 'output'
    fake.body = [{'custom_id': 'one', 'response': {'status_code': 200, 'body': body}}]
    result = worker.pump(include_paid_backup=False)
    assert not result['errors']
    row = worker.state.request('one')
    assert row['status'] == 'failed' and row['error'] == reason
    assert json.loads(row['result']) == body


def test_batch_refusal_excludes_luna_and_routes_to_backup(settings):
    worker, fake, _group, _ = batch_setup(settings, keys=('one',))
    fake.batch.status, fake.batch.output_file_id = 'completed', 'output'
    fake.body = [{'custom_id': 'one', 'response': {'status_code': 200, 'body': {
        'status': 'completed', 'output': [{'type': 'message', 'content': [{'type': 'refusal'}]}]}}}]
    assert not worker.pump(include_paid_backup=False)['errors']
    assert worker.state.model_excluded('openai', 'gpt-6-luna')
    assert worker.state.request('one')['status'] == 'backup_queued'
    worker.state.enqueue('new', {**options(), 'model': 'gpt-6-luna'})
    worker.pump(include_paid_backup=False)
    assert worker.state.request('new')['status'] == 'backup_queued'
    assert len(fake.creates) == 1


def test_paid_reservation_rechecks_terminal_batch_evidence(settings):
    worker, _, _, _ = batch_setup(settings, keys=('one',))
    # Even an accidental local queue transition cannot bypass a live Batch.
    with worker.state.db() as db:
        db.execute("UPDATE llm_requests SET status='backup_queued' WHERE key='one'")
    paid = PaidBackupWorker(settings)
    assert paid._reserve('one', 'anthropic', 'model') is None
    paid.close()


def load_script(name):
    path = Path(__file__).resolve().parents[1] / 'deploy/scripts' / (name + '.py')
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def application_jobs(settings, tmp_path):
    from progcons.db import build_session_factory, session_scope
    from progcons.models import AnalysisJob, FeedRelease, Topic
    factory = build_session_factory(f'sqlite:///{tmp_path / "application.db"}')
    with session_scope(factory) as session:
        release = FeedRelease(snapshot_at=datetime.now(UTC), release_hash='release', status='building')
        session.add(release)
        session.flush()
        ids = []
        for index, status in enumerate(['failed', 'failed', 'ready']):
            topic = Topic(category='economy', cluster_key=str(index), label='topic', article_count=1,
                publisher_count=1, volume_score=1, growth_score=1, diversity_score=1,
                engagement_score=0, issue_score=1)
            session.add(topic)
            session.flush()
            job = AnalysisJob(topic_id=topic.id, release_id=release.id, status=status,
                input_hash=str(index)*64, article_set_hash='a'*64, comment_set_hash='b'*64,
                attempts=7, error='BatchFailed: Luna Batch 실패: ' + str(index+1)*64 + ' (refusal)')
            session.add(job)
            session.flush()
            ids.append(job.id)
    return factory, ids


def test_scoped_application_recovery_never_changes_ready_or_unselected_job(settings, tmp_path):
    from progcons.db import session_scope
    from progcons.models import AnalysisJob
    load_script('recover_selected_failures')
    from batchcheck.common import Report
    factory, ids = application_jobs(settings, tmp_path)
    state = RouterState(settings)
    for key in ('1'*64, '2'*64):
        failed(state, key)
    recovery = load_script('recover_selected_failures')
    report = Report(tmp_path, 'selected')
    assert recovery.recover(settings, factory, report, request_keys=['1'*64], job_ids=[ids[0]])['requeued'] == 0
    assert recovery.recover(settings, factory, report, request_keys=['1'*64], job_ids=[ids[0]], apply=True)['requeued'] == 1
    with session_scope(factory) as session:
        assert [session.get(AnalysisJob, i).status for i in ids] == ['queued', 'failed', 'ready']
        assert [session.get(AnalysisJob, i).attempts for i in ids] == [7, 7, 7]
    assert state.request('1'*64)['status'] == 'failed'
    assert state.request('2'*64)['status'] == 'failed'
    factory.kw['bind'].dispose()


def test_selected_ready_job_causes_no_partial_request_fork(settings, tmp_path):
    load_script('recover_selected_failures')
    from batchcheck.common import Report
    factory, ids = application_jobs(settings, tmp_path)
    state = RouterState(settings)
    failed(state, '1'*64)
    with pytest.raises(ValueError):
        load_script('recover_selected_failures').recover(settings, factory, Report(tmp_path, 'reject'),
            request_keys=['1'*64], job_ids=[ids[0], ids[2]], apply=True)
    assert state.request_key('1'*64) == '1'*64
    factory.kw['bind'].dispose()


def test_migration_links_v16_waiting_rows_and_historical_refusals(settings, tmp_path):
    from progcons.request_migration import migrate_release_context
    factory, _ = application_jobs(settings, tmp_path)
    state = RouterState(settings)
    failed(state, '1'*64)
    with state.db() as db:
        db.execute('INSERT OR REPLACE INTO llm_request_meta VALUES (?,?,?,?)', ('1'*64, 'Answer', 'model', '{"cycle_id":1}'))
    state.event('free_error', key='1'*64, provider='groq', model='old-model', reason='refusal')
    preview = migrate_release_context(state, factory)
    assert len(preview['linked']) == 1
    assert not state.model_excluded('groq', 'old-model')
    migrate_release_context(state, factory, apply=True)
    assert state.model_excluded('groq', 'old-model')
    with state.db() as db:
        context = json.loads(db.execute('SELECT context FROM llm_request_meta').fetchone()[0])
    assert context['release_id'] == 1 and context['topic_id'] == 1
    factory.kw['bind'].dispose()


def test_v16_batch_age_migration_does_not_use_latest_poll(settings):
    settings = settings.model_copy(update={'llm_state_file': settings.llm_state_file.with_name('legacy-v16.db')})
    with sqlite3.connect(settings.llm_state_file) as db:
        db.executescript('''CREATE TABLE llm_batches(id TEXT PRIMARY KEY,status TEXT,file_id TEXT,
        batch_id TEXT,updated REAL,error TEXT); CREATE TABLE llm_requests(key TEXT PRIMARY KEY,status TEXT,
        options TEXT,result TEXT,error TEXT,group_id TEXT,created REAL,updated REAL,lease REAL DEFAULT 0);''')
        db.execute("INSERT INTO llm_batches VALUES ('g','in_progress',NULL,'b',?,NULL)", (time.time(),))
        db.execute("INSERT INTO llm_requests(key,status,group_id,created,updated) VALUES ('k','submitted','g',1,?)", (time.time(),))
    state = RouterState(settings)
    with state.db() as db:
        assert db.execute('SELECT submitted_at FROM llm_batches').fetchone()[0] == 1


def test_apply_plan_does_not_mass_recover_failures_or_restart_by_default(tmp_path):
    script = load_script('apply_provider_v17')
    names = [name for name, _ in script.plan(tmp_path, tmp_path)]
    assert 'migrate_context' in names and 'install_files' in names
    assert not any('recover' in n for n in names)
    assert 'start_schedule' not in names


def test_scoped_failed_request_replay_consumes_one_recovery_child(settings, monkeypatch):
    state = RouterState(settings)
    canonical = {**options(), 'model': 'gpt-6-luna', 'reasoning': {'effort': 'none'}}
    legacy = digest({'routing_version': 1, 'options': canonical})
    with request_context(release_id=10):
        key = state.request_key(legacy)
        state.remember(key, canonical)
    state.enqueue(key, canonical)
    state.fail(key, 'refusal')
    with state.db() as db:
        db.execute('UPDATE llm_requests SET options=NULL WHERE key=?', (key,))
    target = fork_failed(state, [key], apply=True)[0]['target_key']
    router = router_for(settings, monkeypatch, ('ok:free',))
    calls = []
    monkeypatch.setattr(router, '_call', lambda *args: calls.append(args) or response())
    with request_context(release_id=10, cycle_id=100):
        assert request(router).value == 'ok'
        assert request(router).value == 'ok'
    assert len(calls) == 1
    assert state.request(key)['status'] == 'failed'
    assert state.request(target)['status'] == 'completed'
    router.close()


def test_recovery_reapply_after_completion_preserves_ready_job(settings, tmp_path):
    module = load_script('recover_selected_failures')
    from batchcheck.common import Report

    from progcons.db import session_scope
    from progcons.models import AnalysisJob
    factory, ids = application_jobs(settings, tmp_path)
    state = RouterState(settings)
    failed(state, '1'*64)
    kwargs = {'request_keys': ['1'*64], 'job_ids': [ids[0]], 'apply': True}
    assert module.recover(settings, factory, Report(tmp_path, 'first'), **kwargs)['requeued'] == 1
    with session_scope(factory) as session:
        session.get(AnalysisJob, ids[0]).status = 'ready'
    result = module.recover(settings, factory, Report(tmp_path, 'repeat'), **kwargs)
    assert result['requeued'] == 0
    with session_scope(factory) as session:
        assert session.get(AnalysisJob, ids[0]).status == 'ready'
    factory.kw['bind'].dispose()


def test_paid_refusal_is_terminal_and_is_never_repeated(settings, monkeypatch):
    settings.llm_paid_backup_enabled = True
    settings.anthropic_api_key, settings.gemini_paid_api_key = 'paid-a', 'paid-b'
    fallbacks(settings)
    state = RouterState(settings)
    state.enqueue('paid', options())
    state.backup('paid', 'server_error')
    worker = PaidBackupWorker(settings)
    monkeypatch.setattr(worker, '_preflight', lambda *a: None)
    calls = []
    def call(provider, *args):
        calls.append(provider)
        if provider == 'anthropic':
            raise StructuredResponseError('refusal', {})
        return response('gemini')
    monkeypatch.setattr(worker, '_call', call)
    assert worker.pump()['failed'] == 1
    assert worker.pump()['completed'] == 0
    assert calls == ['anthropic']
    assert state.model_excluded('anthropic', settings.llm_anthropic_backup_model)
    assert state.request('paid')['status'] == 'failed'
    assert state.request('paid')['error'] == 'refusal'
    worker.close()


def test_gemini_exclusion_is_shared_across_free_and_paid_credentials(settings):
    state = RouterState(settings)
    state.exclude_model('gemini', 'same-model', 'refusal')
    assert state.model_excluded('gemini_paid', 'same-model')
    state.exclude_model('gemini_paid', 'paid-model', 'refusal')
    assert state.model_excluded('gemini', 'paid-model')
    assert not state.model_excluded('groq', 'same-model')


def test_batch_queue_budget_starts_when_free_exhaustion_enqueues(settings):
    state = RouterState(settings)
    state.claim_free('slow-free', options(), 60)
    with state.db() as db:
        db.execute("UPDATE llm_requests SET created=1 WHERE key='slow-free'")
    state.enqueue('slow-free', {**options(), 'model': 'gpt-6-luna'})
    row = state.request('slow-free')
    assert row['created'] == 1 and row['queued_at'] > time.time()-5


def test_real_publication_pipeline_resumes_all_stages_without_rebilling(tmp_path, monkeypatch):
    from sqlalchemy import select
    from test_batch_fanout import BatchServer, environment, harvest

    from progcons.comment_schemas import CommentImportItem
    from progcons.comments import import_comments
    from progcons.db import session_scope
    from progcons.llm_batch import resume_waiting_releases
    from progcons.models import AnalysisJob, FeedRelease, TopicPublication
    from progcons.publishing import enqueue_latest_release, run_release_jobs
    # Reuse realistic source fixtures; allow either sequential or fanout base runtimes.
    fixture = environment.__wrapped__(tmp_path, monkeypatch)
    config, factory, _, ids = fixture
    from routing_test_support import experiment
    experiment(config)
    config = config.model_copy(update={'min_comments_per_article': 0,
                                      'min_comments_by_category': {'international': 0}})
    import_comments(factory, ids[0], [CommentImportItem(platform='demo', external_id=f'c{i}',
        body=f'협상 의견 {i}', like_count=i) for i in range(25)])
    release_id, _, _ = enqueue_latest_release(factory, config)
    server = BatchServer()
    worker = LunaBatchWorker(config, client=server)
    run_release_jobs(factory, config, release_id, generate_overviews=False)
    for _ in range(20):
        harvest(worker)
        resume_waiting_releases(config, factory)
        with session_scope(factory) as session:
            job = session.scalar(select(AnalysisJob).where(AnalysisJob.release_id == release_id))
            if job.status == 'ready':
                break
    with session_scope(factory) as session:
        job = session.scalar(select(AnalysisJob).where(AnalysisJob.release_id == release_id))
        release = session.get(FeedRelease, release_id)
        assert job.status == 'ready' and release.ready_count == 1
        assert len(list(session.scalars(select(TopicPublication)))) == 1
    count = len(server.sent)
    assert count == 12 and len({r['custom_id'] for r in server.sent}) == count
    worker.pump(include_paid_backup=False)
    assert resume_waiting_releases(config, factory) == []
    assert len(server.sent) == count
    factory.kw['bind'].dispose()


def test_invalid_retained_result_requires_explicit_child_before_any_paid_retry(settings):
    state = RouterState(settings)
    state.enqueue('invalid', options())
    with state.db() as db:
        db.execute("UPDATE llm_requests SET status='submitted' WHERE key='invalid'")
    state.reject_output('invalid', {'status': 'incomplete'}, 'invalid_saved_output')
    state.backup('invalid', 'server_error')
    assert state.request('invalid')['status'] == 'failed'
    worker = PaidBackupWorker(settings)
    with state.db() as db:
        db.execute("UPDATE llm_requests SET status='backup_queued' WHERE key='invalid'")
    assert worker._reserve('invalid', 'anthropic', 'model') is False
    worker.close()


def test_unscoped_v16_active_request_blocks_overlapping_paid_work(settings, monkeypatch):
    state = RouterState(settings)
    canonical = {**options(), 'model': 'gpt-6-luna', 'reasoning': {'effort': 'none'}}
    legacy = digest({'routing_version': 1, 'options': canonical})
    state.enqueue(legacy, canonical)
    with state.db() as db:
        db.execute("UPDATE llm_requests SET status='submitted' WHERE key=?", (legacy,))
    router = router_for(settings, monkeypatch, ('good:free',))
    monkeypatch.setattr(router, '_call', lambda *a: pytest.fail('must not overlap unresolved v16 work'))
    with request_context(release_id=1), pytest.raises(BatchPending) as pending:
        request(router)
    assert pending.value.key == legacy
    assert state.summary()['requests'] == {'submitted': 1}
    router.close()
