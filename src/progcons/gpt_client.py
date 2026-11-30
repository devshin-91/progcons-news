from __future__ import annotations

import json
import random
import re
import sqlite3
import time
import uuid
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Protocol, TypeVar

from openai import APIConnectionError, APIStatusError, APITimeoutError, RateLimitError
from openai.lib._pydantic import to_strict_json_schema
from pydantic import BaseModel, ValidationError

from .api_limits import APITokenBudgetError, SharedAPILimiter
from .config import Settings
from .prompt_review import (
    PROMPT_REVIEW_VERSION,
    prompt_fingerprint,
    reviewed_system_prompt,
)
from .runtime_logs import log_runtime_event
from .usage_audit import write_usage

T = TypeVar("T", bound=BaseModel)


class StructuredGPT(Protocol):
    def parse(self, *, model: str, system_prompt: str, user_input: str, schema: type[T]) -> T: ...


class StructuredResponseError(RuntimeError):
    """A response failure with metadata only; never retain provider text or inputs."""

    def __init__(self, reason: str, diagnostics: dict):
        self.reason = reason
        self.diagnostics = {**diagnostics, "reason": reason}
        explanation = {
            "max_output_tokens": "출력 토큰 상한으로 응답이 중단됐습니다",
            "comment_id_mismatch": "댓글 결과 ID의 누락·중복 또는 허용되지 않은 ID가 있습니다",
            "policy_blocked": "OpenAI가 해당 요청을 정책 관련 사유로 거부했습니다. 자동 우회·재시도하지 않습니다",
            "refusal": "모델이 응답을 거절했습니다",
            "content_filter": "콘텐츠 필터로 응답이 중단됐습니다",
            "invalid_json": "완료된 응답이 요청 스키마와 일치하지 않습니다",
            "missing_output": "완료된 응답에 최종 구조화 결과가 없습니다",
            "request_budget_exceeded": "OpenAI 대기·호출·재시도 예산을 소진했습니다",
            "queue_budget_exceeded": "공유 OpenAI 대기열에서 호출 기회를 얻지 못했습니다",
            "token_budget_exceeded": "단일 요청이 공유 또는 서버 TPM 한도를 초과합니다",
        }.get(reason, "OpenAI 응답이 정상 완료되지 않았습니다")
        super().__init__(f"{explanation}. " + json.dumps(self.diagnostics, ensure_ascii=False))


@dataclass
class _RequestBudget:
    deadline: float
    max_calls: int = 3
    scope: str = "request"
    calls: int = 0
    queue_seconds: float = 0
    call_seconds: float = 0
    request_group_id: str = field(default_factory=lambda: uuid.uuid4().hex)


def _field(value, name, default=None):
    return value.get(name, default) if isinstance(value, dict) else getattr(value, name, default)


def _response_result(response, schema: type[T], diagnostics: dict) -> T:
    """Check completion before parsing: SDK parsing can hide interrupted output."""
    status = _field(response, "status", "completed")
    details = _field(response, "incomplete_details")
    diagnostics.update(status=status, response_id=_field(response, "id"),
                       request_id=_field(response, "_request_id"))
    usage = _field(response, "usage")
    diagnostics["usage"] = {
        "input": _field(usage, "input_tokens"), "output": _field(usage, "output_tokens"),
        "total": _field(usage, "total_tokens"),
        "reasoning": _field(_field(usage, "output_tokens_details"), "reasoning_tokens"),
        "cached_input": _field(_field(usage, "input_tokens_details"), "cached_tokens"),
        "cache_write": _field(_field(usage, "input_tokens_details"), "cache_write_tokens"),
    }
    if status != "completed":
        reason = _field(details, "reason") or _field(_field(response, "error"), "code") or status
        raise StructuredResponseError(reason, diagnostics)
    texts = []
    for item in _field(response, "output", []) or []:
        if _field(item, "type") != "message":
            continue
        for content in _field(item, "content", []) or []:
            if _field(content, "type") == "refusal":
                raise StructuredResponseError("refusal", diagnostics)
            if (_field(content, "type") == "output_text"
                    and _field(item, "phase") in {None, "final_answer"}):
                texts.append(_field(content, "text", ""))
    parsed = _field(response, "output_parsed")
    if isinstance(parsed, schema):
        return parsed
    # output_text is useful for clients without output items. Never treat a
    # commentary/analysis phase as the final answer when output items exist.
    text = "".join(texts) if _field(response, "output") else _field(response, "output_text", "")
    if not text:
        raise StructuredResponseError("missing_output", diagnostics)
    try:
        return schema.model_validate_json(text)
    except ValidationError as exc:
        diagnostics["validation"] = [{"path": list(e["loc"]), "type": e["type"]}
            for e in exc.errors(include_input=False, include_url=False)[:5]]
        diagnostics["json_truncated"] = any(e["type"] == "json_invalid" and
            "EOF" in str(e.get("ctx", {}).get("error", "")) for e in exc.errors(include_input=False))
        raise StructuredResponseError("invalid_json", diagnostics) from None


def _duration(value: str) -> float:
    value = value.strip()
    try:
        return max(0, float(value))
    except ValueError:
        parts = re.findall(r"([0-9.]+)\s*(ms|s|m|h)", value)
        return sum(float(number) * {"ms": .001, "s": 1, "m": 60, "h": 3600}[unit]
                   for number, unit in parts)


def retry_delay(exc: Exception) -> float:
    """Honor provider headers and the TPM delay embedded in OpenAI's error message."""
    headers = getattr(getattr(exc, "response", None), "headers", {})
    delays = []
    if headers.get("retry-after-ms"):
        delays.append(_duration(headers["retry-after-ms"]) / 1000)
    if headers.get("retry-after"):
        value = headers["retry-after"]
        try:
            delays.append(max(0, float(value)))
        except ValueError:
            try:
                stamp = parsedate_to_datetime(value)
                delays.append(max(0, (stamp - datetime.now(UTC)).total_seconds()))
            except (TypeError, ValueError, OverflowError):
                pass
    for name in ("x-ratelimit-reset-tokens", "x-ratelimit-reset-project-tokens",
                 "x-ratelimit-reset-requests", "x-ratelimit-reset-project-requests"):
        if headers.get(name):
            delays.append(_duration(headers[name]))
    match = re.search(r"try again in\s+([0-9.]+\s*(?:ms|s|m|h))", str(exc), re.IGNORECASE)
    if match:
        delays.append(_duration(match[1]))
    return max(delays, default=0)


def _retryable(exc: Exception) -> bool:
    if isinstance(exc, RateLimitError):
        body = getattr(exc, "body", {}) or {}
        if isinstance(body, dict):
            body = body.get("error", body)
            if isinstance(body, dict) and body.get("code") in {"insufficient_quota", "billing_hard_limit_reached", "credit_balance_exhausted"}:
                return False
        return True
    return isinstance(exc, (APIConnectionError, APITimeoutError)) or (
        isinstance(exc, APIStatusError) and exc.status_code in {502, 503, 504})


class OpenAIResponsesGPT:
    def __init__(self, api_key: str, *, settings: Settings | None = None,
                 timeout_seconds: float | None = None, reasoning_effort: str | None = None,
                 max_attempts: int = 3, deadline: float | None = None):
        if not api_key:
            raise ValueError("OPENAI_API_KEY가 필요합니다.")
        from openai import OpenAI

        self.timeout = timeout_seconds or (settings.openai_request_timeout_seconds if settings else 120)
        self.client = OpenAI(api_key=api_key, timeout=self.timeout, max_retries=0)
        self.reasoning_effort = reasoning_effort
        self.settings = settings
        self.max_attempts = max(1, max_attempts)
        self.wait_seconds = settings.openai_request_wait_seconds if settings else 600
        self.max_output_tokens = settings.openai_max_output_tokens if settings else 12_000
        self.comment_request_batch_size = settings.openai_comment_request_batch_size if settings else 10
        self.search_max_tool_calls = settings.agent_search_max_tool_calls if settings else 2
        self.limiter = SharedAPILimiter(settings, api_key) if settings else None
        self.deadline = deadline

    def _request(self, *, schema: type[T], budget: _RequestBudget,
                 reduce_batch: bool = False, **options) -> T:
        from .bounded_recovery import active
        bounded = active()
        if bounded is not None:
            return bounded.request(schema=schema, options=options, deadline=budget.deadline)
        if self.settings and self.settings.llm_routing_mode == "free_first_batch":
            from .free_llm_router import FreeFirstRouter
            router = FreeFirstRouter(self.settings)
            try:
                return router.request(schema=schema, options=options, deadline=budget.deadline)
            finally:
                router.close()
        model = options["model"]
        from .credit_pause import pause, paused
        if paused(getattr(self, "settings", None)):
            raise StructuredResponseError("insufficient_quota", {
                "model": model, "schema": schema.__name__, "billing_pause": True,
                "provider_error_code": "insufficient_quota", "api_called": False})
        expected_ids = None
        if schema.__name__ in {"CommentBatchAnalysisOutput", "ResearchCommentBatchAnalysisOutput"}:
            payload = json.loads(options["input"][1]["content"])
            expected_ids = [item["comment_id"] for item in payload["comments"]]
            if len(expected_ids) != len(set(expected_ids)):
                raise ValueError("입력 댓글 ID가 중복됩니다.")
            # Stable schema across batches. Exact membership, duplicates and
            # missing IDs are checked below before accepting ANY result.
            options = {**options, "text": deepcopy(options["text"])}
            shape = options["text"]["format"]["schema"]
            results_schema = shape["properties"]["results"]
            item_schema = results_schema["items"]
            if "$ref" in item_schema:
                item_schema = shape["$defs"][item_schema["$ref"].split("/")[-1]]
            # Bound generation only: older cached results remain readable.
            properties = item_schema["properties"]
            properties["target"]["maxLength"] = 48
            properties["theme"]["maxLength"] = 48
            properties["keywords"]["items"]["maxLength"] = 32
        structured_retries = 0
        local_attempt = 0
        previous_call_id = None
        while local_attempt < self.max_attempts and budget.calls < budget.max_calls:
            estimate = (len(str(options["input"]).encode("utf-8")) + 2) // 3 + options["max_output_tokens"]
            diagnostics = {"model": model, "schema": schema.__name__,
                           "call_id": uuid.uuid4().hex, "api_called": False,
                           "request_group_id": budget.request_group_id,
                           "is_retry": local_attempt > 0,
                           "retry_of_call_id": previous_call_id,
                           "reasoning_effort": options.get("reasoning", {}).get("effort", "model_default"),
                           "comment_count": len(expected_ids) if expected_ids is not None else None,
                           "system_sha256": prompt_fingerprint(options["input"][0]["content"]),
                           "input_sha256": prompt_fingerprint(options["input"][1]["content"]),
                           "schema_sha256": prompt_fingerprint(json.dumps(options["text"], sort_keys=True)),
                           "estimated_tokens": estimate,
                           "output_limit": options["max_output_tokens"], "attempt": local_attempt + 1,
                           "prompt_review_version": PROMPT_REVIEW_VERSION,
                           "prompt_sha256": prompt_fingerprint(options["input"][0]["content"]),
                           "request_index": budget.calls + 1,
                           "budget_scope": budget.scope,
                           "remaining_budget_seconds": round(max(0, budget.deadline - time.monotonic()), 3)}
            queued_at = time.monotonic()
            admitted = False
            log_runtime_event("api_queued", message="OpenAI 요청 대기", **diagnostics)
            admission = self.limiter.admission(model, estimate, deadline=budget.deadline,
                timeout=self.timeout) if self.limiter else nullcontext([None])
            try:
                with admission as usage:
                    admitted = True
                    budget.queue_seconds += time.monotonic() - queued_at
                    remaining = budget.deadline - time.monotonic()
                    if remaining <= 0:
                        raise StructuredResponseError("request_budget_exceeded", diagnostics)
                    if paused(getattr(self, "settings", None)):
                        raise StructuredResponseError("insufficient_quota", {
                            **diagnostics, "billing_pause": True,
                            "provider_error_code": "insufficient_quota"})
                    budget.calls += 1
                    local_attempt += 1
                    diagnostics["attempt"] = local_attempt
                    diagnostics["api_called"] = True
                    log_runtime_event("api_request", message="OpenAI 호출", **diagnostics)
                    diagnostics["started_at"] = datetime.now(UTC).isoformat()
                    diagnostics["attempt_queue_seconds"] = round(time.monotonic() - queued_at, 6)
                    previous_call_id = diagnostics["call_id"]
                    started = time.monotonic()
                    try:
                        send_options = dict(options)
                        if model in {"gpt-6-luna", "gpt-6-sol"}:
                            send_options["input"] = [
                                {"role": "developer", "content": [{"type": "input_text",
                                    "text": options["input"][0]["content"],
                                    "prompt_cache_breakpoint": {"mode": "explicit"}}]},
                                options["input"][1]]
                            send_options["extra_body"] = {"prompt_cache_options": {"mode": "explicit"}}
                        raw_client = getattr(self.client.responses, "with_raw_response", None)
                        if raw_client is None:  # Lightweight test/custom SDK adapters.
                            response = self.client.responses.create(timeout=min(self.timeout, remaining), **send_options)
                        else:
                            raw = raw_client.create(timeout=min(self.timeout, remaining), **send_options)
                            self._observe_limits(model, raw.headers, diagnostics,
                                request_id=usage[1] if len(usage) > 1 else None)
                            response = raw.parse()
                    except RateLimitError as exc:
                        # Failed searches can consume more than our preflight
                        # estimate. Keep the provider's observed reservation.
                        requested = re.search(r"Requested\s+(\d+)", str(exc))
                        if requested:
                            usage[0] = int(requested[1])
                        raise
                    finally:
                        elapsed = time.monotonic() - started
                        budget.call_seconds += elapsed
                        diagnostics["finished_at"] = datetime.now(UTC).isoformat()
                        diagnostics["duration_seconds"] = round(elapsed, 6)
                    usage[0] = _field(_field(response, "usage"), "total_tokens")
                    diagnostics.update(queue_seconds=round(budget.queue_seconds, 3),
                                       call_seconds=round(budget.call_seconds, 3))
                    result = _response_result(response, schema, diagnostics)
                    if expected_ids is not None:
                        returned = [item.comment_id for item in result.results]
                        if len(returned) != len(expected_ids) or set(returned) != set(expected_ids):
                            raise StructuredResponseError("comment_id_mismatch", {
                                **diagnostics, "expected_count": len(expected_ids),
                                "returned_count": len(returned),
                                "missing_count": len(set(expected_ids) - set(returned)),
                                "foreign_count": len(set(returned) - set(expected_ids)),
                                "duplicate_count": len(returned) - len(set(returned))})
                    log_runtime_event("api_response", message="구조화 응답 완료", **diagnostics)
                    write_usage(getattr(self, "settings", None), diagnostics, success=True)
                    return result
            except Exception as exc:
                if not admitted:
                    budget.queue_seconds += time.monotonic() - queued_at
                diagnostics.update(queue_seconds=round(budget.queue_seconds, 3),
                                   call_seconds=round(budget.call_seconds, 3))
                if isinstance(exc, StructuredResponseError):
                    diagnostics.update(exc.diagnostics)
                else:
                    diagnostics["reason"] = type(exc).__name__
                    diagnostics["http_status"] = getattr(exc, "status_code", None)
                diagnostics.update(getattr(exc, "sqlite_state_diagnostics", {}))
                if isinstance(exc, APIStatusError):
                    self._observe_limits(model, exc.response.headers, diagnostics)
                    body = getattr(exc, "body", {}) or {}
                    error = body.get("error", body) if isinstance(body, dict) else {}
                    code = error.get("code") if isinstance(error, dict) else None
                    diagnostics["provider_error_code"] = code
                    pause(getattr(self, "settings", None), code)
                    diagnostics["request_id"] = getattr(exc, "request_id", None)
                    if code == "invalid_prompt":
                        exc = StructuredResponseError("policy_blocked", diagnostics)
                if isinstance(exc, TimeoutError) and not admitted:
                    exc = StructuredResponseError("queue_budget_exceeded", diagnostics)
                if isinstance(exc, APITokenBudgetError):
                    exc = StructuredResponseError("token_budget_exceeded", diagnostics)
                exc.diagnostics = diagnostics
                log_runtime_event("api_error", message="OpenAI 요청 실패", level="WARNING", **diagnostics)
                write_usage(getattr(self, "settings", None), diagnostics, success=False)
                repairable = (isinstance(exc, StructuredResponseError)
                    and exc.reason in {"max_output_tokens", "invalid_json", "missing_output", "comment_id_mismatch", "token_budget_exceeded"})
                if reduce_batch and ((repairable and getattr(exc, "reason", None) != "comment_id_mismatch") or isinstance(exc, APITimeoutError)):
                    raise exc from None
                if repairable and not structured_retries and local_attempt < self.max_attempts and budget.calls < budget.max_calls:
                    structured_retries += 1
                    if getattr(exc, "reason", None) == "max_output_tokens" and expected_ids is None:
                        # Rich article/briefing schemas may need more than their
                        # usual cap. One retry can use the configured ceiling;
                        # its larger reservation is recalculated before admission.
                        options["max_output_tokens"] = self.max_output_tokens
                    options["input"] = [dict(item) for item in options["input"]]
                    options["input"][0]["content"] += (
                        "\n이전 응답이 완료된 구조화 결과가 아니었다. JSON 스키마만 반환하라. "
                        "중복 설명을 없애고 각 문장을 짧게 작성하되 필수 항목과 모든 입력 ID를 유지하라. "
                        "허용 ID를 각각 정확히 한 번 반환하고 다른 ID·중복·누락을 만들지 마라.")
                    log_runtime_event("api_retry", message="구조화 결과를 간결하게 재작성", level="WARNING",
                                      model=model, schema=schema.__name__, attempt=budget.calls)
                    continue
                if not _retryable(exc):
                    raise exc from None
                delay = max(retry_delay(exc), min(8, 2 ** (local_attempt - 1))) + random.uniform(.05, .3)
                # Update the common cooldown even when this caller has no retries left.
                if self.limiter and isinstance(exc, (RateLimitError, APIStatusError)):
                    self.limiter.cooldown(model, delay)
                if local_attempt >= self.max_attempts or budget.calls >= budget.max_calls or time.monotonic() + delay >= budget.deadline:
                    raise
                log_runtime_event("api_retry", message=f"{type(exc).__name__}: 요청 재시도 대기",
                                  level="WARNING", model=model, schema=schema.__name__,
                                  attempt=budget.calls, wait_seconds=delay)
                time.sleep(delay)
        raise StructuredResponseError("request_budget_exceeded", {"model": model, "schema": schema.__name__,
            "attempts": budget.calls, "queue_seconds": round(budget.queue_seconds, 3),
            "call_seconds": round(budget.call_seconds, 3)})

    def _observe_limits(self, model, headers, diagnostics, *, request_id=None):
        if self.limiter is None:
            return
        try:
            observed = self.limiter.observe_headers(model, headers, request_id=request_id)
            if observed:
                diagnostics["provider_limits"] = observed
        except (OSError, TimeoutError, sqlite3.Error) as exc:
            log_runtime_event("api_headers_state_error", level="WARNING",
                message="서버 한도 관측 저장 실패: 기존 공유 예산을 유지합니다.", error_type=type(exc).__name__)

    def _output_limit(self, schema, effort, count=None):
        # Reasoning consumes the same output cap; keep its existing allowance.
        if schema.__name__ in {"EditionBriefing", "MainSelection"}:
            return min(self.max_output_tokens, 8000)
        if effort != "none":
            return self.max_output_tokens
        limits = {"ArticleAnalysisOutput": 4000, "TopicAnalysisOutput": 6500,
                  "VerificationOutput": 4000, "ArticleFramingOutput": 4000,
                  "TopicFramingOutput": 6500, "ReaderBriefing": 2500}
        if count is not None:
            return min(self.max_output_tokens, 1000 + 500 * count)
        return min(self.max_output_tokens, limits.get(schema.__name__, self.max_output_tokens))

    def _budget(self) -> _RequestBudget:
        request_deadline = time.monotonic() + self.wait_seconds
        cycle_deadline = self.deadline if self.deadline is not None else float("inf")
        return _RequestBudget(min(request_deadline, cycle_deadline), max_calls=self.max_attempts,
                              scope="cycle" if cycle_deadline <= request_deadline else "request")

    @staticmethod
    def _format(schema):
        return {"format": {"type": "json_schema", "name": schema.__name__, "strict": True,
                           "schema": to_strict_json_schema(schema)}}

    def parse(self, *, model: str, system_prompt: str, user_input: str, schema: type[T]) -> T:
        # GPT-5 mini keeps its model default; Luna analysis explicitly uses none.
        effort = self.reasoning_effort or ("none" if model == "gpt-6-luna" else None)
        options = dict(model=model,
            input=[{"role": "system", "content": reviewed_system_prompt(system_prompt) +
                    "\n요청 JSON 스키마만 반환하라. 설명은 짧은 핵심 문장으로 쓰고 중복을 피하라. "
                    "필수 항목·입력 ID·근거 ID를 생략하거나 새로 만들지 마라."},
                   {"role": "user", "content": user_input}],
            text=self._format(schema), max_output_tokens=self._output_limit(schema, effort), store=False,
            **({"reasoning": {"effort": effort}} if effort else {}))
        payload = None
        if schema.__name__ in {"CommentBatchAnalysisOutput", "ResearchCommentBatchAnalysisOutput"}:
            options["input"][0]["content"] += (
                "\ntarget와 theme은 짧은 명사구로 작성하라(각 20자 정도). "
                "댓글마다 장문의 해설을 넣지 말고, 모든 입력 comment_id를 정확히 한 번씩 반환하라.")
            try:
                payload = json.loads(user_input)
            except (TypeError, ValueError):
                pass
        comments = payload.get("comments") if isinstance(payload, dict) else None
        if isinstance(comments, list):
            options["max_output_tokens"] = self._output_limit(schema, effort, len(comments))
        can_split = isinstance(comments, list) and len(comments) > 1 and self.max_attempts >= 3
        budget = self._budget()
        if can_split:
            # Each smaller request has its own retry allowance. The original
            # wall-time deadline still covers ALL requests and split retries.
            budget.max_calls = self.max_attempts * len(comments)
        if can_split and len(comments) > self.comment_request_batch_size:
            parts = [comments[i:i + self.comment_request_batch_size]
                     for i in range(0, len(comments), self.comment_request_batch_size)]
            if parts:
                log_runtime_event("api_batch_split", message="댓글 출력량을 줄여 나눠 분석", model=model,
                    schema=schema.__name__, cause="proactive_output_budget", original_count=len(comments),
                    split_counts=[len(part) for part in parts])
                return self._comment_parts(schema, budget, options, payload, parts)
        try:
            return self._request(schema=schema, budget=budget, reduce_batch=can_split, **options)
        except (StructuredResponseError, APITimeoutError) as exc:
            if (not can_split
                    or (isinstance(exc, StructuredResponseError)
                        and exc.reason not in {"max_output_tokens", "invalid_json", "missing_output", "comment_id_mismatch", "token_budget_exceeded"})):
                raise
            midpoint = len(comments) // 2
            log_runtime_event("api_batch_split", message="댓글 배치를 나눠 재시도", level="WARNING",
                model=model, schema=schema.__name__, original_count=len(comments),
                split_counts=[midpoint, len(comments) - midpoint])
            return self._comment_parts(schema, budget, options, payload,
                                       [comments[:midpoint], comments[midpoint:]])

    def _comment_parts(self, schema, budget, options, payload, parts):
        results = []
        pending = []
        for part in parts:
            child = {**payload, "comments": part}
            child_options = {**options, "input": [options["input"][0],
                {"role": "user", "content": json.dumps(child, ensure_ascii=False)}]}
            child_options["max_output_tokens"] = self._output_limit(schema,
                options.get("reasoning", {}).get("effort"), len(part))
            try:
                output = self._request(schema=schema, budget=budget, reduce_batch=len(part) > 1, **child_options)
            except Exception as exc:  # enqueue independent comment parts before deferring
                from .llm_state import BatchPending
                if isinstance(exc, BatchPending):
                    pending.append(exc)
                    continue
                if not isinstance(exc, (StructuredResponseError, APITimeoutError)):
                    raise
                if (len(part) <= 1 or (isinstance(exc, StructuredResponseError)
                        and exc.reason not in {"max_output_tokens", "invalid_json", "missing_output", "comment_id_mismatch", "token_budget_exceeded"})):
                    raise
                midpoint = len(part) // 2
                log_runtime_event("api_batch_split", message="실패한 댓글 배치만 더 작게 재시도", level="WARNING",
                    model=options["model"], schema=schema.__name__, original_count=len(part),
                    cause=getattr(exc, "reason", type(exc).__name__),
                    split_counts=[midpoint, len(part) - midpoint])
                output = self._comment_parts(schema, budget, options, payload,
                                             [part[:midpoint], part[midpoint:]])
            results.extend(output.results)
        if pending:
            raise pending[0]
        return schema.model_validate({"results": results})

    def search(self, *, model: str, system_prompt: str, user_input: str, schema: type[T]) -> T:
        """Discovery hints use live search; only the evidence pipeline publishes facts."""
        return self._request(schema=schema, budget=self._budget(), model=model,
            input=[{"role": "system", "content": reviewed_system_prompt(system_prompt)},
                   {"role": "user", "content": user_input}],
            tools=[{"type": "web_search", "search_context_size": "low"}], tool_choice="required",
            max_tool_calls=self.search_max_tool_calls,
            reasoning={"effort": self.reasoning_effort or "medium"}, text=self._format(schema),
            max_output_tokens=min(self.max_output_tokens, 8000 if model == "gpt-6-luna" else 12_000),
            store=False)
