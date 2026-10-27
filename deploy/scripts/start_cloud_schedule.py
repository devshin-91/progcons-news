#!/usr/bin/env python3
"""Start the integrated scheduler after admin setup; disable its old Batch timer."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path


def main():
    if os.geteuid() != 0:
        raise RuntimeError("run_with_sudo")
    root = Path(__file__).resolve().parents[2]
    from check_scheduler_exclusive import main as ensure_exclusive
    from configure_cloud_admin import run, verify_admin_api

    result = subprocess.run(["systemctl", "is-active", "progcons-cloud-schedule.service"],
                            capture_output=True, text=True, timeout=10, check=False)
    if result.stdout.strip() == "active":
        print("INTEGRATED SCHEDULER ALREADY ACTIVE")
        return
    ensure_exclusive()
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8",
           "PROGCONS_PROJECT_ROOT": str(root), "PYTHONDONTWRITEBYTECODE": "1"}
    verify_admin_api(root, env)
    run(["systemctl", "disable", "progcons-cloud-batch.timer"])
    run(["systemctl", "enable", "--now", "progcons-cloud-schedule.service"])
    run(["systemctl", "is-active", "--quiet", "progcons-cloud-schedule.service"])
    print("INTEGRATED SCHEDULER ACTIVE: collection schedule + Batch poll/resume")


if __name__ == "__main__":
    main()
