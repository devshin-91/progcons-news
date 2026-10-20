import json
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest
from openai import APITimeoutError, OpenAI
from pydantic import BaseModel

from progcons.analysis_schemas import CommentBatchAnalysisOutput
from progcons.config import Settings
from progcons.gpt_client import OpenAIResponsesGPT, StructuredResponseError
from progcons.runtime_logs import runtime_logging


class ExampleResult(BaseModel):
    value: str


def _response(text='', *, status='completed', reason=None, refusal=False):
    return {
        'id': 'resp_synthetic', 'object': 'response', 'created_at': 1,
        'model': 'gpt-6-luna', 'status': status, 'error': None,
        'incomplete_details': {'reason': reason} if reason else None,
        'output': [{'type': 'message', 'id': 'msg_synthetic', 'role': 'assistant',
                    'status': status, 'phase': 'final_answer', 'content':
                    [{'type': 'refusal', 'refusal': 'Private refusal text'}] if refusal else
                    [{'type': 'output_text', 'text': text, 'annotations': []}]}],
        'usage': {'input_tokens': 500, 'output_tokens': 12000, 'total_tokens': 12500,
                  'output_tokens_details': {'reasoning_tokens': 11000}},
        'parallel_tool_calls': False, 'tools': [],
    }


def _install(monkeypatch, handler):
    calls = []

    def transport(request):
        body = json.loads(request.content)
        calls.append(body)
        value = handler(body, len(calls))
        return value if isinstance(value, httpx.Response) else httpx.Response(200, json=value)

    monkeypatch.setattr('openai.OpenAI', lambda **kwargs: OpenAI(**kwargs,
        http_client=httpx.Client(transport=httpx.MockTransport(transport))))
    return calls


def test_completed_final_json_is_read_with_actual_sdk_and_strict_schema(monkeypatch):
    def output(body, number):
        response = _response('{"value":"ok"}')
        response['output'].insert(0, {'id':'msg_note','type':'message','role':'assistant',
            'status':'completed','phase':'commentary',
            'content':[{'type':'output_text','text':'Unstructured commentary','annotations':[]}]})
        return response
    calls = _install(monkeypatch, output)
    client = OpenAIResponsesGPT('sk-synthetic-key')
    try:
        assert client.parse(model='gpt-6-luna', system_prompt='s', user_input='i', schema=ExampleResult).value == 'ok'
    finally:
        client.client.close()
    assert len(calls) == 1
    form = calls[0]['text']['format']
    assert form['type'] == 'json_schema' and form['strict']
    assert form['schema']['additionalProperties'] is False
    assert form['schema']['required'] == ['value']
    assert calls[0]['store'] is False


def test_search_bounds_tool_calls_and_context_with_actual_sdk(monkeypatch):
    calls = _install(monkeypatch, lambda *_: _response('{"value":"hint"}'))
    client = OpenAIResponsesGPT('sk-synthetic-key')
    try:
        assert client.search(model='gpt-6-sol', system_prompt='s', user_input='i', schema=ExampleResult).value == 'hint'
    finally:
        client.client.close()
    assert len(calls) == 1
    assert calls[0]['tools'] == [{'type': 'web_search', 'search_context_size': 'low'}]
    assert calls[0]['max_tool_calls'] == 2
    assert calls[0]['max_output_tokens'] == 12000
    assert calls[0]['store'] is False


@pytest.mark.parametrize(('status','reason','refusal','expected'), [
    ('completed',None,True,'refusal'), ('incomplete','content_filter',False,'content_filter'),
    ('failed',None,False,'failed'),
])
def test_non_complete_and_refused_response_is_never_accepted_or_retried(monkeypatch, status, reason, refusal, expected):
    calls = _install(monkeypatch, lambda *_: _response('{"value":"looks valid"}',
        status=status, reason=reason, refusal=refusal))
    client = OpenAIResponsesGPT('sk-synthetic-key')
    try:
        with pytest.raises(StructuredResponseError) as caught:
            client.parse(model='gpt-6-luna', system_prompt='s', user_input='Private input', schema=ExampleResult)
    finally:
        client.client.close()
    assert caught.value.reason == expected and len(calls) == 1
    assert 'Private' not in str(caught.value)
    assert caught.value.diagnostics['response_id'] == 'resp_synthetic'


def test_truncated_response_is_not_parsed_and_compact_retry_is_logged_safely(tmp_path, monkeypatch):
    calls = _install(monkeypatch, lambda body, number: _response('{"value":"ok"}',
        status='incomplete' if number == 1 else 'completed',
        reason='max_output_tokens' if number == 1 else None))
    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path)
    client = OpenAIResponsesGPT('sk-synthetic-key')
    with runtime_logging(settings, 'agent', category='international', cycle_id=7) as output:
        try:
            result = client.parse(model='gpt-6-luna', system_prompt='s', user_input='Private raw article', schema=ExampleResult)
        finally:
            client.client.close()
    events = [json.loads(line) for line in output.path.read_text(encoding='utf-8').splitlines()]
    assert result.value == 'ok' and len(calls) == 2
    assert calls[1]['max_output_tokens'] == calls[0]['max_output_tokens'] == 12000
    failure = next(e for e in events if e['event'] == 'api_error')
    assert failure['reason'] == 'max_output_tokens' and failure['schema'] == 'ExampleResult'
    assert failure['usage']['reasoning'] == 11000
    assert any(e['event'] == 'api_response' for e in events)
    assert 'Private raw article' not in output.path.read_text(encoding='utf-8')


def test_invalid_schema_diagnostics_do_not_copy_provider_text(monkeypatch):
    calls = _install(monkeypatch, lambda *_: _response('{"value":{"private":"raw comment"}}'))
    client = OpenAIResponsesGPT('sk-synthetic-key')
    try:
        with pytest.raises(StructuredResponseError) as caught:
            client.parse(model='gpt-6-luna', system_prompt='s', user_input='i', schema=ExampleResult)
    finally:
        client.client.close()
    assert caught.value.reason == 'invalid_json' and len(calls) == 2
    assert caught.value.diagnostics['validation'] == [{'path':['value'],'type':'string_type'}]
    assert 'raw comment' not in str(caught.value) and 'private' not in str(caught.value)


def _comment_output(items):
    return {'results':[{'comment_id':item['comment_id'], 'issue_relevance':.8,
        'orientation':'neutral','confidence':.8,'target':'자체 작성 사건',
        'stance':'concern','theme':'영향','keywords':[]} for item in items]}


def test_thirty_comments_are_proactively_split_with_shared_context_and_complete_ids(monkeypatch):
    def output(body, number):
        payload = json.loads(body['input'][1]['content'])
        return _response(json.dumps(_comment_output(payload['comments']), ensure_ascii=False))
    calls = _install(monkeypatch, output)
    payload = {'topic':{'id':123}, 'comments':[{'comment_id':i, 'body':'자체 작성 의견'} for i in range(30)]}
    client = OpenAIResponsesGPT('sk-synthetic-key')
    try:
        result = client.parse(model='gpt-6-luna',system_prompt='s',user_input=json.dumps(payload),schema=CommentBatchAnalysisOutput)
    finally:
        client.client.close()
    assert len(calls) == 3
    assert [len(json.loads(c['input'][1]['content'])['comments']) for c in calls] == [10,10,10]
    assert [r.comment_id for r in result.results] == list(range(30))
    assert all(json.loads(c['input'][1]['content'])['topic']['id'] == 123 for c in calls)
    assert all(c['reasoning']['effort'] == 'none' and c['max_output_tokens'] == 6000 for c in calls)


def test_eof_is_distinguished_without_logging_the_partial_json(monkeypatch):
    calls = _install(monkeypatch, lambda *_: _response('{"value":"private unfinished'))
    client = OpenAIResponsesGPT('sk-synthetic-key')
    try:
        with pytest.raises(StructuredResponseError) as caught:
            client.parse(model='gpt-6-luna',system_prompt='s',user_input='i',schema=ExampleResult)
    finally:
        client.client.close()
    assert len(calls) == 2 and caught.value.diagnostics['json_truncated']
    assert 'private unfinished' not in str(caught.value)


@pytest.mark.parametrize('failure', ['max_output_tokens','timeout'])
def test_large_comment_batch_splits_once_without_losing_ids(monkeypatch, failure):
    def output(body, number):
        if number == 1:
            if failure == 'timeout':
                raise httpx.ReadTimeout('synthetic timeout')
            return _response('', status='incomplete', reason=failure)
        items = json.loads(body['input'][1]['content'])['comments']
        return _response(json.dumps(_comment_output(items), ensure_ascii=False))
    calls = _install(monkeypatch, output)
    payload = {'topic':{'id':123}, 'comments':[{'comment_id':i,'body':'자체 작성 댓글'} for i in range(30)]}
    client = OpenAIResponsesGPT('sk-synthetic-key')
    client.comment_request_batch_size = 30  # Exercise fallback after a provider interruption.
    try:
        result = client.parse(model='gpt-6-luna', system_prompt='s',
            user_input=json.dumps(payload), schema=CommentBatchAnalysisOutput)
    finally:
        client.client.close()
    assert [item.comment_id for item in result.results] == list(range(30))
    assert len(calls) == 3
    assert [len(json.loads(body['input'][1]['content'])['comments']) for body in calls] == [30,15,15]
    assert all(json.loads(body['input'][1]['content'])['topic']['id'] == 123 for body in calls)


def test_split_cannot_accept_duplicate_or_foreign_comment_ids(monkeypatch):
    def output(body, number):
        if number == 1:
            return _response('', status='incomplete', reason='max_output_tokens')
        return _response(json.dumps(_comment_output([{'comment_id':99}])))
    calls = _install(monkeypatch, output)
    client = OpenAIResponsesGPT('sk-synthetic-key')
    try:
        with pytest.raises(StructuredResponseError) as caught:
            client.parse(model='gpt-6-luna', system_prompt='s',
                user_input=json.dumps({'comments':[{'comment_id':1},{'comment_id':2}]}), schema=CommentBatchAnalysisOutput)
    finally:
        client.client.close()
    assert len(calls) == 3 and caught.value.reason == 'comment_id_mismatch'


def test_split_shares_original_deadline_and_does_not_start_late_request(monkeypatch):
    from progcons import gpt_client
    clock = SimpleNamespace(now=100.)
    calls = []
    def create(**options):
        calls.append(options)
        clock.now += 4 if len(calls) == 1 else 2
        return _response('', status='incomplete', reason='max_output_tokens') if len(calls) == 1 else _response(
            json.dumps(_comment_output([{'comment_id':1}])))
    monkeypatch.setattr('openai.OpenAI',lambda **kwargs:SimpleNamespace(responses=SimpleNamespace(create=create)))
    monkeypatch.setattr(gpt_client,'time',SimpleNamespace(monotonic=lambda:clock.now,sleep=lambda _:None))
    client = OpenAIResponsesGPT('sk-synthetic-key')
    client.wait_seconds = 5
    with pytest.raises(StructuredResponseError) as caught:
        client.parse(model='gpt-6-luna',system_prompt='s',user_input='{"comments":[{"comment_id":1},{"comment_id":2}]}',schema=CommentBatchAnalysisOutput)
    assert len(calls) == 2 and calls[1]['timeout'] == 1
    assert caught.value.reason == 'request_budget_exceeded'


def test_queue_timeout_is_distinct_from_http_timeout_and_has_no_api_call(monkeypatch):
    calls = _install(monkeypatch, lambda *_: _response('{"value":"ok"}'))
    @contextmanager
    def blocked(*args, **kwargs):
        raise TimeoutError('shared queue exhausted')
        yield
    client = OpenAIResponsesGPT('sk-synthetic-key')
    client.limiter = SimpleNamespace(admission=blocked)
    try:
        with pytest.raises(StructuredResponseError) as caught:
            client.parse(model='gpt-6-luna',system_prompt='s',user_input='i',schema=ExampleResult)
    finally:
        client.client.close()
    assert calls == [] and caught.value.reason == 'queue_budget_exceeded'
    assert caught.value.diagnostics['call_seconds'] == 0


def test_timeout_is_retried_with_bounded_count_for_non_batch(monkeypatch):
    calls = _install(monkeypatch, lambda *_: (_ for _ in ()).throw(httpx.ReadTimeout('synthetic timeout')))
    monkeypatch.setattr('progcons.gpt_client.time.sleep',lambda _:None)
    client = OpenAIResponsesGPT('sk-synthetic-key')
    try:
        with pytest.raises(APITimeoutError) as caught:
            client.parse(model='gpt-6-luna',system_prompt='s',user_input='i',schema=ExampleResult)
    finally:
        client.client.close()
    assert len(calls) == 3 and caught.value.diagnostics['reason'] == 'APITimeoutError'


def test_second_split_part_can_truncate_and_split_without_losing_first_part(monkeypatch):
    def output(body, number):
        items = json.loads(body['input'][1]['content'])['comments']
        if number == 2:
            return _response('private partial JSON', status='incomplete', reason='max_output_tokens')
        return _response(json.dumps(_comment_output(items)))
    calls = _install(monkeypatch, output)
    client = OpenAIResponsesGPT('sk-synthetic-key')
    payload = {'article_context': {'facts': ['context']}, 'comments': [{'comment_id': i} for i in range(30)]}
    try:
        result = client.parse(model='gpt-6-luna',system_prompt='s',user_input=json.dumps(payload),schema=CommentBatchAnalysisOutput)
    finally:
        client.client.close()
    assert [len(json.loads(c['input'][1]['content'])['comments']) for c in calls] == [10,10,5,5,10]
    assert [r.comment_id for r in result.results] == list(range(30))
    assert all(json.loads(c['input'][1]['content'])['article_context'] == payload['article_context'] for c in calls)
    assert [c['max_output_tokens'] for c in calls] == [6000,6000,3500,3500,6000]


def test_each_comment_subrequest_has_its_own_transport_retry_allowance(monkeypatch):
    from progcons import gpt_client
    def output(body, number):
        if number in {1, 3}:
            import httpx
            return httpx.Response(503, json={'error': {'message': 'temporary', 'type': 'server_error'}})
        return _response(json.dumps(_comment_output(json.loads(body['input'][1]['content'])['comments'])))
    calls = _install(monkeypatch, output)
    monkeypatch.setattr(gpt_client.time, 'sleep', lambda _: None)
    client = OpenAIResponsesGPT('sk-synthetic-key')
    try:
        result = client.parse(model='gpt-6-luna',system_prompt='s',user_input=json.dumps(
            {'comments': [{'comment_id':i} for i in range(30)]}),schema=CommentBatchAnalysisOutput)
    finally:
        client.client.close()
    assert len(calls) == 5 and len(result.results) == 30


def test_request_string_bounds_keep_old_comment_cache_readable(monkeypatch):
    calls = _install(monkeypatch, lambda body, _: _response(json.dumps(
        _comment_output(json.loads(body['input'][1]['content'])['comments']))))
    client = OpenAIResponsesGPT('sk-synthetic-key')
    try:
        client.parse(model='gpt-6-luna', system_prompt='s',
            user_input='{"comments":[{"comment_id":1}]}', schema=CommentBatchAnalysisOutput)
    finally:
        client.client.close()
    shape = calls[0]['text']['format']['schema']
    item = shape['$defs'][shape['properties']['results']['items']['$ref'].split('/')[-1]]
    assert item['properties']['target']['maxLength'] == 48
    assert item['properties']['theme']['maxLength'] == 48
    assert item['properties']['keywords']['items']['maxLength'] == 32
    assert calls[0]['max_output_tokens'] == 1500
    old = _comment_output([{'comment_id': 1}])
    old['results'][0]['target'] = '옛 결과' * 100
    assert len(CommentBatchAnalysisOutput.model_validate(old).results[0].target) > 48


def test_real_sdk_response_headers_update_shared_server_limits(monkeypatch, tmp_path):
    calls = _install(monkeypatch, lambda *_: httpx.Response(200, json=_response('{"value":"ok"}'), headers={
        'x-ratelimit-limit-tokens':'50000', 'x-ratelimit-remaining-tokens':'20000',
        'x-ratelimit-reset-tokens':'2s', 'x-ratelimit-limit-project-tokens':'45000',
        'x-ratelimit-remaining-project-tokens':'18000', 'x-ratelimit-reset-project-tokens':'2s'}))
    client = OpenAIResponsesGPT('sk-synthetic-key', settings=Settings(_env_file=None, manager_agent_log_dir=tmp_path))
    try:
        result = client.parse(model='gpt-6-luna', system_prompt='s', user_input='i', schema=ExampleResult)
        assert result.value == 'ok' and len(calls) == 1
        state = client.limiter.snapshot()
        assert state['provider']['gpt-6-luna']['limit_tokens'] == 50000
        assert state['provider']['__project__']['tokens']['remaining'] == 18000
    finally:
        client.client.close()


def test_comment_request_too_large_for_tpm_splits_before_http(monkeypatch):
    from progcons.api_limits import APITokenBudgetError
    calls = _install(monkeypatch, lambda body, _: _response(json.dumps(
        _comment_output(json.loads(body['input'][1]['content'])['comments']))))
    @contextmanager
    def admit(model, estimate, **kwargs):
        if estimate > 11000:
            raise APITokenBudgetError('test cap')
        yield [None]
    client = OpenAIResponsesGPT('sk-synthetic-key')
    client.comment_request_batch_size = 30
    client.limiter = SimpleNamespace(admission=admit, observe_headers=lambda *a, **k: {})
    try:
        output = client.parse(model='gpt-6-luna', system_prompt='s', user_input=json.dumps(
            {'comments':[{'comment_id':i} for i in range(30)]}), schema=CommentBatchAnalysisOutput)
    finally:
        client.client.close()
    assert len(calls) == 2 and len(output.results) == 30
    assert [call['max_output_tokens'] for call in calls] == [8500, 8500]


def test_article_output_retry_expands_cap_and_recalculates_reservation(monkeypatch):
    from progcons.analysis_schemas import ArticleAnalysisOutput
    output = {'one_line':{'statement':'사실','evidence_ids':['P001']}, 'key_facts':[],
        'why_it_matters':[], 'claims':[], 'numbers':[], 'entities':[], 'uncertainties':[]}
    calls = _install(monkeypatch, lambda _body, n: _response('', status='incomplete', reason='max_output_tokens')
        if n == 1 else _response(json.dumps(output)))
    estimates = []
    @contextmanager
    def admit(model, estimate, **kwargs):
        estimates.append(estimate)
        yield [None]
    client = OpenAIResponsesGPT('sk-synthetic-key')
    client.limiter = SimpleNamespace(admission=admit, observe_headers=lambda *a, **k:{})
    try:
        result = client.parse(model='gpt-6-luna',system_prompt='s',user_input='i',schema=ArticleAnalysisOutput)
    finally:
        client.client.close()
    assert result.one_line.statement == '사실'
    assert [c['max_output_tokens'] for c in calls] == [4000, 12000]
    assert estimates[1] > estimates[0] + 8000  # Includes retry instructions as well as the enlarged output cap.
