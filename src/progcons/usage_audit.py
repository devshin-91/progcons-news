"""Append one safe usage record per real API attempt, independent of operation logs."""
from __future__ import annotations

import json
import logging
import os
import sqlite3
from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path

from .runtime_logs import _current_log, log_runtime_event

_task = ContextVar("api_usage_task", default=None)
CONTEXT_KEYS = ("topic_id", "article_id", "family_key", "research_run_id", "release_id", "job_id", "input_hash", "request_key",
                "workflow", "workload", "prompt_version", "metric_version", "sampling_version")
METRICS = ("input", "output", "total", "reasoning", "cached_input", "cache_write")


class ContextualGPT:
    def __init__(self, gpt, **context):
        self.context = {**(gpt.context if isinstance(gpt, ContextualGPT) else {}), **context}
        self.gpt = gpt.gpt if isinstance(gpt, ContextualGPT) else gpt

    def __getattr__(self, name):
        return getattr(self.gpt, name)

    def parse(self, **kwargs):
        token = _task.set({**(_task.get() or {}), **self.context})
        try:
            return self.gpt.parse(**kwargs)
        finally:
            _task.reset(token)


@contextmanager
def _append_lock(fd, *, platform=None):
    """Coordinate short JSONL appends across workers on Windows and POSIX."""
    if (platform or os.name) == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        try:
            os.lseek(fd, 0, os.SEEK_END)
            yield
        finally:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)


def write_usage(settings, diagnostics, *, success):
    if settings is None or not diagnostics.get("api_called"):
        return
    operation = _current_log.get()
    schema = diagnostics.get("schema", "")
    context = dict(_task.get() or {})
    context.update({k:v for k,v in diagnostics.items() if k in {*CONTEXT_KEYS,'cycle_id','category'} and v is not None})
    try:
        from .model_routing_policy import effective
        routing = effective(settings)
    except (OSError, ValueError, sqlite3.Error):
        routing = {}  # An observation failure must not turn a completed call into a retry.
    record = {
        "event": "api_usage", "timestamp": datetime.now(UTC).isoformat(),
        "environment": settings.api_usage_environment,
        "routing_mode": routing.get('mode'),
        "free_routing_enabled": routing.get('free_enabled'),
        "enabled_paid_fallbacks": routing.get('paid_fallbacks'),
        **{key: context.get(key) for key in CONTEXT_KEYS},
        "workload": "research" if schema.startswith("Research") else context.get("workload", "operations"),
        "role": operation.role if operation else None,
        "category": context.get("category") or (operation.category if operation else None),
        "cycle_id": context.get('cycle_id') or (operation.cycle_id if operation else None),
        "success": success,
        **{key: diagnostics.get(key) for key in (
            "call_id", "request_group_id", "request_index", "model", "schema", "attempt",
            "provider", "billing_mode", "batch_id",
            "is_retry", "retry_of_call_id", "response_id", "request_id",
            "started_at", "finished_at", "duration_seconds", "attempt_queue_seconds",
            "reason", "provider_error_code", "http_status", "reasoning_effort",
            "comment_count", "system_sha256", "input_sha256", "schema_sha256",
            "output_limit", "call_seconds", "queue_seconds")},
        "usage": {k: (diagnostics.get("usage") or {}).get(k) for k in METRICS},
        "usage_reported": any(v is not None for v in (diagnostics.get("usage") or {}).values()),
    }
    # Fixed keys only: never write API keys, raw prompts, source text or provider error bodies.
    root = settings.manager_agent_log_dir / "api_usage"
    from .config import PROJECT_ROOT
    if not root.is_absolute():
        root = PROJECT_ROOT / root
    try:
        root.mkdir(parents=True, exist_ok=True)
        data = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        fd = os.open(root / f"{settings.api_usage_environment}.jsonl",
                     os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
        try:
            with _append_lock(fd):
                if os.write(fd, data) != len(data):
                    raise OSError("incomplete audit append")
        finally:
            os.close(fd)
    except (OSError, ValueError, TypeError):
        logging.getLogger(__name__).warning("사용량 로그 저장 실패: 분석은 계속 진행합니다.")
        log_runtime_event("api_usage_log_error", level="WARNING",
                          message="사용량 로그 저장 실패", error_type="OSError")
        return
    log_runtime_event("api_usage_recorded", call_id=record["call_id"])


def summarize_usage(root, *, since=None, until=None):
    from zoneinfo import ZoneInfo
    groups, seen = defaultdict(lambda: {"requests": 0, "failed": 0, "retries": 0, "usage_missing": 0,
                                      "metrics": {}, "missing_fields": defaultdict(int)}), set()
    malformed = duplicates = 0
    paths = sorted(Path(root).rglob("*.jsonl"))
    for path in paths:
        with path.open(encoding="utf-8-sig") as source:
            for line in source:
                try:
                    row = json.loads(line)
                    stamp = datetime.fromisoformat(row["timestamp"])
                    if stamp.tzinfo is None:
                        raise ValueError("naive timestamp")
                    if row.get("event") != "api_usage":
                        continue
                    if (since and stamp < since) or (until and stamp >= until):
                        continue
                    identity = row["call_id"]
                    if not isinstance(identity, str) or not identity:
                        raise ValueError("missing identity")
                    if not isinstance(row.get("usage") or {}, dict):
                        raise TypeError("invalid usage")
                except (ValueError, TypeError, KeyError):
                    malformed += 1
                    continue
                if identity in seen:
                    duplicates += 1
                    continue
                seen.add(identity)
                group = (stamp.astimezone(ZoneInfo("Asia/Seoul")).date().isoformat(),
                         row.get("environment"), row.get("workload"), row.get("model"), row.get("schema"),
                         row.get("category"), row.get("workflow"), row.get("reasoning_effort"),
                         row.get("routing_mode"), row.get("free_routing_enabled"))
                total = groups[group]
                total["requests"] += 1
                total["failed"] += not row.get("success", False)
                total["retries"] += bool(row.get("is_retry", False))
                total["usage_missing"] += not row.get("usage_reported", False)
                for key in METRICS:
                    value = (row.get("usage") or {}).get(key)
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        total["metrics"][key] = total["metrics"].get(key, 0) + value
                    else:
                        total["missing_fields"][key] += 1
    return {"groups": [{**dict(zip(("date_kst", "environment", "workload", "model", "schema",
                                    "category", "workflow", "reasoning_effort", "routing_mode", "free_routing_enabled"), key)),
                         **value} for key, value in sorted(groups.items(), key=lambda pair: str(pair[0]))],
            "files": len(paths), "requests": len(seen), "malformed_lines": malformed,
            "duplicate_records_ignored": duplicates,
            "note": "API가 보고한 토큰만 합산; 미보고 값은 0이 아님. 캐시 토큰을 total에 재가산하지 않음.",
            "llm_calls": 0}
