import json
import multiprocessing as mp
import os
import sqlite3
import time
from itertools import pairwise
from pathlib import Path

import pytest

from progcons.api_limits import SharedAPILimiter
from progcons.config import Settings


def _limiter_worker(root, mailbox, hold):
    settings = Settings(_env_file=None, manager_agent_log_dir=Path(root), openai_max_concurrent_requests=1)
    limiter = SharedAPILimiter(settings, "shared-test-key")
    with limiter.admission("gpt-6-luna", 1000, deadline=time.monotonic() + 10, timeout=10):
        mailbox.put(("start", os.getpid(), time.monotonic()))
        if hold:
            time.sleep(30)
        else:
            time.sleep(.12)
            mailbox.put(("end", os.getpid(), time.monotonic()))


def test_multiple_processes_share_a_single_request_slot(tmp_path):
    context = mp.get_context("spawn")
    mailbox = context.Queue()
    workers = [context.Process(target=_limiter_worker, args=(str(tmp_path), mailbox, False)) for _ in range(3)]
    try:
        for worker in workers:
            worker.start()
        events = [mailbox.get(timeout=20) for _ in range(6)]
        intervals = {}
        for event, pid, stamp in events:
            intervals.setdefault(pid, {})[event] = stamp
        ordered = sorted(intervals.values(), key=lambda r: r["start"])
        assert all(a["end"] <= b["start"] for a, b in pairwise(ordered))
        for worker in workers:
            worker.join(timeout=10)
            assert worker.exitcode == 0
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
            worker.join(timeout=5)
        mailbox.close()


def test_terminated_process_does_not_strand_an_api_slot(tmp_path):
    context = mp.get_context("spawn")
    mailbox = context.Queue()
    worker = context.Process(target=_limiter_worker, args=(str(tmp_path), mailbox, True))
    worker.start()
    try:
        assert mailbox.get(timeout=20)[0] == "start"
        worker.terminate()
        worker.join(timeout=5)
        limiter = SharedAPILimiter(Settings(_env_file=None, manager_agent_log_dir=tmp_path), "shared-test-key")
        with limiter.admission("gpt-6-luna", 1000, deadline=time.monotonic() + 2, timeout=1):
            assert len(limiter.snapshot()["active"]) == 1
        assert limiter.snapshot()["active"] == []
        assert "shared-test-key" not in json.dumps(limiter.snapshot())
    finally:
        if worker.is_alive():
            worker.terminate()
        worker.join(timeout=5)
        mailbox.close()


def test_token_budget_and_provider_cooldown_apply_to_other_clients(tmp_path):
    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path, openai_tokens_per_minute=1000)
    first = SharedAPILimiter(settings, "shared-key")
    second = SharedAPILimiter(settings, "shared-key")
    with first.admission("gpt-6-luna", 800, deadline=time.monotonic()+1, timeout=1):
        pass
    with pytest.raises(TimeoutError), second.admission("gpt-6-luna", 800, deadline=time.monotonic()+.05, timeout=1):
        pytest.fail("TPM budget was not enforced")
    # The key-wide budget includes Sol; Luna's provider cooldown is model-specific.
    first.cooldown("gpt-6-luna", 5)
    with pytest.raises(TimeoutError), second.admission("gpt-6-luna", 1, deadline=time.monotonic()+.05, timeout=1):
        pytest.fail("Provider cooldown was not enforced")
    with pytest.raises(TimeoutError), second.admission("gpt-6-sol", 800, deadline=time.monotonic()+.05, timeout=1):
        pytest.fail("A second model must not multiply the local TPM budget")
    with second.admission("gpt-6-sol", 100, deadline=time.monotonic()+1, timeout=1):
        pass
    assert first.snapshot()["waiting"] == []


def test_live_request_keeps_its_slot_past_expected_completion(tmp_path):
    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path, openai_max_concurrent_requests=1)
    limiter = SharedAPILimiter(settings, "test-key")
    with limiter._state() as state:
        state["active"].append({"id": "live", "pid": os.getpid(), "expires": time.time()-1})
    with pytest.raises(TimeoutError), limiter.admission("gpt-6-luna", 1000, deadline=time.monotonic()+.05, timeout=1):
        pytest.fail("Live request was incorrectly evicted")
    assert limiter.snapshot()["active"][0]["id"] == "live"


def _sharing_error(code=5):
    error = PermissionError("synthetic Windows file sharing denial")
    error.winerror = code
    return error


def test_windows_json_replace_denial_cannot_break_sqlite_admission(tmp_path, monkeypatch):
    from progcons import api_limits
    limiter = SharedAPILimiter(Settings(_env_file=None, manager_agent_log_dir=tmp_path), "synthetic-key")
    monkeypatch.setattr(api_limits, "_WINDOWS", True)
    monkeypatch.setattr(api_limits.os, "replace", lambda *args: (_ for _ in ()).throw(_sharing_error()))
    with limiter.admission("gpt-6-luna", 1000, deadline=time.monotonic()+5, timeout=1):
        assert len(limiter.snapshot()["active"]) == 1
    assert limiter.snapshot()["active"] == []
    assert not list(limiter.path.parent.glob("*.tmp"))
    assert not list(limiter.leases_path.glob("*.lease"))


def test_failed_cleanup_commit_preserves_response_and_cannot_strand_live_pid(tmp_path, monkeypatch):
    limiter = SharedAPILimiter(Settings(_env_file=None, manager_agent_log_dir=tmp_path), "synthetic-key")
    original = limiter._write_state
    fail = {"cleanup": False}
    def write(connection, state):
        if fail["cleanup"]:
            raise sqlite3.OperationalError("synthetic cleanup denial")
        return original(connection, state)
    monkeypatch.setattr(limiter, "_write_state", write)
    with limiter.admission("gpt-6-luna", 1000, deadline=time.monotonic()+5, timeout=1):
        response = "valid response"
        fail["cleanup"] = True
    assert response == "valid response"  # Cleanup must not discard an already received response.
    stale = limiter.snapshot()["active"]
    assert len(stale) == 1 and stale[0]["pid"] == os.getpid()
    assert not list(limiter.leases_path.glob("*.lease"))
    fail["cleanup"] = False
    with pytest.raises(TimeoutError), limiter.admission("gpt-6-sol", 1000, deadline=time.monotonic()+.05, timeout=1):
        pytest.fail("Unknown response usage must preserve a full conservative TPM reservation")
    assert limiter.snapshot()["models"]["gpt-6-luna"]["reservations"][0]["amount"] == limiter.budget
    assert limiter.snapshot()["active"] == []


def test_denied_admission_commit_never_grants_an_api_slot(tmp_path, monkeypatch):
    limiter = SharedAPILimiter(Settings(_env_file=None, manager_agent_log_dir=tmp_path), "synthetic-key")
    monkeypatch.setattr(limiter, "_write_state", lambda *args: (_ for _ in ()).throw(sqlite3.OperationalError("denied")))
    with pytest.raises(sqlite3.OperationalError), limiter.admission(
        "gpt-6-luna", 1000, deadline=time.monotonic()+5, timeout=1
    ):
        pytest.fail("Must not bypass a denied transaction and call the API")
    assert not list(limiter.leases_path.glob("*.lease"))
    with sqlite3.connect(limiter.path) as connection:
        assert not connection.execute("SELECT name FROM sqlite_master WHERE name='api_state'").fetchall()


def test_state_db_lock_wait_obeys_call_deadline(tmp_path):
    limiter = SharedAPILimiter(Settings(_env_file=None, manager_agent_log_dir=tmp_path), "synthetic-key")
    with limiter._state():
        pass
    with sqlite3.connect(limiter.path) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        with pytest.raises(TimeoutError, match="상태 DB 잠금"), limiter.admission(
            "gpt-6-luna", 1000, deadline=started+.1, timeout=1
        ):
            pytest.fail("Locked state DB must not grant an API slot")
        assert time.monotonic() - started < 1


def test_legacy_state_migrates_reservations_but_refuses_a_live_old_worker(tmp_path, monkeypatch):
    from progcons import api_limits
    limiter = SharedAPILimiter(Settings(_env_file=None, manager_agent_log_dir=tmp_path), "synthetic-key")
    limiter.path.parent.mkdir(parents=True)
    state = {"active":[{"id":"old", "pid":31337}], "waiting":[],
             "models":{"gpt-6-luna":{"until":time.time()+5,
                       "reservations":[{"id":"old", "at":time.time(), "amount":4000}]}}}
    limiter.legacy_path.write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(api_limits, "_alive", lambda pid: True)
    with pytest.raises(RuntimeError, match="기존 JSON"), limiter._state():
        pytest.fail("Old and new queue implementations must not run concurrently")
    monkeypatch.setattr(api_limits, "_alive", lambda pid: False)
    with limiter._state():
        pass
    migrated = limiter.snapshot()
    assert migrated["active"] == []
    assert migrated["models"] == state["models"]
    assert json.loads(limiter.legacy_path.read_text(encoding="utf-8")) == state  # No destructive cleanup.


def test_long_call_usage_reservation_survives_lease_release(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from progcons import api_limits
    clock = SimpleNamespace(now=100.)
    monkeypatch.setattr(api_limits, "time", SimpleNamespace(
        time=lambda:clock.now, monotonic=lambda:clock.now, sleep=lambda _:None))
    limiter = SharedAPILimiter(Settings(_env_file=None, manager_agent_log_dir=tmp_path), "synthetic-key")
    with limiter.admission("gpt-6-luna", 1000, deadline=110, timeout=1) as usage:
        clock.now = 190
        usage[0] = 9000
    state = limiter.snapshot()
    assert state["active"] == []
    assert state["models"]["gpt-6-luna"]["reservations"][0]["amount"] == 9000
    assert state["models"]["gpt-6-luna"]["reservations"][0]["at"] == 190


def test_rpm_is_shared_across_models_and_process_clients(tmp_path):
    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path, openai_requests_per_minute=1)
    first, second = (SharedAPILimiter(settings, 'same-key') for _ in range(2))
    with first.admission('gpt-6-luna', 100, deadline=time.monotonic()+1, timeout=1):
        pass
    with pytest.raises(TimeoutError), second.admission('gpt-6-sol', 100, deadline=time.monotonic()+.03, timeout=1):
        pytest.fail('RPM must include the other model/client')
    assert len(first.snapshot()['requests']) == 1
    assert first.snapshot()['waiting'] == []


def test_empty_window_does_not_bypass_single_request_token_budget(tmp_path):
    from progcons.api_limits import APITokenBudgetError
    limiter = SharedAPILimiter(Settings(_env_file=None, manager_agent_log_dir=tmp_path,
        openai_tokens_per_minute=1000), 'same-key')
    with pytest.raises(APITokenBudgetError), limiter.admission('gpt-6-luna', 1001,
            deadline=time.monotonic()+1, timeout=1):
        pytest.fail('An empty window must not bypass TPM')
    assert not limiter.path.exists()


def test_provider_remaining_and_limits_clamp_every_client(tmp_path):
    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path)
    first, second = (SharedAPILimiter(settings, 'same-key') for _ in range(2))
    first.observe_headers('gpt-6-luna', {'x-ratelimit-limit-tokens': '2000',
        'x-ratelimit-remaining-tokens': '500', 'x-ratelimit-reset-tokens': '1m',
        'x-ratelimit-limit-requests': '10', 'x-ratelimit-remaining-requests': '2',
        'x-ratelimit-reset-requests': '1m'})
    with second.admission('gpt-6-luna', 400, deadline=time.monotonic()+1, timeout=1) as usage:
        usage[0] = 10  # A short response must not refund provider cap reservations.
    with pytest.raises(TimeoutError), first.admission('gpt-6-luna', 101,
            deadline=time.monotonic()+.03, timeout=1):
        pytest.fail('The server remaining tokens must be consumed by another client')
    state = first.snapshot()
    assert state['models']['gpt-6-luna']['reservations'][0]['amount'] == 400
    assert state['provider']['gpt-6-luna']['tokens']['remaining'] == 100
    # An older response cannot refill this still-open provider window.
    second.observe_headers('gpt-6-luna', {'x-ratelimit-remaining-tokens': '1000', 'x-ratelimit-reset-tokens': '1m'})
    assert first.snapshot()['provider']['gpt-6-luna']['tokens']['remaining'] == 100


def test_project_token_limit_is_shared_by_luna_and_sol(tmp_path):
    limiter = SharedAPILimiter(Settings(_env_file=None, manager_agent_log_dir=tmp_path), 'same-key')
    limiter.observe_headers('gpt-6-luna', {'x-ratelimit-limit-project-tokens':'1000'})
    with limiter.admission('gpt-6-luna', 600, deadline=time.monotonic()+1, timeout=1):
        pass
    with pytest.raises(TimeoutError), limiter.admission('gpt-6-sol', 600,
            deadline=time.monotonic()+.03, timeout=1):
        pytest.fail('Project TPM must cover both models')


def _two_slot_worker(root, mailbox, ready, start, release):
    settings = Settings(_env_file=None, manager_agent_log_dir=Path(root), openai_max_concurrent_requests=2,
                        openai_tokens_per_minute=180000, openai_requests_per_minute=60)
    limiter = SharedAPILimiter(settings, 'two-slot-key')
    ready.put(os.getpid())
    assert start.wait(60)
    with limiter.admission('gpt-6-luna', 1000, deadline=time.monotonic()+30, timeout=10):
        mailbox.put(('start', os.getpid(), time.monotonic()))
        assert release.wait(30)
        mailbox.put(('end', os.getpid(), time.monotonic()))


def test_three_processes_use_at_most_two_shared_api_slots(tmp_path):
    context = mp.get_context('spawn')
    mailbox, ready = context.Queue(), context.Queue()
    start, release = context.Event(), context.Event()
    workers = [context.Process(target=_two_slot_worker,
        args=(str(tmp_path), mailbox, ready, start, release)) for _ in range(3)]
    try:
        for worker in workers:
            worker.start()
        assert len({ready.get(timeout=60) for _ in workers}) == 3
        start.set()
        events = [mailbox.get(timeout=30) for _ in range(2)]
        assert all(event[0] == 'start' for event in events)
        import queue
        with pytest.raises(queue.Empty):
            mailbox.get(timeout=.1)  # The third worker must wait for a slot.
        release.set()
        events.extend(mailbox.get(timeout=30) for _ in range(4))
        active = high = 0
        for kind, _, _at in sorted(events, key=lambda r:r[2]):
            active += 1 if kind == 'start' else -1
            high = max(high, active)
        assert high == 2 and active == 0
        for worker in workers:
            worker.join(timeout=5)
            assert worker.exitcode == 0
    finally:
        release.set()
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
            worker.join(timeout=5)
        mailbox.close()
        ready.close()


@pytest.mark.parametrize('usage', [None, 1500])
def test_peer_observing_lease_release_cannot_leave_full_tpm_reservation(tmp_path, monkeypatch, usage):
    from progcons import api_limits
    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path)
    owner = SharedAPILimiter(settings, 'race-key')
    peer = SharedAPILimiter(settings, 'race-key')
    original = api_limits._file_operation
    observed = []
    def release_and_observe(action, *, path, operation):
        result = original(action, path=path, operation=operation)
        if operation == 'release_lease':
            with peer._state() as state:
                observed.append(state['models']['gpt-6-luna']['reservations'][0]['amount'])
        return result
    monkeypatch.setattr(api_limits, '_file_operation', release_and_observe)
    with owner.admission('gpt-6-luna', 1000, deadline=time.monotonic()+2, timeout=1) as actual:
        actual[0] = usage
    assert observed == [owner.budget]  # Reproduce the peer's conservative gap observation.
    assert owner.snapshot()['models']['gpt-6-luna']['reservations'][0]['amount'] == max(1000, usage or 0)
    assert owner.snapshot()['active'] == []
    with peer.admission('gpt-6-luna', 1000, deadline=time.monotonic()+2, timeout=1):
        pass  # A valid cleanup must not strand the next worker for a full minute.
