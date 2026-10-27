import time
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select
from test_batch_fanout import environment as environment_fixture
from test_free_llm_router import Answer, options, response
from test_free_llm_router import settings as settings_fixture

from progcons import free_llm_router
from progcons.batch_stages import defer_stage
from progcons.db import session_scope
from progcons.free_llm_router import FreeFirstRouter
from progcons.llm_state import BatchPending, FreeBudgetDeferred, RouterState, digest
from progcons.models import AnalysisJob

settings = settings_fixture
environment = environment_fixture


def clock(monkeypatch, start=0):
    value = SimpleNamespace(now=start)
    monkeypatch.setattr(free_llm_router, 'time', SimpleNamespace(monotonic=lambda: value.now,
                                                               time=time.time, sleep=lambda _: None))
    return value


def invoke(router, deadline):
    return router.request(schema=Answer, options=options(), deadline=deadline)


def test_expired_slice_defers_without_call_batch_or_paid_then_resumes(settings, monkeypatch):
    clock(monkeypatch)
    router = FreeFirstRouter(settings)
    monkeypatch.setattr(router, 'catalog', lambda _: pytest.fail('expired slice must not fetch catalogs'))
    try:
        with pytest.raises(FreeBudgetDeferred) as deferred:
            invoke(router, 0)
        key = deferred.value.key
        assert router.state.request(key)['status'] == 'free_retry'
        with router.state.db() as db:
            assert db.execute('SELECT count(*) FROM llm_batches').fetchone()[0] == 0
            assert db.execute('SELECT count(*) FROM llm_paid_attempts').fetchone()[0] == 0
        monkeypatch.setattr(router, 'catalog', lambda _: ['available:free'])
        monkeypatch.setattr(router, '_call', lambda *args: response())
        assert invoke(router, 30).value == 'ok'
        assert router.state.request(key)['status'] == 'completed'
        assert router.state.get('free_budget:' + key) is None
    finally:
        router.close()


def test_completed_cache_is_available_even_after_slice_expires(settings, monkeypatch):
    clock(monkeypatch)
    router = FreeFirstRouter(settings)
    key = digest({'routing_version': 1, 'options': {**options(), 'model': 'gpt-6-luna', 'reasoning': {'effort': 'none'}}})
    router.state.result(key, response())
    try:
        assert invoke(router, 0).value == 'ok'
    finally:
        router.close()


def test_expired_call_advances_to_untried_model_on_next_slice(settings, monkeypatch):
    timer = clock(monkeypatch)
    router = FreeFirstRouter(settings)
    calls = []
    monkeypatch.setattr(RouterState, 'reserve', lambda *args: True)
    monkeypatch.setattr(router, 'catalog', lambda provider: ['first:free', 'second:free'] if provider == 'openrouter' else [])
    def call(provider, model, *_):
        calls.append(model)
        if model == 'first:free':
            timer.now = 11
            raise httpx.ReadTimeout('synthetic timeout')
        return response()
    monkeypatch.setattr(router, '_call', call)
    try:
        with pytest.raises(FreeBudgetDeferred):
            invoke(router, 10)
        timer.now = 20
        assert invoke(router, 50).value == 'ok'
        assert calls == ['first:free', 'second:free']
    finally:
        router.close()


def test_provider_attempt_cap_survives_resume_and_does_not_starve_gemini(settings, monkeypatch):
    settings.llm_free_max_attempts = 1
    timer = clock(monkeypatch)
    router = FreeFirstRouter(settings)
    calls = []
    monkeypatch.setattr(router, 'catalog', lambda provider: {'openrouter': ['first:free'],
                                                           'groq': [], 'gemini': ['gemini-test']}[provider])
    def call(provider, model, *_):
        calls.append(provider)
        if provider == 'openrouter':
            timer.now = 11
            raise httpx.ReadTimeout('synthetic timeout')
        return response()
    monkeypatch.setattr(router, '_call', call)
    try:
        with pytest.raises(FreeBudgetDeferred):
            invoke(router, 10)
        timer.now = 20
        assert invoke(router, 50).value == 'ok'
        assert calls == ['openrouter', 'gemini']
    finally:
        router.close()


def test_slow_unavailable_catalog_does_not_starve_other_providers(settings, monkeypatch):
    timer = clock(monkeypatch)
    router = FreeFirstRouter(settings)
    catalogs = []
    def catalog(provider):
        catalogs.append(provider)
        if provider == 'openrouter':
            timer.now = 11
            return []
        return ['gemini-test'] if provider == 'gemini' else []
    monkeypatch.setattr(router, 'catalog', catalog)
    monkeypatch.setattr(router, '_call', lambda *args: response())
    try:
        with pytest.raises(FreeBudgetDeferred):
            invoke(router, 10)
        timer.now = 20
        assert invoke(router, 50).value == 'ok'
        assert catalogs == ['openrouter', 'groq', 'gemini']
    finally:
        router.close()


def test_truncation_reason_survives_time_slice_deferral(settings, monkeypatch):
    from progcons.gpt_client import StructuredResponseError
    from progcons.output_recovery import alternate_key
    settings.anthropic_api_key = 'configured-only'
    settings.llm_paid_backup_enabled = True
    timer = clock(monkeypatch)
    router = FreeFirstRouter(settings)
    key = digest({'routing_version': 1, 'options': {**options(), 'model': 'gpt-6-luna', 'reasoning': {'effort': 'none'}}})
    cut = {'status': 'incomplete', 'incomplete_details': {'reason': 'max_output_tokens'}}
    router.state.result(key, cut)
    monkeypatch.setattr(router, 'catalog', lambda provider: ['cut:free'] if provider == 'openrouter' else [])
    def call(*args):
        timer.now = 11
        return cut
    monkeypatch.setattr(router, '_call', call)
    try:
        with pytest.raises(FreeBudgetDeferred):
            invoke(router, 10)
        timer.now = 20
        with pytest.raises(StructuredResponseError) as error:
            invoke(router, 50)
        assert error.value.reason == 'max_output_tokens'
        assert router.state.request(alternate_key(key))['error'] == 'max_output_tokens'
    finally:
        router.close()


def test_genuine_free_unavailability_still_queues_batch(settings, monkeypatch):
    clock(monkeypatch)
    router = FreeFirstRouter(settings)
    monkeypatch.setattr(router, 'catalog', lambda _: [])
    try:
        with pytest.raises(BatchPending) as pending:
            invoke(router, 30)
        assert not isinstance(pending.value, FreeBudgetDeferred)
        assert router.state.request(pending.value.key)['status'] == 'queued'
    finally:
        router.close()


def test_recovery_budget_expiry_does_not_queue_paid_backup(settings, monkeypatch):
    from progcons.output_recovery import alternate_key
    settings.anthropic_api_key = 'configured-only'
    settings.llm_paid_backup_enabled = True
    clock(monkeypatch)
    router = FreeFirstRouter(settings)
    key = digest({'routing_version': 1, 'options': {**options(), 'model': 'gpt-6-luna', 'reasoning': {'effort': 'none'}}})
    router.state.result(key, {'status': 'incomplete', 'incomplete_details': {'reason': 'max_output_tokens'}})
    try:
        with pytest.raises(FreeBudgetDeferred) as deferred:
            invoke(router, 0)
        assert deferred.value.key == alternate_key(key)
        assert router.state.request(deferred.value.key)['status'] == 'free_retry'
        with router.state.db() as db:
            assert db.execute('SELECT count(*) FROM llm_paid_attempts').fetchone()[0] == 0
    finally:
        router.close()


def test_fanout_prioritizes_local_retry_over_independent_remote_wait(settings):
    with pytest.raises(FreeBudgetDeferred) as pending:
        defer_stage(settings, [BatchPending('remote'), FreeBudgetDeferred('local')],
                    stage='article_framing', topic_id=1, total=2, completed=0)
    assert pending.value.key == 'local'


def test_publication_deferral_keeps_job_queued_and_durable_wakeup(environment, monkeypatch):
    from progcons.opinion_service import OpinionAnalysisWorkflow
    from progcons.publishing import enqueue_latest_release, run_release_jobs
    config, factory, _, _ = environment
    config = config.model_copy(update={'min_comments_per_article': 0, 'min_comments_by_category': {'international': 0}})
    release, _, _ = enqueue_latest_release(factory, config)
    monkeypatch.setattr(OpinionAnalysisWorkflow, 'analyze_topic_with_record',
                        lambda *a, **k: (_ for _ in ()).throw(FreeBudgetDeferred('local')))
    events = []
    result = run_release_jobs(factory, config, release, generate_overviews=False, progress=events.append)
    assert not result['errors']
    with session_scope(factory) as session:
        job = session.scalar(select(AnalysisJob).where(AnalysisJob.release_id == release))
        assert job.status == 'queued' and job.error is None and job.worker_id is None
    assert RouterState(config).get('batch_resume_releases') == [release]
    done = next(event for event in events if event['event'] == 'topic_done')
    assert done['status'] == 'queued' and done['eta_seconds'] is None


def test_expired_release_before_claim_still_has_a_durable_wakeup(environment):
    from progcons.publishing import enqueue_latest_release, run_release_jobs
    config, factory, _, _ = environment
    config = config.model_copy(update={'min_comments_per_article': 0, 'min_comments_by_category': {'international': 0}})
    release, _, _ = enqueue_latest_release(factory, config)
    result = run_release_jobs(factory, config, release, generate_overviews=False, deadline=time.monotonic()-1)
    assert not result['errors']
    assert RouterState(config).get('batch_resume_releases') == [release]
    with session_scope(factory) as session:
        job = session.scalar(select(AnalysisJob).where(AnalysisJob.release_id == release))
        assert job.status == 'queued' and job.attempts == 0
