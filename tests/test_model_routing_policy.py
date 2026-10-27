import json
import time
from unittest.mock import Mock

import httpx
import pytest
from routing_comment_fixtures import options, response

from progcons import model_routing_policy as policy
from progcons.analysis_schemas import CommentBatchAnalysisOutput
from progcons.config import Settings
from progcons.free_llm_router import FreeFirstRouter
from progcons.llm_state import BatchPending, RouterState
from progcons.paid_llm_backup import PaidBackupWorker, configured

REAL_SEND = httpx.Client.send


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(httpx.Client,'send',lambda *a,**k:pytest.fail('unexpected network'))
    settings = Settings(_env_file=None,openai_api_key='luna-test-secret',anthropic_api_key='claude-test-secret',
        gemini_paid_api_key='gemini-test-secret',llm_state_file=tmp_path/'router.db',
        database_url=f'sqlite:///{tmp_path}/app.db',manager_agent_log_dir=tmp_path/'logs',
        analysis_dispatch_cutoff_enabled=False,llm_completion_first_enabled=False,
        llm_latency_policy_enabled=False,llm_free_max_attempts=1,llm_qualified_free_only=False)
    state = RouterState(settings)
    return settings,state


def route(env, monkeypatch, *, catalog=None, reply=None):
    settings,_state = env
    router = FreeFirstRouter(settings)
    seen = []
    def models(provider):
        seen.append(provider)
        return (catalog or {}).get(provider,[])
    monkeypatch.setattr(router,'catalog',models)
    monkeypatch.setattr(router,'_call',lambda *a:reply or response([100]))
    return router,seen


def run_request(router):
    return router.request(schema=CommentBatchAnalysisOutput,options=options([100]),deadline=time.monotonic()+60)


def paid(env, monkeypatch, *, fail=None):
    settings,_state = env
    worker = PaidBackupWorker(settings)
    calls = []
    monkeypatch.setattr(worker,'_preflight',lambda *a:None)
    def generate(provider,model,opts,timeout):
        calls.append(provider)
        if fail and provider in fail:
            raise fail[provider]
        return response([100])
    monkeypatch.setattr(worker,'_call',generate)
    return worker,calls


def unavailable(code=503):
    req = httpx.Request('POST','https://example.invalid')
    return httpx.HTTPStatusError('unavailable',request=req,response=httpx.Response(code,request=req))


def queue(state):
    state.enqueue('key',options([100]));state.backup('key','test')


def test_absent_policy_defaults_to_luna_only_and_never_free(env,monkeypatch):
    settings,state = env
    settings.llm_openai_direct_enabled = False
    assert policy.providers(settings) == ('openai_direct',)
    router,seen = route(env,monkeypatch,catalog={'openrouter':['free-model']})
    with pytest.raises(BatchPending) as wait:
        run_request(router)
    assert seen == []
    assert state.request(wait.value.key)['status'] == 'backup_queued'
    router.close()


@pytest.mark.parametrize('mode,free',[('operations',False),('experiment',False)])
def test_no_free_opt_in_skips_catalogs_and_latency_budget(env,monkeypatch,mode,free):
    settings,state = env
    policy.change(settings,mode=mode,free_enabled=free,apply=True)
    router,seen = route(env,monkeypatch)
    from progcons import latency_policy
    monkeypatch.setattr(latency_policy,'prepare',lambda *a:pytest.fail('free latency used'))
    with pytest.raises(BatchPending):run_request(router)
    assert seen == []
    with state.db() as db:
        assert db.execute("SELECT count(*) FROM llm_events WHERE kind='free_started'").fetchone()[0] == 0
    router.close()


def test_free_option_in_operations_is_rejected_before_any_write(env):
    settings,state = env
    with pytest.raises(ValueError):policy.change(settings,mode='operations',free_enabled=True,apply=True)
    assert state.get(policy.KEY) is None


def test_experiment_free_option_actually_uses_free_provider(env,monkeypatch):
    settings,state = env
    settings.openrouter_api_key = 'free-secret'
    policy.change(settings,mode='experiment',free_enabled=True,apply=True)
    router,seen = route(env,monkeypatch,catalog={'openrouter':['test:free']})
    result = run_request(router)
    assert len(result.results) == 1 and seen == ['openrouter']
    with state.db() as db:
        assert db.execute('SELECT count(*) FROM llm_paid_attempts').fetchone()[0] == 0
    audit = [json.loads(x) for x in (settings.manager_agent_log_dir/'api_usage/operations.jsonl').read_text().splitlines()]
    assert audit[-1]['billing_mode'] == 'free'
    router.close()


def test_experiment_free_exhaustion_queues_direct_luna_not_remote_batch(env,monkeypatch):
    settings,state = env
    policy.change(settings,mode='experiment',free_enabled=True,apply=True)
    router,seen = route(env,monkeypatch)
    with pytest.raises(BatchPending) as wait:run_request(router)
    assert seen == ['openrouter','groq','gemini']
    from progcons.llm_batch import LunaBatchWorker
    client = Mock()
    worker = LunaBatchWorker(settings,client=client)
    worker.pump(include_paid_backup=False)
    assert state.request(wait.value.key)['status'] == 'backup_queued'
    client.files.create.assert_not_called();client.batches.create.assert_not_called()
    router.close();worker.close()


@pytest.mark.parametrize('fallbacks,expected',[
    ([],['openai_direct']),(['anthropic'],['openai_direct','anthropic']),
    (['gemini_paid'],['openai_direct','gemini_paid']),
    (['anthropic','gemini_paid'],['openai_direct','anthropic','gemini_paid'])])
def test_fallbacks_are_independent_and_ordered(env,monkeypatch,fallbacks,expected):
    settings,state = env
    policy.change(settings,mode='operations',paid_fallbacks=fallbacks,apply=True);queue(state)
    worker,calls = paid(env,monkeypatch,fail={'openai_direct':unavailable(),'anthropic':unavailable()})
    worker.pump()
    assert calls == expected
    worker.close()


def test_luna_success_never_calls_enabled_fallbacks(env,monkeypatch):
    settings,state = env
    policy.change(settings,mode='operations',paid_fallbacks=policy.FALLBACKS,apply=True);queue(state)
    worker,calls = paid(env,monkeypatch)
    assert worker.pump()['completed'] == 1 and calls == ['openai_direct']
    worker.close()


def test_legacy_backup_flag_does_not_disable_primary_luna(env,monkeypatch):
    settings,state = env
    settings.llm_paid_backup_enabled = False
    settings.llm_openai_direct_enabled = False
    assert configured(settings)
    queue(state);worker,calls = paid(env,monkeypatch)
    assert worker.pump()['completed'] == 1 and calls == ['openai_direct']
    worker.close()


def test_disabled_providers_are_not_configured_merely_because_keys_exist(env):
    settings,_state = env;settings.openai_api_key = ''
    assert not configured(settings)
    policy.change(settings,mode='operations',paid_fallbacks=['gemini_paid'],apply=True)
    assert configured(settings)


@pytest.mark.parametrize('error',[httpx.ReadTimeout('unknown'),httpx.WriteTimeout('unknown')])
def test_unknown_never_falls_back_or_reissues_across_mode_change(env,monkeypatch,error):
    settings,state = env
    policy.change(settings,mode='operations',paid_fallbacks=policy.FALLBACKS,apply=True);queue(state)
    worker,calls = paid(env,monkeypatch,fail={'openai_direct':error})
    assert worker.pump()['unknown'] == 1
    policy.change(settings,mode='experiment',free_enabled=True,paid_fallbacks=policy.FALLBACKS,apply=True)
    worker.pump()
    assert calls == ['openai_direct'] and state.request('key')['status'] == 'backup_unknown'
    worker.close()


def test_excluded_luna_is_visible_without_erasing_exclusion(env,monkeypatch):
    settings,state = env
    policy.change(settings,mode='operations',paid_fallbacks=['anthropic'],apply=True)
    state.exclude_model('openai','gpt-6-luna','policy_blocked');queue(state)
    worker,calls = paid(env,monkeypatch)
    assert worker.pump()['completed'] == 1 and calls == ['anthropic']
    assert policy.status(settings)['providers'][0]['reason'] == 'model_excluded'
    records = [json.loads(x) for x in (settings.manager_agent_log_dir/'analysis-live.log').read_text().splitlines()]
    assert any(x['event']=='paid_provider_skipped' and x['provider']=='openai_direct' and x['reason']=='model_excluded' for x in records)
    assert state.model_excluded('openai','gpt-6-luna')
    worker.close()


def test_status_is_read_only_and_contains_no_credentials(env):
    settings,_state = env
    before = settings.llm_state_file.read_bytes()
    result = json.dumps(policy.status(settings))
    assert settings.llm_state_file.read_bytes() == before
    assert all(secret not in result for secret in ['luna-test-secret','claude-test-secret','gemini-test-secret'])


@pytest.mark.parametrize('old_mode,fallbacks',[
    ('paid_only',list(policy.FALLBACKS)),('free_first',list(policy.FALLBACKS)),('luna_only',[])])
def test_upgrade_v48_installs_operations_without_free_and_preserves_fallbacks(env,old_mode,fallbacks):
    settings,state = env
    state.set(policy.KEY,{'version':48,'mode':old_mode,'cycle_limit':None,'issue_limit':None})
    queue(state)
    with state.db() as db:
        db.execute("INSERT INTO llm_paid_attempts VALUES ('old','anthropic','test','unknown',1,NULL,'ReadTimeout')")
        before = [tuple(x) for x in db.execute('SELECT * FROM llm_paid_attempts')]
    policy.migrate(settings,apply=True)
    assert policy.current(settings) == policy.make_policy('operations',paid_fallbacks=fallbacks)
    with state.db() as db:assert [tuple(x) for x in db.execute('SELECT * FROM llm_paid_attempts')] == before
    assert state.request('key')['status'] == 'backup_queued'


def test_reinstall_preserves_explicit_experiment_and_unlimited_policy(env):
    settings,_state = env
    policy.change(settings,mode='experiment',free_enabled=True,paid_fallbacks=['gemini_paid'],apply=True)
    assert policy.migrate(settings,apply=True)['status'] == 'unchanged'
    assert policy.current(settings)['free_enabled'] is True


def test_operational_discovery_skips_even_candidate_collection(env,monkeypatch):
    from progcons import free_discovery
    settings,_state = env
    monkeypatch.setattr(free_discovery,'collect_candidates',lambda *a,**k:pytest.fail('unexpected collection'))
    monkeypatch.setattr(free_discovery,'FreeFirstRouter',lambda *a,**k:pytest.fail('unexpected free router'))
    result = free_discovery.discover_free(settings,None,['sports'])
    assert result['status'] == 'skipped' and result['issues'] == []


@pytest.mark.parametrize('value',[
    {'version':50,'mode':'operations','free_enabled':True,'paid_fallbacks':[],'cycle_limit':None,'issue_limit':None},
    {'version':50,'mode':'operations','free_enabled':False,'paid_fallbacks':['groq'],'cycle_limit':None,'issue_limit':None},
    {'version':50,'mode':'experiment','free_enabled':'true','paid_fallbacks':[],'cycle_limit':None,'issue_limit':None},
])
def test_malformed_policy_is_not_silently_replaced(env,value):
    settings,state = env;state.set(policy.KEY,value)
    with pytest.raises(ValueError):policy.migrate(settings,apply=True)
    assert state.get(policy.KEY) == value


def test_usage_records_and_summaries_distinguish_modes(env):
    from progcons.usage_audit import summarize_usage, write_usage
    settings,_state = env
    for mode,free in [('operations',False),('experiment',True)]:
        policy.change(settings,mode=mode,free_enabled=free,apply=True)
        write_usage(settings,{'api_called':True,'call_id':mode,'model':'test','usage':{'input':10,'output':2}},success=True)
    root = settings.manager_agent_log_dir/'api_usage'
    rows = [json.loads(x) for x in (root/'operations.jsonl').read_text().splitlines()]
    assert [(r['routing_mode'],r['free_routing_enabled']) for r in rows] == [('operations',False),('experiment',True)]
    summary = summarize_usage(root)
    assert summary['requests'] == 2 and len(summary['groups']) == 2


def test_comment_partition_contract_remains_in_operations(env,monkeypatch):
    # The source-only harness does not include the unchanged optional frontier
    # module. Exercise real partition/aggregate code with its non-pipelined hook.
    settings,state = env
    settings.llm_latency_policy_enabled = True
    settings.llm_comment_part_size = 1
    router,seen = route(env,monkeypatch)
    with pytest.raises(BatchPending):
        router.request(schema=CommentBatchAnalysisOutput,options=options([100,101]),deadline=time.monotonic()+60)
    assert seen == []
    with state.db() as db:
        queued = [json.loads(r[0]) for r in db.execute("SELECT options FROM llm_requests WHERE status='backup_queued'")]
    assert len(queued) == 2
    assert all(len(json.loads(r['input'][1]['content'])['comments']) == 1 for r in queued)
    router.close()


def test_primary_transport_sends_luna_to_official_endpoint(env,monkeypatch):
    settings,state = env
    policy.change(settings,mode='operations',paid_fallbacks=policy.FALLBACKS,apply=True)
    queue(state);sent = []
    payload = response([100])
    payload.update(id='response-test',usage={'input_tokens':10,'output_tokens':2,'total_tokens':12})
    def handle(request):
        sent.append((str(request.url),json.loads(request.content)))
        return httpx.Response(200,json=payload)
    # Restore send only inside this client, whose transport cannot use a socket.
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr(client,'send',REAL_SEND.__get__(client,httpx.Client))
        worker = PaidBackupWorker(settings,http=client)
        assert worker.pump()['completed'] == 1
    assert len(sent) == 1 and sent[0][0] == 'https://api.openai.com/v1/responses'
    assert sent[0][1]['model'] == 'gpt-6-luna' and sent[0][1]['store'] is False


def test_public_cli_rejects_operations_free_before_bootstrap():
    import os
    import subprocess
    import sys
    from pathlib import Path
    env = os.environ.copy()
    env['PYTHONPATH'] = str(Path(__file__).resolve().parents[1] / 'src') + os.pathsep + env.get('PYTHONPATH', '')
    result = subprocess.run([sys.executable,'-m','progcons.model_routing_policy',
        '--root','/nonexistent','--mode','operations','--free','--apply'],
        text=True,capture_output=True,env=env,check=False)
    assert result.returncode == 2 and '--free requires --mode experiment' in result.stderr
