"""Free-only structured inference, then a durable Luna Batch queue.

Catalogs fail closed: no stale-price fallback, no paid model IDs, no optional tools.
Groq and Gemini additionally require operator-confirmed unbilled credentials because
neither Models API exposes an account's billing tier or per-model free eligibility.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

import httpx
from bs4 import BeautifulSoup

from .free_provider_health import response_evidence
from .free_provider_limits import (
    cooldown_decision,
    groq_budget,
    mark_success,
    policy_number,
    rank_models,
    record_response,
)
from .llm_state import BatchFailed, BatchPending, RouterState, digest, error_identity
from .runtime_logs import log_runtime_event
from .usage_audit import write_usage

URLS = {
    'openrouter': 'https://openrouter.ai/api/v1/models',
    'groq': 'https://api.groq.com/openai/v1/models',
    'gemini': 'https://generativelanguage.googleapis.com/v1beta/models',
}
GROQ_POLICY = 'https://console.groq.com/docs/rate-limits'
GEMINI_POLICY = 'https://ai.google.dev/gemini-api/docs/pricing'


def zero_priced(model):
    prices = model.get('pricing')
    if not isinstance(prices, dict) or not {'prompt', 'completion'} <= prices.keys():
        return False
    try:
        # Includes request, image, reasoning and other catalog fee dimensions.
        return all(Decimal(str(value)).is_finite() and Decimal(str(value)) == 0
                   for value in prices.values())
    except (InvalidOperation, TypeError, ValueError):
        return False


def groq_free_ids(html, *, include_limits=False):
    soup = BeautifulSoup(html, 'html.parser')
    if 'Free Plan Limits' not in soup.get_text(' ', strip=True):
        return {} if include_limits else set()
    tables = soup.find_all('table')
    for index, table in enumerate(tables):
        rows = table.find_all('tr')
        header_index = None
        for j, row in enumerate(rows):
            headers = [c.get_text(' ', strip=True).upper() for c in row.find_all(['th', 'td'])]
            if {'MODEL ID', 'RPM', 'RPD', 'TPM', 'TPD'} <= set(headers):
                header_index = j
                break
        if header_index is None:
            continue
        # Groq renders the sticky header and its body in separate tables.
        data_rows = rows[header_index + 1:]
        if not data_rows and index + 1 < len(tables):
            data_rows = tables[index + 1].find_all('tr')
        limits = {}
        for row in data_rows:
            cells = [c.get_text(' ', strip=True) for c in row.find_all(['th', 'td'])]
            if len(cells) >= 5:
                limits[cells[0]] = {'policy_tpm': policy_number(cells[headers.index('TPM')]),
                                   'policy_rpd': policy_number(cells[headers.index('RPD')])}
        return limits if include_limits else set(limits)
    return {} if include_limits else set()


def gemini_free_ids(html):
    soup = BeautifulSoup(html, 'html.parser')
    eligible = set()
    for heading in soup.find_all('h2'):
        ids, table = set(), None
        # Headings sit in their own wrapper div, so next_siblings is insufficient.
        for element in heading.next_elements:
            name = getattr(element, 'name', None)
            if name == 'h2':
                break
            if name == 'code':
                model_id = element.get_text(strip=True).strip('`')
                if re.fullmatch(r'gemini-[a-zA-Z0-9.\-]+', model_id):
                    ids.add(model_id)
            if name == 'table' and table is None:
                table = element
        if not ids or table is None:
            continue
        rows = table.find_all('tr')
        if not rows:
            continue
        headers = [c.get_text(' ', strip=True).lower() for c in rows[0].find_all(['th', 'td'])]
        if 'free tier' not in headers:
            continue
        column = headers.index('free tier')
        free = set()
        for row in rows[1:]:
            cells = [c.get_text(' ', strip=True).lower() for c in row.find_all(['th', 'td'])]
            if len(cells) <= column or cells[column] != 'free of charge':
                continue
            if cells[0].startswith('input price'):
                free.add('input')
            if cells[0].startswith('output price'):
                free.add('output')
        if free == {'input', 'output'}:
            eligible.update(ids)
    return eligible


def _chat_response(payload):
    from .gpt_client import StructuredResponseError
    choices = payload.get('choices') or []
    if not choices:
        raise StructuredResponseError('missing_output', {})
    choice = choices[0]
    message = choice.get('message') or {}
    if message.get('refusal') or choice.get('finish_reason') == 'content_filter':
        raise StructuredResponseError('refusal', {
            'refusal_signal': 'message_refusal' if message.get('refusal') else 'finish_content_filter',
            'provider_finish_reason': choice.get('finish_reason')})
    if choice.get('finish_reason') != 'stop':
        raise StructuredResponseError('max_output_tokens' if choice.get('finish_reason') == 'length'
                                      else 'missing_output', {})
    usage = payload.get('usage') or {}
    return {'id': payload.get('id'), 'status': 'completed',
            'output_text': message.get('content') or '',
            'usage': {'input_tokens': usage.get('prompt_tokens'),
                      'output_tokens': usage.get('completion_tokens'),
                      'total_tokens': usage.get('total_tokens'),
                      'output_tokens_details': usage.get('completion_tokens_details'),
                      'input_tokens_details': usage.get('prompt_tokens_details')}}


def _gemini_response(payload):
    from .gpt_client import StructuredResponseError
    if (payload.get('promptFeedback') or {}).get('blockReason'):
        raise StructuredResponseError('refusal', {'refusal_signal': 'prompt_feedback_block',
            'provider_block_reason': payload['promptFeedback']['blockReason']})
    candidates = payload.get('candidates') or []
    if not candidates:
        raise StructuredResponseError('missing_output', {})
    candidate = candidates[0]
    finish = candidate.get('finishReason')
    if finish in {'SAFETY', 'PROHIBITED_CONTENT', 'BLOCKLIST', 'RECITATION', 'SPII'}:
        raise StructuredResponseError('refusal', {'refusal_signal': 'candidate_finish_block',
                                                'provider_finish_reason': finish})
    if finish != 'STOP':
        raise StructuredResponseError('max_output_tokens' if finish == 'MAX_TOKENS'
                                      else 'missing_output', {})
    text = ''.join(p.get('text', '') for p in candidate.get('content', {}).get('parts', [])
                   if not p.get('thought'))
    usage = payload.get('usageMetadata') or {}
    return {'id': payload.get('responseId'), 'status': 'completed', 'output_text': text,
            'usage': {'input_tokens': usage.get('promptTokenCount'),
                      'output_tokens': usage.get('candidatesTokenCount'),
                      'total_tokens': usage.get('totalTokenCount'),
                      'output_tokens_details': {'reasoning_tokens': usage.get('thoughtsTokenCount')},
                      'input_tokens_details': {'cached_tokens': usage.get('cachedContentTokenCount')}}}


MAX_RECOVERY_DEPTH = 3          # candidate88: alternates after the original request
DEPTH = 'recovery_depth_v88:'


def recovery_depth(state, key):
    """How many alternates deep this request key is (0 for an original request)."""
    value = state.get(DEPTH + key, 0)
    return value if isinstance(value, int) and value > 0 else 0


def mark_recovery_depth(state, parent, key):
    """Record the alternate's depth once; returns True only the first time (resume re-entry is silent)."""
    first = recovery_depth(state, key) == 0
    state.set(DEPTH + key, recovery_depth(state, parent) + 1)
    return first


def recovery_allowed(state, key):
    return recovery_depth(state, key) < MAX_RECOVERY_DEPTH


def policy_flagged(state, key):
    """True when the provider rejected this exact request as a usage-policy violation (candidate94).

    OpenAI answers HTTP 400 `invalid_prompt` ("flagged as potentially violating our usage
    policy") for the request content. Re-sending the same content cannot succeed and only
    repeats a flagged prompt, so such a request is never retried unchanged. The error class
    stays `invalid_paid_output` on purpose: the existing `policy_blocked` class would exclude
    the whole model.
    """
    try:
        with state.db() as db:
            return db.execute("SELECT 1 FROM llm_events WHERE request_key=? AND kind='paid_attempt_failed' "
                              "AND details LIKE '%\"error_code\": \"invalid_prompt\"%' LIMIT 1", (key,)).fetchone() is not None
    except Exception:  # noqa: BLE001 - unknown means "not known to be flagged": keep the old behaviour
        return False


def request_identity(state, options, *, allow_batch=True, output_parent=None):
    """One canonical identity implementation for normal and explicitly bounded recovery."""
    from .output_recovery import alternate_key
    batch_options = {**options, 'model': 'gpt-6-luna', 'reasoning': {'effort': 'none'}}
    key = digest({'routing_version': 1, 'options': batch_options})
    if not allow_batch:
        key = digest({'free_only_discovery': 1, 'options': options})
    if output_parent is not None:
        key = alternate_key(output_parent)
    return state.request_key(key), batch_options


class FreeFirstRouter:
    def __init__(self, settings, *, http=None, on_event=None):
        self.settings = settings
        self.state = RouterState(settings)
        self.state.observer = on_event
        self.http = http or httpx.Client(timeout=settings.llm_free_timeout_seconds,
                                         follow_redirects=False)
        self._owns_http = http is None

    def close(self):
        if self._owns_http:
            self.http.close()

    def _post(self, url, **kwargs):
        if getattr(self.settings, 'llm_latency_policy_enabled', False):
            from .latency_policy import deadline_post
            return deadline_post(self.http, url, **kwargs)
        return self.http.post(url, **kwargs)

    def _get(self, url, **kwargs):
        deadline = getattr(self, '_catalog_deadline', None)
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise httpx.TimeoutException('catalog_deadline')
            kwargs['timeout'] = min(remaining, self.settings.llm_free_timeout_seconds)
        response = self.http.get(url, **kwargs)
        response.raise_for_status()
        return response

    def scope(self, provider):
        key = getattr(self.settings, provider + '_api_key') or ''
        return provider + ':' + digest(key)[:16]

    def catalog(self, provider):
        from .qualified_free import approved
        reviewed = approved(self.settings, getattr(self, '_schema_name', None), provider)
        if reviewed == []:
            self.state.event('provider_skipped', key=getattr(self, '_request_key', None),
                provider=provider, reason='no_quality_approved_free_model')
            return []
        s = self.settings
        key = getattr(s, provider + '_api_key')
        if not key or (provider == 'groq' and not s.groq_free_plan_confirmed) or (
                provider == 'gemini' and not s.gemini_unbilled_project_confirmed):
            self.state.event('provider_skipped', key=getattr(self, '_request_key', None),
                             provider=provider, reason='missing_key' if not key else 'free_tier_not_confirmed')
            return []
        cache_key = 'catalog:' + self.scope(provider)
        cache = self.state.get(cache_key)
        if cache and time.time() - cache['at'] < s.llm_catalog_ttl_seconds:
            models = cache['models']
        else:
            try:
                if provider == 'gemini':
                    # Price eligibility is NOT inferred from Models.list availability.
                    free = gemini_free_ids(self._get(GEMINI_POLICY).text)
                    active, page = [], None
                    for _ in range(30):
                        params = {'pageSize': 100}
                        if page:
                            params['pageToken'] = page
                        data = self._get(URLS[provider], headers={'x-goog-api-key': key}, params=params).json()
                        active.extend(m for m in data.get('models', [])
                                      if 'generateContent' in m.get('supportedGenerationMethods', []))
                        page = data.get('nextPageToken')
                        if not page:
                            break
                    models = [m['name'].removeprefix('models/') for m in active
                              if m['name'].removeprefix('models/') in free
                              and not any(x in m['name'] for x in
                                          ('audio', 'tts', 'live', 'image', 'transcribe', 'robotics'))]
                else:
                    data = self._get(URLS[provider], headers={'Authorization': 'Bearer ' + key}).json()
                    active = data.get('data') or []
                    if provider == 'openrouter':
                        models = [m['id'] for m in active if m['id'].endswith(':free')
                                  and zero_priced(m) and 'text' in
                                  m.get('architecture', {}).get('output_modalities', [])]
                    else:
                        free = groq_free_ids(self._get(GROQ_POLICY).text, include_limits=True)
                        for model, limits in free.items():
                            quota_key = 'quota:' + self.scope(provider) + ':' + model
                            quota = self.state.get(quota_key, {})
                            quota.update({k: v for k, v in limits.items() if v is not None})
                            self.state.set(quota_key, quota)
                        models = [m['id'] for m in active if m['id'] in free
                                  and not any(v in m['id'].lower() for v in
                                              ('guard', 'whisper', 'orpheus', 'tts'))
                                  and m.get('active', True)]
                self.state.set(cache_key, {'at': time.time(), 'models': sorted(set(models))})
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                # Never use an expired catalog after a refresh failure.
                log_runtime_event('llm_catalog_unverified', provider=provider,
                                  message='무료 제공 여부 확인 실패: 공급자를 건너뜁니다.')
                self.state.event('catalog_unverified', key=getattr(self, '_request_key', None),
                                 provider=provider, **error_identity(exc))
                return []
        if reviewed is not None:
            models = [m for m in models if m in reviewed]
        allowed = getattr(s, 'llm_' + provider + '_models')
        models = [m for m in models if not allowed or m in allowed]
        if not models:
            self.state.event('provider_skipped', key=getattr(self, '_request_key', None),
                             provider=provider, reason='no_verified_free_models')
        models = [m for m in models if not self.state.model_excluded(provider, m)]
        return rank_models(self.state, self.scope(provider),
                           self.state.rotate('rotation:' + self.scope(provider), models))

    def _call(self, provider, model, options, timeout):
        s = self.settings
        key = getattr(s, provider + '_api_key')
        messages = options['input']
        shape = options['text']['format']
        if provider == 'gemini':
            body = {'systemInstruction': {'parts': [{'text': messages[0]['content']}]},
                    'contents': [{'role': 'user', 'parts': [{'text': messages[1]['content']}]}],
                    'generationConfig': {'maxOutputTokens': options['max_output_tokens'],
                                         'responseMimeType': 'application/json',
                                         'responseJsonSchema': shape['schema']}}
            response = self._post(URLS[provider] + '/' + model + ':generateContent',
                                      headers={'x-goog-api-key': key}, json=body, timeout=timeout)
            response.raise_for_status()
            return _gemini_response(response.json())
        body = {'model': model, 'messages': messages,
                'response_format': {'type': 'json_object'},
                'max_tokens': min(options['max_output_tokens'], 4096) if provider == 'groq'
                              else options['max_output_tokens']}
        # Include the full schema even for models without native strict schemas.
        body['messages'] = [dict(m) for m in messages]
        body['messages'][0]['content'] += '\nJSON Schema:\n' + json.dumps(shape['schema'], ensure_ascii=False)
        if provider == 'openrouter':
            body['provider'] = {'max_price': {'prompt': 0, 'completion': 0},
                                'allow_fallbacks': True}
            url = 'https://openrouter.ai/api/v1/chat/completions'
        else:
            url = 'https://api.groq.com/openai/v1/chat/completions'
        response = self._post(url, headers={'Authorization': 'Bearer ' + key},
                                  json=body, timeout=timeout)
        if provider == 'groq':
            record_response(self.state, self.scope(provider), model, response)
        response.raise_for_status()
        return _chat_response(response.json())

    def _error(self, provider, model, exc):
        from .gpt_client import StructuredResponseError
        scope = self.scope(provider)
        if isinstance(exc, StructuredResponseError):
            if exc.reason in {'refusal', 'policy_blocked', 'content_filter'}:
                self.state.exclude_model(provider, model, exc.reason)
                return
            self.state.cooldown(scope, model, 120)
            return
        response = getattr(exc, 'response', None)
        status = response.status_code if response is not None else None
        try:
            body = response.json() if response is not None else {}
            error = body.get('error', {}) if isinstance(body, dict) else {}
            code = str(error.get('code', '')).lower() if isinstance(error, dict) else ''
        except ValueError:
            error, code = {}, ''
        if code in {'content_policy_violation', 'content_filter', 'safety',
                    'prohibited_content'}:
            self.state.exclude_model(provider, model, 'policy_blocked')
            return
        evidence = response_evidence(response)
        target, delay, category = cooldown_decision(provider, evidence, type(exc).__name__, self.settings)
        metadata = error.get('metadata') or {} if isinstance(error, dict) else {}
        if not isinstance(metadata, dict):
            metadata = {}
        if provider == 'openrouter' and status == 402 and metadata.get('limit_source') and not metadata.get('provider_name'):
            target = None
        if status == 429:
            # OpenRouter platform quota is shared across its free models.
            global_limit = provider == 'openrouter' and not metadata.get('provider_name') and not metadata.get('provider_code')
            if global_limit:
                target = None
            if response.headers.get('x-ratelimit-remaining') == '0':
                try:
                    reset = float(response.headers.get('x-ratelimit-reset', '0'))
                    if reset > 1e12:
                        reset /= 1000
                    delay = max(delay, reset - time.time())
                except ValueError:
                    pass
        health = self.state.get('health:' + scope + ':' + model, {})
        health.update(last_error_at=time.time(), classification=category, evidence=evidence)
        if status in {404, 410}:
            health.update(status='unavailable', unavailable_until=time.time()+delay)
        self.state.set('health:' + scope + ':' + model, health)
        if target != 'request':
            self.state.cooldown(scope, model if target == 'model' else None, delay)
        self.state.event('provider_health_changed', key=getattr(self, '_request_key', None),
                         provider=provider, model=model, quota_class=category, cooldown_seconds=delay,
                         http_status=status)

    def request(self, *, schema, options, deadline, allow_batch=True, _output_parent=None):
        from .comment_contract import input_ids
        input_ids(options)
        self._schema_name = schema.__name__
        from .free_budget import (
            MINIMUM_WINDOW_SECONDS,
            clear_progress,
            defer,
            save_progress,
        )
        from .gpt_client import StructuredResponseError
        from .output_recovery import output_limit_response
        if options.get('tools'):
            raise StructuredResponseError('paid_tools_disabled', {'api_called': False})
        # Force EVERY paid fallback, including Manager/verification, to Luna Batch.
        key, batch_options = request_identity(self.state, options, allow_batch=allow_batch, output_parent=_output_parent)
        self._request_key = key
        if _output_parent is not None:
            if mark_recovery_depth(self.state, _output_parent, key):
                self.state.event('recovery_retry', key=key, parent_key=_output_parent,
                                 attempt=recovery_depth(self.state, key))
            from .output_budget import RECOVERY, proven
            if proven(self.state, _output_parent, self.state.request(_output_parent)):
                self.state.set(RECOVERY + key, {'parent_key':_output_parent})
        from .dispatch_policy import DispatchDeferred, DispatchPolicy
        from .llm_state import current_context
        policy = DispatchPolicy(self.settings, self.state)
        dispatch_context = current_context()
        from .selected_recovery import revalidate
        revalidate(self.state, key, dispatch_context)
        if policy.enabled:
            self.state.remember(key, batch_options if allow_batch else options)
            dispatch_context = {**policy.metadata(key), **dispatch_context}
        previous = self.state.request(key)
        from .completion_policy import replay_only
        aggregate_replay = bool(replay_only() and previous and previous['status'] == 'free_retry'
            and self.state.get('comment_parts_v26:' + key))
        if replay_only() and (not previous or previous['status'] != 'completed') and not aggregate_replay:
            raise DispatchDeferred(key)
        if (not previous or previous['status'] != 'completed') and not aggregate_replay:
            decision = policy.decision(dispatch_context)
            if not decision['allowed']:
                policy.note(key, decision)
                raise DispatchDeferred(key)
            if decision.get('until') is not None:
                deadline = min(deadline, time.monotonic() + max(0, decision['until'] - time.time()))
        saved = self.state.claim_free(key, batch_options if allow_batch else options,
            max(0, deadline - time.monotonic()) + self.settings.llm_free_timeout_seconds * 2)
        if saved:
            if saved['status'] == 'completed':
                try:
                    return self._validate(json.loads(saved['result']), schema, options, {})
                except StructuredResponseError as exc:
                    if replay_only():
                        # Cached inspection must not demote or reopen a saved result.
                        raise StructuredResponseError('cached_output_invalid', {'api_called': False,
                            'request_key': key, 'schema': schema.__name__}) from exc
                    self.state.event('saved_output_invalid', key=key, schema=schema.__name__,
                                     validation=exc.diagnostics.get('validation'), **error_identity(exc))
                    self.state.fail(key, 'max_output_tokens' if exc.reason == 'max_output_tokens'
                                    else 'invalid_saved_output', invalid_saved=True)
                    if exc.reason == 'max_output_tokens' and allow_batch and recovery_allowed(self.state, key):
                        return self.request(schema=schema, options=options, deadline=deadline,
                                            _output_parent=key)
                    raise
            if saved['status'] == 'failed':
                from .comment_contract import proven as proven_comment_contract
                if allow_batch and proven_comment_contract(self.state, key):
                    if _output_parent is None:
                        self.state.event('comment_contract_recovery', key=key, reason='comment_id_mismatch')
                        return self.request(schema=schema, options=options, deadline=deadline, _output_parent=key)
                    raise StructuredResponseError('comment_id_mismatch', {'request_key':key})
                if allow_batch and saved['error'] == 'invalid_paid_output' and policy_flagged(self.state, key):
                    if self.state.get('policy_not_resent_v94:' + key) is None:
                        self.state.set('policy_not_resent_v94:' + key, time.time())
                        self.state.event('policy_rejection_not_resent', key=key, reason='invalid_prompt')
                    # Same boundary the comment stage already honours for refusal/content_filter/policy_blocked:
                    # stop this topic's remaining comment calls, keep finished results, mark the rest
                    # safety_excluded with the reason. The denied batch is never split, altered or resent.
                    raise StructuredResponseError('policy_blocked', {'request_key': key, 'schema': schema.__name__,
                                                                   'provider_error_code': 'invalid_prompt'})
                if allow_batch and saved['error'] == 'invalid_paid_output' and recovery_allowed(self.state, key):
                    return self.request(schema=schema, options=options, deadline=deadline, _output_parent=key)
                if allow_batch and (saved['error'] == 'max_output_tokens' or
                                    (saved['error'] == 'invalid_saved_output' and output_limit_response(saved))):
                    from .output_budget import ambiguous, proven
                    if ambiguous(self.state, key):
                        raise BatchPending(key)
                    if recovery_allowed(self.state, key) and proven(self.state, key, saved):
                        return self.request(schema=schema, options=options, deadline=deadline,
                                            _output_parent=key)
                    # A smaller comment request gets a different canonical key.
                    # Reopening this same alternate would create an infinite retry loop.
                    raise StructuredResponseError('max_output_tokens', {'request_key': key})
                if not allow_batch:
                    raise StructuredResponseError('free_discovery_failed', {'request_key': key})
                if (saved['error'] in {'refusal', 'content_filter', 'policy_blocked'}
                        and schema.__name__ == 'CommentBatchAnalysisOutput'):
                    # A comment batch the provider already refused: the comment stage excludes only this
                    # batch (same boundary as a fresh refusal). Never resend, split or change the request.
                    self.state.event('saved_refusal_not_resent', key=key, reason=saved['error'])
                    raise StructuredResponseError(saved['error'], {'request_key': key, 'schema': schema.__name__,
                                                                   'api_called': False})
                raise BatchFailed(key, saved['error'])
            if not allow_batch and saved['status'] == 'discovery_fallback':
                raise StructuredResponseError('free_providers_unavailable', {'request_key': key, 'api_called': False})
            if not allow_batch:
                raise StructuredResponseError('free_discovery_in_progress', {'request_key': key})
            raise BatchPending(key)
        # Comment partitioning is an input contract, independent of whether a
        # free provider is enabled. Preserve existing stable parent/child keys.
        if allow_batch:
            from .latency_policy import enabled, parts, prepare, run_parts
            if enabled(self.settings):
                children = parts(self, key, options)
                if children:
                    return run_parts(self, key, children, schema, deadline, options)
        from .model_routing_policy import free_enabled
        if not free_enabled(self.settings):
            if not allow_batch:
                self.state.free_unavailable(key)
                raise StructuredResponseError('free_disabled_by_routing_mode', {'api_called':False, 'request_key':key})
            # Keep canonical identities; skip free catalog/latency/pacing work.
            self.state.enqueue(key, batch_options)
            self.state.backup(key, 'luna_primary_direct')
            self.state.event('paid_route_queued', key=key, provider='openai_direct',
                             model='gpt-6-luna', reason='luna_primary_direct')
            raise BatchPending(key)
        if allow_batch and enabled(self.settings):
            deadline = prepare(self, key, deadline)
        if allow_batch and deadline - time.monotonic() <= MINIMUM_WINDOW_SECONDS:
            defer(self.state, key)
        self.state.event('free_started', key=key, schema=schema.__name__)
        if _output_parent is not None:
            from .comment_contract import proven as proven_comment_contract
            self.state.event('output_recovery_started', key=key, parent_key=_output_parent,
                             reason='comment_id_mismatch' if proven_comment_contract(self.state, _output_parent)
                                 else 'max_output_tokens', schema=schema.__name__)
        attempts = 0
        carried = self.state.get('free_budget:' + key, {}) if allow_batch else {}
        truncated = bool(carried.get('truncated'))
        # max attempts is PER PROVIDER: one noisy catalog must not starve Groq/Gemini.
        for provider_index, provider in enumerate(('openrouter', 'groq', 'gemini')):
            if provider_index < carried.get('provider_index', 0):
                continue
            attempted = set(carried.get('attempted_models', [])) if provider_index == carried.get('provider_index') else set()
            if allow_batch and deadline - time.monotonic() <= MINIMUM_WINDOW_SECONDS:
                defer(self.state, key)
            provider_deadline = time.monotonic() + max(0, deadline - time.monotonic()) / (3 - provider_index)
            if provider_deadline - time.monotonic() <= 1:
                self.state.event('provider_skipped', key=key, provider=provider, reason='deadline')
                continue
            self._catalog_deadline = provider_deadline
            if self.state.get('cool:' + self.scope(provider), 0) > time.time():
                self.state.event('provider_skipped', key=key, provider=provider, reason='cooldown')
                continue
            models = [m for m in self.catalog(provider) if not self.state.model_excluded(provider, m)]
            if allow_batch and getattr(self.settings, 'llm_latency_policy_enabled', False):
                models = models[:1]  # Try another provider before spending the global attempt budget.
            if allow_batch and not models:
                # A failed/empty catalog is observed provider unavailability.
                # Do not restart the same slow catalog on every time slice.
                save_progress(self.state, key, provider_index + 1, set(), truncated=truncated)
            for model in models[:self.settings.llm_free_max_attempts]:
                if model in attempted or len(attempted) >= self.settings.llm_free_max_attempts:
                    continue
                remaining = provider_deadline - time.monotonic()
                if remaining <= 1:
                    break
                scope = self.scope(provider)
                reservation = None
                if provider == 'groq':
                    admitted, window, estimate, limit, available = groq_budget(
                        self.state, scope, model, options, self.settings)
                    if not admitted:
                        self.state.event('provider_skipped', key=key, provider=provider, model=model,
                                         reason='groq_token_budget', estimated_tokens=estimate,
                                         token_limit=limit, available_tokens=available)
                        continue
                    reservation = (estimate, window)
                interval = {'openrouter': 3.1, 'groq': 2.1, 'gemini': .1}[provider]
                if not self.state.reserve(scope, model, interval):
                    now = time.time()
                    delay = self.state.get('pace:' + scope, 0) - now
                    blocked = max(self.state.get('cool:' + scope, 0),
                                  self.state.get('cool:' + scope + ':' + model, 0)) > now
                    if blocked or delay <= 0 or delay > interval + .1 or delay + 1 >= remaining:
                        if reservation:
                            self.state.settle_tokens(scope, model, reservation[0], 0, reservation[1])
                        self.state.event('provider_skipped', key=key, provider=provider, model=model,
                                         reason='cooldown' if blocked else 'pacing_budget')
                        continue
                    time.sleep(delay)
                    if not self.state.reserve(scope, model, interval):
                        if reservation:
                            self.state.settle_tokens(scope, model, reservation[0], 0, reservation[1])
                        continue
                if allow_batch and getattr(self.settings, 'llm_latency_policy_enabled', False):
                    from .latency_policy import before_attempt
                    before_attempt(self, key)
                attempts += 1
                if allow_batch:
                    attempted.add(model)
                    save_progress(self.state, key, provider_index, attempted, truncated=truncated)
                started = time.monotonic()
                diagnostics = {'call_id': uuid.uuid4().hex, 'model': model,
                               'provider': provider, 'schema': schema.__name__, 'api_called': True,
                               'attempt': attempts, 'started_at': datetime.now(UTC).isoformat(),
                               'reasoning_effort': 'provider_default', 'billing_mode': 'free'}
                self.state.event('free_attempt', key=key, provider=provider, model=model,
                                 schema=schema.__name__, attempt=attempts)
                try:
                    # Recheck after catalog/pacing: neither is permission to call past grace.
                    decision = policy.decision(dispatch_context)
                    if not decision['allowed']:
                        policy.note(key, decision)
                        from .free_budget import defer
                        defer(self.state, key)
                    response = self._call(provider, model, options,
                                          min(max(.001, provider_deadline-time.monotonic()),
                                              self.settings.llm_free_timeout_seconds))
                    result = self._validate(response, schema, options, diagnostics)
                    mark_success(self.state, scope, model)
                    if reservation:
                        actual = (response.get('usage') or {}).get('total_tokens')
                        if isinstance(actual, (int, float)) and actual >= 0:
                            self.state.settle_tokens(scope, model, reservation[0], actual, reservation[1])
                    self.state.result(key, response)
                    clear_progress(self.state, key)
                    diagnostics.update(finished_at=datetime.now(UTC).isoformat(),
                                       duration_seconds=round(time.monotonic() - started, 6))
                    write_usage(self.settings, diagnostics, success=True)
                    self.state.event('free_completed', key=key, provider=provider, model=model)
                    log_runtime_event('llm_free_success', provider=provider, model=model,
                                      schema=schema.__name__, request_key=key)
                    return result
                except (httpx.HTTPError, StructuredResponseError, ValueError, KeyError, TypeError) as exc:
                    truncated = truncated or getattr(exc, 'reason', None) == 'max_output_tokens'
                    if allow_batch:
                        save_progress(self.state, key, provider_index, attempted, truncated=truncated)
                    if reservation and getattr(getattr(exc, 'response', None), 'status_code', None) == 413:
                        self.state.settle_tokens(scope, model, reservation[0], 0, reservation[1])
                    diagnostics.update(reason=getattr(exc, 'reason', type(exc).__name__),
                                       http_status=getattr(getattr(exc, 'response', None), 'status_code', None))
                    diagnostics.update(finished_at=datetime.now(UTC).isoformat(),
                                       duration_seconds=round(time.monotonic() - started, 6))
                    write_usage(self.settings, diagnostics, success=False)
                    self.state.event('free_error', key=key, provider=provider, model=model,
                                     **error_identity(exc))
                    try:
                        self._error(provider, model, exc)
                    except StructuredResponseError as policy_error:
                        clear_progress(self.state, key)
                        self.state.fail(key, policy_error.reason)
                        raise
                    log_runtime_event('llm_free_unavailable', provider=provider, model=model,
                                      reason=diagnostics['reason'], http_status=diagnostics['http_status'])
                finally:
                    diagnostics.update(finished_at=datetime.now(UTC).isoformat(),
                                       duration_seconds=round(time.monotonic() - started, 6))
            if allow_batch and len(attempted) >= self.settings.llm_free_max_attempts:
                save_progress(self.state, key, provider_index + 1, set(), truncated=truncated)
        if allow_batch and deadline - time.monotonic() <= MINIMUM_WINDOW_SECONDS:
            defer(self.state, key)
        clear_progress(self.state, key)
        if allow_batch and getattr(self.settings, 'llm_latency_policy_enabled', False):
            from .latency_policy import route_paid
            route_paid(self, key)
        if _output_parent is not None:
            from .paid_llm_backup import configured
            if not truncated and configured(self.settings):
                # The original Batch has a known terminal response. Never create
                # another Luna Batch or mark a request-specific output cap as an outage.
                self.state.backup(key, 'luna_output_limit')
                self.state.event('output_recovery_backup_queued', key=key,
                                 parent_key=_output_parent, reason='max_output_tokens')
                raise BatchPending(key)
            self.state.fail(key, 'max_output_tokens')
            raise StructuredResponseError('max_output_tokens', {'request_key': key})
        if not allow_batch:
            self.state.free_unavailable(key)
            self.state.event('discovery_fallback', key=key, reason='free_providers_unavailable')
            raise StructuredResponseError('free_providers_unavailable', {'request_key': key, 'api_called': False})
        self.state.enqueue(key, batch_options)
        self.state.event('batch_queued', key=key, model='gpt-6-luna', schema=schema.__name__)
        log_runtime_event('llm_batch_queued', model='gpt-6-luna', request_key=key,
                          schema=schema.__name__, message='무료 공급자 사용 불가: Luna Batch 대기열 등록')
        raise BatchPending(key)

    @staticmethod
    def _validate(response, schema, options, diagnostics):
        from .gpt_client import StructuredResponseError, _response_result
        result = _response_result(response, schema, diagnostics)
        if schema.__name__ in {'CommentBatchAnalysisOutput', 'ResearchCommentBatchAnalysisOutput'}:
            expected = [c['comment_id'] for c in json.loads(options['input'][1]['content'])['comments']]
            returned = [r.comment_id for r in result.results]
            if len(set(expected)) != len(expected):
                raise ValueError('입력 댓글 ID가 중복됩니다.')
            if len(returned) != len(expected) or set(returned) != set(expected):
                raise StructuredResponseError('comment_id_mismatch', {'model': options['model']})
        return result
