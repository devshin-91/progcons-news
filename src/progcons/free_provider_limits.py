"""Safe quota learning and request budgets for free providers."""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .free_provider_health import classify, duration, response_evidence


def policy_number(value):
    import re
    match = re.fullmatch(r'(\d+(?:\.\d+)?)([KM]?)', value.replace(',', '').upper())
    return float(match[1])*{'': 1, 'K': 1000, 'M': 1_000_000}[match[2]] if match else None


def next_day_delay(zone):
    now = datetime.now(ZoneInfo(zone))
    midnight = (now+timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.timestamp()-now.timestamp()+1


def cooldown_decision(provider, evidence, reason, settings):
    status, category = evidence.get('http_status'), classify(provider, evidence, reason)
    delay = max(1, evidence.get('retry_delay_seconds', 0))
    if status == 401:
        return None, max(delay, settings.llm_provider_auth_retry_seconds), category
    if status in {402, 403}:
        return 'model', max(delay, settings.llm_provider_auth_retry_seconds), category
    if status in {404, 410}:
        return 'model', max(delay, settings.llm_model_unavailable_retry_seconds), category
    if status == 413:
        return 'request', 0, category
    if status == 429:
        headers = evidence.get('headers', {})
        if category in {'DAILY_QUOTA_LIMIT_REACHED', 'DAILY_REQUEST_LIMIT_REACHED'}:
            if provider == 'groq':
                request_limit = category == 'DAILY_REQUEST_LIMIT_REACHED' or 'RPD' in evidence.get('limit_windows', [])
                reset = duration(headers.get('x-ratelimit-reset-requests')) if request_limit else None
                delay = max(delay, reset or (60 if request_limit else (evidence.get('retry_delay_seconds') or 3600)))
            else:
                delay = max(delay, next_day_delay('America/Los_Angeles' if provider == 'gemini' else 'UTC'))
        elif category == 'QUOTA_NOT_ALLOCATED':
            delay = max(delay, 3600)
        else:
            delay = max(delay, duration(headers.get('x-ratelimit-reset-tokens')) or 60)
        return 'model', delay, category
    return 'model', max(delay, 120), category


def merge_quota(previous, evidence, *, now=None):
    now = time.time() if now is None else now
    headers = evidence.get('headers', {})
    quota = dict(previous)
    for header, field in (('x-ratelimit-limit-tokens', 'tpm'),
                          ('x-ratelimit-limit-requests', 'rpd'),
                          ('x-ratelimit-remaining-tokens', 'remaining_tokens'),
                          ('x-ratelimit-remaining-requests', 'remaining_requests')):
        if header in headers:
            quota[field] = headers[header]
    for header, field in (('x-ratelimit-reset-tokens', 'tokens_reset_at'),
                          ('x-ratelimit-reset-requests', 'requests_reset_at')):
        seconds = duration(headers.get(header))
        if seconds is not None:
            quota[field] = now+seconds
    if headers:
        quota['at'] = now
    return quota


def record_response(state, scope, model, response):
    evidence = response_evidence(response)
    quota_key = 'quota:' + scope + ':' + model
    before = state.get(quota_key, {})
    quota = merge_quota(before, evidence)
    if quota != before:
        state.set(quota_key, quota)
    return evidence


def groq_estimate(options):
    """UTF-8/2 plus framing margin is a heuristic, not a tokenizer count."""
    messages = [dict(m) for m in options['input']]
    messages[0]['content'] += '\nJSON Schema:\n' + json.dumps(options['text']['format']['schema'])
    return (len(json.dumps(messages, ensure_ascii=False).encode('utf-8'))+1)//2+64+min(options['max_output_tokens'], 4096)


def groq_budget(state, scope, model, options, settings):
    quota, now = state.get('quota:' + scope + ':' + model, {}), time.time()
    measured = quota.get('tpm') if now-quota.get('at', 0) < 3600 else None
    budget = measured if measured is not None else quota.get('policy_tpm', settings.llm_groq_default_tpm)
    limit = max(0, int(budget if budget is not None else settings.llm_groq_default_tpm))
    estimate = groq_estimate(options)
    available = limit
    if quota.get('tokens_reset_at', 0) > now and 'remaining_tokens' in quota:
        available = min(available, max(0, quota['remaining_tokens']))
    if quota.get('requests_reset_at', 0) > now and quota.get('remaining_requests') == 0:
        return False, None, estimate, limit, 0
    if estimate > available:
        return False, None, estimate, limit, available
    admitted, window, available = state.reserve_tokens(scope, model, estimate, limit)
    return admitted, window, estimate, limit, available


def mark_success(state, scope, model):
    previous = state.get('health:' + scope + ':' + model, {})
    previous.update(status='available', last_success_at=time.time(), unavailable_until=0)
    state.set('health:' + scope + ':' + model, previous)


def rank_models(state, scope, models):
    now, available = time.time(), []
    for model in models:
        health = state.get('health:' + scope + ':' + model, {})
        if health.get('unavailable_until', 0) > now:
            continue
        available.append((health.get('last_success_at', 0) > now-86400, model))
    # Python's stable sort preserves rotation among models with the same rank.
    return [model for _, model in sorted(available, key=lambda pair: not pair[0])]
