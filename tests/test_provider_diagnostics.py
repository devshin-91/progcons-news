"""Real adapter probes distinguish quota windows without mutating production."""
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import httpx
import pytest

from progcons.config import Settings
from progcons.free_llm_router import FreeFirstRouter
from progcons.llm_state import RouterState, digest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/diagnostics"))
from batchcheck.common import Report
from batchcheck.provider_evidence import classify, duration, response_evidence
from batchcheck.providers import check_providers


def response(status, error=None, headers=None):
    return httpx.Response(status, json={"error": error or {}}, headers=headers,
                          request=httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions"))


@pytest.mark.parametrize("status,headers,error,expected", [
    (429, {"x-ratelimit-remaining-tokens": "0", "x-ratelimit-remaining-requests": "50"}, {}, "MINUTE_RATE_LIMIT_REACHED"),
    (429, {"x-ratelimit-remaining-requests": "0"}, {}, "DAILY_REQUEST_LIMIT_REACHED"),
    (429, {}, {}, "RATE_LIMIT_WINDOW_NOT_EXPOSED"),
    (413, {}, {"code": "rate_limit_exceeded"}, "REQUEST_TOO_LARGE_NOT_PROOF_OF_DAILY_EXHAUSTION"),
    (404, {}, {}, "MODEL_OR_ENDPOINT_UNAVAILABLE_FOR_THIS_KEY"),
    (503, {}, {}, "PROVIDER_SERVER_OR_CAPACITY_ERROR"),
    (400, {}, {"code": "json_validate_failed"}, "STRUCTURED_OUTPUT_OR_OUTPUT_BUDGET_PROBLEM"),
])
def test_http_status_does_not_imply_daily_exhaustion(status, headers, error, expected):
    assert classify("groq", response_evidence(response(status, error, headers))) == expected


def test_quota_violation_and_retry_are_safe_and_do_not_claim_reset():
    error = {"message": "PRIVATE_API_KEY PRIVATE_PROMPT", "details": [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{
            "quotaMetric": "generativelanguage.googleapis.com/generate_requests",
            "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier", "quotaValue": "20",
            "description": "PRIVATE_PROJECT", "quotaDimensions": {"project": "PRIVATE_PROJECT"}}]},
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "45s"}]}
    evidence = response_evidence(response(429, error), now=100)
    assert classify("gemini", evidence) == "DAILY_QUOTA_LIMIT_REACHED"
    assert evidence["retry_delay_seconds"] == 45
    assert evidence["retry_time_is_not_guaranteed_quota_reset"] is True
    assert "PRIVATE" not in json.dumps(evidence)
    error["details"][0]["violations"][0]["quotaValue"] = "0"
    assert classify("gemini", response_evidence(response(429, error))) == "QUOTA_NOT_ALLOCATED"
    assert duration("2m59.56s") == pytest.approx(179.56)


def seeded(tmp_path):
    settings = Settings(_env_file=None, groq_api_key="test-groq", gemini_api_key="test-free-gemini",
        gemini_paid_api_key="PRIVATE_PAID_KEY", groq_free_plan_confirmed=True,
        gemini_unbilled_project_confirmed=True, llm_state_file=tmp_path / "production.sqlite3",
        manager_agent_log_dir=tmp_path / "logs")
    state = RouterState(settings)
    state.event("free_error", provider="groq", model="openai/gpt-oss-20b", http_status=429)
    state.event("free_error", provider="gemini", model="gemini-test", http_status=503)
    state.cooldown("groq:" + digest(settings.groq_api_key)[:16], None, 86400)
    return settings


def test_real_adapter_probe_preserves_production_and_uses_only_free_keys(tmp_path, monkeypatch):
    settings = seeded(tmp_path)
    before = hashlib.sha256(settings.llm_state_file.read_bytes()).hexdigest()
    monkeypatch.setattr(FreeFirstRouter, "catalog", lambda self, p:
        {"groq": ["openai/gpt-oss-20b"], "gemini": ["gemini-test"]}.get(p, []))
    requests = []
    def handle(request):
        requests.append(request)
        assert "PRIVATE_PAID_KEY" not in str(request.headers)
        if request.url.host == "api.groq.com":
            assert request.headers["Authorization"] == "Bearer test-groq"
            return httpx.Response(200, headers={"x-ratelimit-remaining-requests": "998"}, json={
                "choices": [{"finish_reason": "stop", "message": {"content": '{"ram_gb":8,"os":"Ubuntu"}'}}],
                "usage": {"prompt_tokens": 40, "completion_tokens": 10, "total_tokens": 50}})
        assert request.url.host == "generativelanguage.googleapis.com"
        assert request.headers["x-goog-api-key"] == "test-free-gemini"
        return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {
            "parts": [{"text": '{"ram_gb":8,"os":"Ubuntu"}'}]}}]})
    report = Report(tmp_path, "providers")
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        assert check_providers(settings, report, http=http, sleep=lambda _: None) == "WAIT"  # OpenRouter key absent
    assert len(requests) == 2
    assert all(r.method == "POST" for r in requests)
    assert hashlib.sha256(settings.llm_state_file.read_bytes()).hexdigest() == before
    assert report.data["providers"][1]["app_cooldowns"]
    assert report.data["providers"][1]["checks"][0]["usage"]["total_tokens"] == 50
    assert all(item["checks"][0]["state"] == "CALLABLE_FOR_SMALL_STRUCTURED_REQUEST"
               for item in report.data["providers"] if item["checks"])
    assert "PRIVATE_PAID_KEY" not in (report.path / "report.json").read_text()


def test_429_stops_remaining_provider_probes_without_sleep_retry(tmp_path, monkeypatch):
    settings = seeded(tmp_path)
    RouterState(settings).event("free_error", provider="groq", model="other-model", http_status=429)
    monkeypatch.setattr(FreeFirstRouter, "catalog", lambda self, p: ["other-model", "openai/gpt-oss-20b"])
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(429, headers={"retry-after": "60"}, json={"error": {"message": "TPM Limit 8000 Used 8000"}})
    report = Report(tmp_path, "providers")
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        assert check_providers(settings, report, provider="groq", http=http,
                               sleep=lambda _: pytest.fail("must not retry 429")) == "WAIT"
    assert len(calls) == 1
    assert report.data["providers"][0]["checks"][1]["state"] == "DEFERRED_AFTER_PROVIDER_LIMIT_OR_ACCESS_ERROR"


def test_openrouter_known_daily_exhaustion_uses_get_only(tmp_path):
    settings = seeded(tmp_path).model_copy(update={"openrouter_api_key": "test-openrouter"})
    calls = []
    def handle(request):
        calls.append(request)
        assert str(request.url) == "https://openrouter.ai/api/v1/key"
        return httpx.Response(200, json={"data": {"label": "PRIVATE_LABEL", "is_free_tier": True,
            "free_model_daily_requests": {"used": 50, "limit": 50, "remaining": 0}}})
    report = Report(tmp_path, "providers")
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        assert check_providers(settings, report, provider="openrouter", http=http) == "WAIT"
    assert len(calls) == 1 and calls[0].method == "GET"
    assert report.data["inference_calls"] == 0
    assert "PRIVATE_LABEL" not in (report.path / "report.json").read_text()


def test_unverified_free_model_never_called(tmp_path, monkeypatch):
    settings = seeded(tmp_path)
    monkeypatch.setattr(FreeFirstRouter, "catalog", lambda self, p: [])
    with httpx.Client(transport=httpx.MockTransport(lambda req: pytest.fail("no unverified inference"))) as http:
        report = Report(tmp_path, "providers")
        assert check_providers(settings, report, provider="gemini", http=http) == "WAIT"
    assert report.data["inference_calls"] == 0


def test_actual_catalog_keeps_app_whitelist_and_never_probes_other_models(tmp_path):
    settings = seeded(tmp_path).model_copy(update={"llm_groq_models": ["openai/gpt-oss-20b"]})
    RouterState(settings).event("free_error", provider="groq", model="other-model", http_status=404)
    posts = []
    def handle(request):
        if request.method == "POST":
            posts.append(json.loads(request.content)["model"])
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                "message": {"content": '{"ram_gb":8,"os":"Ubuntu"}'}}]})
        if request.url.host == "api.groq.com":
            return httpx.Response(200, json={"data": [{"id": m, "active": True}
                for m in ["openai/gpt-oss-20b", "other-model"]]})
        return httpx.Response(200, text='<h2>Free Plan Limits</h2><table><tr>'
            '<th>MODEL ID</th><th>RPM</th><th>RPD</th><th>TPM</th><th>TPD</th></tr>'
            '<tr><td>openai/gpt-oss-20b</td><td>30</td><td>1000</td><td>8000</td><td>200000</td></tr>'
            '<tr><td>other-model</td><td>30</td><td>1000</td><td>8000</td><td>200000</td></tr></table>')
    report = Report(tmp_path, "providers")
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        assert check_providers(settings, report, provider="groq", http=http) == "WAIT"
    assert posts == ["openai/gpt-oss-20b"]
    from progcons.model_routing_policy import effective
    assert effective(settings)["mode"] == "operations"
    assert report.data["providers"][0]["verified_free_app_models"] == ["openai/gpt-oss-20b"]


def test_provider_entrypoint_does_not_open_openai_or_database(tmp_path, monkeypatch):
    settings = seeded(tmp_path).model_copy(update={"openai_api_key": "", "database_url": "invalid_database_url"})
    (tmp_path / "src/progcons").mkdir(parents=True)
    script = Path(__file__).resolve().parents[1] / "deploy/diagnostics/batch_check.py"
    spec = importlib.util.spec_from_file_location("provider_check_cli", script)
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    def load(root, *, require_openai):
        assert require_openai is False
        return settings
    monkeypatch.setattr(cli, "load_environment", load)
    monkeypatch.setattr(cli, "open_client", lambda *a: pytest.fail("no OpenAI access"))
    from batchcheck import providers
    monkeypatch.setattr(providers, "check_providers", lambda *a, **kw: "PASS")
    monkeypatch.setattr(sys, "argv", [str(script), "providers", "--root", str(tmp_path)])
    assert cli.main() == 0


def test_total_inference_probe_cap_is_enforced(tmp_path, monkeypatch):
    settings = seeded(tmp_path)
    monkeypatch.setattr(FreeFirstRouter, "catalog", lambda self, p: ["other-model", "openai/gpt-oss-20b"])
    RouterState(settings).event("free_error", provider="groq", model="other-model", http_status=404)
    posts = []
    def handle(request):
        posts.append(request)
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
            "message": {"content": '{"ram_gb":8,"os":"Ubuntu"}'}}]})
    report = Report(tmp_path, "providers")
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        assert check_providers(settings, report, provider="groq", http=http, probe_limit=1) == "WAIT"
    assert len(posts) == report.data["inference_calls"] == 1


def test_openrouter_refreshes_remaining_quota_after_probe_consumes_last_request(tmp_path, monkeypatch):
    settings = seeded(tmp_path).model_copy(update={'openrouter_api_key': 'test-openrouter'})
    monkeypatch.setattr(FreeFirstRouter, 'catalog', lambda self, p: ['working:free'])
    gets = []
    def handle(request):
        if request.method == 'GET':
            gets.append(request)
            return httpx.Response(200, json={'data': {'free_model_daily_requests': {
                'used': len(gets)-1, 'limit': 1, 'remaining': 2-len(gets)}}})
        return httpx.Response(200, json={'choices': [{'finish_reason': 'stop',
                'message': {'content': '{"ram_gb":8,"os":"Ubuntu"}'}}]})
    report = Report(tmp_path, 'providers')
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        assert check_providers(settings, report, provider='openrouter', http=http) == 'WAIT'
    assert len(gets) == 2
    item = report.data['providers'][0]
    assert item['key_quota_before_probe']['free_model_daily_requests']['remaining'] == 1
    assert item['key_quota']['free_model_daily_requests']['remaining'] == 0
