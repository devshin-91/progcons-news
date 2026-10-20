"""Opt-in Streamlit execution timings; these are not browser paint timings."""
from __future__ import annotations

import json
import logging
import os
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import wraps
from html import escape
from pathlib import Path

from . import __version__

_current = ContextVar("progcons_screen_span", default=None)
_PARTS = {"navigation", "data_read", "home_render", "detail_render", "issue_cards",
          "perspectives", "comments", "sources", "chart_build"}


@dataclass
class ScreenSpan:
    render_id: str
    run_id: str
    page: dict
    mode: str
    prefix_ms: float | None
    navigation_mode: str = "links"
    runtime_version: str | None = None
    outcome: str = "ok"
    parts: dict = field(default_factory=dict)
    reads: list = field(default_factory=list)
    wall_ms: float = 0

    def marker(self):
        attrs = {"render": self.render_id, "run": self.run_id, "outcome": self.outcome,
                 "navigation": self.navigation_mode,
                 **{key: str(self.page.get(key, "")) for key in ("menu", "topic", "date", "slot", "theme")}}
        return '<span style="display:none" ' + ' '.join(
            f'data-progcons-{key}="{escape(str(value), quote=True)}"'
            for key, value in attrs.items()) + '></span>'


def attach_read(trace_id, duration_ms, operation):
    span = _current.get()
    if span is not None and len(span.reads) < 32:
        span.reads.append({"trace_id": trace_id, "duration_ms": round(duration_ms, 4),
                           "operation": operation})


@contextmanager
def screen_part(name):
    span = _current.get()
    if span is None:
        yield
        return
    if name not in _PARTS:
        raise ValueError("unknown screen timing part")
    start = time.perf_counter()
    try:
        yield
    finally:
        row = span.parts.setdefault(name, {"calls": 0, "total_ms": 0.0})
        row["calls"] += 1
        row["total_ms"] += (time.perf_counter() - start) * 1000


def screen_component(name):
    def decorate(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            with screen_part(name):
                return function(*args, **kwargs)
        return wrapped
    return decorate


@contextmanager
def trace_screen(settings, *, page, mode, prefix_ms=None, navigation_mode="links", runtime_version=None):
    path = getattr(settings, "progcons_screen_trace_file", "")
    if not path:
        yield None
        return
    span = ScreenSpan(uuid.uuid4().hex, settings.progcons_read_trace_run, page, mode, prefix_ms,
                      navigation_mode=navigation_mode, runtime_version=runtime_version)
    token = _current.set(span)
    start, stamp = time.perf_counter(), datetime.now(UTC).isoformat()
    error_type = None
    try:
        yield span
    except BaseException as exc:
        span.outcome, error_type = "interrupted", type(exc).__name__
        raise
    finally:
        span.wall_ms = (time.perf_counter() - start) * 1000
        _current.reset(token)
        row = {"timestamp_utc": stamp, "version": __version__, "pid": os.getpid(),
               "render_id": span.render_id, "run_id": span.run_id, "page": span.page,
               "mode": mode, "outcome": span.outcome, "error_type": error_type,
               "navigation_mode": span.navigation_mode,
               "streamlit_version": span.runtime_version,
               "fragment_wall_ms": round(span.wall_ms, 4),
               "script_prefix_ms": round(prefix_ms, 4) if prefix_ms is not None else None,
               "parts": {name: {**value, "total_ms": round(value["total_ms"], 4)}
                         for name, value in span.parts.items()}, "reads": span.reads}
        # Diagnostic errors must not change the application's result.
        try:
            target = Path(path).expanduser()
            target.parent.mkdir(parents=True, exist_ok=True)
            data = (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                if os.write(descriptor, data) != len(data):
                    raise OSError("partial screen diagnostic write")
            finally:
                os.close(descriptor)
        except OSError as exc:
            logging.getLogger(__name__).warning("Screen diagnostic write failed (%s)", type(exc).__name__)
