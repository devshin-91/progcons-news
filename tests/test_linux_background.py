from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from progcons.config import PROJECT_ROOT


def _live_state(pid):
    for path in Path("/proc").glob("[0-9]*/status"):
        try:
            rows = dict(line.split(":", 1) for line in path.read_text(encoding="utf-8").splitlines() if ":" in line)
            if int(rows.get("NSpid", "0").split()[-1]) == pid:
                return rows["State"].strip()[0] not in {"Z", "X"}
        except (OSError, ValueError, KeyError):
            continue
    return False


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("setsid"), reason="Linux process groups")
@pytest.mark.parametrize("job", ["manager", "schedule"])
def test_linux_manager_jobs_start_once_and_stop_their_children(tmp_path, job):
    script_dir = tmp_path / "deploy/scripts"
    script_dir.mkdir(parents=True)
    script = script_dir / "background.sh"
    shutil.copyfile(PROJECT_ROOT / "deploy/scripts/background.sh", script)
    package = tmp_path / "progcons"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    # A local stand-in waits instead of touching the actual DB or API.
    (package / "cli.py").write_text(
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        "if sys.argv[1] == 'manager-mark-stopped':\n"
        "    Path('stop-hook.args').write_text(' '.join(sys.argv[2:]))\n"
        "    sys.exit(0)\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(sys.argv[1], flush=True)\n"
        # Publish readiness only after both the PID content and log are ready.
        "Path('child.pid.tmp').write_text(str(child.pid))\n"
        "Path('child.pid.tmp').replace('child.pid')\n"
        "time.sleep(60)\n", encoding="utf-8")
    environment = {**os.environ, "PROGCONS_PYTHON": sys.executable}

    def command(action):
        return subprocess.run(["bash", str(script), action, job], cwd=tmp_path,
                              env=environment, capture_output=True, text=True, timeout=15, check=False)

    pids = []
    try:
        started = command("start")
        assert started.returncode == 0, started.stderr
        parent_pid = int((tmp_path / f"logs/{job}.pid").read_text(encoding="utf-8"))
        pids.append(parent_pid)
        deadline = time.monotonic() + 5
        while not (tmp_path / "child.pid").exists() and time.monotonic() < deadline:
            time.sleep(.02)
        child_pid = int((tmp_path / "child.pid").read_text(encoding="utf-8"))
        pids.append(child_pid)
        assert _live_state(parent_pid) and _live_state(child_pid)
        assert (tmp_path / f"logs/{job}.log").read_text(encoding="utf-8").strip() == (
            "manager-run" if job == "manager" else "schedule")
        assert command("status").returncode == 0
        duplicate = command("start")
        assert duplicate.returncode != 0 and "이미 실행 중" in duplicate.stderr
        stopped = command("stop")
        assert stopped.returncode == 0, stopped.stderr
        assert "프로세스 그룹" in stopped.stdout
        deadline = time.monotonic() + 5
        while any(_live_state(pid) for pid in pids) and time.monotonic() < deadline:
            time.sleep(.02)
        assert not any(_live_state(pid) for pid in pids)
        assert (tmp_path / 'stop-hook.args').read_text(encoding="utf-8") == f'--pid {parent_pid} --job {job}'
    finally:
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
