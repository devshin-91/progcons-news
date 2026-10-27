"""Bounded error/quota evidence; never persist raw provider bodies or prompts."""
from __future__ import annotations

import math
import re
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) and not isinstance(value, bool) else None
    except (ValueError, TypeError):
        return None


def identifier(value):
    return value if isinstance(value, str) and re.fullmatch(r"[\w.:/\-]{1,200}", value) else None


def duration(value):
    if not isinstance(value, str):
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", value):
        return float(value)
    parts = re.findall(r"(\d+(?:\.\d+)?)(ms|d|h|m|s)", value)
    if not parts or "".join(a+b for a, b in parts) != value:
        return None
    return sum(float(a)*{"ms": .001, "s": 1, "m": 60, "h": 3600, "d": 86400}[b] for a, b in parts)


def at_kst(timestamp):
    return datetime.fromtimestamp(timestamp, ZoneInfo("Asia/Seoul")).isoformat(timespec="seconds")


def response_evidence(response, *, now=None):
    if response is None:
        return {}
    now = time.time() if now is None else now
    data = {"http_status": response.status_code, "headers": {}, "quota_violations": []}
    for suffix in ("limit-requests", "remaining-requests", "limit-tokens", "remaining-tokens"):
        name = "x-ratelimit-" + suffix
        value = number(response.headers.get(name))
        if value is not None:
            data["headers"][name] = value
    for suffix in ("reset-requests", "reset-tokens"):
        name = "x-ratelimit-" + suffix
        seconds = duration(response.headers.get(name))
        if seconds is not None and 0 <= seconds <= 604800:
            data["headers"][name] = response.headers[name]
    retry = response.headers.get("retry-after")
    seconds = duration(retry)
    if retry and seconds is None:
        try:
            seconds = max(0, parsedate_to_datetime(retry).timestamp()-now)
        except (ValueError, TypeError, OverflowError):
            pass
    try:
        payload = response.json()
        error = payload.get("error", {}) if isinstance(payload, dict) else {}
    except ValueError:
        error = {}
    if not isinstance(error, dict):
        error = {}
    for name in ("code", "type", "status"):
        value = identifier(error.get(name))
        if value:
            data["provider_" + name] = value
    # Extract only named windows/numbers from messages, never save the message.
    message = error.get("message", "")
    if isinstance(message, str):
        data["limit_windows"] = sorted(set(re.findall(r"\b(?:ITPM|OTPM|TPM|RPM|TPD|RPD)\b", message)))
        for name in ("limit", "used", "requested"):
            found = re.search(r"\b" + name + r"\s*[:=]?\s*(\d+(?:\.\d+)?)", message, re.IGNORECASE)
            if found:
                data["reported_" + name] = number(found.group(1))
        found = re.search(r"(?:retry|try again) in\s+(\d+(?:\.\d+)?)(ms|s|m|h)\b", message, re.IGNORECASE)
        if found and seconds is None:
            seconds = duration(found.group(1) + found.group(2).lower())
    details = error.get("details")
    for detail in (details if isinstance(details, list) else [])[:20]:
        if not isinstance(detail, dict):
            continue
        if str(detail.get("@type", "")).endswith("RetryInfo"):
            delay = duration(detail.get("retryDelay"))
            if delay is not None:
                seconds = max(seconds or 0, delay)
        if str(detail.get("@type", "")).endswith("QuotaFailure"):
            violations = detail.get("violations")
            for violation in (violations if isinstance(violations, list) else [])[:20]:
                if not isinstance(violation, dict):
                    continue
                item = {k: identifier(violation.get(k)) for k in ("quotaMetric", "quotaId")}
                item["quotaValue"] = number(violation.get("quotaValue"))
                data["quota_violations"].append({k: v for k, v in item.items() if v is not None})
    if seconds is not None and 0 <= seconds <= 604800:
        data.update(retry_delay_seconds=seconds, suggested_retry_at_kst=at_kst(now+seconds),
                    retry_time_is_not_guaranteed_quota_reset=True)
    return data


def classify(provider, evidence, reason=None):
    status = evidence.get("http_status")
    if reason in {"max_output_tokens", "invalid_json", "json_validate_failed", "comment_id_mismatch"}:
        return "STRUCTURED_OUTPUT_OR_OUTPUT_BUDGET_PROBLEM"
    if evidence.get("provider_code") == "json_validate_failed":
        return "STRUCTURED_OUTPUT_OR_OUTPUT_BUDGET_PROBLEM"
    if status == 401:
        return "AUTHENTICATION_FAILED"
    if status == 402:
        return "PAYMENT_OR_CREDIT_REQUIRED"
    if status == 403:
        return "PERMISSION_OR_ACCESS_DENIED"
    if status in {404, 410}:
        return "MODEL_OR_ENDPOINT_UNAVAILABLE_FOR_THIS_KEY"
    if status == 413:
        return "REQUEST_TOO_LARGE_NOT_PROOF_OF_DAILY_EXHAUSTION"
    if status == 429:
        violations = evidence.get("quota_violations", [])
        if any(v.get("quotaValue") == 0 for v in violations):
            return "QUOTA_NOT_ALLOCATED"
        windows = set(evidence.get("limit_windows", []))
        names = " ".join(str(v.get("quotaId", ""))+" "+str(v.get("quotaMetric", "")) for v in violations).lower()
        if windows & {"RPD", "TPD"} or "perday" in names or "per_day" in names:
            return "DAILY_QUOTA_LIMIT_REACHED"
        headers = evidence.get("headers", {})
        if provider == "groq" and headers.get("x-ratelimit-remaining-requests") == 0:
            return "DAILY_REQUEST_LIMIT_REACHED"
        if (windows & {"TPM", "RPM", "ITPM", "OTPM"} or "perminute" in names or "per_minute" in names
                or (provider == "groq" and headers.get("x-ratelimit-remaining-tokens") == 0)):
            return "MINUTE_RATE_LIMIT_REACHED"
        return "RATE_LIMIT_WINDOW_NOT_EXPOSED"
    if status is not None and status >= 500:
        return "PROVIDER_SERVER_OR_CAPACITY_ERROR"
    if reason and ("Timeout" in reason or "Connect" in reason):
        return "NETWORK_OR_TIMEOUT_NOT_PROOF_OF_QUOTA_EXHAUSTION"
    return "REQUEST_FAILED_REQUIRES_REVIEW"
