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

from .llm_state import BatchFailed, BatchPending, RouterState, digest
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


def groq_free_ids(html):
    soup = BeautifulSoup(html, 'html.parser')
    if 'Free Plan Limits' not in soup.get_text(' ', strip=True):
        return set()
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
        return {r.find_all(['th', 'td'])[0].get_text(' ', strip=True) for r in data_rows
                if len(r.find_all(['th', 'td'])) >= 5}
    return set()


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
        raise StructuredResponseError('refusal', {})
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
        raise StructuredResponseError('refusal', {})
    candidates = payload.get('candidates') or []
    if not candidates:
        raise StructuredResponseError('missing_output', {})
    candidate = candidates[0]
    finish = candidate.get('finishReason')
    if finish in {'SAFETY', 'PROHIBITED_CONTENT', 'BLOCKLIST', 'RECITATION', 'SPII'}:
        raise StructuredResponseError('refusal', {})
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


class FreeFirstRouter:
    def __init__(self, settings, *, http=None):
        self.settings = settings
        self.state = RouterState(settings)
        self.http = http or httpx.Client(timeout=settings.llm_free_timeout_seconds,
                                         follow_redirects=False)
        self._owns_http = http is None

    def close(self):
        if self._owns_http:
            self.http.close()

    def _get(self, url, **kwargs):
        response = self.http.get(url, **kwargs)
        response.raise_for_status()
        return response

    def scope(self, provider):
        key = getattr(self.settings, provider + '_api_key') or ''
        return provider + ':' + digest(key)[:16]

    def catalog(self, provider):
        s = self.settings
        key = getattr(s, provider + '_api_key')
        if not key or (provider == 'groq' and not s.groq_free_plan_confirmed) or (
                provider == 'gemini' and not s.gemini_unbilled_project_confirmed):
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
                        free = groq_free_ids(self._get(GROQ_POLICY).text)
                        models = [m['id'] for m in active if m['id'] in free
                                  and not any(v in m['id'].lower() for v in
                                              ('guard', 'whisper', 'orpheus', 'tts'))
                                  and m.get('active', True)]
                self.state.set(cache_key, {'at': time.time(), 'models': sorted(set(models))})
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                # Never use an expired catalog after a refresh failure.
                log_runtime_event('llm_catalog_unverified', provider=provider,
                                  message='무료 제공 여부 확인 실패: 공급자를 건너뜁니다.')
                return []
        allowed = getattr(s, 'llm_' + provider + '_models')
        models = [m for m in models if not allowed or m in allowed]
        return self.state.rotate('rotation:' + self.scope(provider), models)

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
            response = self.http.post(URLS[provider] + '/' + model + ':generateContent',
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
        response = self.http.post(url, headers={'Authorization': 'Bearer ' + key},
                                  json=body, timeout=timeout)
        response.raise_for_status()
        return _chat_response(response.json())

    def _error(self, provider, model, exc):
        from .gpt_client import StructuredResponseError, retry_delay
        scope = self.scope(provider)
        if isinstance(exc, StructuredResponseError):
            if exc.reason in {'refusal', 'policy_blocked', 'content_filter'}:
                raise exc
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
                    'prohibited_content', 'invalid_prompt'}:
            raise StructuredResponseError('policy_blocked', {'provider': provider, 'model': model})
        if status in {401, 402, 403}:
            self.state.cooldown(scope, None, 86400)
        elif status == 429:
            metadata = error.get('metadata') or {} if isinstance(error, dict) else {}
            # OpenRouter platform quota is shared across its free models.
            global_limit = provider == 'openrouter' and not metadata.get('provider_name') and not metadata.get('provider_code')
            delay = max(60, retry_delay(exc))
            if response.headers.get('x-ratelimit-remaining') == '0':
                try:
                    reset = float(response.headers.get('x-ratelimit-reset', '0'))
                    if reset > 1e12:
                        reset /= 1000
                    delay = max(delay, reset - time.time())
                except ValueError:
                    pass
            self.state.cooldown(scope, None if global_limit else model, delay)
        else:
            self.state.cooldown(scope, model, 3600 if status in {404, 410} else 120)

    def request(self, *, schema, options, deadline):
        from .gpt_client import StructuredResponseError
        if options.get('tools'):
            raise StructuredResponseError('paid_tools_disabled', {'api_called': False})
        # Force EVERY paid fallback, including Manager/verification, to Luna Batch.
        batch_options = {**options, 'model': 'gpt-6-luna', 'reasoning': {'effort': 'none'}}
        key = digest({'routing_version': 1, 'options': batch_options})
        saved = self.state.claim_free(key, batch_options,
            max(0, deadline - time.monotonic()) + self.settings.llm_free_timeout_seconds * 2)
        if saved:
            if saved['status'] == 'completed':
                try:
                    return self._validate(json.loads(saved['result']), schema, options, {})
                except StructuredResponseError:
                    self.state.fail(key, 'invalid_saved_output')
                    raise
            if saved['status'] == 'failed':
                raise BatchFailed(key, saved['error'])
            raise BatchPending(key)
        attempts = 0
        # max attempts is PER PROVIDER: one noisy catalog must not starve Groq/Gemini.
        for provider_index, provider in enumerate(('openrouter', 'groq', 'gemini')):
            provider_deadline = time.monotonic() + max(0, deadline - time.monotonic()) / (3 - provider_index)
            models = self.catalog(provider)
            for model in models[:self.settings.llm_free_max_attempts]:
                remaining = provider_deadline - time.monotonic()
                if remaining <= 1:
                    break
                scope = self.scope(provider)
                interval = {'openrouter': 3.1, 'groq': 2.1, 'gemini': .1}[provider]
                if not self.state.reserve(scope, model, interval):
                    now = time.time()
                    delay = self.state.get('pace:' + scope, 0) - now
                    blocked = max(self.state.get('cool:' + scope, 0),
                                  self.state.get('cool:' + scope + ':' + model, 0)) > now
                    if blocked or delay <= 0 or delay > interval + .1 or delay + 1 >= remaining:
                        continue
                    time.sleep(delay)
                    if not self.state.reserve(scope, model, interval):
                        continue
                attempts += 1
                started = time.monotonic()
                diagnostics = {'call_id': uuid.uuid4().hex, 'model': model,
                               'provider': provider, 'schema': schema.__name__, 'api_called': True,
                               'attempt': attempts, 'started_at': datetime.now(UTC).isoformat(),
                               'reasoning_effort': 'provider_default', 'billing_mode': 'free'}
                try:
                    response = self._call(provider, model, options,
                                          min(remaining, self.settings.llm_free_timeout_seconds))
                    result = self._validate(response, schema, options, diagnostics)
                    self.state.result(key, response)
                    diagnostics.update(finished_at=datetime.now(UTC).isoformat(),
                                       duration_seconds=round(time.monotonic() - started, 6))
                    write_usage(self.settings, diagnostics, success=True)
                    log_runtime_event('llm_free_success', provider=provider, model=model,
                                      schema=schema.__name__, request_key=key)
                    return result
                except (httpx.HTTPError, StructuredResponseError, ValueError, KeyError, TypeError) as exc:
                    diagnostics.update(reason=getattr(exc, 'reason', type(exc).__name__),
                                       http_status=getattr(getattr(exc, 'response', None), 'status_code', None))
                    diagnostics.update(finished_at=datetime.now(UTC).isoformat(),
                                       duration_seconds=round(time.monotonic() - started, 6))
                    write_usage(self.settings, diagnostics, success=False)
                    try:
                        self._error(provider, model, exc)
                    except StructuredResponseError as policy_error:
                        self.state.fail(key, policy_error.reason)
                        raise
                    log_runtime_event('llm_free_unavailable', provider=provider, model=model,
                                      reason=diagnostics['reason'], http_status=diagnostics['http_status'])
                finally:
                    diagnostics.update(finished_at=datetime.now(UTC).isoformat(),
                                       duration_seconds=round(time.monotonic() - started, 6))
        self.state.enqueue(key, batch_options)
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
