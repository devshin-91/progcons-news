import sqlite3
import threading
import time
from contextlib import contextmanager

import pytest
from test_structured_responses import ExampleResult, _install, _response

from progcons import api_limits, sqlite_control
from progcons.api_limits import SharedAPILimiter
from progcons.config import Settings
from progcons.gpt_client import OpenAIResponsesGPT, StructuredResponseError


def busy(code=sqlite3.SQLITE_BUSY):
    error = sqlite3.OperationalError("database is locked")
    error.sqlite_errorcode = code
    error.sqlite_errorname = "SQLITE_BUSY"
    return error


@contextmanager
def reader_lock(path):
    ready, release = threading.Event(), threading.Event()
    errors = []
    def read():
        try:
            connection = sqlite3.connect(path, timeout=0, isolation_level=None)
            try:
                connection.execute("BEGIN")
                connection.execute("SELECT value FROM api_state WHERE id=1").fetchall()
                ready.set()
                if not release.wait(5):
                    raise TimeoutError("test reader was not released")
            finally:
                connection.close()
        except (sqlite3.Error, TimeoutError) as exc:
            errors.append(exc)
            ready.set()
    worker = threading.Thread(target=read)
    worker.start()
    try:
        assert ready.wait(5) and not errors
        yield release
    finally:
        release.set()
        worker.join(5)
        assert not worker.is_alive() and not errors


def limiter_for(tmp_path):
    limiter = SharedAPILimiter(Settings(_env_file=None, manager_agent_log_dir=tmp_path), "synthetic")
    with limiter._state():
        pass
    return limiter


def test_real_reader_blocks_commit_then_one_permit_is_committed_without_replaying_body(tmp_path, monkeypatch):
    limiter = limiter_for(tmp_path)
    waits, bodies = [], []
    with reader_lock(limiter.path) as release:
        def log(event, **details):
            waits.append((event, details["state_operation"]))
            if details["state_operation"] == "commit":
                release.set()
        monkeypatch.setattr(sqlite_control, "log_runtime_event", log)
        with limiter.admission("gpt-6-luna", 1000, deadline=time.monotonic() + 2, timeout=1):
            bodies.append("API permitted")
            assert len(limiter.snapshot()["active"]) == 1
    assert bodies == ["API permitted"]
    assert waits == [("api_state_wait", "commit")]
    state = limiter.snapshot()
    assert state["active"] == [] and state["waiting"] == []
    assert len(state["requests"]) == 1
    assert [r["amount"] for r in state["models"]["gpt-6-luna"]["reservations"]] == [1000]


def test_locked_commit_cannot_grant_a_permit_and_deadline_includes_ungranted_cleanup(tmp_path):
    limiter = limiter_for(tmp_path)
    with reader_lock(limiter.path):
        started = time.monotonic()
        with pytest.raises(TimeoutError) as caught, limiter.admission(
            "gpt-6-luna", 1000, deadline=started + .12, timeout=1
        ):
            pytest.fail("A denied commit must not call HTTP")
        assert time.monotonic() - started < 1
        assert caught.value.sqlite_state_diagnostics["state_operation"] == "commit"
    assert limiter.snapshot()["active"] == []
    assert limiter.snapshot()["requests"] == []
    assert not list(limiter.leases_path.glob("*.lease"))


@pytest.mark.parametrize("operation", ["begin", "schema", "read", "write", "commit"])
@pytest.mark.parametrize("code", [sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_BUSY_RECOVERY])
def test_busy_primary_and_extended_codes_retry_the_statement_once(operation, code):
    attempts = []
    def action():
        attempts.append(True)
        if len(attempts) == 1:
            raise busy(code)
        return "committed"
    assert sqlite_control.state_operation(action, deadline=time.monotonic() + 1,
        operation=operation, scope="openai") == "committed"
    assert len(attempts) == 2


def test_stale_snapshot_and_nonlock_errors_are_not_retried():
    for error in [busy(sqlite3.SQLITE_BUSY_SNAPSHOT), sqlite3.OperationalError("disk I/O error")]:
        calls = []
        def action(calls=calls, error=error):
            calls.append(True)
            raise error
        with pytest.raises(sqlite3.OperationalError):
            sqlite_control.state_operation(action, deadline=time.monotonic() + 1,
                operation="write", scope="openai")
        assert len(calls) == 1


def test_snapshot_explicitly_closes_connection(tmp_path, monkeypatch):
    limiter = limiter_for(tmp_path)
    original = sqlite3.connect
    connections = []
    def connect(*args, **kwargs):
        connection = original(*args, **kwargs)
        connections.append(connection)
        return connection
    monkeypatch.setattr(api_limits.sqlite3, "connect", connect)
    limiter.snapshot()
    assert len(connections) == 1
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connections[0].execute("SELECT 1")


def test_transient_write_contention_does_not_duplicate_http_request(tmp_path, monkeypatch):
    calls = _install(monkeypatch, lambda *_: _response('{"value":"ok"}'))
    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path)
    client = OpenAIResponsesGPT("sk-synthetic", settings=settings)
    original = client.limiter._write_state
    writes = []
    def write(connection, state):
        writes.append(True)
        if len(writes) == 1:
            raise busy()
        return original(connection, state)
    monkeypatch.setattr(client.limiter, "_write_state", write)
    try:
        assert client.parse(model="gpt-6-luna", system_prompt="s", user_input="i", schema=ExampleResult).value == "ok"
    finally:
        client.client.close()
    assert len(calls) == 1 and client.limiter.snapshot()["active"] == []


def test_pre_http_sqlite_timeout_reports_operation_and_never_sends_a_request(tmp_path, monkeypatch):
    calls = _install(monkeypatch, lambda *_: pytest.fail("No HTTP without a committed permit"))
    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path)
    client = OpenAIResponsesGPT("sk-synthetic", settings=settings)
    with client.limiter._state():
        pass
    try:
        with reader_lock(client.limiter.path):
            client.deadline = time.monotonic() + .12
            with pytest.raises(StructuredResponseError) as caught:
                client.parse(model="gpt-6-luna", system_prompt="s", user_input="i", schema=ExampleResult)
    finally:
        client.client.close()
    assert calls == []
    assert caught.value.reason == "queue_budget_exceeded"
    assert caught.value.diagnostics["state_scope"] == "openai"
    assert caught.value.diagnostics["state_operation"] == "commit"
    assert caught.value.diagnostics["sqlite_errorcode"] == sqlite3.SQLITE_BUSY
    assert caught.value.diagnostics["call_seconds"] == 0
