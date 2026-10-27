#!/usr/bin/env python3
"""Refuse a second worker owner before the integrated scheduler starts."""
from __future__ import annotations

import subprocess
from pathlib import Path


def main():
    from pause_cloud_workers import local_workers

    result = subprocess.run(["systemctl", "is-active", "progcons-cloud-batch.timer",
                             "progcons-cloud-batch.service", "progcons-cloud-trial.service"],
                            capture_output=True, text=True, timeout=10, check=False)
    states = result.stdout.split()
    if len(states) != 3 or any(s not in {"inactive", "failed", "unknown"} for s in states):
        raise RuntimeError("stop_standalone_batch_timer_and_oneoff_workers_before_schedule")
    workers = local_workers(Path(__file__).resolve().parents[2])
    if any(row["job"] and row["job"] != "monitor_cloud_pipeline" for row in workers.values()):
        raise RuntimeError("another_local_worker_is_running")
    print("SCHEDULER EXCLUSIVITY CHECK PASS")


if __name__ == "__main__":
    main()
