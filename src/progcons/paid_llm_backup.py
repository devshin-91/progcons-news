"""Paid Haiku → Flash-Lite emergency inference after a proven Luna failure.

Invoked under the Batch worker's cross-process lock. Every inference attempt is
reserved durably before sending. Unknown outcomes never trigger another paid call.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from datetime import UTC, datetime

import httpx
from jsonschema import Draft202012Validator, ValidationError

from .free_llm_router import _gemini_response
from .gpt_client import StructuredResponseError
from .llm_state import RouterState, digest
from .runtime_logs import log_runtime_event
from .usage_audit import write_usage


def configured(settings):
    return settings.llm_paid_backup_enabled and bool(
        settings.anthropic_api_key or settings.gemini_paid_api_key)


def luna_scope(settings):
    return 'luna-outage:' + digest(settings.openai_api_key or '')[:16]


def unavailable(state, settings):
    state.set(luna_scope(settings), time.time() + settings.llm_luna_outage_cooldown_seconds)


def outage_active(state, settings):
    return state.get(luna_scope(settings), 0) > time.time()


def availability_error(code, status=None):
    code = str(code or '').lower()
    if any(x in code for x in ('policy', 'content_filter', 'invalid_prompt', 'refusal', 'safety')):
        return False
    return (status in {401, 402, 403, 404, 408, 429, 500, 502, 503, 504, 529}
            or code in {'server_error', 'internal_error', 'internal_server_error',
                        'service_unavailable', 'overloaded_error', 'rate_limit_exceeded',
                        'insufficient_quota', 'billing_hard_limit_reached', 'model_not_found',
                        'batch_expired', 'batch_cancelled', 'batch_request_failed',
                        'batch_failed', 'request_timeout', 'batch_create_http_401',
                        'batch_create_http_402', 'batch_create_http_403', 'batch_create_http_404',
                        'batch_create_http_429'})


def claude_schema(value):
    """Keep the grammar supported by Claude; enforce ALL original constraints locally."""
    if isinstance(value, list):
        return [claude_schema(v) for v in value]
    if not isinstance(value, dict):
        return value
    unsupported = {'minimum', 'maximum', 'exclusiveMinimum', 'exclusiveMaximum',
                   'minLength', 'maxLength', 'minItems', 'maxItems', 'multipleOf',
                   'pattern', 'format'}
    result = {k: claude_schema(v) for k, v in value.items() if k not in unsupported}
    removed = {k: v for k, v in value.items() if k in unsupported}
    if removed:
        result['description'] = (result.get('description', '') + '\nConstraints: ' + json.dumps(removed)).strip()
    return result


def validate_result(response, options):
    value = json.loads(response['output_text'])
    Draft202012Validator(options['text']['format']['schema']).validate(value)
    if options['text']['format']['name'] in {'CommentBatchAnalysisOutput', 'ResearchCommentBatchAnalysisOutput'}:
        expected = [c['comment_id'] for c in json.loads(options['input'][1]['content'])['comments']]
        returned = [c['comment_id'] for c in value['results']]
        if len(expected) != len(set(expected)) or len(returned) != len(expected) or set(returned) != set(expected):
            raise StructuredResponseError('comment_id_mismatch', {})
    return response


def _anthropic_response(payload):
    if payload.get('stop_reason') == 'refusal':
        raise StructuredResponseError('refusal', {})
    if payload.get('stop_reason') != 'end_turn':
        raise StructuredResponseError('max_output_tokens' if payload.get('stop_reason') == 'max_tokens'
                                      else 'missing_output', {})
    text = ''.join(c.get('text', '') for c in payload.get('content', []) if c.get('type') == 'text')
    usage = payload.get('usage') or {}
    input_tokens = usage.get('input_tokens')
    if input_tokens is not None:
        input_tokens += (usage.get('cache_read_input_tokens') or 0) + (usage.get('cache_creation_input_tokens') or 0)
    output_tokens = usage.get('output_tokens')
    return {'id': payload.get('id'), 'status': 'completed', 'output_text': text,
            'usage': {'input_tokens': input_tokens, 'output_tokens': output_tokens,
                      'total_tokens': input_tokens + output_tokens if input_tokens is not None and output_tokens is not None else None,
                      'input_tokens_details': {'cached_tokens': usage.get('cache_read_input_tokens'),
                                              'cache_write_tokens': usage.get('cache_creation_input_tokens')}}}


class PaidBackupWorker:
    def __init__(self, settings, *, http=None):
        self.settings = settings
        self.state = RouterState(settings)
        self.http = http or httpx.Client(timeout=settings.llm_paid_backup_timeout_seconds,
                                         follow_redirects=False)
        self._owns_http = http is None

    def close(self):
        if self._owns_http:
            self.http.close()

    def _credentials(self, provider):
        if provider == 'anthropic':
            return self.settings.anthropic_api_key, self.settings.llm_anthropic_backup_model
        return self.settings.gemini_paid_api_key, self.settings.llm_gemini_paid_backup_model

    def _scope(self, provider):
        key, _ = self._credentials(provider)
        return 'paid:' + provider + ':' + digest(key or '')[:16]

    def _preflight(self, provider, model, timeout):
        key, _ = self._credentials(provider)
        if provider == 'anthropic':
            if not re.fullmatch(r'claude-haiku-[a-z0-9.-]+', model):
                raise ValueError('Only the Haiku model line is allowed')
            headers = {'x-api-key': key, 'anthropic-version': '2023-06-01'}
            url = 'https://api.anthropic.com/v1/models/' + model
        else:
            if not re.fullmatch(r'gemini-[a-z0-9.-]*flash-lite(?:-[a-z0-9.-]+)?', model):
                raise ValueError('Only the Gemini Flash-Lite model line is allowed')
            headers = {'x-goog-api-key': key}
            url = 'https://generativelanguage.googleapis.com/v1beta/models/' + model
        cache = 'paid-model:' + self._scope(provider) + ':' + model
        if self.state.get(cache, 0) > time.time():
            return
        response = self.http.get(url, headers=headers, timeout=timeout)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or not (data.get('id') if provider == 'anthropic' else data.get('name')):
            raise ValueError('Model metadata unavailable')
        if provider == 'gemini_paid' and 'generateContent' not in data.get('supportedGenerationMethods', []):
            raise ValueError('Model does not support generateContent')
        self.state.set(cache, time.time() + self.settings.llm_catalog_ttl_seconds)

    def _call(self, provider, model, options, timeout):
        key, _ = self._credentials(provider)
        maximum = min(options['max_output_tokens'], self.settings.llm_paid_backup_max_output_tokens)
        system, user = options['input'][0]['content'], options['input'][1]['content']
        shape = options['text']['format']['schema']
        if provider == 'anthropic':
            body = {'model': model, 'system': system, 'messages': [{'role': 'user', 'content': user}],
                    'max_tokens': maximum, 'output_config': {'effort': 'low',
                        'format': {'type': 'json_schema', 'schema': claude_schema(shape)}}}
            response = self.http.post('https://api.anthropic.com/v1/messages', json=body,
                headers={'x-api-key': key, 'anthropic-version': '2023-06-01'}, timeout=timeout)
            response.raise_for_status()
            return _anthropic_response(response.json())
        config = {'maxOutputTokens': maximum, 'responseMimeType': 'application/json',
                  'responseJsonSchema': shape}
        if model.startswith('gemini-2.5-'):
            config['thinkingConfig'] = {'thinkingBudget': 0}
        body = {'systemInstruction': {'parts': [{'text': system}]},
                'contents': [{'role': 'user', 'parts': [{'text': user}]}], 'generationConfig': config}
        response = self.http.post('https://generativelanguage.googleapis.com/v1beta/models/' + model + ':generateContent',
                                   headers={'x-goog-api-key': key}, json=body, timeout=timeout)
        response.raise_for_status()
        return _gemini_response(response.json())

    def _reserve(self, key, provider, model):
        now = time.time()
        today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self.state.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM llm_paid_attempts WHERE request_key=? AND provider=?', (key, provider)).fetchone():
                return False
            count = db.execute('SELECT count(*) FROM llm_paid_attempts WHERE started>=?', (today,)).fetchone()[0]
            if count >= self.settings.llm_paid_backup_daily_request_limit:
                return None
            db.execute("INSERT INTO llm_paid_attempts (request_key,provider,model,status,started) VALUES (?,?,?,'running',?)",
                       (key, provider, model, now))
        return True

    def _attempt_done(self, key, provider, status, error=None):
        with self.state.db() as db:
            db.execute('UPDATE llm_paid_attempts SET status=?,error=?,finished=? WHERE request_key=? AND provider=?',
                       (status, error, time.time(), key, provider))

    def pump(self):
        result = {'completed': 0, 'failed': 0, 'deferred': 0, 'unknown': 0}
        if not configured(self.settings):
            return result
        deadline = time.monotonic() + self.settings.llm_paid_backup_tick_seconds
        with self.state.db() as db:
            # A killed worker could have sent a paid request before saving its result.
            db.execute("UPDATE llm_requests SET status='backup_unknown',error='paid_outcome_unknown' "
                       "WHERE status='backup_queued' AND key IN (SELECT request_key FROM llm_paid_attempts WHERE status='running')")
            jobs = [dict(row) for row in db.execute("SELECT * FROM llm_requests WHERE status='backup_queued' "
                'ORDER BY updated LIMIT ?', (self.settings.llm_paid_backup_jobs_per_tick,))]
        for row in jobs:
            if time.monotonic() >= deadline:
                break
            key = row['key']
            options = json.loads(row['options'])
            if time.time() - row['created'] > self.settings.llm_queued_input_retention_hours * 3600:
                self.state.fail(key, 'backup_input_expired')
                result['failed'] += 1
                continue
            if options.get('tools'):
                self.state.fail(key, 'paid_tools_disabled')
                result['failed'] += 1
                continue
            finished = False
            deferred = False
            for provider in ('anthropic', 'gemini_paid'):
                if time.monotonic() + 1 >= deadline:
                    deferred = True
                    break
                api_key, model = self._credentials(provider)
                if not api_key:
                    continue
                with self.state.db() as db:
                    previous = db.execute('SELECT status FROM llm_paid_attempts WHERE request_key=? AND provider=?',
                                          (key, provider)).fetchone()
                if previous:
                    continue
                if self.state.get('cool:' + self._scope(provider), 0) > time.time():
                    deferred = True
                    continue
                timeout = min(self.settings.llm_paid_backup_timeout_seconds, deadline - time.monotonic())
                try:
                    self._preflight(provider, model, timeout)
                except (httpx.HTTPError, ValueError, TypeError) as exc:
                    self.state.cooldown(self._scope(provider), None, 60)
                    log_runtime_event('llm_paid_preflight_unavailable', provider=provider, model=model,
                                      error_type=type(exc).__name__)
                    if isinstance(exc, httpx.TransportError) or availability_error(
                            None, getattr(getattr(exc, 'response', None), 'status_code', None)):
                        deferred = True
                    continue
                if time.monotonic() + 1 >= deadline:
                    deferred = True
                    break
                timeout = min(self.settings.llm_paid_backup_timeout_seconds, deadline - time.monotonic())
                reserved = self._reserve(key, provider, model)
                if reserved is None:
                    deferred = True
                    break
                if not reserved:
                    continue
                diagnostics = {'call_id': uuid.uuid4().hex, 'model': model, 'provider': provider,
                    'billing_mode': 'paid_backup', 'schema': options['text']['format']['name'],
                    'api_called': True, 'started_at': datetime.now(UTC).isoformat()}
                started = time.monotonic()
                try:
                    response = self._call(provider, model, options, timeout)
                    usage = response.get('usage') or {}
                    diagnostics['usage'] = {'input': usage.get('input_tokens'), 'output': usage.get('output_tokens'),
                        'total': usage.get('total_tokens'),
                        'cached_input': (usage.get('input_tokens_details') or {}).get('cached_tokens'),
                        'cache_write': (usage.get('input_tokens_details') or {}).get('cache_write_tokens'),
                        'reasoning': (usage.get('output_tokens_details') or {}).get('reasoning_tokens')}
                    validate_result(response, options)
                    # Persist result first. A crash here must not cause another paid call.
                    self.state.result(key, response)
                    self._attempt_done(key, provider, 'completed')
                    diagnostics['response_id'] = response.get('id')
                    finished = True
                    result['completed'] += 1
                except (httpx.HTTPError, StructuredResponseError, ValidationError, ValueError, KeyError, TypeError) as exc:
                    code = getattr(exc, 'reason', type(exc).__name__)
                    status = getattr(getattr(exc, 'response', None), 'status_code', None)
                    diagnostics.update(reason=code, http_status=status)
                    # Connect failures are safe to fail over; write/read timeouts are ambiguous.
                    ambiguous = isinstance(exc, httpx.TransportError) and not isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
                    blocked = isinstance(exc, StructuredResponseError) and exc.reason in {'refusal', 'policy_blocked', 'content_filter'}
                    if isinstance(exc, httpx.HTTPStatusError):
                        try:
                            error = exc.response.json().get('error') or {}
                            error_code = str(error.get('type') or error.get('code') or '').lower()
                            blocked = blocked or error_code in {'content_policy_violation', 'content_filter', 'invalid_prompt', 'safety'}
                        except (ValueError, AttributeError):
                            pass
                    self._attempt_done(key, provider, 'unknown' if ambiguous else 'failed', code)
                    if ambiguous:
                        with self.state.db() as db:
                            db.execute("UPDATE llm_requests SET status='backup_unknown',error='paid_outcome_unknown' WHERE key=?", (key,))
                        finished = True
                        result['unknown'] += 1
                    elif blocked:
                        self.state.fail(key, 'policy_blocked')
                        finished = True
                        result['failed'] += 1
                    elif status in {401, 402, 403, 429, 500, 502, 503, 504, 529} or isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
                        self.state.cooldown(self._scope(provider), None, 60)
                finally:
                    diagnostics.update(finished_at=datetime.now(UTC).isoformat(),
                                       duration_seconds=round(time.monotonic() - started, 6))
                    write_usage(self.settings, diagnostics, success=finished and not diagnostics.get('reason'))
                    log_runtime_event('llm_paid_backup', provider=provider, model=model, request_key=key,
                                      success=finished and not diagnostics.get('reason'), reason=diagnostics.get('reason'))
                if finished:
                    break
            if not finished:
                if deferred:
                    result['deferred'] += 1
                else:
                    self.state.fail(key, 'paid_backups_unavailable')
                    result['failed'] += 1
        return result
