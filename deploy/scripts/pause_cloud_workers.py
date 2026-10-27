#!/usr/bin/env python3
"""Pause this checkout's local workers; keep API/data/TLS and remote batches.

Uses Python's standard library only. Run with sudo on the Ubuntu host.
No credentials, application imports, database writes or provider API calls.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

JOBS = frozenset({
    "schedule", "manager-run", "pipeline", "run-pipeline", "prepare-feed",
    "work-feed", "resume-feed", "retry-feed", "analyze-topic", "analyze-opinions",
    "analyze-research", "llm-batch-tick", "collect", "collect-naver-comments",
    "collect-comment-candidates", "rewrite-briefings", "repair-article-framing",
})
KNOWN_SERVICES = frozenset({
    "progcons-cloud-batch.service", "progcons-cloud-trial.service",
    "progcons-cloud-schedule.service", "progcons-schedule.service",
    "progcons-cloud-manager.service", "progcons-cloud-research.service",
})
PROTECTED = frozenset({
    "progcons-api.service", "progcons-cert-renew.service",
    "progcons-api-firewall.service", "progcons-api-firewall-refresh.service",
})


def job_name(args):
    """Match actual CLI tokens, never substrings in shell command text."""
    for index, word in enumerate(args[:-2]):
        if word == "-m" and args[index + 1] == "progcons.cli":
            job = args[index + 2]
            return job if job in JOBS else None
    for index, word in enumerate(args[:-1]):
        if Path(word).name == "cloud_worker.py":
            job = args[index + 1]
            return job if job in JOBS else None
    if any(Path(word).name == "monitor_cloud_pipeline.py" for word in args):
        return "monitor_cloud_pipeline"
    return None


def processes(root):
    rows = {}
    for directory in Path("/proc").glob("[0-9]*"):
        try:
            raw = (directory / "stat").read_text()
            fields = raw[raw.rfind(")") + 2:].split()
            args = (directory / "cmdline").read_bytes().decode(
                "utf-8", errors="replace").rstrip("\0").split("\0")
            cwd = (directory / "cwd").resolve(strict=True)
            rows[int(directory.name)] = {
                "pid": int(directory.name), "ppid": int(fields[1]),
                "started": fields[19], "state": fields[0],
                "job": job_name(args) if cwd == root else None,
            }
        except (OSError, ValueError, IndexError):
            continue
    return rows


def local_workers(root):
    rows = processes(root)
    selected = {pid: row for pid, row in rows.items() if row["job"]}
    # Include spawned Agent children even when their command has no CLI job token.
    changed = True
    while changed:
        changed = False
        for pid, row in rows.items():
            if pid not in selected and row["ppid"] in selected:
                selected[pid] = {**row, "job": "worker_child"}
                changed = True
    return selected


def alive(row):
    try:
        raw = Path(f"/proc/{row['pid']}/stat").read_text()
        fields = raw[raw.rfind(")") + 2:].split()
        return fields[19] == row["started"] and fields[0] not in {"Z", "X"}
    except (OSError, IndexError):
        return False


class Pause:
    def __init__(self, root, log):
        self.root, self.log = root, log
        self.errors = []

    def say(self, message):
        line = f"{datetime.now().astimezone().isoformat(timespec='seconds')} {message}"
        print(line, flush=True)
        self.log.write(line + "\n")
        self.log.flush()

    def ctl(self, *args, check=True):
        result = subprocess.run(
            ["systemctl", *args], check=False, capture_output=True, text=True, timeout=20,
        )
        if check and result.returncode:
            self.errors.append(f"systemctl {' '.join(args)}: exit={result.returncode}")
            self.say(self.errors[-1])
            if result.stderr.strip():
                self.say(result.stderr.strip()[:2000])
        return result.stdout.strip()

    def properties(self, unit):
        raw = self.ctl("show", unit, "--no-pager", check=False)
        data = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
        # Never include ExecStart, Environment or command arguments in reports.
        return {name: data.get(name, "") for name in (
            "Id", "LoadState", "ActiveState", "SubState", "UnitFileState",
            "WorkingDirectory", "Triggers", "TriggeredBy", "Result",
        )}

    def discover(self):
        names = set(KNOWN_SERVICES) | {"progcons-cloud-batch.timer"}
        for mode in ("list-units", "list-unit-files"):
            raw = self.ctl(mode, "progcons*", "--all", "--no-legend", "--no-pager")
            for line in raw.splitlines():
                words = line.split()
                if words and words[0].startswith("progcons"):
                    names.add(words[0])
        states = {name: self.properties(name) for name in names}
        services = []
        for name, state in states.items():
            if not name.endswith(".service") or name in PROTECTED:
                continue
            if state["LoadState"] in {"not-found", ""}:
                continue
            workdir = state["WorkingDirectory"]
            # Known Oracle units may be transient, but never target another checkout.
            same_root = bool(workdir) and Path(workdir).resolve() == self.root
            if name in KNOWN_SERVICES and (same_root or not workdir):
                services.append(name)
            elif same_root:
                command = self.ctl("show", name, "--property=ExecStart", "--value")
                # systemctl serializes argv as whitespace; identify explicit job tokens.
                if job_name(command.replace(";", " ").split()):
                    services.append(name)
        timers = []
        for name, state in states.items():
            if not name.endswith(".timer") or state["LoadState"] in {"not-found", ""}:
                continue
            targets = set(state["Triggers"].split())
            if targets.intersection(services) or (
                name == "progcons-cloud-batch.timer"
                and "progcons-cloud-batch.service" in services
            ):
                timers.append(name)
        return sorted(services), sorted(timers), states

    def snapshot(self, services, timers):
        return {
            "units": {name: self.properties(name) for name in timers + services},
            "workers": list(local_workers(self.root).values()),
        }

    def stop(self, services, timers, initial, wait_seconds):
        # Disable boot/login activation as well as stopping current timers/services.
        # The JSON report retains every unit's original enable/active state.
        for unit in timers + services:
            state = initial["units"][unit]
            if state["UnitFileState"] in {"enabled", "enabled-runtime"}:
                self.say(f"자동 시작 등록 해제: {unit}")
                self.ctl("disable", unit)
        for unit in timers:
            self.say(f"타이머 중지: {unit}")
            self.ctl("stop", unit)
        remembered = local_workers(self.root)
        for unit in services:
            self.say(f"워커 중지 요청: {unit}")
            self.ctl("stop", "--no-block", unit)
        for row in remembered.values():
            if alive(row) and row["pid"] != os.getpid():
                self.say(f"TERM: PID={row['pid']} job={row['job']}")
                try:
                    os.kill(row["pid"], signal.SIGTERM)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    self.errors.append(f"PID {row['pid']}: permission denied")
        deadline = time.monotonic() + wait_seconds
        while True:
            # Retain original child identities if their parent exits first.
            remembered.update(local_workers(self.root))
            remaining = [row for row in remembered.values() if alive(row)]
            busy = [unit for unit in timers + services if self.properties(unit)["ActiveState"]
                    in {"active", "activating", "deactivating", "reloading"}]
            if not remaining and not busy:
                return []
            if time.monotonic() >= deadline:
                self.errors.append("종료 대기 시간 초과: 남은 PID/유닛은 report.json 참조")
                return remaining
            time.sleep(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("/home/ubuntu/progcons-news-cloud"))
    parser.add_argument("--status", action="store_true", help="상태만 조회, 중지하지 않음")
    parser.add_argument("--wait-seconds", type=int, default=50, choices=range(1, 61), metavar="1..60")
    args = parser.parse_args()
    root = args.root.resolve()
    if not (root / "src/progcons").is_dir():
        parser.error("--root가 ProgCons checkout이 아닙니다.")
    if os.geteuid() != 0:
        parser.error("sudo python3로 실행하세요. 사용자별 작업까지 확인해야 합니다.")
    if Path("/proc/1/comm").read_text().strip() != "systemd":
        parser.error("systemd로 실행 중인 Ubuntu 호스트에서 실행하세요.")
    os.umask(0o077)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    directory = root / "logs" / "worker-pause" / stamp
    created_parents = [parent for parent in (directory.parent, directory.parent.parent)
                       if not parent.exists()]
    directory.mkdir(parents=True, mode=0o700)
    with (directory / "pause.log").open("x", encoding="utf-8") as log:
        pause = Pause(root, log)
        pause.say(f"로그 디렉터리: {directory}")
        services, timers, _ = pause.discover()
        before = pause.snapshot(services, timers)
        report = {"root": str(root), "status_only": args.status, "before": before}
        report_path = directory / "report.json"
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        try:
            pause.say(f"대상 서비스={services} 타이머={timers}")
            for row in before["workers"]:
                pause.say(f"실행 중: PID={row['pid']} job={row['job']}")
            remaining = [] if args.status else pause.stop(services, timers, before, args.wait_seconds)
            report["after"] = pause.snapshot(services, timers)
            report["remaining_workers"] = remaining
            report["errors"] = pause.errors
            for unit, state in report["after"]["units"].items():
                pause.say(f"최종 상태: {unit} active={state['ActiveState']} enabled={state['UnitFileState']}")
            if args.status:
                pause.say("상태 조회 완료. 중지 명령은 실행하지 않았습니다.")
            elif pause.errors:
                pause.say("중지 확인 미완료. report.json의 errors/remaining_workers/after를 확인하세요.")
            else:
                pause.say("LOCAL WORKERS PAUSED: 대상 워커·타이머 중지 확인 완료")
            pause.say("OpenAI 원격 Batch는 조회·취소하지 않았습니다. 원격 처리는 계속될 수 있습니다.")
            pause.say("API·웹·DB·Redis·인증서 갱신은 중지 대상에서 제외했습니다.")
        except Exception as exc:
            pause.errors.append(f"중지 확인 중 예외: {type(exc).__name__}")
            report["errors"] = pause.errors
            pause.say(pause.errors[-1])
            raise
        finally:
            report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
            # Let the invoking Ubuntu user download the diagnostic files directly.
            uid, gid = int(os.environ.get("SUDO_UID", "0")), int(os.environ.get("SUDO_GID", "0"))
            for item in (directory, directory / "pause.log", report_path):
                os.chown(item, uid, gid)
            for parent in created_parents:
                os.chown(parent, uid, gid)
    return 1 if pause.errors else 0


if __name__ == "__main__":
    sys.exit(main())
