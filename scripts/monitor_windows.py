"""Read-only Windows host/Compose monitor; no service or load-test startup."""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import monitor_resources as shared


def inside_project(value: str | None) -> bool:
    if not value:
        return False
    try:
        path = Path(value).resolve()
        return path == shared.PROJECT or shared.PROJECT in path.parents
    except (OSError, ValueError):
        return False


def belongs_to_project(info: dict) -> bool:
    if inside_project(info.get("cwd")):
        return True
    words = info.get("cmdline") or []
    # Only absolute script paths provide a safe fallback when cwd is unavailable.
    # A shared Python interpreter or a module name alone cannot identify a project.
    return any(Path(word).is_absolute() and word.endswith(".py") and inside_project(word)
               for word in words[1:])


def host_snapshot(psutil, previous: dict | None = None) -> dict:
    # psutil 6+ can cache Process objects across PID reuse; start a fresh inventory.
    clear_cache = getattr(psutil.process_iter, "cache_clear", None)
    if clear_cache:
        clear_cache()
    current = time.monotonic()
    delta = current - (previous or {}).get("monotonic", current)
    prior = {(row["pid"], row["create_time"]): row
             for row in (previous or {}).get("processes", [])}
    rows, infrastructure = [], []
    unavailable = 0
    for proc in psutil.process_iter():
        try:
            name = proc.name().lower()
            if proc.pid == os.getpid():
                continue
            is_python = name.startswith("python")
            is_infrastructure = name in {"vmmem", "vmmemwsl", "com.docker.backend.exe",
                                          "postgres.exe", "redis-server.exe"}
            if not (is_python or is_infrastructure):
                continue
            info = {"cmdline": [], "cwd": None}
            if is_python:
                # cwd access may be denied independently of cmdline access.
                try:
                    info["cwd"] = proc.cwd()
                except psutil.AccessDenied:
                    pass
                try:
                    info["cmdline"] = proc.cmdline()
                except psutil.AccessDenied:
                    pass
                if not belongs_to_project(info):
                    unavailable += int(info["cwd"] is None)
                    continue
                if any(Path(word).name in {"monitor_windows.py", "monitor_resources.py"}
                       for word in info["cmdline"]):
                    continue
            birth = proc.create_time()
            cpu_times = proc.cpu_times()
            seconds = cpu_times.user + cpu_times.system
            before = prior.get((proc.pid, birth))
            cpu = (max(0, seconds - before["cpu_seconds"]) / delta * 100
                   if before and delta > 0 else None)
            row = {"pid": proc.pid, "create_time": birth,
                   "role": shared.process_role(info["cmdline"]) if is_python else name,
                   "cpu_seconds": seconds,
                   "cpu_percent_one_core": round(cpu, 2) if cpu is not None else None,
                   "rss_mib": round(proc.memory_info().rss / 1024**2, 2),
                   "state": proc.status(), "scope": "project" if is_python else "system"}
            rows.append(row)
            if is_infrastructure:
                infrastructure.append(proc.pid)
        except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
            unavailable += 1
    memory = psutil.virtual_memory()
    cpu = psutil.cpu_percent(interval=None)
    return {"monotonic": current, "cpu_count": psutil.cpu_count(),
            "cpu_percent_total": cpu if previous else None,
            "memory": {"MemTotal_mib": round(memory.total / 1024**2, 2),
                       "MemAvailable_mib": round(memory.available / 1024**2, 2)},
            "processes": sorted(rows, key=lambda row: row["pid"]),
            "system_infrastructure_pids": infrastructure, "unavailable_processes": unavailable,
            "note": "System infrastructure may serve other projects. RSS values are not additive. "
                    "Windows paging is not reported as Linux Swap; use Resource Monitor for hard faults."}


def display(row: dict) -> str:
    lines = [row["timestamp_utc"]]
    if "host" in row:
        host = row["host"]
        mem = host["memory"]
        lines += [f"Host CPU total: {host['cpu_percent_total']}% / {host['cpu_count']} logical CPUs",
                  f"RAM available/total MiB: {mem['MemAvailable_mib']}/{mem['MemTotal_mib']}",
                  "PID       SCOPE    ROLE                    CPU%     RSS MiB"]
        for proc in host["processes"]:
            cpu = proc["cpu_percent_one_core"]
            label = f"{cpu:.1f}" if cpu is not None else "-"
            lines.append(f"{proc['pid']:<9} {proc['scope']:<8} {proc['role'][:23]:<23} "
                         f"{label:>6} {proc['rss_mib']:>10.1f}")
        lines += [f"Unavailable process readings: {host['unavailable_processes']}",
                  "Process CPU 100% = one logical core. First sample CPU is unavailable.", host["note"]]
    if "infrastructure" in row:
        lines.append(shared.display({"timestamp_utc": row["timestamp_utc"],
                                     "infrastructure": row["infrastructure"]}))
    return "\n".join(lines)


def log_updates(path: Path, state: tuple | None) -> tuple[tuple | None, str]:
    """Follow missing, appended, truncated, and replaced files without keeping them open."""
    try:
        with path.open("rb") as handle:
            stat = os.fstat(handle.fileno())
            identity = (stat.st_dev, stat.st_ino)
            if state is None:
                offset = max(0, stat.st_size - 16384)
            elif state[0] != identity or stat.st_size < state[1]:
                offset = 0
            else:
                offset = state[1]
            handle.seek(offset)
            data = handle.read(65536)
            new_state = (identity, handle.tell())
        return new_state, data.decode("utf-8", errors="replace")
    except OSError:
        return state, ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--view", choices=("host", "containers", "all", "logs"), default="all")
    parser.add_argument("--interval", type=float, default=5)
    parser.add_argument("--duration", type=float, default=0)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--output", type=Path, help="Append UTC snapshots to JSONL")
    args = parser.parse_args()
    if not math.isfinite(args.interval) or args.interval < 1 or not math.isfinite(args.duration) or args.duration < 0:
        parser.error("interval >= 1 and duration >= 0 required")
    if sys.platform != "win32":
        parser.error("Use monitor_resources.py on Linux; this entry point is for Windows.")
    psutil = None
    if args.view in {"host", "all"}:
        try:
            import psutil
        except ImportError:
            parser.error('Install monitoring dependencies: python -m pip install -e ".[monitor]"')
    started, previous, states = time.monotonic(), None, {}
    handle = None
    if args.output and args.view != "logs":
        args.output.parent.mkdir(parents=True, exist_ok=True)
        handle = args.output.open("a", encoding="utf-8")
    try:
        while True:
            row = {"timestamp_utc": datetime.now(UTC).isoformat(), "project": str(shared.PROJECT)}
            if args.view == "logs":
                for path in shared.log_paths():
                    states[path], data = log_updates(path, states.get(path))
                    if data:
                        print(f"\n[{row['timestamp_utc']}] {path.name}\n{data}", flush=True)
            else:
                if args.view in {"host", "all"}:
                    previous = host_snapshot(psutil, previous)
                    row["host"] = previous
                if args.view in {"containers", "all"}:
                    row["infrastructure"] = shared.containers_snapshot()
                print(display(row), flush=True)
                if handle:
                    handle.write(json.dumps(row, ensure_ascii=False) + "\n")
                    handle.flush()
            if args.once or (args.duration and time.monotonic() - started >= args.duration):
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        pass
    finally:
        if handle:
            handle.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
