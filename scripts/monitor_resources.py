#!/usr/bin/env python3
"""Linux host/Compose monitor. Standard library only; never starts services."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]


def setting(name: str, default: str = "") -> str:
    if name in os.environ:
        return os.environ[name]
    try:
        for line in (PROJECT / ".env").read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == name:
                return value.strip().strip("\"'")
    except OSError:
        pass
    return default


def command(args: list[str]) -> str:
    try:
        result = subprocess.run(args, cwd=PROJECT, text=True, capture_output=True,
                                timeout=6, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout if result.returncode == 0 else ""


def compose(*args: str) -> list[str]:
    return ["docker", "compose", "-f", str(PROJECT / "compose.yaml"), *args]


def process_role(words: list[str]) -> str:
    if "streamlit" in words and any(word.endswith("streamlit_app.py") for word in words):
        return "streamlit"
    if any("progcons.api:app" in word for word in words):
        return "fastapi"
    if "progcons.cli" in words:
        i = words.index("progcons.cli")
        return words[i + 1] if len(words) > i + 1 else "cli"
    return "python-worker"


def host_snapshot(previous: dict | None = None, *, proc_root: Path = Path("/proc")) -> dict:
    current = time.monotonic()
    clock = os.sysconf("SC_CLK_TCK")
    page_size = os.sysconf("SC_PAGE_SIZE")
    old = (previous or {}).get("processes", [])
    prior = {(row["pid"], row["start_ticks"]): row for row in old}
    delta = current - (previous or {}).get("monotonic", current)
    rows = []
    for proc in proc_root.glob("[0-9]*"):
        try:
            words = proc.joinpath("cmdline").read_bytes().decode(errors="replace").split("\0")
            if not words or not any("python" in Path(w).name for w in words[:1]):
                continue
            cwd = proc.joinpath("cwd").resolve(strict=True)
            if cwd != PROJECT and PROJECT not in cwd.parents:
                continue
            if any(Path(w).name == "monitor_resources.py" for w in words):
                continue
            # Fields after comm (which may contain spaces) start at stat field 3.
            fields = proc.joinpath("stat").read_text().rsplit(") ", 1)[1].split()
            status = proc.joinpath("status").read_text().splitlines()
            nspid = next((line.split()[1:] for line in status if line.startswith("NSpid:")), [])
            pid = int(nspid[-1]) if nspid else int(proc.name)
            if pid == os.getpid():
                continue
            ticks = int(fields[11]) + int(fields[12])
            start_ticks = int(fields[19])
            before = prior.get((pid, start_ticks))
            cpu = ((ticks - before["cpu_ticks"]) / clock / delta * 100
                   if before is not None and delta > 0 else None)
            rows.append({"pid": pid, "role": process_role(words), "state": fields[0],
                         "rss_mib": round(int(fields[21]) * page_size / 1024**2, 2),
                         "cpu_percent_one_core": round(max(0, cpu), 2) if cpu is not None else None,
                         "cpu_ticks": ticks, "start_ticks": start_ticks})
        except (OSError, ValueError, IndexError, RuntimeError):
            continue  # Processes may exit while /proc is being read.
    memory = {}
    try:
        for line in proc_root.joinpath("meminfo").read_text().splitlines():
            key, value = line.split(":", 1)
            if key in {"MemTotal", "MemAvailable", "SwapTotal", "SwapFree"}:
                memory[key + "_mib"] = round(int(value.split()[0]) / 1024, 2)
    except (OSError, ValueError):
        pass
    return {"monotonic": current, "cpu_count": os.cpu_count(), "memory": memory,
            "load_average": list(os.getloadavg()), "processes": sorted(rows, key=lambda r: r["pid"])}


def containers_snapshot(*, include_nginx: bool = False) -> dict:
    services = ["db", "redis"] + (["nginx"] if include_nginx else [])
    ids = command(compose("ps", "--status", "running", "-q", *services)).split()
    stats = []
    if ids:
        for line in command(["docker", "stats", "--no-stream", "--format", "{{json .}}", *ids]).splitlines():
            try:
                stats.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    redis = {}
    for section in ("stats", "memory"):
        output = command(compose("exec", "-T", "redis", "redis-cli", "INFO", section))
        for line in output.splitlines():
            key, sep, value = line.partition(":")
            if sep and key in {"keyspace_hits", "keyspace_misses", "evicted_keys",
                               "used_memory", "total_connections_received"}:
                try:
                    redis[key] = int(value.strip())
                except ValueError:
                    pass
    return {"containers": stats, "redis_global_counters": redis,
            "note": "Counters and I/O are cumulative; compare deltas. Redis hits include control keys.",
            "unavailable": not bool(stats)}


def log_paths() -> list[Path]:
    root = Path(setting("MANAGER_AGENT_LOG_DIR", "logs"))
    if not root.is_absolute():
        root = PROJECT / root
    return [*(PROJECT / "logs" / f"{name}.log" for name in ("ui", "api", "schedule", "manager")),
            root / "manager" / "events.log",
            *(root / "agents" / f"{name}.log" for name in
              ("politics", "international", "society", "economy", "culture", "sports", "tech_science"))]


def display(row: dict) -> str:
    lines = [row["timestamp_utc"]]
    if "host" in row:
        host = row["host"]
        memory = host["memory"]
        lines += [f"Host: {host['cpu_count']} logical CPUs  load={host['load_average']}",
                  f"RAM available/total MiB: {memory.get('MemAvailable_mib')}/{memory.get('MemTotal_mib')}",
                  f"Swap free/total MiB: {memory.get('SwapFree_mib')}/{memory.get('SwapTotal_mib')}",
                  "PID       ROLE                    CPU%    RSS MiB  STATE"]
        for proc in host["processes"]:
            cpu = proc["cpu_percent_one_core"]
            cpu_text = f"{cpu:.1f}" if cpu is not None else "-"
            lines.append(f"{proc['pid']:<9} {proc['role'][:23]:<23} {cpu_text:>6} "
                         f"{proc['rss_mib']:>9.1f}  {proc['state']}")
        if not host["processes"]:
            lines.append("No Python process in this project directory.")
        lines.append("CPU 100% = one logical core. First sample CPU is unavailable.")
    if "infrastructure" in row:
        infra = row["infrastructure"]
        for item in infra["containers"]:
            lines += [f"{item.get('Name')} CPU {item.get('CPUPerc')} RAM {item.get('MemUsage')}",
                      f"  net={item.get('NetIO')} block={item.get('BlockIO')}"]
        if infra["unavailable"]:
            lines.append("No container stats: check Docker access / Compose project / running services.")
        lines.append("Redis global counters: " + json.dumps(infra["redis_global_counters"]))
        lines.append(infra["note"])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--view", choices=("host", "containers", "all", "logs", "guide"), default="all")
    parser.add_argument("--interval", type=float, default=5)
    parser.add_argument("--duration", type=float, default=0, help="0: until Ctrl+C")
    parser.add_argument("--include-nginx", action="store_true", help="Include existing Nginx container stats for UI A/B")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--output", type=Path, help="Append timestamped snapshots to JSONL")
    args = parser.parse_args()
    if args.interval < 1 or args.duration < 0:
        parser.error("interval >= 1 and duration >= 0 required")
    if args.view == "logs":
        print("Following project logs; missing files are retried by tail -F.", flush=True)
        os.execvp("tail", ["tail", "-n", "15", "-F", *map(str, log_paths())])
    if args.view == "guide":
        print("This pane is for notes/results, not automatic load generation.\n"
              "Run bench-read-api on a separate PC/server.\n"
              "Host PID discovery refreshes every sample; CPU 100% means one core.\n"
              "Container I/O is cumulative. Redis counters include all clients.\n"
              "Compare idle / collectors-active / post-test recovery separately.\n"
              "API calls do not reproduce Streamlit browser sessions.")
        return 0
    if sys.platform != "linux":
        parser.error("Host monitoring requires Linux /proc; run this on the EC2 server.")
    previous = None
    started = time.monotonic()
    handle = None
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        handle = args.output.open("a", encoding="utf-8")
    try:
        while True:
            stamp = datetime.now(UTC).isoformat()
            row = {"timestamp_utc": stamp, "project": str(PROJECT)}
            if args.view in {"host", "all"}:
                previous = host_snapshot(previous)
                row["host"] = previous
            if args.view in {"containers", "all"}:
                row["infrastructure"] = containers_snapshot(include_nginx=args.include_nginx)
            if sys.stdout.isatty():
                print("\033[2J\033[H", end="")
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
