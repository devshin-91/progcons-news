import importlib.util
import json
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import BaseModel
from sqlalchemy import select
from test_free_llm_router import Answer, options, response
from test_free_llm_router import settings as settings_fixture

from progcons.free_llm_router import FreeFirstRouter
from progcons.gpt_client import OpenAIResponsesGPT, StructuredResponseError
from progcons.llm_state import BatchFailed, BatchPending, RouterState, digest
from progcons.output_recovery import alternate_key, output_limit_response
from progcons.paid_llm_backup import PaidBackupWorker, outage_active

settings = settings_fixture


def truncated():
    return {'status': 'incomplete', 'incomplete_details': {'reason': 'max_output_tokens'},
            'output_text': 'PRIVATE_PARTIAL_OUTPUT',
            'usage': {'input_tokens': 3207, 'output_tokens': 6000, 'total_tokens': 9207}}


def seed(settings, *, legacy=False, terminal=True):
    state = RouterState(settings)
    canonical = {**options(), 'model': 'gpt-6-luna', 'reasoning': {'effort': 'none'}}
    key = digest({'routing_version': 1, 'options': canonical})
    state.enqueue(key, canonical)
    if terminal:
        state.result(key, truncated())
        if legacy:
            state.fail(key, 'invalid_saved_output', invalid_saved=True)
    return state, key


def run(router):
    return router.request(schema=Answer, options=options(), deadline=time.monotonic() + 30)


@pytest.mark.parametrize('legacy', [False, True])
def test_truncated_saved_response_switches_to_alternate_free_once(settings, monkeypatch, legacy):
    state, key = seed(settings, legacy=legacy)
    calls = []
    monkeypatch.setattr(FreeFirstRouter, 'catalog', lambda self, provider: ['alternate:free'] if provider == 'openrouter' else [])
    monkeypatch.setattr(FreeFirstRouter, '_call', lambda self, *args: calls.append(args[:2]) or response())
    router = FreeFirstRouter(settings)
    try:
        assert run(router).value == 'ok'
        assert run(router).value == 'ok'
    finally:
        router.close()
    assert calls == [('openrouter', 'alternate:free')]
    assert state.request(alternate_key(key))['status'] == 'completed'
    assert state.request(key)['result'] == json.dumps(truncated())
    with state.db() as db:
        assert db.execute('SELECT count(*) FROM llm_batches').fetchone()[0] == 0
        assert 'PRIVATE_PARTIAL_OUTPUT' not in str([tuple(r) for r in db.execute('SELECT * FROM llm_events')])


def test_no_free_alternate_uses_existing_paid_worker_without_new_luna_batch(settings, monkeypatch):
    settings.anthropic_api_key = 'configured-test-key'
    settings.llm_paid_backup_enabled = True
    state, key = seed(settings)
    monkeypatch.setattr(FreeFirstRouter, 'catalog', lambda *args: [])
    router = FreeFirstRouter(settings)
    try:
        for _ in range(2):
            with pytest.raises(BatchPending) as pending:
                run(router)
            assert pending.value.key == alternate_key(key)
    finally:
        router.close()
    assert state.request(alternate_key(key))['status'] == 'backup_queued'
    assert not outage_active(state, settings)
    with state.db() as db:
        assert db.execute('SELECT count(*) FROM llm_paid_attempts').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM llm_batches').fetchone()[0] == 0


@pytest.mark.parametrize('paid', [False, True])
def test_alternate_truncation_is_bounded_and_returns_split_signal(settings, monkeypatch, paid):
    settings.llm_paid_backup_enabled = paid
    settings.anthropic_api_key = 'configured-test-key'
    state, key = seed(settings)
    calls = []
    monkeypatch.setattr(FreeFirstRouter, 'catalog', lambda self, provider: ['alternate:free'] if provider == 'openrouter' else [])
    monkeypatch.setattr(FreeFirstRouter, '_call', lambda self, *args: calls.append(args) or truncated())
    router = FreeFirstRouter(settings)
    try:
        for _ in range(2):
            with pytest.raises(StructuredResponseError) as error:
                run(router)
            assert error.value.reason == 'max_output_tokens'
    finally:
        router.close()
    assert len(calls) == 1
    assert state.request(alternate_key(key))['error'] == 'max_output_tokens'
    assert state.request(alternate_key(key))['status'] == 'failed'


def test_active_or_unknown_batch_never_switches_to_an_alternate(settings, monkeypatch):
    state, key = seed(settings, terminal=False)
    with state.db() as db:
        db.execute("UPDATE llm_requests SET status='submitted' WHERE key=?", (key,))
    monkeypatch.setattr(FreeFirstRouter, 'catalog', lambda *args: pytest.fail('must wait for terminal evidence'))
    router = FreeFirstRouter(settings)
    try:
        with pytest.raises(BatchPending):
            run(router)
    finally:
        router.close()
    assert state.request(alternate_key(key)) is None


def test_paid_exhaustion_without_retained_batch_response_splits_without_replaying_providers(settings, monkeypatch):
    state, key = seed(settings, terminal=False)
    state.fail(key, 'max_output_tokens')
    monkeypatch.setattr(FreeFirstRouter, 'catalog', lambda *args: pytest.fail('completed paid attempts must not be replayed'))
    router = FreeFirstRouter(settings)
    try:
        with pytest.raises(StructuredResponseError) as error:
            run(router)
        assert error.value.reason == 'max_output_tokens'
    finally:
        router.close()
    assert state.request(alternate_key(key)) is None


def test_refusal_in_alternate_excludes_and_uses_available_backup(settings, monkeypatch):
    settings.anthropic_api_key = 'paid-test'
    settings.llm_paid_backup_enabled = True
    state, key = seed(settings)
    calls = []
    monkeypatch.setattr(FreeFirstRouter, 'catalog', lambda *args: ['blocked:free'])
    def blocked(self, *args):
        calls.append(args)
        raise StructuredResponseError('refusal', {})
    monkeypatch.setattr(FreeFirstRouter, '_call', blocked)
    router = FreeFirstRouter(settings)
    try:
        for _ in range(2):
            with pytest.raises(BatchPending):
                run(router)
    finally:
        router.close()
    assert len(calls) == 3
    assert state.request(alternate_key(key))['status'] == 'backup_queued'



class Item(BaseModel):
    comment_id: int


class CommentBatchAnalysisOutput(BaseModel):
    results: list[Item]


def test_real_parse_splits_after_alternate_truncates_and_reuses_children(settings, monkeypatch):
    settings.llm_paid_backup_enabled = False
    monkeypatch.setattr(FreeFirstRouter, 'catalog', lambda *args: [])
    gpt = OpenAIResponsesGPT('test', settings=settings)
    payload = {'comments': [{'comment_id': i} for i in range(4)]}
    kwargs = {'model': 'gpt-6-luna', 'system_prompt': 'classify', 'user_input': json.dumps(payload),
              'schema': CommentBatchAnalysisOutput}
    state = RouterState(settings)
    try:
        with pytest.raises(BatchPending) as pending:
            gpt.parse(**kwargs)
        parent = pending.value.key
        state.result(parent, truncated())
        calls = []
        monkeypatch.setattr(FreeFirstRouter, 'catalog', lambda self, provider: ['alternate:free'] if provider == 'openrouter' else [])
        monkeypatch.setattr(RouterState, 'reserve', lambda *args: True)
        def call(self, provider, model, opts, timeout):
            ids = json.loads(opts['input'][1]['content'])['comments']
            calls.append(len(ids))
            if len(ids) > 2:
                return truncated()
            return {'status': 'completed', 'output_text': json.dumps({'results': ids})}
        monkeypatch.setattr(FreeFirstRouter, '_call', call)
        result = gpt.parse(**kwargs)
        assert [r.comment_id for r in result.results] == list(range(4))
        assert calls == [4, 2, 2]
        assert [r.comment_id for r in gpt.parse(**kwargs).results] == list(range(4))
        assert calls == [4, 2, 2]
    finally:
        gpt.client.close()


def test_paid_backup_daily_cap_still_defers_output_recovery(settings, monkeypatch):
    settings.anthropic_api_key = 'configured-test-key'
    settings.llm_paid_backup_enabled = True
    settings.llm_paid_backup_daily_request_limit = 1
    state, key = seed(settings)
    monkeypatch.setattr(FreeFirstRouter, 'catalog', lambda *args: [])
    router = FreeFirstRouter(settings)
    try:
        with pytest.raises(BatchPending):
            run(router)
    finally:
        router.close()
    with state.db() as db:
        db.execute("INSERT INTO llm_paid_attempts (request_key,provider,model,status,started) VALUES ('old','anthropic','old','completed',?)", (time.time(),))
    worker = PaidBackupWorker(settings)
    monkeypatch.setattr(worker, '_preflight', lambda *args: None)
    monkeypatch.setattr(worker, '_call', lambda *args: pytest.fail('daily cap must prevent inference'))
    try:
        assert worker.pump()['deferred'] == 1
    finally:
        worker.close()
    assert state.request(alternate_key(key))['status'] == 'backup_queued'


def test_paid_truncation_retains_split_reason_without_provider_switch(settings, monkeypatch):
    settings.llm_paid_backup_enabled = True
    settings.anthropic_api_key, settings.gemini_paid_api_key = 'paid-a', 'paid-b'
    from routing_test_support import fallbacks
    fallbacks(settings)
    state = RouterState(settings)
    state.enqueue('recovery', options())
    state.backup('recovery', 'luna_output_limit')
    worker = PaidBackupWorker(settings)
    calls = []
    monkeypatch.setattr(worker, '_preflight', lambda *args: None)
    def cut(*args):
        calls.append(args[0])
        raise StructuredResponseError('max_output_tokens', {})
    monkeypatch.setattr(worker, '_call', cut)
    try:
        assert worker.pump()['failed'] == 1
        assert worker.pump()['failed'] == 0
    finally:
        worker.close()
    assert calls == ['anthropic']
    assert state.request('recovery')['error'] == 'max_output_tokens'


@pytest.mark.parametrize('value', [None, {}, {'result': 'not-json'}, {'result': '{}'},
    {'result': json.dumps({'status': 'completed', 'error': 'max_output_tokens'})}])
def test_generic_labels_are_not_proof_of_truncation(value):
    assert not output_limit_response(value)


def test_scoped_recovery_requeues_only_proven_failed_job_and_preserves_ready(tmp_path):
    from progcons.config import Settings
    from progcons.db import build_session_factory, session_scope
    from progcons.models import AnalysisJob, FeedRelease, Topic
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location('recover_output', root/'deploy/scripts/recover_output_failures.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    from batchcheck.common import Report
    config = Settings(_env_file=None, llm_state_file=tmp_path/'router.db',
                      database_url=f'sqlite:///{tmp_path / "app.db"}')
    factory = build_session_factory(config.database_url)
    state = RouterState(config)
    key = 'a'*64
    state.enqueue(key, options())
    state.result(key, truncated())
    state.fail(key, 'invalid_saved_output', invalid_saved=True)
    with session_scope(factory) as session:
        release = FeedRelease(snapshot_at=datetime.now(UTC), release_hash='test-recovery',
                              status='building', expected_count=3)
        session.add(release)
        session.flush()
        for index, status in enumerate(['failed', 'ready', 'failed']):
            topic = Topic(category='economy', cluster_key=str(index), label='test', article_count=1,
                          publisher_count=1, volume_score=1, growth_score=1, diversity_score=1,
                          engagement_score=0, issue_score=1)
            session.add(topic)
            session.flush()
            session.add(AnalysisJob(topic_id=topic.id, release_id=release.id, status=status,
                                    input_hash=str(index)*64, article_set_hash='a'*64, comment_set_hash='b'*64,
                                    attempts=19, error='BatchFailed: '+key+' (invalid_saved_output)' if index<2 else 'policy_blocked'))
    report = Report(tmp_path, 'output-recovery-test')
    assert mod.recover(config, factory, report)['requeued'] == 0
    assert mod.recover(config, factory, report, apply=True)['requeued'] == 1
    assert mod.recover(config, factory, report, apply=True)['requeued'] == 0
    with session_scope(factory) as session:
        jobs = list(session.scalars(select(AnalysisJob).order_by(AnalysisJob.id)))
        assert [j.status for j in jobs] == ['queued', 'ready', 'failed']
        assert [j.attempts for j in jobs] == [19, 19, 19]
        assert jobs[2].error == 'policy_blocked'
    assert state.request(key)['result'] == json.dumps(truncated())
    assert state.get('batch_resume_releases') == [1]
    factory.kw['bind'].dispose()
