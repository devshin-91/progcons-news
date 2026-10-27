"""Portable process and SSH helpers. No import of Linux server-only modules."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
from pathlib import Path, PurePosixPath

from common import OpsError


def platform_name():
    return 'windows' if sys.platform == 'win32' else 'linux' if sys.platform.startswith('linux') else sys.platform


def application_python(root, *, system=None):
    platform = system or platform_name()
    relative = 'venv/Scripts/python.exe' if platform == 'windows' else 'venv/bin/python'
    result = Path(root) / relative
    if not result.is_file():
        raise OpsError('native_virtual_environment_missing_run_local_setup')
    return result


def checked_project(root):
    root = Path(root).expanduser().resolve()
    if not (root / 'pyproject.toml').is_file() or not (root / 'config/sources.yaml').is_file():
        raise OpsError('local_application_source_missing_use_full_app_directory')
    return root


def posix_project(value):
    if not re.fullmatch(r'/[A-Za-z0-9_./-]+', value) or '..' in PurePosixPath(value).parts:
        raise OpsError('remote_root_requires_absolute_linux_path_without_parent_traversal')
    return value.rstrip('/') or '/'


def ssh_settings(root, args):
    value = {'schema_version': 1, 'host': '161.33.221.57', 'user': 'ubuntu', 'port': 22,
             'identity_file': '~/.ssh/progcons.key', 'remote_root': '/home/ubuntu/progcons-news-cloud',
             'remote_socket': '/run/progcons-api/api.sock', 'local_port': 18080}
    specified = getattr(args, 'ssh_config', None)
    config_path = Path(specified).expanduser() if specified else Path(root) / 'ops/client.json'
    if specified and not config_path.is_file():
        raise OpsError('ssh_client_configuration_missing')
    if config_path.is_file():
        loaded = json.loads(config_path.read_text(encoding='utf-8-sig'))
        if not isinstance(loaded, dict) or set(loaded) - set(value):
            raise OpsError('unsupported_ssh_client_configuration_fields')
        value.update(loaded)
    for argument, key in (('host', 'host'), ('user', 'user'), ('port', 'port'),
                          ('identity', 'identity_file'), ('remote_root', 'remote_root'),
                          ('remote_socket', 'remote_socket'), ('local_port', 'local_port')):
        override = getattr(args, argument, None)
        if override is not None:
            value[key] = override
    if value['schema_version'] != 1:
        raise OpsError('unsupported_ssh_configuration_version')
    host = str(value['host'])
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if (len(host) > 253 or not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?', host)
                or any(not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?', x) for x in host.split('.'))):
            raise OpsError('invalid_ssh_hostname') from None
    if not re.fullmatch(r'[a-z_][a-z0-9_-]*', str(value['user'])):
        raise OpsError('invalid_ssh_username')
    if not 1 <= int(value['port']) <= 65535 or not 1024 <= int(value['local_port']) <= 65535:
        raise OpsError('invalid_ssh_or_local_port')
    value['remote_root'] = posix_project(str(value['remote_root']))
    remote_socket = str(value['remote_socket'])
    if not re.fullmatch(r'/[A-Za-z0-9_./-]+', remote_socket) or '..' in PurePosixPath(remote_socket).parts:
        raise OpsError('invalid_remote_unix_socket')
    identity = Path(value['identity_file']).expanduser()
    # Paths are local to the machine executing the command, never to the SSH server.
    if not identity.is_absolute():
        identity = (config_path.parent / identity).resolve()
    value['identity_file'] = str(identity)
    return value


def ssh_command(settings, *, system=None, validate_key=True, lookup=None):
    platform = system or platform_name()
    lookup = lookup or shutil.which
    executable = lookup('ssh.exe' if platform == 'windows' else 'ssh')
    if not executable:
        raise OpsError('openssh_client_missing_install_windows_optional_client_or_ubuntu_openssh_client')
    identity = Path(settings['identity_file'])
    if validate_key:
        if not identity.is_file():
            raise OpsError('ssh_identity_file_missing_on_this_client')
        if platform != 'windows' and identity.stat().st_mode & 0o077:
            raise OpsError('ssh_identity_permissions_too_open_use_chmod_600_on_linux')
    return [executable, '-i', str(identity), '-p', str(settings['port']),
            '-o', 'IdentitiesOnly=yes', '-o', 'ExitOnForwardFailure=yes',
            '-o', 'ServerAliveInterval=30', '-o', 'ServerAliveCountMax=3']


def destination(settings):
    return settings['user'] + '@' + settings['host']


def tunnel_command(settings, **kwargs):
    return ssh_command(settings, **kwargs) + ['-N', '-T', '-L',
        f"127.0.0.1:{settings['local_port']}:{settings['remote_socket']}", destination(settings)]


def remote_command(settings, profile, options, *, tty=False, **kwargs):
    root = settings['remote_root']
    command = [root + '/venv/bin/python', root + '/ops/ops.py', 'server', profile,
               '--root', root, *options]
    # SSH executes the final command through the remote login shell. Quote that
    # one remote POSIX boundary, while preserving local Windows argv separately.
    remote = 'cd ' + shlex.quote(root) + ' && ' + shlex.join(command)
    return ssh_command(settings, **kwargs) + (['-tt'] if tty else ['-T']) + [destination(settings), remote]


def check_local_port(port):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(('127.0.0.1', port))
    except OSError as exc:
        raise OpsError('local_tunnel_port_in_use_choose_another_local_port') from exc


def run_foreground(command, *, cwd=None, env=None):
    # Preserve the controlling terminal for key passphrases, host-key checks and
    # sudo. Do not persist a detached SSH process or disable host-key verification.
    process = subprocess.Popen(command, cwd=cwd, env=env)
    try:
        return process.wait()
    except KeyboardInterrupt:
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        return 130


def wsl_command(distribution, linux_root, arguments, *, lookup=None):
    lookup = lookup or shutil.which
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', distribution):
        raise OpsError('invalid_wsl_distribution_name')
    posix_project(linux_root)
    executable = lookup('wsl.exe')
    if not executable:
        raise OpsError('wsl_executable_not_found')
    return [executable, '--distribution', distribution, '--cd', linux_root,
            '--exec', 'bash', 'ops/run.sh', 'server', *arguments]


def demo_environment(root):
    # Override the application .env only in the child process. Never rewrite it.
    env = dict(os.environ)
    for name in ('OPENAI_API_KEY', 'OPENROUTER_API_KEY', 'GROQ_API_KEY', 'GEMINI_API_KEY',
                 'ANTHROPIC_API_KEY', 'GEMINI_PAID_API_KEY', 'NAVER_CLIENT_ID',
                 'NAVER_CLIENT_SECRET', 'KAKAO_REST_API_KEY', 'API_WRITE_TOKEN',
                 'ADMIN_PASSWORD', 'ADMIN_PASSWORD_FILE', 'ADMIN_PIPELINE_STATUS_FILE'):
        env[name] = ''
    url = 'sqlite:///' + (Path(root) / 'ops/state/local-demo.sqlite3').resolve().as_posix()
    env.update(PROGCONS_PROJECT_ROOT=str(root), DATABASE_URL=url, POSTGRES_DATABASE_URL=url,
               REDIS_URL='', RIGHTS_PROFILE='portfolio', RIGHTS_DATASET_CONFIRMED='false',
               RIGHTS_COMMENTS_CONFIRMED='false', PROGCONS_UI_DEMO_MODE='true',
               PROGCONS_UI_FORCE_API='false', PROGCONS_API_URL='',
               LLM_ROUTING_MODE='openai', LLM_PAID_BACKUP_ENABLED='false',
               LLM_OPENAI_DIRECT_ENABLED='false', PYTHONDONTWRITEBYTECODE='1',
               PROGCONS_BACKGROUND_LEGACY_ONLY='1', PYTHONUTF8='1')
    return env
