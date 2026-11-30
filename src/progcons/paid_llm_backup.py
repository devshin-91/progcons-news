"""Paid Haiku → Flash-Lite emergency inference after a proven Luna failure.

Invoked under the Batch worker's cross-process lock. Every inference attempt is
reserved durably before sending. Unknown outcomes never trigger another paid call.
"""
from __future__ import annotations

import json
import re
import threading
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
    from .model_routing_policy import providers
    credentials = {'openai_direct':settings.openai_api_key,
                   'anthropic':settings.anthropic_api_key, 'gemini_paid':settings.gemini_paid_api_key}
    # Luna is primary, independent of the historical backup master flag.
    return any(credentials[p] for p in providers(settings))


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
    from .comment_contract import validate
    validate(response, options)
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


_SAFE_CODE = re.compile(r'[\w.:/\[\]-]{1,120}')


def provider_error_fields(response):
    """Non-content diagnostics from a provider HTTP error body (candidate87).

    Keeps the error type/code/param. The message is kept only when it is short, ASCII-only
    and carries no quoted value, so a prompt or comment text cannot leak into the ledger.
    """
    try:
        payload = response.json().get('error') or {}
    except (ValueError, AttributeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    out = {}
    for key, field in (('error_type', 'type'), ('error_code', 'code'), ('parameter', 'param')):
        value = payload.get(field)
        if isinstance(value, str) and _SAFE_CODE.fullmatch(value):
            out[key] = value
    message = payload.get('message')
    if (isinstance(message, str) and 0 < len(message) <= 200 and message.isascii()
            and not any(ch in message for ch in '"\'`')):
        out['error_message'] = message
    return out


def safety_identifier(options):
    """OpenAI `safety_identifier`(candidate110): 지원 권고에 따라 '작업 유형'이 아니라 **이슈(토픽) 단위**의 안정적인 해시.
    입력 JSON의 topic.label(공개된 기사 제목)을 해시하며 댓글 작성자·개인 정보는 쓰지 않는다. 같은 이슈는 항상 같은 값이고
    토픽 정보가 없으면 작업 유형(스키마 이름)으로 대체한다. 요청 키·입력 hash 계산 이후 전송 직전에만 붙는다."""
    import hashlib
    label = None
    try:
        payload = json.loads(options['input'][1]['content'])
        topic = payload.get('topic') if isinstance(payload, dict) else None
        label = topic.get('label') if isinstance(topic, dict) else None
    except Exception:
        label = None
    if label:
        seed = 'progcons-news:topic:' + str(label).strip()[:300]
    else:
        fmt = (options.get('text') or {}).get('format') or {}
        seed = 'progcons-news:task:' + str(fmt.get('name') or 'unknown')[:64]
    return hashlib.sha256(seed.encode('utf-8')).hexdigest()[:48]


class PaidBackupWorker:
    # The provider's request id belongs to one call; concurrent calls must not overwrite each other's.
    @property
    def _server_request_id(self):
        return getattr(self._tls, 'request_id', None)

    @_server_request_id.setter
    def _server_request_id(self, value):
        self._tls.request_id = value

    def __init__(self, settings, *, http=None):
        self._tls = threading.local()
        self.settings = settings
        self.state = RouterState(settings)
        self.http = http or httpx.Client(timeout=settings.llm_paid_backup_timeout_seconds,
                                         follow_redirects=False)
        self._owns_http = http is None

    def close(self):
        if self._owns_http:
            self.http.close()

    def _route_event(self, kind, key, **details):
        self.state.event(kind, key=key, **details)
        from .analysis_live import call
        call(self.settings, kind, key, **details)

    def _credentials(self, provider):
        if provider == 'openai_direct':
            return self.settings.openai_api_key, 'gpt-6-luna'
        if provider == 'anthropic':
            return self.settings.anthropic_api_key, self.settings.llm_anthropic_backup_model
        from .paid_model_gate import model
        return self.settings.gemini_paid_api_key, model(self.settings, self.state)

    def _scope(self, provider):
        key, _ = self._credentials(provider)
        return 'paid:' + provider + ':' + digest(key or '')[:16]

    def _preflight(self, provider, model, timeout):
        key, _ = self._credentials(provider)
        if provider == 'openai_direct':
            return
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

    def _call(self, provider, model, options, timeout, client_request_id=None):
        self._server_request_id = None
        from .comment_contract import transport
        options = transport(options, enums=provider != 'gemini_paid')
        key, _ = self._credentials(provider)
        maximum = min(options['max_output_tokens'], self.settings.llm_paid_backup_max_output_tokens)
        if provider == 'openai_direct':
            # Fixed official endpoint, no SDK retries, same durable paid-attempt reservation.
            body = {**options, 'model': model, 'max_output_tokens': maximum, 'store': False,
                    'safety_identifier': safety_identifier(options)}   # candidate109: OpenAI support 권고, 요청 키·입력 hash에는 영향 없음
            headers = {'Authorization': 'Bearer ' + key}
            if client_request_id and re.fullmatch(r'[\w-]{1,128}', client_request_id):
                headers['X-Client-Request-Id'] = client_request_id     # candidate91: findable in OpenAI logs/support
            response = self.http.post('https://api.openai.com/v1/responses', json=body,
                headers=headers, timeout=timeout)
            self._server_request_id = response.headers.get('x-request-id')
            response.raise_for_status()
            data = response.json()
            if data.get('status') != 'completed':
                usage = data.get('usage') or {}
                raise StructuredResponseError('max_output_tokens' if
                    (data.get('incomplete_details') or {}).get('reason') == 'max_output_tokens'
                    else 'missing_output', {'usage':{'input':usage.get('input_tokens'),
                        'output':usage.get('output_tokens'), 'total':usage.get('total_tokens'),
                        'reasoning':(usage.get('output_tokens_details') or {}).get('reasoning_tokens')}})
            all_chunks = [part for item in data.get('output', []) for part in item.get('content', [])]
            if any(part.get('type') == 'refusal' for part in all_chunks):
                raise StructuredResponseError('refusal', {})
            chunks = [part for item in data.get('output', [])
                      if item.get('type', 'message') == 'message'
                      and item.get('phase') in {None, 'final_answer'}
                      for part in item.get('content', [])]
            text = ''.join(part.get('text', '') for part in chunks if part.get('type') == 'output_text')
            if not data.get('output'):
                text = data.get('output_text') or ''
            if not text:
                raise StructuredResponseError('missing_output', {})
            data['output_text'] = text
            return data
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

    def _reserve(self, key, provider, model, *, tick_deadline=None):
        from .dispatch_policy import DispatchPolicy
        policy = DispatchPolicy(self.settings, self.state)
        from .paid_call_window import note, timeout
        seconds,reason = timeout(self.settings,policy.for_key(key),tick_deadline=tick_deadline)
        if seconds is None:
            note(self.settings,self.state,key,reason)
            return None
        context = policy.metadata(key)
        now = time.time()
        today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self.state.db() as db:
            db.execute('BEGIN IMMEDIATE')
            from .operations_policy import issue_budget_blocked
            if issue_budget_blocked(self.settings, self.state, context, db):
                return None
            row = db.execute('SELECT status,result,group_id FROM llm_requests WHERE key=?', (key,)).fetchone()
            if not row or row['status'] != 'backup_queued' or row['result'] is not None:
                return False
            group = db.execute('SELECT status FROM llm_batches WHERE id=?', (row['group_id'],)).fetchone()
            if group and group[0] not in {'completed', 'failed', 'expired', 'cancelled'}:
                return None
            if db.execute('SELECT 1 FROM llm_paid_attempts WHERE request_key=? AND provider=?', (key, provider)).fetchone():
                return False
            count = db.execute('SELECT count(*) FROM llm_paid_attempts WHERE started>=?', (today,)).fetchone()[0]
            from .paid_budget_policy import unlimited
            if not unlimited(db) and count >= self.settings.llm_paid_backup_daily_request_limit:
                return None
            seconds,reason = timeout(self.settings,policy.for_key(key),tick_deadline=tick_deadline)
            if seconds is None:
                return None
            from .fresh_policy import reserve_paid
            if not reserve_paid(db, context):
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
        _count_lock = threading.Lock()

        def bump(name):
            with _count_lock:
                result[name] += 1
        if not configured(self.settings):
            return result
        from .operations_policy import current, fair_order
        operations = current(self.settings, self.state)
        seconds = min(self.settings.llm_paid_backup_tick_seconds, operations['paid_tick_seconds']) if operations else self.settings.llm_paid_backup_tick_seconds
        limit = operations['paid_jobs_per_tick'] if operations else self.settings.llm_paid_backup_jobs_per_tick
        deadline = time.monotonic() + seconds
        from .fresh_policy import read as fresh_state
        from .fresh_policy import request_filter
        suffix, scope_args = request_filter(fresh_state(self.settings, self.state))
        with self.state.db() as db:
            # A killed worker could have sent a paid request before saving its result.
            db.execute("UPDATE llm_requests SET status='backup_unknown',error='paid_outcome_unknown' "
                       "WHERE status='backup_queued' AND key IN (SELECT request_key FROM llm_paid_attempts WHERE status='running')"+suffix, scope_args)
            jobs = [dict(row) for row in db.execute("SELECT * FROM llm_requests WHERE status='backup_queued' "
                'ORDER BY updated')]
        from .completion_policy import enabled, paid_budget
        if enabled(self.settings):
            budget = paid_budget(self.settings, self.state)
            result['budget'] = budget
            self.state.set('paid_budget_status_v28', budget)
            if budget['blocked']:
                result['blocked_reason'] = 'paid_daily_limit'
                result['deferred'] = len(jobs)
                marker = 'paid_budget_held_v28:' + budget['resets_at']
                if self.state.get(marker) != budget['limit']:
                    self.state.set(marker, budget['limit'])
                    self.state.event('paid_budget_held', **budget)
                return result
        # Existing free expiry rule, applied before admission so held rows still expire.
        live = []
        for row in jobs:
            if time.time() - row['created'] > self.settings.llm_queued_input_retention_hours * 3600:
                self.state.fail(row['key'], 'backup_input_expired')
                result['failed'] += 1
            else:
                live.append(row)
        jobs = live
        from .dispatch_policy import DispatchPolicy
        policy = DispatchPolicy(self.settings, self.state)
        jobs = policy.select(jobs)
        from .request_owner_admission import admitted
        jobs, owner_held = admitted(self.settings, jobs, policy.metadata)
        if owner_held:
            from .paid_call_window import note as hold_note
            for held_key, held_reason in owner_held:
                hold_note(self.settings, self.state, held_key, held_reason)
            result['owner_held'] = len(owner_held)
        if operations:
            jobs = fair_order(self.state, jobs, policy.metadata)
            self.state.set('operations_fair_turn_v38', self.state.get('operations_fair_turn_v38', 0)+1)
        from .dispatch_priority import primary_first
        jobs = primary_first(jobs, policy.metadata, self.settings)
        jobs = jobs[:limit]
        def process(row):
            if time.monotonic() >= deadline:
                return
            key = row['key']
            options = json.loads(row['options'])
            if time.time() - row['created'] > self.settings.llm_queued_input_retention_hours * 3600:
                self.state.fail(key, 'backup_input_expired')
                bump('failed')
                return
            if options.get('tools'):
                self.state.fail(key, 'paid_tools_disabled')
                bump('failed')
                return
            from .comment_contract import input_ids
            try:
                input_ids(options)
            except StructuredResponseError as exc:
                self.state.fail(key, exc.reason)
                from .comment_contract import ID_FIELDS
                self.state.event('paid_attempt_failed', key=key, reason=exc.reason,
                    **{k:v for k,v in exc.diagnostics.items() if k in ID_FIELDS})
                bump('failed')
                return
            finished = False
            deferred = False
            from .model_routing_policy import providers as ordered_providers
            providers = ordered_providers(self.settings)
            for provider in providers:
                from .paid_call_window import note
                from .paid_call_window import timeout as call_timeout
                timeout,held_reason = call_timeout(self.settings,policy.for_key(key),tick_deadline=deadline)
                if timeout is None:
                    note(self.settings,self.state,key,held_reason)
                    deferred = True
                    break
                api_key, model = self._credentials(provider)
                if not api_key or self.state.model_excluded('openai' if provider == 'openai_direct' else provider, model):
                    self._route_event('paid_provider_skipped', key, provider=provider, model=model,
                        reason='api_key_missing' if not api_key else 'model_excluded')
                    continue
                with self.state.db() as db:
                    previous = db.execute('SELECT status FROM llm_paid_attempts WHERE request_key=? AND provider=?',
                                          (key, provider)).fetchone()
                if previous:
                    self._route_event('paid_provider_skipped', key, provider=provider, model=model,
                        reason='provider_already_attempted')
                    continue
                if self.state.get('cool:' + self._scope(provider), 0) > time.time():
                    self._route_event('paid_provider_skipped', key, provider=provider, model=model,
                        reason='availability_cooldown')
                    deferred = True
                    continue
                try:
                    self._preflight(provider, model, timeout)
                except (httpx.HTTPError, ValueError, TypeError) as exc:
                    self.state.cooldown(self._scope(provider), None, 60)
                    self._route_event('paid_provider_skipped', key, provider=provider, model=model,
                        reason='model_preflight_unavailable', error_type=type(exc).__name__,
                        http_status=getattr(getattr(exc, 'response', None), 'status_code', None))
                    log_runtime_event('llm_paid_preflight_unavailable', provider=provider, model=model,
                                      error_type=type(exc).__name__)
                    if isinstance(exc, httpx.TransportError) or availability_error(
                            None, getattr(getattr(exc, 'response', None), 'status_code', None)):
                        deferred = True
                    continue
                decision = policy.for_key(key)
                timeout,held_reason = call_timeout(self.settings,decision,tick_deadline=deadline)
                if timeout is None:
                    note(self.settings,self.state,key,held_reason)
                    deferred = True
                    break
                if self.state.model_excluded('openai' if provider == 'openai_direct' else provider, model):
                    continue
                from .output_budget import bind, comment_rows
                call_options = bind(self.state, key, provider, self.settings, options)
                reserved = self._reserve(key, provider, model, tick_deadline=deadline)
                if reserved is None:
                    deferred = True
                    break
                if not reserved:
                    continue
                self._route_event('paid_provider_selected', key, provider=provider, model=model,
                    reason='luna_primary' if provider == 'openai_direct' else 'paid_availability_fallback')
                self.state.set('paid_admission_hold_v39:'+key,None)
                diagnostics = {'call_id': uuid.uuid4().hex, 'model': model, 'provider': provider,
                    'billing_mode': 'paid_backup', 'schema': options['text']['format']['name'],
                    'api_called': True, 'started_at': datetime.now(UTC).isoformat(),
                    'output_limit':call_options['max_output_tokens'],
                    'comment_count':len(comment_rows(options) or [])}
                diagnostics.update(request_key=key, **{k:v for k,v in policy.metadata(key).items()
                    if k in {'cycle_id','release_id','topic_id','job_id','input_hash','category','workflow','workload'}})
                self.state.event('paid_output_budget', key=key, provider=provider, model=model,
                    token_limit=call_options['max_output_tokens'],
                    count=diagnostics['comment_count'])
                from .analysis_live import call as live_call
                live_call(self.settings,'paid_started',key,provider=provider,model=model,
                          output_limit=diagnostics['output_limit'],comment_count=diagnostics['comment_count'])
                started = time.monotonic()
                try:
                    if provider == 'openai_direct':
                        from .moderation_shadow import start as _moderation_shadow
                        _moderation_shadow(self.settings, key, call_options)   # candidate110: 기록만, 호출 경로 비차단
                    response = self._call(provider, model, call_options, timeout, client_request_id=diagnostics['call_id'])
                    server_id = getattr(self, '_server_request_id', None)
                    if server_id and re.fullmatch(r'[\w-]{1,120}', server_id):
                        diagnostics['request_id'] = server_id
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
                    bump('completed')
                except (httpx.HTTPError, StructuredResponseError, ValidationError, ValueError, KeyError, TypeError) as exc:
                    code = getattr(exc, 'reason', type(exc).__name__)
                    failure_usage = (getattr(exc, 'diagnostics', None) or {}).get('usage')
                    if isinstance(failure_usage, dict):
                        diagnostics['usage'] = failure_usage
                    if code == 'max_output_tokens':
                        self.state.event('paid_output_truncated', key=key, provider=provider,
                            model=model, token_limit=call_options['max_output_tokens'],
                            count=diagnostics['comment_count'])
                    status = getattr(getattr(exc, 'response', None), 'status_code', None)
                    diagnostics.update(reason=code, http_status=status)
                    contract = {k:v for k,v in (getattr(exc, 'diagnostics', None) or {}).items()
                        if k in {'expected_ids','returned_ids','missing_ids','unexpected_ids','duplicate_ids'}}
                    if isinstance(exc, httpx.HTTPStatusError):
                        try:
                            payload = exc.response.json().get('error') or {}
                            value = str(payload.get('status') or payload.get('type') or payload.get('code') or '')
                            if re.fullmatch(r'[\w.-]{1,120}', value):
                                diagnostics['provider_error_code'] = value
                        except (ValueError, AttributeError):
                            pass
                    _headers = getattr(getattr(exc, 'response', None), 'headers', {})
                    request_id = _headers.get('x-request-id') or _headers.get('request-id') or getattr(self, '_server_request_id', None)
                    if request_id and re.fullmatch(r'[\w-]{1,120}', request_id):
                        diagnostics['request_id'] = request_id
                    self.state.event('paid_attempt_failed', key=key, provider=provider, model=model,
                        reason=code, http_status=status, provider_error_code=diagnostics.get('provider_error_code'),
                        request_id=diagnostics.get('request_id'), **contract,
                        **(provider_error_fields(getattr(exc, 'response', None)) if isinstance(exc, httpx.HTTPStatusError) else {}))
                    # Connect failures are safe to fail over; write/read timeouts are ambiguous.
                    ambiguous = isinstance(exc, httpx.TransportError) and not isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
                    blocked = isinstance(exc, StructuredResponseError) and exc.reason in {'refusal', 'policy_blocked', 'content_filter'}
                    if isinstance(exc, httpx.HTTPStatusError):
                        try:
                            error = exc.response.json().get('error') or {}
                            error_code = str(error.get('type') or error.get('code') or '').lower()
                            blocked = blocked or error_code in {'content_policy_violation', 'content_filter', 'safety'}
                        except (ValueError, AttributeError):
                            pass
                    self._attempt_done(key, provider, 'unknown' if ambiguous else 'failed', code)
                    if ambiguous:
                        with self.state.db() as db:
                            db.execute("UPDATE llm_requests SET status='backup_unknown',error='paid_outcome_unknown' WHERE key=?", (key,))
                        finished = True
                        bump('unknown')
                    elif blocked:
                        # One refused/flagged request is that request's problem, not the model's. Excluding the model
                        # failed every later request as paid_backups_unavailable (2026-11-15 03:22, cycle 88).
                        if getattr(self.settings, 'llm_paid_backup_exclude_model_on_block', False):
                            self.state.exclude_model('openai' if provider == 'openai_direct' else provider, model, 'policy_blocked')
                        else:
                            self.state.event('request_blocked_model_kept', key=key, provider=provider, model=model, reason=code)
                        self.state.fail(key, code)
                        bump('failed')
                        finished = True
                    elif status in {401, 402, 403, 404, 429, 500, 502, 503, 504, 529} or isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
                        self.state.cooldown(self._scope(provider), None, 60)
                    else:
                        # A schema/content failure is not provider unavailability.
                        # Keep normal output-recovery handling, without switching
                        # providers under the guise of an outage.
                        self.state.fail(key, 'comment_id_mismatch' if code == 'comment_id_mismatch' else
                            'max_output_tokens' if code == 'max_output_tokens' else 'invalid_paid_output')
                        bump('failed')
                        finished = True
                finally:
                    diagnostics.update(finished_at=datetime.now(UTC).isoformat(),
                                       duration_seconds=round(time.monotonic() - started, 6))
                    write_usage(self.settings, diagnostics, success=finished and not diagnostics.get('reason'))
                    log_runtime_event('llm_paid_backup', provider=provider, model=model, request_key=key,
                                      success=finished and not diagnostics.get('reason'), reason=diagnostics.get('reason'),
                                      output_limit=diagnostics['output_limit'], comment_count=diagnostics['comment_count'])
                    live_call(self.settings,'paid_result',key,provider=provider,model=model,
                        output_limit=diagnostics['output_limit'],comment_count=diagnostics['comment_count'],
                        success=bool(finished and not diagnostics.get('reason')), reason=diagnostics.get('reason'),
                        http_status=diagnostics.get('http_status'), provider_error_code=diagnostics.get('provider_error_code'),
                        duration_seconds=diagnostics['duration_seconds'])
                if finished:
                    break
            if not finished:
                if deferred:
                    bump('deferred')
                else:
                    with self.state.db() as db:
                        truncated = db.execute("SELECT 1 FROM llm_paid_attempts WHERE request_key=? "
                                               "AND status='failed' AND error='max_output_tokens' LIMIT 1",
                                               (key,)).fetchone()
                        mismatch = db.execute("SELECT 1 FROM llm_paid_attempts WHERE request_key=? "
                            "AND status='failed' AND error='comment_id_mismatch' LIMIT 1", (key,)).fetchone()
                        invalid = db.execute("SELECT 1 FROM llm_paid_attempts WHERE request_key=? "
                            "AND provider='openai_direct' AND status='failed' AND error IN ('JSONDecodeError','invalid_json','missing_output') LIMIT 1", (key,)).fetchone()
                    self.state.fail(key, 'comment_id_mismatch' if mismatch else 'max_output_tokens' if truncated else
                                    'invalid_paid_output' if invalid and enabled(self.settings) else 'paid_backups_unavailable')
                    bump('failed')
        conc = max(1, int(getattr(self.settings, 'llm_paid_backup_concurrency', 1)))
        if conc == 1:
            for row in jobs:
                if time.monotonic() >= deadline:
                    break
                process(row)
        else:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=conc, thread_name_prefix='paid-call') as pool:
                list(pool.map(process, jobs))
        return result
