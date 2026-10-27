from routing_test_support import experiment
import json
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from pydantic import BaseModel

from progcons import free_discovery
from progcons.category_agents import CycleWindow, manager_dashboard, search_issues
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.free_llm_router import FreeFirstRouter
from progcons.gpt_client import OpenAIResponsesGPT, StructuredResponseError
from progcons.llm_batch import LunaBatchWorker
from progcons.llm_state import RouterState, digest
from progcons.models import AnalysisJob, CategoryAgentRun, FeedRelease, ManagerCycle, Topic
from progcons.normalizer import RawArticle
from progcons.pipeline_status import pipeline_snapshot, render_pipeline


class Answer(BaseModel):
    value: str


@pytest.fixture
def settings(tmp_path):
    sources = tmp_path / 'sources.yaml'
    sources.write_text('sources: []\n')
    return experiment(Settings(_env_file=None, openai_api_key=None, rights_profile='research', llm_routing_mode='free_first_batch',
        sources_file=sources, database_url=f'sqlite:///{tmp_path / "app.db"}',
        llm_state_file=tmp_path / 'router.db', manager_agent_log_dir=tmp_path / 'logs',
        openrouter_api_key='test-secret', groq_api_key=None, gemini_api_key=None))


def options():
    return {'model': 'gpt-6-sol', 'input': [{'role': 'system', 'content': 'private prompt'},
        {'role': 'user', 'content': 'private source'}], 'max_output_tokens': 1000,
        'text': OpenAIResponsesGPT._format(Answer), 'store': False}


def test_finished_batch_elapsed_is_frozen_at_app_terminal_record(settings):
    factory = build_session_factory(settings.database_url)
    state = RouterState(settings)
    state.enqueue('timed', options())
    with state.db() as db:
        db.execute("UPDATE llm_requests SET created=100, group_id='timed-group' WHERE key='timed'")
        db.execute("INSERT INTO llm_batches(id,status,updated) VALUES ('timed-group','completed',200)")
    first = pipeline_snapshot(settings, factory)['llm']['batches'][0]
    second = pipeline_snapshot(settings, factory)['llm']['batches'][0]
    assert first['elapsed_seconds'] == second['elapsed_seconds'] == 100
    assert first['elapsed_kind'] == 'app_terminal_duration'


def test_free_discovery_uses_candidates_without_openai_key_or_paid_tools(settings, monkeypatch):
    now = datetime.now(UTC)
    candidate = {'candidate_id': '1', 'category': 'culture', 'title': '확인된 사건',
        'summary': '확인된 기사 요약', 'source_url': 'https://example.com/real',
        'published_at': (now-timedelta(minutes=1)).isoformat()}
    monkeypatch.setattr(free_discovery, 'collect_candidates', lambda *a, **k: ([candidate], []))
    monkeypatch.setattr(FreeFirstRouter, 'catalog', lambda self, p: ['model:free'] if p == 'openrouter' else [])
    def call(self, provider, model, opts, timeout):
        assert provider == 'openrouter' and not opts.get('tools')
        assert json.loads(opts['input'][1]['content'])['candidates'] == [candidate]
        return {'status': 'completed', 'output_text': json.dumps({'choices': [
            {'candidate_id': 'invented', 'query': '가짜 사건', 'reason': '근거 없음'},
            {'candidate_id': '1', 'query': '확인된 사건', 'reason': '추가 확인'},
            {'candidate_id': '1', 'query': '중복 사건', 'reason': '중복'}]})}
    monkeypatch.setattr(FreeFirstRouter, '_call', call)
    result = search_issues(settings, CycleWindow.at(now, 'Asia/Seoul'), ['culture'])
    assert result['status'] == 'completed' and result['errors'] == []
    assert len(result['issues']) == 1 and len(result['unverified']) == 2
    assert result['issues'][0]['source_url'] == candidate['source_url']
    assert result['issues'][0]['published_at'] == candidate['published_at']
    assert RouterState(settings).summary()['requests'] == {'completed': 1}


def test_free_exhaustion_has_durable_reason_and_never_enqueues_discovery(settings, monkeypatch):
    router = FreeFirstRouter(settings)
    monkeypatch.setattr(router, 'catalog', lambda p: [])
    with pytest.raises(StructuredResponseError, match='free_providers_unavailable'):
        router.request(schema=Answer, options=options(), deadline=time.monotonic()+10, allow_batch=False)
    summary = router.state.summary()
    assert summary['requests'] == {'discovery_fallback': 1} and summary['batches'] == []
    assert any(e['kind'] == 'discovery_fallback' for e in summary['recent_events'])
    with router.state.db() as db:
        row = db.execute('SELECT key FROM llm_requests').fetchone()
    assert router.state.request(row['key'])['options'] is None
    assert row['key'] != digest({'routing_version': 1, 'options': {
        **options(), 'model': 'gpt-6-luna', 'reasoning': {'effort': 'none'}}})
    router.close()


def test_catalog_not_called_after_deadline(settings, monkeypatch):
    router = FreeFirstRouter(settings)
    monkeypatch.setattr(router, 'catalog', lambda p: pytest.fail('expired catalog lookup'))
    with pytest.raises(StructuredResponseError):
        router.request(schema=Answer, options=options(), deadline=time.monotonic()-1, allow_batch=False)
    router.close()


def test_missing_free_keys_are_visible_not_an_openai_key_error(settings, monkeypatch):
    settings = settings.model_copy(update={'openrouter_api_key': None})
    router = FreeFirstRouter(settings)
    monkeypatch.setattr(router.http, 'get', lambda *a, **k: pytest.fail('missing credentials must not call API'))
    with pytest.raises(StructuredResponseError):
        router.request(schema=Answer, options=options(), deadline=time.monotonic()+10, allow_batch=False)
    events = router.state.summary()['recent_events']
    assert {e['details']['provider'] for e in events if e['kind'] == 'provider_skipped'} == {'groq', 'gemini', 'openrouter'}
    assert all(e['details'].get('reason') != 'OPENAI_API_KEY' for e in events)
    router.close()


def test_catalog_http_timeout_is_bounded_by_provider_deadline(settings):
    seen = []
    def handler(request):
        seen.append(request.extensions['timeout']['read'])
        return httpx.Response(200, json={'data': []})
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        router = FreeFirstRouter(settings, http=http)
        router._catalog_deadline = time.monotonic()+.25
        router.catalog('openrouter')
    assert 0 < seen[0] <= .25


def test_metadata_survives_prompt_cleanup_and_legacy_backfill(settings):
    state = RouterState(settings)
    state.enqueue('legacy', options())
    assert state.backfill_metadata() == 1
    state.result('legacy', {'output_text': '{"value":"ok"}'})
    assert state.request('legacy')['options'] is None
    with state.db() as db:
        meta = dict(db.execute('SELECT * FROM llm_request_meta').fetchone())
    assert meta['schema_name'] == 'Answer'
    assert 'private' not in json.dumps(meta)
    state.event('test_error', reason='TimeoutError', prompt='private source', api_key='secret')
    assert state.summary()['recent_events'][0]['details'] == {'reason': 'TimeoutError'}


def test_candidate_collection_rejects_unknown_times_old_and_future_news(settings, monkeypatch):
    now = datetime.now(UTC)
    settings.sources_file.write_text('sources:\n  - id: rss\n    kind: rss\n    category: culture\n    url: https://example.com/feed\n')
    values = [now-timedelta(minutes=1), None, now.replace(tzinfo=None), now-timedelta(days=2), now+timedelta(days=2)]
    rows = [RawArticle('rss', 'rss', 'publisher', 'culture', f'제목 {i}', f'https://example.com/{i}', value)
            for i, value in enumerate(values)]
    from progcons.collectors.rss import RssCollector
    monkeypatch.setattr(RssCollector, 'collect', lambda self: rows)
    candidates, details = free_discovery.collect_candidates(settings, CycleWindow.at(now, 'Asia/Seoul'),
        ['culture'], time.monotonic()+10, state=RouterState(settings))
    assert [c['source_url'] for c in candidates] == ['https://example.com/0']
    assert details[0]['count'] == 1


def test_discovery_obeys_source_rights_before_fetch(settings, monkeypatch):
    settings = settings.model_copy(update={'rights_profile': 'licensed', 'rights_dataset_confirmed': True})
    settings.sources_file.write_text('sources:\n  - id: denied\n    kind: google_news\n    category: culture\n    queries: [문화]\n')
    from progcons.collectors.google_news import GoogleNewsCollector
    monkeypatch.setattr(GoogleNewsCollector, 'collect', lambda self: pytest.fail('unauthorized fetch'))
    candidates, details = free_discovery.collect_candidates(settings, CycleWindow.at(datetime.now(UTC), 'Asia/Seoul'),
        ['culture'], time.monotonic()+10, state=RouterState(settings))
    assert not candidates and details[0]['reason'] == 'RightsConfigurationError'


def seed_pipeline(factory):
    with session_scope(factory) as session:
        cycle = ManagerCycle(window_key='test', window_end=datetime.now(UTC), status='completed_with_errors',
            phase='done', report_json=json.dumps({'errors': ['historical test-secret']}))
        topic = Topic(label='test', category='culture', cluster_key='cluster', article_count=1, publisher_count=1, volume_score=1, growth_score=0, diversity_score=1, engagement_score=0, issue_score=1)
        release = FeedRelease(snapshot_at=datetime.now(UTC), release_hash='release')
        session.add_all([cycle, topic, release])
        session.flush()
        session.add(CategoryAgentRun(cycle_id=cycle.id, category='culture', status='completed_with_errors',
            phase='done', report_json=json.dumps({'release_id': release.id, 'errors': ['historical']})))
        job = AnalysisJob(release_id=release.id, topic_id=topic.id, input_hash='input', article_set_hash='a',
            comment_set_hash='c', status='waiting_batch', error='batch_pending:request')
        session.add(job)
        session.flush()
        return job.id


def test_dashboard_tracks_live_jobs_without_rewriting_history(settings):
    factory = build_session_factory(settings.database_url)
    job_id = seed_pipeline(factory)
    first = manager_dashboard(factory)['cycles'][0]['agents'][0]
    assert first['status'] == 'completed_with_errors' and first['pipeline']['status'] == 'waiting_batch'
    assert first['pipeline']['jobs'][0]['error'] is None
    with session_scope(factory) as session:
        job = session.get(AnalysisJob, job_id)
        job.status, job.error = 'failed', 'invalid_json'
    second = manager_dashboard(factory)['cycles'][0]['agents'][0]
    assert second['status'] == first['status'] and second['pipeline']['status'] == 'failed'
    assert second['pipeline']['jobs'][0]['error'] == 'invalid_json'


def test_monitor_handles_null_legacy_options_and_redacts_stored_errors(settings):
    factory = build_session_factory(settings.database_url)
    seed_pipeline(factory)
    state = RouterState(settings)
    state.result('old-completed', {'output_text': 'discarded'})
    report = pipeline_snapshot(settings, factory)
    assert report['llm']['stages'] == {'unknown_legacy': {'completed': 1}}
    rendered = render_pipeline(report, 'Asia/Seoul')
    assert 'test-secret' not in rendered and '[REDACTED]' in rendered
    assert 'waiting_batch' in rendered


@pytest.mark.parametrize('poll_error', [False, True])
def test_remote_batch_progress_and_poll_errors_persist(settings, poll_error):
    state = RouterState(settings)
    with state.db() as db:
        db.execute("INSERT INTO llm_batches(id,status,batch_id,updated) VALUES ('group','in_progress','batch',0)")
    def retrieve(_):
        if poll_error:
            raise TimeoutError('private echoed provider body')
        return SimpleNamespace(status='in_progress', request_counts=SimpleNamespace(total=27, completed=4, failed=1))
    client = SimpleNamespace(batches=SimpleNamespace(retrieve=retrieve))
    worker = LunaBatchWorker(settings, client=client)
    worker.pump()
    group = worker.state.summary()['batches'][0]
    if poll_error:
        assert group['error'] == 'TimeoutError'
        assert 'private' not in json.dumps(worker.state.summary())
    else:
        progress = state.get('batch_progress:group')
        assert (progress['total'], progress['completed'], progress['failed']) == (27, 4, 1)
        assert progress['polled_at'] > 0


def test_error_identity_preserves_provider_code_request_id_and_stack_without_body(settings):
    from progcons.llm_state import error_identity
    response = httpx.Response(429, json={'error': {'code': 'rate_limit_exceeded', 'type': 'quota',
        'param': 'model', 'message': 'private prompt test-secret'}}, headers={'x-request-id': 'req-safe'},
        request=httpx.Request('POST', 'https://example.com'))
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        detail = error_identity(exc)
    assert detail['http_status'] == 429 and detail['provider_error_code'] == 'rate_limit_exceeded'
    assert detail['request_id'] == 'req-safe' and detail['trace']
    assert 'private' not in json.dumps(detail) and 'test-secret' not in json.dumps(detail)
    state = RouterState(settings)
    state.event('free_error', **detail)
    assert state.summary()['recent_events'][0]['details']['trace']


def test_discovery_without_free_credentials_explains_fallback_before_fetch(settings, monkeypatch):
    settings = settings.model_copy(update={'openrouter_api_key': None})
    monkeypatch.setattr(free_discovery, 'collect_candidates', lambda *a, **k: pytest.fail('no eligible models'))
    result = search_issues(settings, CycleWindow.at(datetime.now(UTC), 'Asia/Seoul'), ['culture'])
    assert result['reason'] == 'free_credentials_not_configured'
    assert result['status'] == 'fallback' and not result['errors']


def test_router_reports_provider_attempt_progress(settings, monkeypatch):
    events = []
    router = FreeFirstRouter(settings, on_event=events.append)
    monkeypatch.setattr(router, 'catalog', lambda p: ['model:free'] if p == 'openrouter' else [])
    monkeypatch.setattr(router, '_call', lambda *a: {'status': 'completed', 'output_text': '{"value":"ok"}'})
    assert router.request(schema=Answer, options=options(), deadline=time.monotonic()+10).value == 'ok'
    assert [e['event'] for e in events] == ['free_started', 'free_attempt', 'free_completed']
    assert events[1]['provider'] == 'openrouter' and events[1]['request_key']
    router.close()


def test_discovery_fallback_can_retry_after_cooldown_without_retaining_input(settings, monkeypatch):
    router = FreeFirstRouter(settings)
    monkeypatch.setattr(router, 'catalog', lambda p: [])
    with pytest.raises(StructuredResponseError):
        router.request(schema=Answer, options=options(), deadline=time.monotonic()+10, allow_batch=False)
    with router.state.db() as db:
        db.execute('UPDATE llm_requests SET updated=0')
    monkeypatch.setattr(router, 'catalog', lambda p: ['model:free'] if p == 'openrouter' else [])
    monkeypatch.setattr(router, '_call', lambda *a: {'status': 'completed', 'output_text': '{"value":"retried"}'})
    assert router.request(schema=Answer, options=options(), deadline=time.monotonic()+10, allow_batch=False).value == 'retried'
    assert router.state.summary()['requests'] == {'completed': 1}
    router.close()
