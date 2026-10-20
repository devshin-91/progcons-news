from __future__ import annotations

import json
import subprocess
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from progcons import windows_background as background


@pytest.mark.parametrize("job,args,expected", [
    ("api", ["--root-path", "/api"], [
        "uvicorn", "progcons.api:app", "--host", "127.0.0.1", "--port", "8000", "--root-path", "/api"
    ]),
    ("manager", ["--no-progress"], ["progcons.cli", "manager-run", "--no-progress"]),
])
def test_windows_start_tracks_creation_time_and_rejects_duplicate(tmp_path, monkeypatch, job, args, expected):
    monkeypatch.setattr(background, "LOG_DIR", tmp_path)
    monkeypatch.setattr(background, "_launch_lock", lambda job: nullcontext())
    monkeypatch.setattr(background, "_identity", lambda pid: (123456, sys.executable))
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 512, raising=False)
    monkeypatch.setattr(subprocess, "DETACHED_PROCESS", 8, raising=False)
    launches = []

    def launch(command, **kwargs):
        launches.append((command, kwargs))
        return SimpleNamespace(pid=18002)

    monkeypatch.setattr(subprocess, "Popen", launch)
    background.run_background("start", job, args)
    record = json.loads((tmp_path / f"{job}.pid.json").read_text(encoding="utf-8"))
    assert record["created"] == 123456
    assert record["root"] == str(background.PROJECT_ROOT)
    assert launches[0][0][3:] == expected
    assert launches[0][1]["creationflags"] == 520
    with pytest.raises(background.BackgroundError, match="이미 실행 중"):
        background.run_background("start", job, [])
    assert len(launches) == 1


def test_windows_stale_pid_is_never_terminated(tmp_path, monkeypatch):
    monkeypatch.setattr(background, "LOG_DIR", tmp_path)
    (tmp_path / "pipeline.pid.json").write_text(json.dumps({
        "pid": 19, "created": 123456, "python": sys.executable,
        "root": str(background.PROJECT_ROOT), "job": "pipeline", "args": [],
    }), encoding="utf-8")
    monkeypatch.setattr(background, "_identity", lambda pid: (999999, sys.executable))
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("wrong PID killed"))
    background.run_background("stop", "pipeline", [])
    assert background._running("pipeline") is None
    with pytest.raises(background.BackgroundError, match="아닙니다"):
        background.run_background("stop", "pipeline", ["--pid", "19"])


def test_windows_restart_preserves_arguments_and_limited_jobs(tmp_path, monkeypatch):
    record = {"pid": 73, "args": ["--root-path", "/api"]}
    states = iter([record, None])
    monkeypatch.setattr(background, "_running", lambda job: next(states))
    stopped = []
    started = []
    monkeypatch.setattr(background, "_stop", lambda job, args: stopped.append((job, args)))
    monkeypatch.setattr(background, "_start", lambda job, args: started.append((job, args)))
    background.run_background("restart", "api", [])
    assert stopped == [("api", ["--pid", "73"])]
    assert started == [("api", ["--root-path", "/api"])]
    with pytest.raises(background.BackgroundError, match="api/ui"):
        background.run_background("restart", "schedule", [])


def test_windows_task_uses_current_python_and_project(monkeypatch):
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert background.install_windows_task("install") == 0
    command, kwargs = calls[0]
    assert command[0] == "powershell.exe"
    assert command[command.index("-Python") + 1] == sys.executable
    assert command[command.index("-ProjectRoot") + 1] == str(background.PROJECT_ROOT)
    assert command[command.index("-TaskName") + 1].startswith("ProgCons-Scheduler-")
    assert kwargs["cwd"] == background.PROJECT_ROOT


def test_cli_routes_windows_background_options(monkeypatch):
    from progcons import cli

    monkeypatch.setattr(cli, "os", SimpleNamespace(name="nt"))
    calls = []
    monkeypatch.setattr(background, "run_background", lambda *args: calls.append(args))
    result = CliRunner().invoke(
        cli.app, ["background", "start", "api", "--root-path", "/api"]
    )
    assert result.exit_code == 0, result.output
    assert calls == [("start", "api", ["--root-path", "/api"])]


def test_windows_schedule_stop_syncs_db_only_after_verified_tree_exit(monkeypatch):
    from progcons import manager_runtime
    states=iter([{'pid':77},None])
    monkeypatch.setattr(background,'_running',lambda job:next(states))
    calls=[]
    monkeypatch.setattr(subprocess,'run',lambda cmd,**kwargs:calls.append(cmd) or SimpleNamespace(returncode=0))
    monkeypatch.setattr(manager_runtime,'sync_background_stop',
        lambda pid,job:calls.append((pid,job)) or {'status':'interrupted','cycles':[10]})
    background.run_background('stop','schedule',[])
    assert calls==[['taskkill.exe','/PID','77','/T','/F'],(77,'schedule')]
