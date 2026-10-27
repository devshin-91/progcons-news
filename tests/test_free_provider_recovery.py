"""Routing health, quota reservations and selective repair must preserve work."""
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import test_free_llm_router as base

from progcons.free_llm_router import FreeFirstRouter, groq_free_ids
from progcons.free_provider_limits import groq_budget, mark_success, rank_models, record_response
from progcons.llm_state import RouterState, digest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'deploy/diagnostics'))
from batchcheck import repair
from batchcheck.common import Report

settings = base.settings


def test_forbidden_model_does_not_disable_other_models(settings, monkeypatch):
    monkeypatch.setattr(RouterState, 'reserve', lambda *args, **kwargs: True)
    router = FreeFirstRouter(settings)
    monkeypatch.setattr(router, 'catalog', lambda p: ['bad:free', 'good:free'] if p == 'openrouter' else [])
    calls = []
    def call(provider, model, *args):
        calls.append(model)
        if model == 'bad:free':
            raise base.error(403)
        return base.response()
    monkeypatch.setattr(router, '_call', call)
    assert base.run(router).value == 'ok'
    assert calls == ['bad:free', 'good:free']
    assert router.state.get('cool:' + router.scope('openrouter'), 0) == 0


def test_model_404_is_key_scoped_and_expires(settings):
    router = FreeFirstRouter(settings)
    router._error('gemini', 'missing', base.error(404))
    scope = router.scope('gemini')
    assert rank_models(router.state, scope, ['missing', 'other']) == ['other']
    assert router.state.get('cool:' + scope, 0) == 0
    health = router.state.get('health:' + scope + ':missing')
    assert health['unavailable_until'] > time.time()+86000
    health['unavailable_until'] = 0
    router.state.set('health:' + scope + ':missing', health)
    assert rank_models(router.state, scope, ['missing', 'other']) == ['missing', 'other']
    assert rank_models(router.state, scope + '-different-key', ['missing']) == ['missing']


def test_success_priority_retains_rotation_within_proven_models(settings):
    state = RouterState(settings)
    mark_success(state, 'gemini:key', 'a')
    mark_success(state, 'gemini:key', 'b')
    assert rank_models(state, 'gemini:key', ['unknown', 'b', 'a']) == ['b', 'a', 'unknown']


def test_request_413_does_not_cool_down_healthy_model(settings):
    router = FreeFirstRouter(settings)
    router._error('groq', 'good', base.error(413, {'error': {'code': 'rate_limit_exceeded',
                   'message': 'TPM Limit 8000 Requested 20000'}}))
    assert router.state.get('cool:' + router.scope('groq') + ':good', 0) == 0


def test_groq_observed_tpm_headers_and_retry_are_learned(settings):
    router = FreeFirstRouter(settings)
    exc = base.error(429, {'error': {'message': 'TPM Limit 8000 Used 8000 Requested 600'}},
                     {'retry-after': '70', 'x-ratelimit-limit-tokens': '8000',
                      'x-ratelimit-remaining-tokens': '0', 'x-ratelimit-reset-tokens': '80s'})
    scope = router.scope('groq')
    record_response(router.state, scope, 'm', exc.response)
    router._error('groq', 'm', exc)
    assert router.state.get('cool:' + scope + ':m') >= time.time()+79
    assert groq_budget(router.state, scope, 'm', base.options(), settings)[0] is False
    health = router.state.get('health:' + scope + ':m')
    assert health['classification'] == 'MINUTE_RATE_LIMIT_REACHED'
    assert 'message' not in json.dumps(health)


def test_groq_rejects_large_input_without_calling_or_truncating_it(settings, monkeypatch):
    router = FreeFirstRouter(settings)
    monkeypatch.setattr(router, 'catalog', lambda p: [p] if p in {'groq', 'gemini'} else [])
    options = base.options()
    options['input'][1]['content'] = 'X'*20000
    calls = []
    def call(provider, model, received, timeout):
        calls.append(provider)
        assert received['input'][1]['content'] == 'X'*20000
        return base.response()
    monkeypatch.setattr(router, '_call', call)
    assert router.request(schema=base.Answer, options=options, deadline=time.monotonic()+30).value == 'ok'
    assert calls == ['gemini']
    assert any(e['details'].get('reason') == 'groq_token_budget' for e in router.state.summary()['recent_events'])


def test_token_reservations_are_shared_atomic_and_settle_unused_tokens(settings):
    states = [RouterState(settings) for _ in range(4)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        reservations = list(pool.map(lambda s: s.reserve_tokens('groq:key', 'm', 800, 2000), states))
    assert sum(r[0] for r in reservations) == 2
    admitted = next(r for r in reservations if r[0])
    states[0].settle_tokens('groq:key', 'm', 800, 100, admitted[1])
    assert states[1].reserve_tokens('groq:key', 'm', 800, 2000)[0] is True


def test_zero_measured_tpm_is_not_replaced_by_default_allowance(settings):
    state = RouterState(settings)
    state.set('quota:groq:key:m', {'tpm': 0, 'at': time.time()})
    assert groq_budget(state, 'groq:key', 'm', base.options(), settings)[0] is False


def verified_probe(settings, report, **kwargs):
    report.save('WAIT', providers=[
        {'provider': 'openrouter', 'key_quota': {'free_model_daily_requests': {'remaining': 999}},
         'checks': [{'model': 'working:free', 'state': 'CALLABLE_FOR_SMALL_STRUCTURED_REQUEST'}]},
        {'provider': 'gemini', 'checks': [
            {'model': 'gone', 'state': 'MODEL_OR_ENDPOINT_UNAVAILABLE_FOR_THIS_KEY', 'evidence': {'http_status': 404}},
            {'model': 'busy', 'state': 'PROVIDER_SERVER_OR_CAPACITY_ERROR'}]},
        {'provider': 'groq', 'checks': [{'model': 'working', 'state': 'CALLABLE_FOR_SMALL_STRUCTURED_REQUEST',
           'evidence': {'headers': {'x-ratelimit-limit-tokens': 8000, 'x-ratelimit-remaining-tokens': 7000,
                                     'x-ratelimit-reset-tokens': '5s'}}}]}])
    return 'WAIT'


def seed_cooldown(settings):
    state = RouterState(settings)
    scope = 'openrouter:' + digest(settings.openrouter_api_key)[:16]
    state.cooldown(scope, None, 86400)
    state.enqueue('existing', {**base.options(), 'model': 'gpt-6-luna'})
    return state, scope


def test_repair_and_selective_undo_preserve_requests_and_other_state(settings, tmp_path, monkeypatch):
    state, scope = seed_cooldown(settings)
    state.set('unrelated', {'keep': True})
    original_request, original_cool = state.request('existing'), state.get('cool:' + scope)
    monkeypatch.setattr(repair, 'ensure_batch_paused', lambda: None)
    plan = Report(tmp_path, 'repair-providers')
    before = repair.routing_snapshot(settings.llm_state_file)
    assert repair.repair_providers(settings, plan, probe=verified_probe) == 'PASS'
    assert repair.routing_snapshot(settings.llm_state_file) == before
    report = Report(tmp_path, 'repair-providers')
    assert repair.repair_providers(settings, report, apply=True, probe=verified_probe) == 'PASS'
    assert state.get('cool:' + scope) is None
    assert state.request('existing') == original_request and state.get('unrelated') == {'keep': True}
    gm_scope = 'gemini:' + digest(settings.gemini_api_key)[:16]
    assert state.get('health:' + gm_scope + ':gone')['unavailable_until'] > time.time()+86000
    assert state.get('health:' + gm_scope + ':busy').get('unavailable_until', 0) == 0
    assert time.time()+100 < state.get('cool:' + gm_scope + ':busy') < time.time()+150
    undo = Report(tmp_path, 'undo-provider-repair')
    assert repair.undo_repair(settings, undo, report.path, apply=True) == 'PASS'
    assert state.get('cool:' + scope) == original_cool
    assert state.request('existing') == original_request


def test_repair_cas_refuses_concurrent_change_without_partial_writes(settings, tmp_path, monkeypatch):
    state, scope = seed_cooldown(settings)
    monkeypatch.setattr(repair, 'ensure_batch_paused', lambda: None)
    def changed(settings, report, **kwargs):
        verified_probe(settings, report)
        state.set('cool:' + scope, time.time()+999)
        return 'WAIT'
    report = Report(tmp_path, 'repair-providers')
    with pytest.raises(RuntimeError, match='routing_state_changed_during_probe'):
        repair.repair_providers(settings, report, apply=True, probe=changed)
    assert not any(key.startswith('health:') for key in repair.routing_snapshot(settings.llm_state_file))


def test_no_repair_removal_without_success_and_positive_daily_quota(settings):
    _state, scope = seed_cooldown(settings)
    verified = {'providers': [{'provider': 'openrouter', 'checks': [],
                               'key_quota': {'free_model_daily_requests': {'remaining': 1000}}}]}
    changes = repair.proposed_changes(settings, verified, repair.routing_snapshot(settings.llm_state_file))
    assert 'cool:' + scope not in changes
    verified['providers'][0]['checks'] = [{'model': 'working:free', 'state': 'CALLABLE_FOR_SMALL_STRUCTURED_REQUEST'}]
    verified['providers'][0]['key_quota']['free_model_daily_requests']['remaining'] = 0
    assert 'cool:' + scope not in repair.proposed_changes(settings, verified, repair.routing_snapshot(settings.llm_state_file))


def test_repaired_provider_is_used_by_real_request_routing(settings, tmp_path, monkeypatch):
    seed_cooldown(settings)
    monkeypatch.setattr(repair, 'ensure_batch_paused', lambda: None)
    report = Report(tmp_path, 'repair-providers')
    repair.repair_providers(settings, report, apply=True, probe=verified_probe)
    router = FreeFirstRouter(settings)
    monkeypatch.setattr(router, 'catalog', lambda p: ['working:free'] if p == 'openrouter' else [])
    calls = []
    def call(provider, *args):
        calls.append(provider)
        return base.response()
    monkeypatch.setattr(router, '_call', call)
    assert base.run(router).value == 'ok'
    assert calls == ['openrouter']


def test_policy_parser_reads_tpm_units():
    html = '''Free Plan Limits<table><tr><th>MODEL ID</th><th>RPM</th><th>RPD</th><th>TPM</th><th>TPD</th></tr>
    <tr><td>m</td><td>30</td><td>1K</td><td>8K</td><td>200K</td></tr></table>'''
    assert groq_free_ids(html, include_limits=True)['m'] == {'policy_tpm': 8000, 'policy_rpd': 1000}
