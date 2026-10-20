"""Opt-in reader diagnostics. Never records SQL, parameters, bodies or credentials."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import event

from . import __version__
from .screen_trace import attach_read

log = logging.getLogger(__name__)
_current: ContextVar[ReadSpan | None] = ContextVar("progcons_read_span", default=None)
_listeners_lock = threading.Lock()
TRACE_HEADER = "X-Progcons-Read-Trace"
_STAGES = frozenset({"backend_open", "local_settings", "db_import", "engine_build",
                     "loader_import", "cache_import", "cache_read", "redis_client",
                     "redis_generation", "redis_get", "cache_decode", "database_load"})


def config_fingerprint(settings) -> str | None:
    if not hasattr(settings, "database_url"):
        return None
    names = ("database_url", "redis_url", "feed_cache_namespace",
             "home_shared_snapshot_enabled", "home_auto_refresh_seconds", "feed_timezone",
             "category_agents_enabled", "manager_fixed_briefing_schedule", "manager_cycle_hours",
             "rights_profile", "rights_dataset_confirmed")
    values = {name: getattr(settings, name, None) for name in names}
    return hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()


@dataclass
class ReadSpan:
    source: str
    transport: str
    operation: str
    run_id: str
    trace_id: str
    backend_config: str | None = None
    sql_observed: bool = False
    sql_queries: int = 0
    sql_errors: int = 0
    sql_ms: float = 0.0
    stages: list[dict] = field(default_factory=list)
    local_backend_lazy: bool | None = None
    engine_initialized: bool | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


def request_headers() -> dict[str, str]:
    span = _current.get()
    return {TRACE_HEADER: span.trace_id} if span else {}


def _before_cursor(_conn, _cursor, _statement, _parameters, context, _many):
    span = _current.get()
    if span is not None:
        context._progcons_read_span = (span, time.perf_counter())
        with span._lock:
            span.sql_queries += 1


def _finish_cursor(context, *, failed=False):
    pending = getattr(context, "_progcons_read_span", None)
    if pending is not None:
        del context._progcons_read_span
        span, began = pending
        with span._lock:
            span.sql_ms += (time.perf_counter() - began) * 1000
            span.sql_errors += int(failed)


def _after_cursor(_conn, _cursor, _statement, _parameters, context, _many):
    _finish_cursor(context)


def _cursor_error(context):
    if context.execution_context is not None:
        _finish_cursor(context.execution_context, failed=True)


def observe_engine(engine, settings=None) -> None:
    """Install once per Engine; request-local ContextVars isolate concurrent reads."""
    span = _current.get()
    if span is None or (span.source == "ui" and span.transport == "api"):
        return
    with _listeners_lock:
        if not event.contains(engine, "before_cursor_execute", _before_cursor):
            event.listen(engine, "before_cursor_execute", _before_cursor)
            event.listen(engine, "after_cursor_execute", _after_cursor)
            event.listen(engine, "handle_error", _cursor_error)
    span.sql_observed = True
    span.engine_initialized = True
    if settings is not None:
        span.backend_config = config_fingerprint(settings)


def observe_factory(factory, settings) -> None:
    """Observe a reader factory without opening its deferred engine on a cache hit.

    The deferred factory installs SQL listeners before exposing its engine/session.
    A cache-only read is observed even when it never needs an SQL engine.
    """
    span = _current.get()
    if span is None:
        return
    span.local_backend_lazy = bool(settings.progcons_local_backend_lazy)
    if hasattr(factory, "peek_engine"):
        engine = factory.peek_engine()
        span.engine_initialized = engine is not None
        span.sql_observed = True
        span.backend_config = config_fingerprint(settings)
        if engine is not None:
            observe_engine(engine, settings)
    else:
        observe_engine(factory.kw["bind"], settings)


@contextmanager
def read_stage(name: str):
    """Inclusive timings inside one read; no separate rows, data or query text."""
    span = _current.get()
    if span is None:
        yield
        return
    if name not in _STAGES:
        raise ValueError("unknown reader timing stage")
    began = time.perf_counter()
    error_type = None
    try:
        yield
    except BaseException as exc:
        error_type = type(exc).__name__
        raise
    finally:
        stage = {"name": name, "duration_ms": round((time.perf_counter() - began) * 1000, 4),
                 "error_type": error_type}
        with span._lock:
            if len(span.stages) < 32:
                span.stages.append(stage)


def _append(path: str, row: dict) -> None:
    """One append write per short JSON row; a failed diagnostic never fails a read."""
    try:
        target = Path(path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        data = (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            if os.write(fd, data) != len(data):
                raise OSError("partial diagnostic write")
        finally:
            os.close(fd)
    except OSError as exc:
        log.warning("Reader diagnostic write failed (%s)", type(exc).__name__)


@contextmanager
def trace_read(settings, *, source: str, transport: str, operation: str,
               engine=None, trace_id: str | None = None):
    path = getattr(settings, "progcons_read_trace_file", "")
    if not path:
        yield None
        return
    incoming = trace_id if trace_id and re.fullmatch(r"[0-9a-f]{32}", trace_id) else None
    span = ReadSpan(source, transport, operation,
                    getattr(settings, "progcons_read_trace_run", ""),
                    incoming or uuid.uuid4().hex, config_fingerprint(settings))
    token = _current.set(span)
    began, stamp = time.perf_counter(), datetime.now(UTC).isoformat()
    error_type = None
    try:
        if engine is not None:
            observe_engine(engine, settings)
        yield span
    except BaseException as exc:
        error_type = type(exc).__name__
        raise
    finally:
        duration = (time.perf_counter() - began) * 1000
        if source == "ui":
            attach_read(span.trace_id, duration, operation)
        _current.reset(token)
        _append(path, {
            "timestamp_utc": stamp, "version": __version__, "pid": os.getpid(),
            "source": span.source, "transport": span.transport, "operation": span.operation,
            "run_id": span.run_id, "trace_id": span.trace_id,
            "backend_config_sha256": span.backend_config,
            "local_backend_lazy": span.local_backend_lazy,
            "engine_initialized": span.engine_initialized,
            "duration_ms": round(duration, 4), "error_type": error_type,
            "sql_observed": span.sql_observed,
            "sql_queries": span.sql_queries if span.sql_observed else None,
            "sql_errors": span.sql_errors if span.sql_observed else None,
            "sql_ms": round(span.sql_ms, 4) if span.sql_observed else None,
            "stages": span.stages,
        })
