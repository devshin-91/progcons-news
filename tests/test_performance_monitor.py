from __future__ import annotations

import importlib.util
import json
import os
import subprocess

from progcons.config import PROJECT_ROOT


def load_monitor():
    spec = importlib.util.spec_from_file_location("monitor_test", PROJECT_ROOT / "scripts/monitor_resources.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_host_tracks_only_project_processes_and_resets_reused_pid(tmp_path, monkeypatch):
    monitor = load_monitor()
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(monitor, "PROJECT", project)
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    (proc_root / "meminfo").write_text("MemTotal: 8192000 kB\nMemAvailable: 4096000 kB\n")

    def process(pid, cwd, ticks, birth):
        proc = proc_root / str(pid)
        proc.mkdir(exist_ok=True)
        if not (proc / "cwd").exists():
            (proc / "cwd").symlink_to(cwd, target_is_directory=True)
        (proc / "cmdline").write_bytes(b"python3\0-m\0streamlit\0run\0streamlit_app.py\0")
        (proc / "status").write_text(f"NSpid:\t{pid}\n")
        fields = ["0"] * 22
        fields[0], fields[11], fields[12] = "S", str(ticks), "0"
        fields[19], fields[21] = str(birth), "100"
        (proc / "stat").write_text(f"{pid} (python worker) " + " ".join(fields))

    process(900001, project, 100, 50)
    process(900002, tmp_path, 100, 50)
    monkeypatch.setattr(monitor.time, "monotonic", lambda: 1.0)
    first = monitor.host_snapshot(proc_root=proc_root)
    assert [row["pid"] for row in first["processes"]] == [900001]
    assert first["processes"][0]["cpu_percent_one_core"] is None
    process(900001, project, 100 + os.sysconf("SC_CLK_TCK"), 50)
    monkeypatch.setattr(monitor.time, "monotonic", lambda: 3.0)
    second = monitor.host_snapshot(first, proc_root=proc_root)
    assert second["processes"][0]["cpu_percent_one_core"] == 50.0
    process(900001, project, 5, 60)  # same PID, different process incarnation
    third = monitor.host_snapshot(second, proc_root=proc_root)
    assert third["processes"][0]["cpu_percent_one_core"] is None


def test_containers_are_resolved_by_compose_services_without_mutations(monkeypatch):
    monitor = load_monitor()
    calls = []

    def command(args):
        calls.append(args)
        if "ps" in args:
            return "db-container-id\nredis-container-id\n"
        if "stats" in args and "--no-stream" in args:
            return '{"Name":"actual-project-redis-1","CPUPerc":"1%"}\n'
        return "keyspace_hits:15\r\nkeyspace_misses:4\r\nused_memory:1024\r\n"

    monkeypatch.setattr(monitor, "command", command)
    result = monitor.containers_snapshot()
    assert result["containers"][0]["Name"] == "actual-project-redis-1"
    assert result["redis_global_counters"]["keyspace_hits"] == 15
    assert calls[0][-2:] == ["db", "redis"]
    assert calls[1][-2:] == ["db-container-id", "redis-container-id"]
    assert not any(word in {"up", "down", "stop", "restart", "FLUSHALL"}
                   for args in calls for word in args)


def test_tmux_launches_four_views_and_quotes_paths_with_spaces(tmp_path):
    root = tmp_path / "project with spaces"
    target = root / "deploy/scripts/monitor.sh"
    target.parent.mkdir(parents=True)
    target.write_bytes((PROJECT_ROOT / "deploy/scripts/monitor.sh").read_bytes())
    binaries = tmp_path / "bin"
    binaries.mkdir()
    call_file = tmp_path / "calls.jsonl"
    fake_tmux = binaries / "tmux"
    fake_tmux.write_text("#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "with open(os.environ['TEST_CALLS'], 'a') as f: f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if sys.argv[1] == 'has-session': sys.exit(1)\n"
        "if sys.argv[1] in ('new-session', 'split-window'): print('%1')\n")
    fake_tmux.chmod(0o755)
    result = subprocess.run(["bash", str(target), "--detach"], capture_output=True, text=True,
        env={**os.environ, "PATH": str(binaries) + os.pathsep + os.environ["PATH"],
             "TEST_CALLS": str(call_file)}, check=False)
    assert result.returncode == 0, result.stderr
    calls = [json.loads(line) for line in call_file.read_text().splitlines()]
    launches = [call[-1] for call in calls if call[0] in {"new-session", "split-window"}]
    assert len(launches) == 4
    for view in ("host", "containers", "logs", "guide"):
        assert any("--view " + view in command for command in launches)
    assert all("project\\ with\\ spaces" in command for command in launches)
