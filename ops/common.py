from __future__ import annotations

import ipaddress
import json
import os
import re
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path


class OpsError(RuntimeError):
    pass


def stamp():
    return datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')


def atomic(path, data, mode=0o600):
    path = Path(path)
    if path.is_symlink():
        raise OpsError('symlink_target_refused')
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.cloud-ops-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data if isinstance(data, bytes) else data.encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, mode)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def save_json(path, value):
    atomic(path, json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def config(root, path, *, require_file=True):
    root = Path(root).resolve()
    if not re.fullmatch(r'/[A-Za-z0-9_./-]+', str(root)) or not (root / 'src/progcons').is_dir():
        raise OpsError('invalid_project_root')
    path = Path(path)
    if not path.is_absolute():
        path = root / path
    if not path.is_file():
        if require_file:
            raise OpsError('copy_ops_cloud_example_json_to_cloud_json_first')
        path = root / 'ops/cloud.example.json'
    value = json.loads(path.read_text())
    if value.get('schema_version') != 1 or value.get('compose_project') != 'progcons-cloud':
        raise OpsError('unsupported_configuration')
    if Path(value['project_root']).resolve() != root:
        raise OpsError('configuration_root_mismatch')
    ip = ipaddress.ip_address(value['public_ip'])
    if ip.version != 4 or not ip.is_global:
        raise OpsError('public_ipv4_required_for_current_template')
    if value.get('database_mode') not in {'new', 'restore'}:
        raise OpsError('database_mode_must_be_new_or_restore')
    if value['database_mode'] == 'restore' and not value.get('database_backup'):
        raise OpsError('restore_requires_explicit_backup_path')
    if value['database_mode'] == 'restore' and not value.get('router_backup'):
        raise OpsError('restore_requires_router_ledger_backup_to_preserve_paid_attempts')
    if not 1024 <= int(value.get('admin_local_port', 0)) <= 65535:
        raise OpsError('invalid_admin_local_port')
    if not re.fullmatch(r'[a-z_][a-z0-9_-]*', value.get('ssh_user', '')):
        raise OpsError('invalid_ssh_user')
    if value.get('rights_profile') not in {'research', 'portfolio', 'licensed'}:
        raise OpsError('invalid_rights_profile')
    # Configuration is data, never a free-form shell command.
    forbidden = re.compile(r'(password|api_key|client_secret|private_key)', re.IGNORECASE)
    if any(forbidden.search(k) for k in value):
        raise OpsError('secrets_belong_in_private_worker_file')
    return value, path.resolve()


def python(root):
    path = Path(root) / 'venv/bin/python'
    if not path.is_file():
        raise OpsError('target_virtual_environment_missing')
    return str(path)


def run(argv, *, root=None, timeout=120, input=None, capture=False):
    return subprocess.run([str(x) for x in argv], cwd=root, check=True,
                          timeout=timeout, input=input, capture_output=capture)


def compose(root, *args, http=False):
    root = Path(root)
    env = root / '.env.compose'
    if env.is_symlink() or not env.is_file() or env.stat().st_mode & 0o077:
        raise OpsError('compose_credentials_missing_or_not_private')
    files = ['compose.yaml', 'compose.runtime-react.yaml']
    files += ['ops/compose.http.yaml'] if http else ['compose.cloud.yaml', 'compose.cloud-tls.yaml']
    command = ['sudo', 'docker', 'compose', '--env-file', str(env), '-p', 'progcons-cloud']
    for file in files:
        command += ['-f', str(root / file)]
    identity = root / 'ops/state/compose.identity.json'
    if not http and identity.is_file():
        command += ['-f', str(identity)]
    return command + [str(x) for x in args]


def private_env(root, name):
    from dotenv import dotenv_values

    path = Path(root) / name
    if path.is_symlink() or not path.is_file():
        raise OpsError('required_environment_file_missing')
    if path.stat().st_mode & 0o007:
        raise OpsError('environment_file_has_world_permissions')
    if name != '.env' and path.stat().st_mode & 0o077:
        raise OpsError('worker_or_compose_environment_not_private')
    return dict(dotenv_values(path, interpolate=False))


def worker_environment(root):
    # Do not inherit another checkout's credentials or PROGCONS_* overrides.
    values = private_env(root, '.env.worker')
    keep = {k: v for k, v in os.environ.items()
            if k in {'PATH', 'LANG', 'LC_ALL', 'TERM', 'HOME', 'USER', 'LOGNAME'}}
    keep.update({k: v for k, v in values.items() if v is not None})
    keep.update(PROGCONS_PROJECT_ROOT=str(root), PYTHONDONTWRITEBYTECODE='1')
    return keep
