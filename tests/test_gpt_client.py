from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from progcons.gpt_client import OpenAIResponsesGPT


class ExampleResult(BaseModel):
    value: str


@pytest.mark.parametrize(
    ("model", "expected_reasoning"),
    [
        ("gpt-5-mini", None),
        ("gpt-6-luna", {"effort": "none"}),
    ],
)
def test_reasoning_options_follow_model_support(monkeypatch, model, expected_reasoning):
    calls = []
    parsed = ExampleResult(value="ok")

    def fake_parse(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(output_parsed=parsed)

    monkeypatch.setattr(
        "openai.OpenAI",
        lambda api_key, **options: SimpleNamespace(responses=SimpleNamespace(create=fake_parse)),
    )
    client = OpenAIResponsesGPT("test-key")

    result = client.parse(
        model=model,
        system_prompt="system",
        user_input="input",
        schema=ExampleResult,
    )
    assert result is parsed
    assert len(calls) == 1
    assert calls[0].get("reasoning") == expected_reasoning
    assert ("reasoning" in calls[0]) == (expected_reasoning is not None)


def _rate_error(*, delay="2.187s", headers=None, code="rate_limit_exceeded"):
    import httpx
    from openai import RateLimitError
    response = httpx.Response(429, headers=headers or {}, request=httpx.Request("POST", "https://api.openai.com/v1/responses"))
    return RateLimitError(f"Rate limit reached. Please try again in {delay}.", response=response,
                          body={"code": code})


def test_search_retries_429_and_honors_server_delay(monkeypatch):
    from progcons import gpt_client
    calls, waits, options = [], [], []
    def parse(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise _rate_error(headers={"retry-after": "3"})
        return SimpleNamespace(output_parsed=ExampleResult(value="searched"))
    def create(**kwargs):
        options.append(kwargs)
        return SimpleNamespace(responses=SimpleNamespace(create=parse))
    monkeypatch.setattr("openai.OpenAI", create)
    monkeypatch.setattr(gpt_client.time, "sleep", waits.append)
    result = OpenAIResponsesGPT("test-key").search(model="gpt-6-luna", system_prompt="s", user_input="i", schema=ExampleResult)
    assert result.value == "searched" and len(calls) == 2
    assert 3 <= waits[0] < 3.5
    assert options[0]["max_retries"] == 0
    assert calls[0]["max_output_tokens"] == 8000


def test_quota_error_is_not_retried(monkeypatch):
    calls = []
    error = _rate_error(code="insufficient_quota")
    def parse(**kwargs):
        calls.append(kwargs)
        raise error
    monkeypatch.setattr("openai.OpenAI", lambda **kwargs: SimpleNamespace(responses=SimpleNamespace(create=parse)))
    with pytest.raises(type(error)):
        OpenAIResponsesGPT("test-key").parse(model="gpt-6-luna", system_prompt="s", user_input="i", schema=ExampleResult)
    assert len(calls) == 1


def test_retry_delay_handles_milliseconds_and_reset_headers():
    from progcons.gpt_client import retry_delay
    assert retry_delay(_rate_error(delay="600ms")) == .6
    assert retry_delay(_rate_error(headers={"x-ratelimit-reset-tokens": "1m2s"})) == 62
    assert retry_delay(_rate_error(headers={"retry-after-ms": "4000"})) == 4


def test_long_retry_after_is_deferred_without_an_early_retry(monkeypatch):
    from progcons import gpt_client
    error = _rate_error(headers={"retry-after": "1200"})
    calls = []
    def parse(**kwargs):
        calls.append(kwargs)
        raise error
    monkeypatch.setattr("openai.OpenAI", lambda **kwargs: SimpleNamespace(responses=SimpleNamespace(create=parse)))
    monkeypatch.setattr(gpt_client.time, "sleep", lambda _: pytest.fail("should defer, not retry early"))
    with pytest.raises(type(error)):
        OpenAIResponsesGPT("test-key").search(model="gpt-6-luna", system_prompt="s", user_input="i", schema=ExampleResult)
    assert len(calls) == 1
