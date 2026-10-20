from __future__ import annotations

import importlib.util
import sys
from types import SimpleNamespace

from progcons.config import PROJECT_ROOT


def load_monitor(monkeypatch):
    monkeypatch.syspath_prepend(str(PROJECT_ROOT / "scripts"))
    sys.modules.pop("monitor_resources", None)
    spec = importlib.util.spec_from_file_location("windows_monitor_test",
                                                PROJECT_ROOT / "scripts/monitor_windows.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Denied(Exception):
    pass


class Gone(Exception):
    pass


class Process:
    def __init__(self, pid, cwd, words, *, name="python.exe", birth=1, seconds=10, denied=False):
        self.pid, self.directory, self.words = pid, cwd, words
        self.label, self.birth, self.seconds, self.denied = name, birth, seconds, denied

    def name(self):
        return self.label

    def cwd(self):
        if self.denied:
            raise Denied()
        return self.directory

    def cmdline(self):
        return self.words

    def create_time(self):
        return self.birth

    def cpu_times(self):
        return SimpleNamespace(user=self.seconds, system=0)

    def memory_info(self):
        return SimpleNamespace(rss=1024**2)

    def status(self):
        return "running"


def provider(processes):
    return SimpleNamespace(
        process_iter=lambda: processes, AccessDenied=Denied, NoSuchProcess=Gone,
        virtual_memory=lambda: SimpleNamespace(total=32 * 1024**3, available=8 * 1024**3),
        cpu_count=lambda: 12, cpu_percent=lambda interval: 25,
    )


def test_pid_reuse_project_scope_and_virtualization(tmp_path, monkeypatch):
    monitor = load_monitor(monkeypatch)
    monkeypatch.setattr(monitor.shared, "PROJECT", tmp_path)
    local = Process(900001, str(tmp_path), ["python", "-m", "progcons.cli", "schedule"])
    other = Process(900002, str(tmp_path.parent), ["python", "-m", "progcons.cli", "schedule"])
    vm = Process(900003, "", [], name="vmmemWSL")
    monitor_process = Process(900004, str(tmp_path), ["python", "scripts/monitor_windows.py"])
    fake = provider([local, other, vm, monitor_process])
    monkeypatch.setattr(monitor.time, "monotonic", lambda: 10)
    first = monitor.host_snapshot(fake)
    assert [p["pid"] for p in first["processes"]] == [900001, 900003]
    assert first["system_infrastructure_pids"] == [900003]
    assert first["cpu_percent_total"] is None
    local.seconds = 11
    monkeypatch.setattr(monitor.time, "monotonic", lambda: 12)
    second = monitor.host_snapshot(fake, first)
    assert second["processes"][0]["cpu_percent_one_core"] == 50
    assert second["cpu_percent_total"] == 25
    local.birth, local.seconds = 2, 0
    assert monitor.host_snapshot(fake, second)["processes"][0]["cpu_percent_one_core"] is None


def test_denied_cwd_fallback_does_not_match_shared_python(tmp_path, monkeypatch):
    monitor = load_monitor(monkeypatch)
    monkeypatch.setattr(monitor.shared, "PROJECT", tmp_path)
    absolute = Process(900001, "", ["python", str(tmp_path / "streamlit_app.py")], denied=True)
    ambiguous = Process(900002, "", [str(tmp_path / "venv/python.exe"), "-m", "progcons.cli"], denied=True)
    rows = monitor.host_snapshot(provider([absolute, ambiguous]))
    assert [p["pid"] for p in rows["processes"]] == [900001]
    assert rows["unavailable_processes"] == 1


def test_log_follow_missing_append_truncate_replace(tmp_path, monkeypatch):
    monitor = load_monitor(monkeypatch)
    log = tmp_path / "ui.log"
    assert monitor.log_updates(log, None) == (None, "")
    log.write_text("first\n")
    state, text = monitor.log_updates(log, None)
    assert text == "first\n"
    with log.open("a") as handle:
        handle.write("second\n")
    state, text = monitor.log_updates(log, state)
    assert text == "second\n"
    log.write_text("new\n")
    state, text = monitor.log_updates(log, state)
    assert text == "new\n"
    replacement = tmp_path / "replacement.log"
    replacement.write_text("replacement\n")
    replacement.replace(log)
    assert monitor.log_updates(log, state)[1] == "replacement\n"


def test_windows_container_view_reuses_read_only_compose(tmp_path, monkeypatch, capsys):
    monitor = load_monitor(monkeypatch)
    monkeypatch.setattr(monitor.sys, "platform", "win32")
    monkeypatch.setattr(monitor.sys, "argv", ["monitor_windows.py", "--view", "containers", "--once",
                                           "--output", str(tmp_path / "infra.jsonl")])
    monkeypatch.setattr(monitor.shared, "containers_snapshot", lambda: {
        "containers": [], "redis_global_counters": {}, "unavailable": True, "note": "unavailable"})
    assert monitor.main() == 0
    assert "No container stats" in capsys.readouterr().out
    assert '"infrastructure"' in (tmp_path / "infra.jsonl").read_text()
