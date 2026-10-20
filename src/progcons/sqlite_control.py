"""Bounded SQLite lock waits for host-local control storage, not user data."""
from __future__ import annotations

import sqlite3
import time

from .runtime_logs import log_runtime_event


def state_operation(action, *, deadline: float, operation: str, scope: str):
    """Retry one busy statement without replaying its transaction or API call."""
    logged = False
    while True:
        try:
            return action()
        except sqlite3.Error as exc:
            code = getattr(exc, "sqlite_errorcode", None)
            details = {"state_backend": "sqlite", "state_scope": scope,
                       "state_operation": operation, "sqlite_errorcode": code,
                       "sqlite_errorname": getattr(exc, "sqlite_errorname", None)}
            exc.sqlite_state_diagnostics = details
            # Extended codes include their primary code in the low byte. A
            # stale WAL snapshot cannot recover by retrying the same statement.
            retryable = (isinstance(code, int) and code & 0xff in
                         {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}
                         and code != sqlite3.SQLITE_BUSY_SNAPSHOT)
            if not retryable:
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                error = TimeoutError("OpenAI 공유 상태 DB 잠금 대기 시간 예산 초과")
                error.sqlite_state_diagnostics = details
                raise error from None
            if not logged:
                log_runtime_event("api_state_wait", message="공유 API 상태 DB 잠금 대기",
                                  backend="sqlite", **details)
                logged = True
            time.sleep(min(.05, remaining))
