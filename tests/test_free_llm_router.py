from routing_test_support import historical_batch, fallbacks
from routing_test_support import experiment
import json
import time
from types import SimpleNamespace

import httpx
import pytest
from pydantic import BaseModel

from progcons.config import Settings
from progcons.free_llm_router import (
    FreeFirstRouter,
    gemini_free_ids,
    groq_free_ids,
    zero_priced,
)
from progcons.gpt_client import OpenAIResponsesGPT, StructuredResponseError
from progcons.llm_batch import LunaBatchWorker
from progcons.llm_state import BatchFailed, BatchPending, RouterState, digest


class Answer(BaseModel):
    value: str


@pytest.fixture
def settings(tmp_path):
    return experiment(Settings(_env_file=None, openai_api_key='test', llm_routing_mode='free_first_batch',
                    llm_state_file=tmp_path / 'router.db', manager_agent_log_dir=tmp_path / 'logs',
                    openrouter_api_key='or-test', groq_api_key='g-test', gemini_api_key='gm-test',
                    groq_free_plan_confirmed=True, gemini_unbilled_project_confirmed=True,
                    llm_catalog_ttl_seconds=0))


def options():
    return {'model': 'gpt-6-sol', 'input': [{'role': 'system', 'content': 'system'},
                                         {'role': 'user', 'content': 'question'}],
            'max_output_tokens': 1000, 'text': OpenAIResponsesGPT._format(Answer), 'store': False}


def response(value='ok'):
    return {'status': 'completed', 'output_text': json.dumps({'value': value}),
            'usage': {'input_tokens': 2, 'output_tokens': 3, 'total_tokens': 5}}


def run(router):
    return router.request(schema=Answer, options=options(), deadline=time.monotonic() + 30)


def error(status, body=None, headers=None):
    r = httpx.Response(status, json=body or {}, headers=headers,
                       request=httpx.Request('POST', 'https://example.com'))
    return httpx.HTTPStatusError('provider error', request=r.request, response=r)


def test_invalid_cached_output_preserves_specific_reason_without_response_text(settings):
    router = FreeFirstRouter(settings)
    try:
        canonical = {**options(), 'model':'gpt-6-luna', 'reasoning':{'effort':'none'}}
        key = digest({'routing_version':1,'options':canonical})
        router.state.enqueue(key, canonical)
        router.state.result(key, {'status':'completed','output_text':'PRIVATE_OUTPUT_NOT_JSON'})
        with pytest.raises(StructuredResponseError, match='invalid_json'):
            run(router)
        with router.state.db() as db:
            event = db.execute("SELECT details FROM llm_events WHERE kind='saved_output_invalid'").fetchone()
        details = json.loads(event[0])
        assert details['reason'] == 'invalid_json' and details['schema'] == 'Answer'
        assert 'PRIVATE_OUTPUT' not in event[0]
        assert router.state.request(key)['status'] == 'failed'
    finally:
        router.close()


@pytest.mark.parametrize('prices,allowed', [
    ({'prompt': '0', 'completion': '0'}, True),
    ({'prompt': '0', 'completion': '.1'}, False),
    ({'prompt': '0', 'completion': '0', 'request': '.01'}, False),
    ({'prompt': '0'}, False),
    ({'prompt': 'NaN', 'completion': '0'}, False),
    ({'prompt': None, 'completion': '0'}, False),
])
def test_price_gate_checks_every_fee_dimension(prices, allowed):
    assert zero_priced({'pricing': prices}) is allowed


def test_policy_parsers_distinguish_free_input_output_from_paid():
    html = '''<h2>Free model</h2><p><code>gemini-free</code></p><h3>Standard</h3>
    <table><tr><th></th><th>Free Tier</th><th>Paid Tier</th></tr>
    <tr><td>Input price</td><td>Free of charge</td><td>$1</td></tr>
    <tr><td>Output price (including thinking tokens)</td><td>Free of charge</td><td>$2</td></tr></table>
    <h2>Paid model</h2><code>gemini-paid</code><table><tr><th></th><th>Free Tier</th></tr>
    <tr><td>Input price</td><td>Free of charge</td></tr>
    <tr><td>Output price</td><td>Not available</td></tr></table>'''
    assert gemini_free_ids(html) == {'gemini-free'}
    groq = '''Free Plan Limits<table><tr><th>MODEL ID</th><th>RPM</th><th>RPD</th>
    <th>TPM</th><th>TPD</th></tr><tr><td>free-model</td><td>30</td><td>10</td>
    <td>100</td><td>1000</td></tr></table>'''
    assert groq_free_ids(groq) == {'free-model'}
    assert not gemini_free_ids('<h2>New layout</h2>')
    assert not groq_free_ids('<h2>New layout</h2>')


def test_live_catalog_excludes_repriced_and_missing_price_models(settings):
    models = [{'id': name, 'pricing': prices, 'architecture': {'output_modalities': ['text']}}
              for name, prices in [('free:free', {'prompt': '0', 'completion': '0'}),
                                    ('repriced:free', {'prompt': '1', 'completion': '0'}),
                                    ('unknown:free', {})]]
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={'data': models}))
    router = FreeFirstRouter(settings, http=httpx.Client(transport=transport))
    assert router.catalog('openrouter') == ['free:free']
    models[0]['pricing']['completion'] = '1'
    assert router.catalog('openrouter') == []


def test_expired_catalog_is_not_used_when_refresh_fails(settings):
    router = FreeFirstRouter(settings, http=httpx.Client(transport=httpx.MockTransport(
        lambda req: httpx.Response(503))))
    router.state.set('catalog:' + router.scope('openrouter'), {'at': 0, 'models': ['old:free']})
    assert router.catalog('openrouter') == []


def test_unconfirmed_accounts_are_never_called(settings):
    settings.groq_free_plan_confirmed = False
    settings.gemini_unbilled_project_confirmed = False
    router = FreeFirstRouter(settings, http=SimpleNamespace(get=lambda *a, **k: pytest.fail('network')))
    assert router.catalog('groq') == []
    assert router.catalog('gemini') == []


def test_provider_order_and_success_cache_survive_restart(settings, monkeypatch):
    router = FreeFirstRouter(settings)
    monkeypatch.setattr(router, 'catalog', lambda p: [p + '-model'])
    calls = []
    def call(provider, *args):
        calls.append(provider)
        if provider == 'openrouter':
            raise error(429)
        if provider == 'groq':
            raise error(503)
        return response('gemini')
    monkeypatch.setattr(router, '_call', call)
    assert run(router).value == 'gemini'
    assert calls == ['openrouter', 'groq', 'gemini']
    restarted = FreeFirstRouter(settings)
    monkeypatch.setattr(restarted, 'catalog', lambda p: pytest.fail('cached result must not call'))
    assert run(restarted).value == 'gemini'


def test_openrouter_global_429_stops_its_other_models(settings, monkeypatch):
    router = FreeFirstRouter(settings)
    monkeypatch.setattr(router, 'catalog', lambda p: ['a:free', 'b:free'] if p == 'openrouter' else [])
    calls = []
    def call(provider, model, *args):
        calls.append(model)
        raise error(429, headers={'x-ratelimit-remaining': '0',
                                 'x-ratelimit-reset': str(time.time() + 600)})
    monkeypatch.setattr(router, '_call', call)
    with pytest.raises(BatchPending):
        run(router)
    assert calls == ['a:free']
    assert router.state.get('cool:' + router.scope('openrouter')) > time.time() + 500


def test_auth_failure_disables_provider_and_moves_on(settings, monkeypatch):
    router = FreeFirstRouter(settings)
    monkeypatch.setattr(router, 'catalog', lambda p: ['a', 'b'] if p == 'groq' else [])
    calls = []
    def call(*args):
        calls.append(args[1])
        raise error(401)
    monkeypatch.setattr(router, '_call', call)
    with pytest.raises(BatchPending):
        run(router)
    assert calls == ['a']


def test_schema_failure_moves_to_next_provider(settings, monkeypatch):
    router = FreeFirstRouter(settings)
    monkeypatch.setattr(router, 'catalog', lambda p: [p])
    monkeypatch.setattr(router, '_call', lambda p, *args: response(7) if p == 'openrouter' else response())
    assert run(router).value == 'ok'


def test_refusal_excludes_model_and_moves_to_next_provider(settings, monkeypatch):
    router = FreeFirstRouter(settings)
    monkeypatch.setattr(router, 'catalog', lambda p: [p])
    def refused(*args):
        raise StructuredResponseError('refusal', {})
    monkeypatch.setattr(router, '_call', refused)
    with pytest.raises(BatchPending):
        run(router)
    assert len(router.state.summary()['excluded_models']) == 3
    assert router.state.summary()['requests'] == {'queued': 1}


def test_openrouter_sends_zero_price_cap_and_no_paid_tools(settings):
    seen = []
    def handle(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={'choices': [{'finish_reason': 'stop',
            'message': {'content': '{"value":"ok"}'}}]})
    router = FreeFirstRouter(settings, http=httpx.Client(transport=httpx.MockTransport(handle)))
    router._call('openrouter', 'foo:free', options(), 1)
    assert seen[0]['provider']['max_price'] == {'prompt': 0, 'completion': 0}
    assert 'tools' not in seen[0]


def test_all_unavailable_enqueue_once_and_never_use_online_luna(settings, monkeypatch):
    client = OpenAIResponsesGPT('test', settings=settings)
    monkeypatch.setattr(FreeFirstRouter, 'catalog', lambda *args: [])
    monkeypatch.setattr(client.client.responses, 'create', lambda **kw: pytest.fail('online paid call'))
    for _ in range(2):
        with pytest.raises(BatchPending):
            client.parse(model='gpt-6-sol', system_prompt='s', user_input='u', schema=Answer)
    state = RouterState(settings)
    assert state.summary()['requests'] == {'queued': 1}
    with state.db() as db:
        opts = json.loads(db.execute('SELECT options FROM llm_requests').fetchone()[0])
    assert opts['model'] == 'gpt-6-luna' and opts['reasoning'] == {'effort': 'none'}


class FakeBatchClient:
    def __init__(self):
        self.creates = []
        self.uploads = []
        self.body = []
        self.batch = SimpleNamespace(id='batch-1', status='in_progress', metadata={},
                                     output_file_id=None, error_file_id=None)
        self.files = SimpleNamespace(create=self.upload, content=lambda id: SimpleNamespace(
            text='\n'.join(json.dumps(r) for r in self.body)))
        self.batches = SimpleNamespace(create=self.create, retrieve=lambda id: self.batch,
                                      list=lambda **kw: SimpleNamespace(data=[self.batch]))
    def upload(self, **kwargs):
        self.uploads.append(kwargs)
        return SimpleNamespace(id='file-1')
    def create(self, **kwargs):
        self.creates.append(kwargs)
        self.batch.metadata = kwargs['metadata']
        return self.batch


def queue_request(settings, monkeypatch):
    router = FreeFirstRouter(settings)
    monkeypatch.setattr(router, 'catalog', lambda p: [])
    with pytest.raises(BatchPending) as caught:
        run(router)
    return caught.value.key


def test_historical_batch_restart_harvest_and_consume_without_rebilling(settings, monkeypatch):
    key = queue_request(settings, monkeypatch)
    fake = FakeBatchClient()
    worker = LunaBatchWorker(settings, client=fake)
    assert historical_batch(worker) == 1
    uploaded = json.loads(fake.uploads[0]['file'][1])
    assert uploaded['custom_id'] == key
    assert uploaded['url'] == '/v1/responses'
    assert fake.creates[0]['completion_window'] == '24h'
    assert fake.creates[0]['endpoint'] == '/v1/responses'
    restarted = LunaBatchWorker(settings, client=fake)
    with restarted.state.db() as db:
        db.execute('UPDATE llm_batches SET updated=0')
    fake.batch.status = 'completed'
    fake.batch.output_file_id = 'output-1'
    fake.body = [{'custom_id': key, 'response': {'status_code': 200, 'body': response('batch')}}]
    assert restarted.pump()['completed'] == 1
    assert len(fake.creates) == 1
    assert run(FreeFirstRouter(settings)).value == 'batch'


def test_expired_batch_keeps_completed_rows_and_marks_missing_failed(settings):
    worker = LunaBatchWorker(settings, client=FakeBatchClient())
    worker.state.enqueue('done', {**options(), 'model': 'gpt-6-luna'})
    worker.state.enqueue('missing', {**options(), 'model': 'gpt-6-luna'})
    historical_batch(worker)
    settings.openai_api_key = None
    with worker.state.db() as db:
        db.execute('UPDATE llm_batches SET updated=0')
    fake = worker.client
    fake.batch.status = 'expired'
    fake.batch.output_file_id = 'partial'
    fake.body = [{'custom_id': 'done', 'response': {'status_code': 200, 'body': response()}}]
    report = worker.pump(include_paid_backup=False)
    assert report == {'submitted': 0, 'completed': 1, 'failed': 1, 'errors': []}
    assert worker.state.request('done')['status'] == 'completed'
    assert worker.state.request('missing')['status'] == 'failed'


def test_historical_ambiguous_submission_reconciles_without_duplicate(settings, monkeypatch):
    queue_request(settings, monkeypatch)
    fake = FakeBatchClient()
    def timeout_after_remote_create(**kwargs):
        fake.create(**kwargs)
        raise TimeoutError('connection lost after acceptance')
    fake.batches.create = timeout_after_remote_create
    worker = LunaBatchWorker(settings, client=fake)
    historical_batch(worker)
    assert worker.state.summary()['batches'][0]['status'] == 'submission_unknown'
    with worker.state.db() as db:
        db.execute('UPDATE llm_batches SET updated=0')
    worker.pump()
    assert worker.state.summary()['batches'][0]['batch_id'] == 'batch-1'
    assert len(fake.creates) == 1


def test_persistent_model_rotation_and_shared_pacing(settings):
    first, second = RouterState(settings), RouterState(settings)
    assert first.rotate('r', ['a', 'b']) == ['a', 'b']
    assert second.rotate('r', ['a', 'b']) == ['b', 'a']
    assert first.reserve('provider', 'a', 30)
    assert not second.reserve('provider', 'b', 30)


def test_actual_policy_layouts_support_split_headers_and_wrapped_headings():
    groq = '''<table><tr><th>Free Plan Limits Developer Plan Limits</th></tr>
    <tr><th>MODEL ID</th><th>RPM</th><th>RPD</th><th>TPM</th><th>TPD</th></tr></table>
    <table><tr><td>free-model</td><td>30</td><td>1000</td><td>8000</td><td>200000</td></tr></table>'''
    assert groq_free_ids(groq) == {'free-model'}
    gemini = '''<div><h2>Free model</h2><em><code>gemini-free</code></em></div>
    <div><h3>Standard</h3><table><tr><th></th><th>Free Tier</th></tr>
    <tr><td>Input price</td><td>Free of charge</td></tr>
    <tr><td>Output price</td><td>Free of charge</td></tr></table></div>
    <div><h2>Paid model</h2><em><code>gemini-paid</code></em></div>
    <table><tr><th></th><th>Free Tier</th></tr>
    <tr><td>Input price</td><td>Not available</td></tr></table>'''
    assert gemini_free_ids(gemini) == {'gemini-free'}


def test_model_error_rotates_within_provider(settings, monkeypatch):
    router = FreeFirstRouter(settings)
    monkeypatch.setattr(router, 'catalog', lambda p: ['old', 'new'] if p == 'groq' else [])
    monkeypatch.setattr(router.state, 'reserve', lambda *args: True)
    calls = []
    def call(provider, model, *args):
        calls.append(model)
        if model == 'old':
            raise error(404)
        return response()
    monkeypatch.setattr(router, '_call', call)
    assert run(router).value == 'ok'
    assert calls == ['old', 'new']





def test_queued_sources_expire_without_being_submitted(settings, monkeypatch):
    key = queue_request(settings, monkeypatch)
    fake = FakeBatchClient()
    worker = LunaBatchWorker(settings, client=fake)
    with worker.state.db() as db:
        db.execute('UPDATE llm_requests SET created=0')
    assert worker.pump()['submitted'] == 0
    assert worker.state.request(key)['error'] == 'queued_input_expired'
    assert worker.state.request(key)['options'] is None


def test_production_default_uses_free_first_batch():
    assert Settings.model_fields['llm_routing_mode'].default == 'free_first_batch'


def test_provider_http_policy_rejection_excludes_each_refusing_model(settings, monkeypatch):
    router = FreeFirstRouter(settings)
    monkeypatch.setattr(router, 'catalog', lambda p: [p])
    calls = []
    def call(provider, *args):
        calls.append(provider)
        raise error(400, {'error': {'code': 'content_policy_violation'}})
    monkeypatch.setattr(router, '_call', call)
    with pytest.raises(BatchPending):
        run(router)
    assert calls == ['openrouter', 'groq', 'gemini']
    assert len(router.state.summary()['excluded_models']) == 3


def test_identical_concurrent_requests_share_a_lease(settings):
    first, second = RouterState(settings), RouterState(settings)
    assert first.claim_free('same', options(), 60) is None
    observed = second.claim_free('same', options(), 60)
    assert observed['status'] == 'free_running'
    second.enqueue('same', options())
    assert first.request('same')['status'] == 'queued'


def test_crashed_free_caller_retries_free_before_any_paid_submission(settings):
    state = RouterState(settings)
    state.claim_free('crashed', {**options(), 'model': 'gpt-6-luna'}, -1)
    worker = LunaBatchWorker(settings, client=FakeBatchClient())
    assert worker.pump()['submitted'] == 0
    assert state.request('crashed')['status'] == 'free_retry'
    assert state.claim_free('crashed', {**options(), 'model': 'gpt-6-luna'}, 60) is None
