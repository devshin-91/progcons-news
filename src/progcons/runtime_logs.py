"""Independent UTF-8 operation logs; DB reports remain the source of truth."""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
import traceback
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from threading import RLock
from zoneinfo import ZoneInfo

from sqlalchemy.engine import make_url

from .briefing import CATEGORY_LABELS
from .config import PROJECT_ROOT, Settings

AGENT_CATEGORIES = (
    "politics", "international", "society", "economy", "culture", "sports", "tech_science"
)
_current_log: ContextVar[RuntimeLog | None] = ContextVar("runtime_log", default=None)


def log_runtime_event(event: str, **details) -> None:
    output = _current_log.get()
    if output is not None:
        output.write(event, **details)


def require_manager_editor() -> None:
    output = _current_log.get()
    if output is not None and output.role == "agent":
        raise RuntimeError("메뉴 브리핑과 주요 이슈 편집은 Manager만 실행할 수 있습니다.")


def normalize_category(value: str) -> str:
    category = {CATEGORY_LABELS[c]: c for c in AGENT_CATEGORIES}.get(value, value)
    if category not in AGENT_CATEGORIES:
        raise ValueError("분야는 " + ", ".join(AGENT_CATEGORIES) + " 중 하나입니다.")
    return category


def runtime_log_path(settings: Settings, role: str, *, category: str | None = None,
                     cycle_id: int | None = None) -> Path:
    root = settings.manager_agent_log_dir
    if not root.is_absolute():
        root = PROJECT_ROOT / root
    if cycle_id is not None and cycle_id < 1:
        raise ValueError("cycle-id는 1 이상이어야 합니다.")
    if role == "manager":
        return root / "manager" / (f"cycle-{cycle_id}.log" if cycle_id else "events.log")
    if role == "agent" and category is not None:
        category = normalize_category(category)
        if cycle_id is not None:
            return root / "agents" / category / f"cycle-{cycle_id}.log"
        return root / "agents" / f"{category}.log"
    raise ValueError("Manager 또는 분야별 Agent 로그를 지정하세요.")


class RuntimeLog:
    def __init__(self, settings: Settings, role: str, *, category: str | None = None,
                 cycle_id: int | None = None):
        self.settings, self.role, self.category = settings, role, category
        self.cycle_id = cycle_id
        self.path = runtime_log_path(settings, role, category=category)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(exist_ok=True)
        self.lock = RLock()
        self.warned = False
        self.secrets = [str(value) for key, value in settings.model_dump().items()
                        if isinstance(value, str) and value
                        and re.search(r"password|secret|token|api_key|client_id", key)]
        password = make_url(settings.database_url).password
        if password:
            self.secrets.append(password)
        if cycle_id is not None:
            self.set_cycle(cycle_id)

    def set_cycle(self, cycle_id: int) -> None:
        self.cycle_id = cycle_id
        path = runtime_log_path(self.settings, self.role, category=self.category, cycle_id=cycle_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=True)

    def _redact(self, value):
        if isinstance(value, dict):
            metrics = {"estimated_tokens", "reserved_tokens", "token_budget", "input_tokens",
                       "output_tokens", "total_tokens", "reasoning_tokens", "output_limit"}
            return {key: "[REDACTED]" if re.search(
                r"password|secret|token|authorization|api_key", str(key), re.IGNORECASE
            ) and not (key in metrics and isinstance(item, (int, float))
                       and not isinstance(item, bool))
                    else self._redact(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._redact(item) for item in value]
        if isinstance(value, str):
            for secret in sorted(self.secrets, key=len, reverse=True):
                value = value.replace(secret, "[REDACTED]")
            return re.sub(r"(://[^\s/@:]+:)[^\s/@]+(@)", r"\1[REDACTED]\2", value)
        return value

    def write(self, event: str, *, message: str = "", level: str = "INFO", **details) -> None:
        record = self._redact({
            "timestamp": datetime.now(ZoneInfo(self.settings.feed_timezone)).isoformat(),
            "level": level, "role": self.role, "pid": os.getpid(), "cycle_id": self.cycle_id,
            **({"category": self.category} if self.category else {}),
            "event": event, "message": message, **details,
        })
        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        paths = [self.path]
        if self.cycle_id is not None:
            paths.append(runtime_log_path(self.settings, self.role,
                         category=self.category, cycle_id=self.cycle_id))
        with self.lock:
            for path in paths:
                try:
                    with path.open("a", encoding="utf-8", newline="\n") as output:
                        output.write(line)
                except OSError as exc:
                    # A full disk must not cancel already completed publications.
                    if not self.warned:
                        self.warned = True
                        print(f"[로그 저장 실패] {path}: {exc}", file=sys.__stderr__, flush=True)

    def progress(self, payload: dict) -> None:
        self.write(payload["event"], message=payload.get("message", ""),
                   payload={key: value for key, value in payload.items() if key not in {"event", "message"}})

    def errors(self, errors, *, event: str = "operation_error") -> None:
        for error in errors:
            self.write(event, message=str(error), level="WARNING")

    def exception(self, event: str, exc: BaseException) -> None:
        self.write(event, message=f"{type(exc).__name__}: {exc}", level="ERROR",
                   traceback="".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))


class _PythonLogHandler(logging.Handler):
    def __init__(self, output: RuntimeLog):
        super().__init__(level=logging.WARNING)
        self.output = output

    def emit(self, record: logging.LogRecord) -> None:
        details = {"logger": record.name}
        if record.exc_info:
            details["traceback"] = "".join(traceback.format_exception(*record.exc_info))
        self.output.write("python_log", message=record.getMessage(), level=record.levelname, **details)


class _LogStream:
    encoding = "utf-8"

    def __init__(self, output: RuntimeLog, event: str):
        self.output, self.event = output, event
        self.pending = ""
        self.lock = RLock()

    def write(self, text: str) -> int:
        with self.lock:
            self.pending += text
            while "\n" in self.pending:
                line, self.pending = self.pending.split("\n", 1)
                if line:
                    self.output.write(self.event, message=line.rstrip("\r"))
        return len(text)

    def flush(self) -> None:
        with self.lock:
            if self.pending:
                self.output.write(self.event, message=self.pending)
                self.pending = ""

    def isatty(self) -> bool:
        return False


@contextmanager
def runtime_logging(settings: Settings, role: str, *, category: str | None = None,
                    cycle_id: int | None = None, capture_output: bool = False) -> Iterator[RuntimeLog]:
    output = RuntimeLog(settings, role, category=category, cycle_id=cycle_id)
    token = _current_log.set(output)
    handler = _PythonLogHandler(output)
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        if capture_output:
            stdout, stderr = _LogStream(output, "stdout"), _LogStream(output, "stderr")
            with redirect_stdout(stdout), redirect_stderr(stderr):
                try:
                    yield output
                finally:
                    stdout.flush()
                    stderr.flush()
        else:
            yield output
    finally:
        _current_log.reset(token)
        root.removeHandler(handler)
        handler.close()


def _open_log_reader(path: Path):
    """Let Windows writers rename a followed log while its reader is open."""
    if sys.platform != "win32":
        return path.open("r", encoding="utf-8", errors="replace")

    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    # GENERIC_READ; FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE;
    # OPEN_EXISTING; FILE_ATTRIBUTE_NORMAL. No write or delete permission is granted.
    handle = kernel.CreateFileW(str(path), 0x80000000, 0x7, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError()
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(handle)
        raise
    # open_osfhandle transfers ownership; closing the stream closes the handle.
    try:
        return os.fdopen(descriptor, "r", encoding="utf-8", errors="replace")
    except BaseException:
        os.close(descriptor)
        raise


def show_runtime_log(path: Path, *, lines: int = 100, follow: bool = False) -> None:
    """Read without opening a database; follow creation and rotation on both OSes."""
    if lines < 1:
        raise ValueError("lines는 1 이상이어야 합니다.")
    if not follow and not path.is_file():
        raise FileNotFoundError(f"로그 파일이 없습니다: {path}. 새 버전으로 작업을 실행하면 생성됩니다.")
    first = True
    try:
        while True:
            if not path.is_file():
                if first:
                    print(f"로그 생성 대기: {path}", flush=True)
                    first = False
                time.sleep(0.5)
                continue
            try:
                reader = _open_log_reader(path)
            except FileNotFoundError:
                if not follow:
                    raise
                # Rotation may remove the path between is_file() and opening it.
                continue
            with reader as handle:
                identity = os.fstat(handle.fileno())
                for line in deque(handle, maxlen=lines):
                    print(line, end="", flush=True)
                if not follow:
                    return
                while True:
                    line = handle.readline()
                    if line:
                        print(line, end="", flush=True)
                    else:
                        time.sleep(0.5)
                        try:
                            current = path.stat()
                        except FileNotFoundError:
                            break
                        if ((current.st_dev, current.st_ino) != (identity.st_dev, identity.st_ino)
                                or current.st_size < handle.tell()):
                            break
    except KeyboardInterrupt:
        return
