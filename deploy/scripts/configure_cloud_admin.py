#!/usr/bin/env python3
"""Configure admin credentials, safe status sharing and the stopped scheduler."""
from __future__ import annotations

import argparse
import getpass
import grp
import json
import os
import pwd
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "diagnostics"))


class AdminCommandError(RuntimeError):
    def __init__(self, args, stderr):
        scripts = [Path(item).stem for item in args if item.endswith(".py")]
        self.reason = "admin_setup_command_failed_" + (scripts[-1] if scripts else Path(args[0]).name.replace("-", "_"))
        match = re.search(r"(?m)^RuntimeError: ([a-z0-9_]{1,160})$", stderr)
        self.child_reason = match[1] if match else None
        kind = re.findall(r"(?m)^(?:[a-zA-Z_][\w.]*\.)?([A-Z][A-Za-z0-9_]*(?:Error|Timeout)):", stderr)
        self.child_error_type = kind[-1] if kind else None
        super().__init__(self.reason)


def run(args, *, env=None):
    result = subprocess.run(args, env=env, capture_output=True, text=True, timeout=60, check=False)
    if result.returncode:
        # Commands may read private settings. Never echo arbitrary child output.
        raise AdminCommandError(args, result.stderr)
    return result.stdout


def updated_env(text, updates):
    lines = []
    for line in text.splitlines():
        match = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        if match is None or match[1] not in updates:
            lines.append(line)
    return "\n".join([*lines, *(key + "=" + value for key, value in updates.items())]) + "\n"


def verify_admin_api(root, env):
    """Wait for the socket only; credential/permission failures must stop immediately."""
    if Path('/etc/progcons/credentials-v52/api.cred').is_file():
        return run([str(root/'venv/bin/python'),str(root/'deploy/scripts/secrets_run.py'),'--root',str(root),
                    '--api','--',str(root/'venv/bin/python'),str(root/'deploy/scripts/check_admin_local.py')],env=env)
    import time
    for attempt in range(10):
        try:
            return run(["runuser", "-u", "progcons-web", "--", str(root / "venv/bin/python"),
                        str(root / "deploy/scripts/check_admin_local.py")], env=env)
        except AdminCommandError as exc:
            if exc.child_error_type not in {"ConnectError", "ConnectionError", "FileNotFoundError"} or attempt == 9:
                raise
            time.sleep(0.5)


def atomic_write(path, content, *, uid, gid, mode):
    if path.is_symlink():
        raise RuntimeError("admin_setup_refuses_symlink")
    fd, name = tempfile.mkstemp(prefix=".admin-setup-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chown(temporary, uid, gid)
        temporary.chmod(mode)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def configure_files(root, directory, password, *, operator, web_gid):
    if len(password) < 12 or "\n" in password or "\r" in password:
        raise RuntimeError("admin_password_requires_12_characters_and_one_line")
    secret = root / ".admin-password"
    paths = [root / ".env", root / ".env.worker", secret]
    if any(path.is_symlink() for path in paths):
        raise RuntimeError("admin_configuration_symlink_refused")
    if not all(path.is_file() for path in paths[:2]):
        raise RuntimeError("api_and_worker_environment_files_required")
    backup = directory / "before"
    backup.mkdir(mode=0o700)
    for path in paths:
        if path.exists():
            shutil.copy2(path, backup / path.name)
            (backup / path.name).chmod(0o600)
    updates = {"ADMIN_PASSWORD": "", "ADMIN_PASSWORD_FILE": str(secret),
               "ADMIN_PIPELINE_STATUS_FILE": "/run/progcons-status/pipeline.json"}
    contents = [updated_env(path.read_text(encoding="utf-8"), updates) for path in paths[:2]]
    # Write the secret before referring to it. File contents are literal, so
    # ${...}, quotes and Unicode in a password are not dotenv interpolation.
    atomic_write(secret, password + "\n", uid=operator.pw_uid, gid=web_gid, mode=0o640)
    atomic_write(paths[0], contents[0], uid=operator.pw_uid, gid=web_gid, mode=0o640)
    atomic_write(paths[1], contents[1], uid=operator.pw_uid, gid=operator.pw_gid, mode=0o600)
    return backup


def main():
    if Path('/etc/progcons/credentials-v52/state.json').is_file():
        raise RuntimeError('credentials_managed_use_credential_rotation_not_legacy_setup')
    from batchcheck.common import Report, error_details

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    if os.geteuid() != 0:
        parser.error("run with sudo using the checkout's venv/bin/python")
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(root)) or not (root / "src/progcons").is_dir():
        parser.error("unsupported project path")
    operator = pwd.getpwuid(root.stat().st_uid)
    if operator.pw_uid < 1000 or not re.fullmatch(r"[a-z_][a-z0-9_-]*", operator.pw_name):
        parser.error("checkout must belong to the unprivileged deployment operator")
    report = Report(root, "configure-admin")
    try:
        states = subprocess.run(["systemctl", "is-active", "progcons-cloud-batch.timer",
            "progcons-cloud-batch.service", "progcons-cloud-schedule.service"],
            capture_output=True, text=True, timeout=10, check=False).stdout.split()
        if len(states) != 3 or any(s not in {"inactive", "failed", "unknown"} for s in states):
            raise RuntimeError("pause_batch_and_scheduler_before_admin_setup")
        environment = run(["systemctl", "show", "progcons-api.service", "-p", "Environment", "--value"])
        if any(item.partition("=")[0] in {"ADMIN_PASSWORD", "ADMIN_PASSWORD_FILE", "ADMIN_PIPELINE_STATUS_FILE"}
               for item in shlex.split(environment)):
            raise RuntimeError("api_service_environment_overrides_admin_configuration")
        web_gid = grp.getgrnam("progcons-web").gr_gid
        unit_path = Path("/etc/systemd/system/progcons-cloud-schedule.service")
        unit = (root / "deploy/systemd/progcons-cloud-schedule.service.in").read_text().replace(
            "@PROJECT@", str(root)).replace("@OPERATOR@", operator.pw_name)
        tmp_path = Path("/etc/tmpfiles.d/progcons-status.conf")
        tmp = f"d /run/progcons-status 2750 {operator.pw_name} progcons-web -\n"
        for path, text in ((unit_path, unit), (tmp_path, tmp)):
            if path.is_symlink() or (path.exists() and path.read_text() != text):
                raise RuntimeError("existing_admin_or_schedule_system_file_differs")
        report.save("PLAN", scope="admin_password_api_restart_status_snapshot_scheduler_install_only",
                    scheduler_started=False, external_admin="403_preserved", password_source="private_file")
        if not args.apply:
            print("PLAN ONLY: use --apply for the password prompt and configuration")
            return 0
        if not sys.stdin.isatty():
            raise RuntimeError("interactive_terminal_required_for_hidden_password_input")
        password = getpass.getpass("새 관리자 비밀번호 (12자 이상, 입력 숨김): ")
        if password != getpass.getpass("비밀번호 확인: "):
            raise RuntimeError("admin_password_confirmation_mismatch")
        configure_files(root, report.path, password, operator=operator, web_gid=web_gid)
        password = None
        report.save("RUNNING", configuration_applied=True)
        report.event("admin_credentials_saved", password_printed=False)
        status_dir = Path("/run/progcons-status")
        if status_dir.is_symlink():
            raise RuntimeError("admin_status_directory_symlink_refused")
        status_dir.mkdir(exist_ok=True)
        os.chown(status_dir, operator.pw_uid, web_gid)
        status_dir.chmod(0o2750)
        for path, text in ((unit_path, unit), (tmp_path, tmp)):
            atomic_write(path, text, uid=0, gid=0, mode=0o644)
        run(["systemd-analyze", "verify", str(unit_path)])
        run(["systemctl", "daemon-reload"])
        run(["usermod", "-a", "-G", "progcons-web", operator.pw_name])
        env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8",
               "PROGCONS_PROJECT_ROOT": str(root), "PYTHONDONTWRITEBYTECODE": "1"}
        python = str(root / "venv/bin/python")
        snapshot = run(["runuser", "-u", operator.pw_name, "--", python,
                        str(root / "deploy/scripts/refresh_admin_status.py")], env=env)
        report.event("admin_snapshot_written", result=json.loads(snapshot))
        run(["systemctl", "restart", "progcons-api.service"])
        # Uvicorn Type=exec becomes active before the socket is ready. Bound
        # retries below only check readiness; no repeated setting changes.
        check = verify_admin_api(root, env)
        if check is None:
            raise RuntimeError("admin_api_verification_failed_check_service_journal")
        report.save("PASS", authentication=json.loads(check), scheduler_started=False,
                    browser_url="http://127.0.0.1:18080/admin",
                    tunnel="127.0.0.1:18080:/run/progcons-api/api.sock")
        report.event("admin_setup_finished", status="PASS", report=str(report.path / "report.json"))
        return 0
    except Exception as exc:  # noqa: BLE001 - never expose child output or the entered credential
        details = error_details(exc)
        if isinstance(exc, AdminCommandError):
            details["child_reason"] = exc.child_reason
            details["child_error_type"] = exc.child_error_type
        if type(exc) is RuntimeError and re.fullmatch(r"[a-z0-9_]{1,160}", str(exc)):
            details["reason"] = str(exc)
        report.save("FAIL", error=details)
        report.event("admin_setup_failed", **details)
        print("Report:", report.path / "report.json")
        return 1
    finally:
        for path in [report.path, *report.path.rglob("*")]:
            os.chown(path, operator.pw_uid, operator.pw_gid)


if __name__ == "__main__":
    raise SystemExit(main())
