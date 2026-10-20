import json
import time
from types import SimpleNamespace

import httpx
import pytest
from openai import InternalServerError
from pydantic import BaseModel

from progcons.config import Settings
from progcons.gpt_client import OpenAIResponsesGPT
from progcons.llm_batch import LunaBatchWorker
from progcons.llm_state import RouterState
from progcons.paid_llm_backup import PaidBackupWorker, outage_active, unavailable


class Answer(BaseModel):
    value: str


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, llm_routing_mode='free_first_batch', openai_api_key='openai-test',
        anthropic_api_key='anthropic-test', gemini_api_key='FREE-ONLY-KEY',
        gemini_paid_api_key='PAID-ONLY-KEY', llm_state_file=tmp_path / 'state.db',
        manager_agent_log_dir=tmp_path / 'logs')


def options():
    return {'model': 'gpt-6-luna', 'input': [{'role': 'system', 'content': 'system'},
                                         {'role': 'user', 'content': 'input'}],
            'max_output_tokens': 2000, 'text': OpenAIResponsesGPT._format(Answer), 'store': False}


def queued(settings, key='key'):
    state = RouterState(settings)
    state.enqueue(key, options())
    state.backup(key, 'server_error')
    return state


def claude(value='ok'):
    return {'id': 'msg-1', 'stop_reason': 'end_turn',
            'content': [{'type': 'thinking', 'thinking': 'not final JSON'},
                        {'type': 'text', 'text': json.dumps({'value': value})}],
            'usage': {'input_tokens': 10, 'output_tokens': 20}}


def gemini():
    return {'responseId': 'gemini-1', 'candidates': [{'finishReason': 'STOP',
            'content': {'parts': [{'text': '{"value":"gemini"}'}]}}],
            'usageMetadata': {'promptTokenCount': 11, 'candidatesTokenCount': 21, 'totalTokenCount': 32}}


def transport(handler, seen):
    def handle(req):
        seen.append(req)
        if req.method == 'GET':
            if 'anthropic' in req.url.host:
                return httpx.Response(200, json={'id': 'claude-haiku-5-5'})
            return httpx.Response(200, json={'name': 'models/gemini-2.5-flash-lite',
                                           'supportedGenerationMethods': ['generateContent']})
        return handler(req)
    return httpx.Client(transport=httpx.MockTransport(handle))


def test_claude_is_first_and_completed_backup_is_never_repeated(settings):
    state = queued(settings)
    seen = []
    worker = PaidBackupWorker(settings, http=transport(lambda req: httpx.Response(200, json=claude()), seen))
    assert worker.pump()['completed'] == 1
    assert json.loads(state.request('key')['result'])['output_text'] == '{"value": "ok"}'
    assert len([r for r in seen if r.method == 'POST']) == 1
    assert not any('google' in r.url.host for r in seen)
    assert worker.pump()['completed'] == 0
    assert len([r for r in seen if r.method == 'POST']) == 1
    body = json.loads(next(r.content for r in seen if r.method == 'POST'))
    assert body['model'] == 'claude-haiku-5-5'
    assert body['output_config']['effort'] == 'low'
    assert 'tools' not in body


def test_claude_overload_falls_back_to_paid_gemini_with_separate_key(settings):
    state = queued(settings)
    seen = []
    def handle(req):
        return httpx.Response(503, json={'error': {'type': 'overloaded_error'}}) if 'anthropic' in req.url.host else httpx.Response(200, json=gemini())
    worker = PaidBackupWorker(settings, http=transport(handle, seen))
    assert worker.pump()['completed'] == 1
    posts = [r for r in seen if r.method == 'POST']
    assert [r.url.host for r in posts] == ['api.anthropic.com', 'generativelanguage.googleapis.com']
    assert posts[1].headers['x-goog-api-key'] == 'PAID-ONLY-KEY'
    assert 'FREE-ONLY-KEY' not in str(posts[1].headers)
    assert json.loads(posts[1].content)['generationConfig']['thinkingConfig'] == {'thinkingBudget': 0}
    assert json.loads(state.request('key')['result'])['output_text'] == '{"value":"gemini"}'
    logs = (settings.manager_agent_log_dir / 'api_usage/operations.jsonl').read_text()
    assert 'paid_backup' in logs and 'anthropic-test' not in logs


def test_invalid_claude_output_uses_next_provider(settings):
    state = queued(settings)
    seen = []
    def handle(req):
        return httpx.Response(200, json=claude(99) if 'anthropic' in req.url.host else gemini())
    worker = PaidBackupWorker(settings, http=transport(handle, seen))
    assert worker.pump()['completed'] == 1
    assert state.request('key')['status'] == 'completed'
    assert len([r for r in seen if r.method == 'POST']) == 2


def test_unknown_paid_outcome_does_not_call_second_provider_or_repeat(settings):
    state = queued(settings)
    seen = []
    def timeout(req):
        raise httpx.ReadTimeout('response lost after request accepted', request=req)
    worker = PaidBackupWorker(settings, http=transport(timeout, seen))
    assert worker.pump()['unknown'] == 1
    assert state.request('key')['status'] == 'backup_unknown'
    assert worker.pump()['completed'] == 0
    assert len([r for r in seen if r.method == 'POST']) == 1


def test_crash_after_reserving_paid_request_does_not_resend(settings):
    state = queued(settings)
    with state.db() as db:
        db.execute("INSERT INTO llm_paid_attempts VALUES ('key','anthropic','claude-haiku-5-5','running',?,NULL,NULL)", (time.time(),))
    seen = []
    worker = PaidBackupWorker(settings, http=transport(lambda req: pytest.fail('inference'), seen))
    worker.pump()
    assert not seen
    assert state.request('key')['status'] == 'backup_unknown'


def test_daily_paid_budget_is_persistent_and_includes_failed_attempts(settings):
    settings.llm_paid_backup_daily_request_limit = 1
    state = queued(settings)
    seen = []
    def handle(req):
        return httpx.Response(503) if 'anthropic' in req.url.host else httpx.Response(200, json=gemini())
    worker = PaidBackupWorker(settings, http=transport(handle, seen))
    assert worker.pump()['deferred'] == 1
    assert state.request('key')['status'] == 'backup_queued'
    assert len([r for r in seen if r.method == 'POST']) == 1
    assert PaidBackupWorker(settings, http=worker.http).pump()['deferred'] == 1
    with state.db() as db:
        db.execute('UPDATE llm_paid_attempts SET started=started-86400')
    assert worker.pump()['completed'] == 1
    assert len([r for r in seen if r.method == 'POST']) == 2


def test_paid_backups_are_disabled_without_reusing_free_key(settings):
    settings.anthropic_api_key = None
    settings.gemini_paid_api_key = None
    state = queued(settings)
    worker = PaidBackupWorker(settings, http=SimpleNamespace(get=lambda *a, **k: pytest.fail('network')))
    assert worker.pump()['completed'] == 0
    assert state.request('key')['status'] == 'backup_queued'


def test_paid_refusal_stops_the_chain(settings):
    state = queued(settings)
    seen = []
    def handle(req):
        return httpx.Response(200, json={'stop_reason': 'refusal', 'content': []})
    worker = PaidBackupWorker(settings, http=transport(handle, seen))
    assert worker.pump()['failed'] == 1
    assert state.request('key')['error'] == 'policy_blocked'
    assert len([r for r in seen if r.method == 'POST']) == 1


def test_large_model_override_is_not_called(settings):
    settings.llm_anthropic_backup_model = 'claude-sonnet-5-5'
    settings.llm_gemini_paid_backup_model = 'gemini-4-argon'
    state = queued(settings)
    seen = []
    worker = PaidBackupWorker(settings, http=transport(lambda req: pytest.fail('inference'), seen))
    assert worker.pump()['failed'] == 1
    assert not seen
    assert state.request('key')['status'] == 'failed'


def inject_paid(monkeypatch, settings):
    seen = []
    paid = PaidBackupWorker(settings, http=transport(lambda req: httpx.Response(200, json=claude()), seen))
    monkeypatch.setattr('progcons.llm_batch.PaidBackupWorker', lambda settings: paid)
    return paid, seen


def test_openai_upload_outage_uses_paid_backup_without_batch_submission(settings, monkeypatch):
    state = RouterState(settings)
    state.enqueue('key', options())
    _, seen = inject_paid(monkeypatch, settings)
    def upload(**kwargs):
        r = httpx.Response(503, request=httpx.Request('POST', 'https://api.openai.com/v1/files'))
        raise InternalServerError('outage', response=r, body={'code': 'server_error'})
    fake = SimpleNamespace(files=SimpleNamespace(create=upload), batches=SimpleNamespace(create=lambda **kw: pytest.fail('batch')))
    worker = LunaBatchWorker(settings, client=fake)
    assert worker.pump()['paid_backup']['completed'] == 1
    assert state.request('key')['status'] == 'completed'
    assert outage_active(state, settings)
    assert len([r for r in seen if r.method == 'POST']) == 1


def test_known_luna_outage_skips_batch_for_new_jobs(settings, monkeypatch):
    state = RouterState(settings)
    unavailable(state, settings)
    state.enqueue('key', options())
    inject_paid(monkeypatch, settings)
    worker = LunaBatchWorker(settings, client=SimpleNamespace())
    assert worker.pump()['paid_backup']['completed'] == 1
    assert state.request('key')['status'] == 'completed'


def test_ambiguous_luna_submission_is_held_without_paid_backup(settings, monkeypatch):
    state = RouterState(settings)
    state.enqueue('key', options())
    _, seen = inject_paid(monkeypatch, settings)
    def create(**kwargs):
        raise TimeoutError('unknown acceptance')
    fake = SimpleNamespace(files=SimpleNamespace(create=lambda **kw: SimpleNamespace(id='file-1')),
                           batches=SimpleNamespace(create=create))
    worker = LunaBatchWorker(settings, client=fake)
    worker.pump()
    assert state.request('key')['status'] == 'submitted'
    assert state.summary()['batches'][0]['status'] == 'submission_unknown'
    assert not seen


def test_in_progress_luna_is_not_treated_as_failed(settings, monkeypatch):
    state = RouterState(settings)
    state.enqueue('key', options())
    _, seen = inject_paid(monkeypatch, settings)
    batch = SimpleNamespace(id='batch-1', status='in_progress')
    fake = SimpleNamespace(files=SimpleNamespace(create=lambda **kw: SimpleNamespace(id='file-1')),
                           batches=SimpleNamespace(create=lambda **kw: batch, retrieve=lambda id: batch))
    worker = LunaBatchWorker(settings, client=fake)
    worker.pump()
    with state.db() as db:
        db.execute('UPDATE llm_batches SET updated=0')
    worker.pump()
    assert state.request('key')['status'] == 'submitted'
    assert not seen


def test_expired_luna_only_sends_unfinished_items_to_backup(settings, monkeypatch):
    state = RouterState(settings)
    state.enqueue('done', options()); state.enqueue('pending', options())
    _, seen = inject_paid(monkeypatch, settings)
    batch = SimpleNamespace(id='batch-1', status='in_progress', output_file_id=None, error_file_id=None)
    fake = SimpleNamespace(files=SimpleNamespace(create=lambda **kw: SimpleNamespace(id='file-1'),
            content=lambda id: SimpleNamespace(text=json.dumps({'custom_id': 'done', 'response': {
                'status_code': 200, 'body': {'status': 'completed', 'output_text': '{"value":"luna"}'}}}))),
        batches=SimpleNamespace(create=lambda **kw: batch, retrieve=lambda id: batch))
    worker = LunaBatchWorker(settings, client=fake)
    worker.pump()
    with state.db() as db:
        db.execute('UPDATE llm_batches SET updated=0')
    batch.status = 'expired'; batch.output_file_id = 'partial'
    report = worker.pump()
    assert report['paid_backup']['completed'] == 1
    assert json.loads(state.request('done')['result'])['output_text'] == '{"value":"luna"}'
    assert json.loads(state.request('pending')['result'])['output_text'] == '{"value": "ok"}'
    assert len([r for r in seen if r.method == 'POST']) == 1


def test_immediately_failed_batch_is_harvested_then_backed_up(settings, monkeypatch):
    state = RouterState(settings)
    state.enqueue('key', options())
    inject_paid(monkeypatch, settings)
    batch = SimpleNamespace(id='batch-1', status='failed', output_file_id=None, error_file_id=None,
                            errors=SimpleNamespace(data=[SimpleNamespace(code='model_not_found')]))
    fake = SimpleNamespace(files=SimpleNamespace(create=lambda **kw: SimpleNamespace(id='file-1')),
                           batches=SimpleNamespace(create=lambda **kw: batch, retrieve=lambda id: batch))
    worker = LunaBatchWorker(settings, client=fake)
    worker.pump()
    assert state.request('key')['status'] == 'submitted'
    assert worker.pump()['paid_backup']['completed'] == 1
    assert state.request('key')['status'] == 'completed'


def test_schema_error_does_not_trigger_paid_backup(settings, monkeypatch):
    state = RouterState(settings)
    state.enqueue('key', options())
    _, seen = inject_paid(monkeypatch, settings)
    batch = SimpleNamespace(id='batch-1', status='failed', output_file_id=None, error_file_id=None,
                            errors=SimpleNamespace(data=[SimpleNamespace(code='invalid_json_schema')]))
    fake = SimpleNamespace(files=SimpleNamespace(create=lambda **kw: SimpleNamespace(id='file-1')),
                           batches=SimpleNamespace(create=lambda **kw: batch, retrieve=lambda id: batch))
    worker = LunaBatchWorker(settings, client=fake)
    worker.pump(); worker.pump()
    assert state.request('key')['status'] == 'failed'
    assert not seen
