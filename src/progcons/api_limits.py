"""Host-local, cross-process API admission; locks are released on process exit."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .config import PROJECT_ROOT, Settings
from .runtime_logs import log_runtime_event
from .sqlite_control import state_operation

_WINDOWS = os.name == "nt"


class APITokenBudgetError(ValueError):
    """One request cannot fit even in an otherwise empty token window."""


def _reset_seconds(value):
    if not value:
        return 60.0
    try:
        return max(0.0, float(value))
    except ValueError:
        parts = re.findall(r"(\d+(?:\.\d+)?)(ms|s|m|h)", value)
        return sum(float(n) * {"ms": .001, "s": 1, "m": 60, "h": 3600}[unit]
                   for n, unit in parts) if parts else 60.0


def _file_operation(action, *, path: Path, operation: str):
    """Retry transient Windows sharing/AV locks without bypassing admission."""
    for attempt in range(8):
        try:
            return action()
        except PermissionError as exc:
            if not _WINDOWS or getattr(exc, "winerror", None) not in {5, 32, 33} or attempt == 7:
                raise
            log_runtime_event("api_state_retry", message="공유 API 상태 파일 잠금 해제 대기",
                level="WARNING", operation=operation, state_file=path.name, attempt=attempt + 1,
                windows_error=exc.winerror)
            time.sleep(min(.4, .05 * 2 ** attempt))


def _alive(pid: int) -> bool:
    if os.name == "nt":
        from .windows_background import _identity
        return _identity(pid) is not None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    if os.name == "posix":
        try:
            rows = dict(line.split(":", 1) for line in Path(f"/proc/{pid}/status").read_text().splitlines() if ":" in line)
            if int(rows.get("NSpid", str(pid)).split()[-1]) == pid and rows.get("State", "").strip().startswith(("Z", "X")):
                return False
        except (OSError, ValueError):
            pass
    return True


class SharedAPILimiter:
    def __init__(self, settings: Settings, api_key: str):
        root = settings.manager_agent_log_dir
        if not root.is_absolute():
            root = PROJECT_ROOT / root
        # Only a credential fingerprint is persisted, never the key itself.
        self.path = root / "openai-state" / (hashlib.sha256(api_key.encode()).hexdigest() + ".sqlite3")
        self.legacy_path = self.path.with_suffix(".json")
        self.leases_path = self.path.with_suffix(".leases")
        self.concurrency = settings.openai_max_concurrent_requests
        self.budget = settings.openai_tokens_per_minute
        self.rpm = settings.openai_requests_per_minute

    @contextmanager
    def _state(self, *, keep_reservations: set[str] | None = None, deadline=None):
        # SQLite commits atomically without replacing an open Windows file.
        # Never hold this control transaction across a network request. A busy
        # COMMIT may briefly wait while preserving the same transaction.
        until = min(time.monotonic() + 5, deadline if deadline is not None else float("inf"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        def run(action, operation):
            return state_operation(action, deadline=until, operation=operation, scope="openai")
        connection = run(lambda: sqlite3.connect(self.path, timeout=0, isolation_level=None), "connect")
        try:
            run(lambda: connection.execute("BEGIN IMMEDIATE"), "begin")
            run(lambda: connection.execute("CREATE TABLE IF NOT EXISTS api_state (id INTEGER PRIMARY KEY, value TEXT NOT NULL)"), "schema")
            row = run(lambda: connection.execute("SELECT value FROM api_state WHERE id=1").fetchone(), "read")
            if row:
                state = json.loads(row[0])
            elif self.legacy_path.exists():
                state = json.loads(self.legacy_path.read_text(encoding="utf-8"))
                if any(_alive(r["pid"]) for r in state["active"] + state["waiting"]):
                    raise RuntimeError("기존 JSON OpenAI 대기열의 프로세스가 실행 중입니다. GPT 작업을 모두 중지한 뒤 새 버전으로 시작하세요.")
                log_runtime_event("api_state_migrated", message="기존 API 예약·쿨다운 보존", backend="sqlite")
            else:
                state = {"active": [], "waiting": [], "models": {}}
            now = time.time()
            # HTTP timeouts limit individual I/O waits, not total response duration.
            # Never free a live caller's slot based only on its expected finish time.
            released = {r["id"] for r in state["active"] if r.get("lease")
                        and not (self.leases_path / (r["id"] + ".lease")).exists()}
            state["active"] = [r for r in state["active"] if _alive(r["pid"])
                and (not r.get("lease") or (self.leases_path / (r["id"] + ".lease")).exists())]
            state["waiting"] = [r for r in state["waiting"] if r["deadline"] > now and _alive(r["pid"])]
            active_ids = {r["id"] for r in state["active"]} | (keep_reservations or set())
            state["requests"] = [r for r in state.get("requests", [])
                                 if r["at"] > now - 60 or r["id"] in active_ids]
            for value in state["models"].values():
                for reservation in value["reservations"]:
                    if reservation["id"] in released - (keep_reservations or set()):
                        reservation["at"] = now
                        # Cleanup failed: observed tool usage could be unknown.
                        # Reserve a full local minute rather than undercount it.
                        reservation["amount"] = max(reservation["amount"], self.budget)
                value["reservations"] = [r for r in value["reservations"]
                                         if r["at"] > now - 60 or r["id"] in active_ids]
            yield state
            run(lambda: self._write_state(connection, state), "write")
            run(connection.commit, "commit")
        finally:
            connection.close()  # An uncommitted transaction rolls back, including denied admissions.

    def _write_state(self, connection, state):
        connection.execute("INSERT INTO api_state(id,value) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value",
                           (json.dumps(state),))

    def snapshot(self):
        """Read committed diagnostics without acquiring a request permit."""
        connection = sqlite3.connect(self.path, timeout=0, isolation_level=None)
        try:
            row = state_operation(lambda: connection.execute("SELECT value FROM api_state WHERE id=1").fetchone(),
                                  deadline=time.monotonic() + 1, operation="snapshot", scope="openai")
        finally:
            connection.close()
        return json.loads(row[0]) if row else {"active": [], "waiting": [], "models": {}}

    def cooldown(self, model: str, seconds: float) -> None:
        with self._state() as state:
            value = state["models"].setdefault(model, {"until": 0, "reservations": []})
            value["until"] = max(value["until"], time.time() + seconds)

    def observe_headers(self, model: str, headers, *, request_id=None):
        """Clamp local budgets using provider observations, without raising them.

        Remaining counters expire at the advertised reset and are decremented
        by every subsequent local admission. Out-of-order responses may reduce
        a counter, but never refill an unexpired window.
        """
        headers = {str(k).lower(): str(v) for k, v in headers.items()}
        observed = {}
        with self._state() as state:
            now = time.time()
            for scope in (model, "__project__"):
                bucket = state.setdefault("provider", {}).setdefault(scope, {})
                for resource in ("tokens", "requests"):
                    resource_key = f"project-{resource}" if scope == "__project__" else resource
                    for kind in ("limit", "remaining"):
                        key = f"x-ratelimit-{kind}-{resource_key}"
                        try:
                            number = max(0, int(headers[key]))
                        except (KeyError, ValueError):
                            continue
                        observed[key] = number
                        if kind == "limit":
                            bucket[f"limit_{resource}"] = number
                        else:
                            counter = bucket.get(resource, {})
                            reset_key = f"x-ratelimit-reset-{resource_key}"
                            until = now + _reset_seconds(headers.get(reset_key))
                            # Other in-flight requests might not yet be reflected
                            # in this response's provider snapshot.
                            outstanding = sum(r.get("estimate", 0) if resource == "tokens" else 1
                                for r in state["active"] if r["id"] != request_id
                                and (scope == "__project__" or r.get("model") == model))
                            number = max(0, number - outstanding)
                            bucket[resource] = {"remaining": min(number, counter["remaining"])
                                if counter.get("until", 0) > now else number,
                                "until": max(until, counter.get("until", 0))}
        return observed

    @contextmanager
    def admission(self, model: str, estimate: int, *, deadline: float, timeout: float):
        if estimate > self.budget:
            raise APITokenBudgetError(f"단일 요청 예상 토큰 {estimate}이 공유 TPM 예산 {self.budget}을 초과합니다.")
        identity = uuid.uuid4().hex
        lease = self.leases_path / (identity + ".lease")
        registered = False
        granted = False
        response_usage = [None, identity]
        wait_reason = None
        queued_at = time.monotonic()
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("OpenAI 요청 대기·재시도 시간 예산 초과")
                with self._state(deadline=deadline) as state:
                    now = time.time()
                    if not registered:
                        state["waiting"].append({"id": identity, "pid": os.getpid(),
                                                 "deadline": now + remaining})
                        registered = True
                    value = state["models"].setdefault(model, {"until": 0, "reservations": []})
                    used = sum(r["amount"] for r in value["reservations"])
                    project_used = sum(r["amount"] for v in state["models"].values() for r in v["reservations"])
                    buckets = [state.get("provider", {}).get(scope, {}) for scope in (model, "__project__")]
                    token_budget = min([self.budget] + [b["limit_tokens"] for b in buckets if "limit_tokens" in b])
                    if estimate > token_budget:
                        raise APITokenBudgetError(f"단일 요청 예상 토큰 {estimate}이 서버 TPM 한도 {token_budget}을 초과합니다.")
                    request_budget = min([self.rpm] + [b["limit_requests"] for b in buckets if "limit_requests" in b])
                    project_budget = buckets[1].get("limit_tokens")
                    # One host/key-wide local TPM budget; adding an Agent or
                    # using Sol alongside Luna must not multiply that budget.
                    project_ready = project_used + estimate <= self.budget and (
                        project_budget is None or project_used + estimate <= project_budget)
                    provider_ready = all(b.get(resource, {}).get("until", 0) <= now
                        or b[resource]["remaining"] >= amount
                        for b in buckets for resource, amount in (("tokens", estimate), ("requests", 1)))
                    allowed = (state["waiting"][0]["id"] == identity
                        and len(state["active"]) < self.concurrency
                        and now >= value["until"]
                        and used + estimate <= token_budget
                        and len(state["requests"]) < request_budget and provider_ready and project_ready)
                    if allowed:
                        self.leases_path.mkdir(parents=True, exist_ok=True)
                        lease.touch(exist_ok=False)
                        state["waiting"] = [r for r in state["waiting"] if r["id"] != identity]
                        state["active"].append({"id": identity, "pid": os.getpid(),
                                                "model": model, "estimate": estimate,
                                                "lease": True,
                                                "expires": now + min(timeout, remaining) + 30})
                        value["reservations"].append({"id": identity, "at": now, "amount": estimate})
                        state["requests"].append({"id": identity, "at": now})
                        for bucket in buckets:
                            for resource, amount in (("tokens", estimate), ("requests", 1)):
                                if bucket.get(resource, {}).get("until", 0) > now:
                                    bucket[resource]["remaining"] -= amount
                    else:
                        reason = ("request_slot" if len(state["active"]) >= self.concurrency else
                                  "provider_cooldown" if now < value["until"] else
                                  "token_budget" if used + estimate > token_budget or not project_ready else
                                  "request_budget" if len(state["requests"]) >= request_budget else
                                  "provider_remaining" if not provider_ready else "queue_turn")
                        if reason != wait_reason:
                            wait_reason = reason
                            log_runtime_event("api_waiting", message="OpenAI 호출 승인 대기", model=model,
                                reason=reason, estimated_tokens=estimate, reserved_tokens=used,
                                token_budget=token_budget, request_budget=request_budget, backend="sqlite")
                if allowed:
                    granted = True  # The permit is committed before any HTTP.
                    break
                if remaining < .25:
                    raise TimeoutError("OpenAI 요청 대기·재시도 시간 예산 초과")
                time.sleep(.25)
            log_runtime_event("api_admitted", message="OpenAI 공유 대기열에서 요청 시작", model=model,
                              queue_seconds=round(time.monotonic() - queued_at, 3), backend="sqlite")
            yield response_usage
        finally:
            if registered:
                # Release proof is independent of committing the control DB.
                # A failed cleanup write cannot leave a live PID occupying a
                # slot after its HTTP request has finished.
                try:
                    _file_operation(lambda: lease.unlink(missing_ok=True),
                                    path=lease, operation="release_lease")
                except OSError:
                    log_runtime_event("api_state_cleanup_error", message="API 점유 표식 정리 실패",
                                      level="WARNING", state_file=lease.name)
                try:
                    with self._state(keep_reservations={identity},
                                     deadline=None if granted else deadline) as state:
                        state["active"] = [r for r in state["active"] if r["id"] != identity]
                        state["waiting"] = [r for r in state["waiting"] if r["id"] != identity]
                        for reservation in state["requests"]:
                            if reservation["id"] == identity:
                                reservation["at"] = time.time()
                        for value in state["models"].values():
                            for reservation in value["reservations"]:
                                if reservation["id"] == identity:
                                    reservation["at"] = time.time()
                                    # A peer may have seen the removed lease in
                                    # the short gap before this commit and used
                                    # the conservative full-budget fallback.
                                    # The owner's successful cleanup replaces
                                    # that fallback, including when usage is
                                    # unavailable. A failed commit still leaves
                                    # the fallback in place for safe recovery.
                                    reservation["amount"] = max(estimate, response_usage[0] or 0)
                except (OSError, sqlite3.Error, TimeoutError) as exc:
                    # Preserve a valid response. The next admission uses the
                    # removed lease as proof of completion and keeps its TPM reservation.
                    log_runtime_event("api_state_cleanup_error", message="응답 종료 후 API 상태 정리 실패",
                        level="WARNING", backend="sqlite", error_type=type(exc).__name__)
