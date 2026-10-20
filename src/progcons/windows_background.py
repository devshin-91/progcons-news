"""Windows counterpart of deploy/scripts/background.sh (standard library only)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .config import PROJECT_ROOT

JOBS = ("pipeline", "prepare-feed", "schedule", "manager", "research", "api", "ui")
LOG_DIR = PROJECT_ROOT / "logs"


class BackgroundError(Exception):
    def __init__(self, message: str, exit_code: int = 1):
        super().__init__(message)
        self.exit_code = exit_code


def _identity(pid: int) -> tuple[int, str] | None:
    """Read creation FILETIME and image via the same Windows process handle.

    Creation time prevents a stale PID file from targeting a recycled PID.
    """
    import ctypes
    from ctypes import wintypes

    class FILETIME(ctypes.Structure):
        _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(FILETIME),) * 4
    kernel.GetProcessTimes.restype = wintypes.BOOL
    kernel.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    )
    kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    # SYNCHRONIZE allows checking that the handle still points to a live process.
    handle = kernel.OpenProcess(0x101000, False, pid)
    if not handle:
        return None
    try:
        if kernel.WaitForSingleObject(handle, 0) != 0x102:  # WAIT_TIMEOUT = still active
            return None
        created, exited, kernel_time, user_time = (FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(
            handle, ctypes.byref(created), ctypes.byref(exited),
            ctypes.byref(kernel_time), ctypes.byref(user_time),
        ):
            return None
        image = ctypes.create_unicode_buffer(32768)
        length = wintypes.DWORD(len(image))
        if not kernel.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(length)):
            return None
        return (created.high << 32) | created.low, image.value
    finally:
        kernel.CloseHandle(handle)


def _record_path(job: str) -> Path:
    return LOG_DIR / f"{job}.pid.json"


def _read_record(job: str) -> dict | None:
    try:
        record = json.loads(_record_path(job).read_text(encoding="utf-8"))
        if record.get("root") != str(PROJECT_ROOT) or record.get("job") != job:
            return None
        return record
    except (OSError, ValueError, AttributeError):
        return None


def _running(job: str) -> dict | None:
    record = _read_record(job)
    if record is None:
        return None
    try:
        identity = _identity(int(record["pid"]))
        if (identity is not None and identity[0] == int(record["created"])
                and os.path.normcase(identity[1]) == os.path.normcase(record["python"])):
            return record
    except (TypeError, ValueError, KeyError):
        pass
    return None


@contextmanager
def _launch_lock(job: str) -> Iterator[None]:
    import msvcrt

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with (LOG_DIR / f"{job}.lock").open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise BackgroundError(f"[{job}] 다른 시작 요청이 진행 중입니다.") from exc
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def _command(job: str, args: list[str]) -> list[str]:
    if job == "api":
        if any(arg in {"--reload", "--workers"} or arg.startswith(("--reload=", "--workers="))
               for arg in args):
            raise BackgroundError("[api] --reload/--workers는 백그라운드에서 지원하지 않습니다.", 2)
        defaults = []
        if not any(arg == "--host" or arg.startswith("--host=") for arg in args):
            defaults += ["--host", "127.0.0.1"]
        if not any(arg == "--port" or arg.startswith("--port=") for arg in args):
            defaults += ["--port", "8000"]
        return [sys.executable, "-u", "-m", "uvicorn", "progcons.api:app", *defaults, *args]
    if job == "ui":
        defaults = []
        if not any(arg == "--server.address" or arg.startswith("--server.address=") for arg in args):
            defaults += ["--server.address=127.0.0.1"]
        if not any(arg == "--server.port" or arg.startswith("--server.port=") for arg in args):
            defaults += ["--server.port=8501"]
        return [sys.executable, "-u", "-m", "streamlit", "run", "streamlit_app.py", *defaults, *args]
    command = {"research": "analyze-research", "manager": "manager-run"}.get(job, job)
    return [sys.executable, "-u", "-m", "progcons.cli", command, *args]


def _start(job: str, args: list[str]) -> None:
    if args[:1] == ["--"]:
        args = args[1:]
    command = _command(job, args)
    with _launch_lock(job):
        existing = _running(job)
        if existing is not None:
            raise BackgroundError(f"[{job}] 이미 실행 중입니다: {existing['pid']}")
        log_path = LOG_DIR / f"{job}.log"
        if log_path.is_file() and log_path.stat().st_size:
            archive_dir = LOG_DIR / "archive"
            archive_dir.mkdir(exist_ok=True)
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
            archived = archive_dir / f"{job}-{stamp}-{os.getpid()}.log"
            log_path.replace(archived)
            print(f"[{job}] 이전 로그 보관: {archived}")
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        with log_path.open("wb") as output:
            process = subprocess.Popen(
                command, cwd=PROJECT_ROOT, stdin=subprocess.DEVNULL,
                stdout=output, stderr=subprocess.STDOUT, creationflags=flags,
                close_fds=True,
                env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
            )
        identity = _identity(process.pid)
        if identity is None:
            raise BackgroundError(f"[{job}] 프로세스 확인 실패: {log_path}")
        record = {
            "pid": process.pid, "created": identity[0], "python": identity[1],
            "root": str(PROJECT_ROOT), "job": job, "args": args,
        }
        path = _record_path(job)
        temp = path.with_suffix(f".{os.getpid()}.tmp")
        temp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        temp.replace(path)
        print(f"[{job}] 시작 PID={process.pid} 로그={log_path}")


def _status(job: str) -> None:
    record = _running(job)
    if record:
        print(f"[{job}] 실행 중: PID {record['pid']}")
    else:
        print(f"[{job}] 실행 중인 프로세스 없음")
        previous = _read_record(job)
        if previous:
            print(f"  이전 PID 파일: {previous['pid']} (현재 실행 중인 {job} 아님)")


def _stop(job: str, args: list[str]) -> None:
    if args and (len(args) != 2 or args[0] != "--pid" or not args[1].isdigit()):
        raise BackgroundError("stop은 --pid PID만 추가할 수 있습니다.", 2)
    record = _running(job)
    if record is None:
        if args:
            raise BackgroundError(f"[{job}] PID {args[1]}는 이 프로젝트의 해당 작업이 아닙니다.")
        print(f"[{job}] 실행 중인 프로세스가 없습니다.")
        return
    pid = int(record["pid"])
    if args and int(args[1]) != pid:
        raise BackgroundError(f"[{job}] PID {args[1]}는 이 프로젝트의 해당 작업이 아닙니다.")
    # taskkill /T also stops child processes, if an optional dependency spawned any.
    result = subprocess.run(["taskkill.exe", "/PID", str(pid), "/T", "/F"],
                            capture_output=True, text=True, check=False)
    if result.returncode and _running(job):
        raise BackgroundError(f"[{job}] 종료 실패: {result.stderr.strip()}")
    if job in {"manager", "schedule"}:
        for _ in range(100):
            if _running(job) is None:
                break
            time.sleep(.1)
        else:
            raise BackgroundError(f"[{job}] 프로세스가 아직 종료되지 않아 DB 상태 정리를 하지 않았습니다.")
        from .manager_runtime import sync_background_stop
        try:
            synced = sync_background_stop(pid, job)
            print(f"[{job}] 운영자 실행 상태 정리: {synced['status']} · 작업 {synced['cycles']}")
        except Exception as exc:  # noqa: BLE001 - stopping must not depend on DB availability
            print(f"[{job}] 프로세스 종료 후 DB 상태 정리 실패: {type(exc).__name__}", file=sys.stderr)
    print(f"[{job}] PID {pid} 종료 요청")


def _logs(job: str) -> None:
    path = LOG_DIR / f"{job}.log"
    if not path.is_file():
        raise BackgroundError(f"[{job}] 로그 파일이 없습니다.")
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in deque(handle, maxlen=100):
                print(line, end="", flush=True)
            while True:
                line = handle.readline()
                if line:
                    print(line, end="", flush=True)
                else:
                    time.sleep(0.5)
    except KeyboardInterrupt:
        return


def run_background(action: str, job: str, args: list[str]) -> None:
    if action not in {"start", "status", "logs", "stop", "restart"}:
        raise BackgroundError("start, status, logs, stop, restart 중 하나를 지정하세요.", 2)
    if job == "analyze-research":
        job = "research"
    if job not in JOBS and not (job == "all" and action == "status"):
        raise BackgroundError("작업은 pipeline, prepare-feed, schedule, manager, research, api, ui 중 하나입니다.", 2)
    if action == "restart" and job not in {"api", "ui"}:
        raise BackgroundError("restart는 api/ui 전용입니다.", 2)
    if action in {"status", "logs", "restart"} and args:
        raise BackgroundError(f"{action}에는 추가 옵션을 넣을 수 없습니다.", 2)
    if action == "start":
        _start(job, args)
    elif action == "status":
        for target in JOBS if job == "all" else (job,):
            _status(target)
    elif action == "logs":
        _logs(job)
    elif action == "stop":
        _stop(job, args)
    else:
        record = _running(job)
        if record is None:
            raise BackgroundError(f"[{job}] 실행 중인 프로세스가 정확히 하나여야 합니다.")
        old_args = record.get("args")
        if not isinstance(old_args, list) or not all(isinstance(x, str) for x in old_args):
            raise BackgroundError(f"[{job}] 기존 실행 옵션을 읽을 수 없습니다.")
        _stop(job, ["--pid", str(record["pid"])])
        for _ in range(100):
            if _running(job) is None:
                break
            time.sleep(0.1)
        else:
            raise BackgroundError(f"[{job}] 이전 프로세스가 10초 안에 종료되지 않았습니다.")
        _start(job, old_args)


def install_windows_task(action: str) -> int:
    import hashlib

    task_name = "ProgCons-Scheduler-" + hashlib.sha256(
        os.path.normcase(str(PROJECT_ROOT)).encode("utf-8")
    ).hexdigest()[:10]
    script = PROJECT_ROOT / "deploy" / "scripts" / "windows_schedule_task.ps1"
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(script), "-Action", action, "-TaskName", task_name,
         "-ProjectRoot", str(PROJECT_ROOT), "-Python", sys.executable],
        cwd=PROJECT_ROOT, check=False,
    )
    return result.returncode
