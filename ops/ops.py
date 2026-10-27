#!/usr/bin/env python3
"""Shared Windows/Ubuntu operator CLI; role-specific work uses existing backends."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from collections import deque
from pathlib import Path

from common import OpsError, stamp
from platform_ops import (
    application_python,
    check_local_port,
    checked_project,
    demo_environment,
    platform_name,
    remote_command,
    run_foreground,
    ssh_settings,
    tunnel_command,
    wsl_command,
)

ROOT = Path(__file__).resolve().parents[1]
READ_PROFILES = {'status', 'logs'}


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    sub = result.add_subparsers(dest='scope', required=True)
    doctor = sub.add_parser('doctor', help='Inspect this client, without installing anything')
    doctor.add_argument('--root', type=Path, default=ROOT)
    snapshot = sub.add_parser('snapshot', help='Export source/context on either OS without server control')
    snapshot.add_argument('--root', type=Path, default=ROOT)
    snapshot.add_argument('--output', type=Path)
    snapshot.add_argument('--apply', action='store_true')
    for name in ('server', 'wsl'):
        p = sub.add_parser(name, help='Ubuntu host backend' if name == 'server' else 'Run the Ubuntu backend inside an explicit WSL distro')
        if name == 'wsl':
            p.add_argument('--distribution', default='Ubuntu-24.04')
            p.add_argument('--linux-root', default='/home/ubuntu/progcons-news-cloud')
        p.add_argument('arguments', nargs=argparse.REMAINDER)
    tunnel = sub.add_parser('tunnel', help='Foreground SSH tunnel to the administrator Unix socket')
    remote = sub.add_parser('remote', help='Run an existing server profile via SSH')
    remote.add_argument('profile')
    for p in (tunnel, remote):
        p.add_argument('--root', type=Path, default=ROOT)
        p.add_argument('--ssh-config', type=Path)
        p.add_argument('--host')
        p.add_argument('--user')
        p.add_argument('--port', type=int)
        p.add_argument('--identity', help='Private-key path on this client; key contents are never read')
        p.add_argument('--remote-root')
        p.add_argument('--remote-socket')
        p.add_argument('--local-port', type=int)
        p.add_argument('--plan', action='store_true', help='Print argv without connecting or reading a private key')
    remote.add_argument('--apply', action='store_true')
    remote.add_argument('--server-config', default='ops/cloud.json')
    remote.add_argument('--cycle', type=int)
    remote.add_argument('--minutes', type=int, default=30, choices=range(1, 61), metavar='1..60')
    remote.add_argument('--job', choices=('schedule', 'api', 'db', 'redis', 'nginx'), default='schedule')
    remote.add_argument('--lines', type=int, default=100, choices=range(1, 5001), metavar='1..5000')
    remote.add_argument('--stage')
    remote.add_argument('--from-stage')
    remote.add_argument('--key', action='append', default=[])
    local = sub.add_parser('local', help='Native Windows/Ubuntu API and Streamlit processes')
    local.add_argument('action', choices=('setup', 'start', 'stop', 'restart', 'status', 'logs'))
    local.add_argument('job', nargs='?', choices=('api', 'ui', 'all'), default='all')
    local.add_argument('--root', type=Path, default=ROOT)
    local.add_argument('--mode', choices=('demo', 'configured'), default='demo')
    local.add_argument('--apply', action='store_true')
    local.add_argument('--api-port', type=int, default=8000)
    local.add_argument('--ui-port', type=int, default=8501)
    local.add_argument('--lines', type=int, default=100, choices=range(1, 5001), metavar='1..5000')
    return result


def server(arguments):
    if platform_name() != 'linux' or not Path('/proc').is_dir():
        raise OpsError('ubuntu_server_backend_requires_linux_use_remote_or_explicit_wsl')
    # Import POSIX locks only after the user has selected the Linux server role.
    from cloud_ops import main as server_main
    return server_main(arguments)


def doctor(root):
    system = platform_name()
    report = {'client_platform': system, 'python': sys.version.split()[0],
        'openssh_client': shutil.which('ssh.exe' if system == 'windows' else 'ssh'),
        'wsl_executable': shutil.which('wsl.exe') if system == 'windows' else None,
        'server_role_requires': 'Ubuntu 24.04 amd64 + systemd + Docker',
        'native_local_role': 'API and Streamlit, demo by default; configured mode uses existing local DB settings',
        'root': str(Path(root).resolve()), 'services_started': False}
    try:
        report['application_python'] = str(application_python(root))
    except OpsError:
        report['application_python'] = None
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def remote_options(a):
    options = ['--config', a.server_config, '--minutes', str(a.minutes),
               '--job', a.job, '--lines', str(a.lines)]
    if a.apply:
        options += ['--apply']
    if a.cycle is not None:
        if a.cycle < 1:
            raise OpsError('explicit_positive_cycle_required')
        options += ['--cycle', str(a.cycle)]
    for name in ('stage', 'from_stage'):
        if getattr(a, name):
            options += ['--' + name.replace('_', '-'), getattr(a, name)]
    for key in a.key:
        if not key.isidentifier() or not key.isupper():
            raise OpsError('invalid_secret_field_name')
        options += ['--key', key]
    return options


def remote(a):
    pipeline = json.loads(Path(__file__).with_name('pipeline.json').read_text())
    if a.profile not in {*pipeline['profiles'], 'stage'}:
        raise OpsError('unknown_remote_server_profile')
    if a.profile == 'stage' and a.stage not in pipeline['timeouts']:
        raise OpsError('unknown_remote_stage')
    if a.from_stage and a.from_stage not in pipeline['timeouts']:
        raise OpsError('unknown_remote_from_stage')
    if a.profile in {'evidence', 'resume-collection', 'resume-analysis'} and not a.cycle:
        raise OpsError('explicit_positive_cycle_required')
    if '\n' in a.server_config or '\r' in a.server_config or '\0' in a.server_config:
        raise OpsError('invalid_server_configuration_path')
    settings = ssh_settings(a.root, a)
    plan = a.plan or (not a.apply and a.profile not in READ_PROFILES)
    effective = a.stage if a.profile == 'stage' else a.profile
    needs_input = effective in {'admin', 'secrets', 'install'} and a.apply
    if needs_input and not plan and not sys.stdin.isatty():
        raise OpsError('interactive_terminal_required_for_remote_password_setup')
    tty = a.apply and sys.stdin.isatty()
    command = remote_command(settings, a.profile, remote_options(a), tty=tty, validate_key=not plan)
    if plan:
        print(json.dumps({'mode': 'plan', 'scope': 'remote', 'argv': command,
                          'connected': False}, ensure_ascii=False, indent=2))
        return 0
    return run_foreground(command)


def tunnel(a):
    settings = ssh_settings(a.root, a)
    command = tunnel_command(settings, validate_key=not a.plan)
    if a.plan:
        print(json.dumps({'mode': 'plan', 'scope': 'tunnel', 'argv': command,
                          'connected': False}, ensure_ascii=False, indent=2))
        return 0
    check_local_port(int(settings['local_port']))
    print('SSH tunnel runs in this terminal. After it connects, open http://127.0.0.1:'
          + str(settings['local_port']) + '/admin ; Ctrl+C closes the tunnel.', flush=True)
    return run_foreground(command)


def local(a):
    root = checked_project(a.root)
    if (root / '.env.worker').exists():
        raise OpsError('local_role_refuses_cloud_worker_checkout_use_server_or_a_separate_local_copy')
    if not all(1024 <= p <= 65535 for p in (a.api_port, a.ui_port)) or a.api_port == a.ui_port:
        raise OpsError('invalid_or_colliding_local_ports')
    mutating = a.action in {'setup', 'start', 'stop', 'restart'}
    if a.action == 'setup':
        if not a.apply:
            print(json.dumps({'mode': 'plan', 'scope': 'local', 'action': 'setup',
                'venv': str(root / 'venv'), 'extras': ['api', 'ui'],
                'database_initialized': False, 'services_started': False}, indent=2))
            return 0
        other = root / ('venv/bin/python' if platform_name() == 'windows' else 'venv/Scripts/python.exe')
        if other.exists():
            raise OpsError('virtual_environment_belongs_to_another_os_create_a_separate_checkout')
        if not (root / 'venv').exists():
            subprocess.run([sys.executable, '-m', 'venv', str(root / 'venv')], check=True)
        executable = application_python(root)
        for command in ([str(executable), '-m', 'pip', 'install', '-c', str(root / 'ci/constraints.txt'),
                         '-e', str(root) + '[api,ui]'],
                        [str(executable), '-m', 'pip', 'check']):
            code = run_foreground(command, cwd=root)
            if code:
                return code
        print('Local dependencies ready. Existing .env and database were not changed.')
        return 0
    if mutating and not a.apply:
        print(json.dumps({'mode': 'plan', 'scope': 'local', 'action': a.action,
                          'job': a.job, 'data_mode': a.mode}, indent=2))
        return 0
    if a.action == 'logs':
        jobs = ('api', 'ui') if a.job == 'all' else (a.job,)
        for job in jobs:
            path = root / 'logs' / (job + '.log')
            if not path.is_file():
                raise OpsError('local_log_file_missing')
            print('[' + job + ']')
            with path.open(encoding='utf-8', errors='replace') as stream:
                print(''.join(deque(stream, maxlen=a.lines)), end='')
        return 0
    executable = application_python(root)
    env = demo_environment(root) if a.mode == 'demo' else {
        **os.environ, 'PROGCONS_PROJECT_ROOT': str(root), 'PROGCONS_BACKGROUND_LEGACY_ONLY': '1'}
    if a.mode == 'configured' and not (root / '.env').is_file():
        raise OpsError('configured_local_mode_requires_existing_local_environment')
    env['PROGCONS_PYTHON'] = str(executable)
    jobs = ('api', 'ui') if a.job == 'all' else (a.job,)
    if a.action == 'stop':
        jobs = tuple(reversed(jobs))
    for job in jobs:
        command = [str(executable), '-m', 'progcons.cli', 'background', a.action, job]
        if a.action == 'start':
            command += (['--host', '127.0.0.1', '--port', str(a.api_port)] if job == 'api'
                        else ['--server.address=127.0.0.1', '--server.port=' + str(a.ui_port)])
        code = run_foreground(command, cwd=root, env=env)
        if code:
            return code
    return 0


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments:
        parser().print_help()
        return 0
    scopes = {'doctor', 'snapshot', 'server', 'remote', 'local', 'tunnel', 'wsl', '-h', '--help'}
    if arguments[0] not in scopes:
        # Preserve existing Ubuntu run.sh status/start/... commands. Windows
        # never silently translates them into a different local or remote target.
        if platform_name() == 'linux':
            return server(arguments)
        raise OpsError('choose_remote_local_tunnel_or_wsl_explicitly_on_windows')
    a = parser().parse_args(arguments)
    if a.scope == 'doctor':
        return doctor(a.root)
    if a.scope == 'snapshot':
        root = a.root.expanduser().resolve()
        output = a.output.expanduser().resolve() if a.output else root / 'logs/ops-client' / stamp()
        if not a.apply:
            print(json.dumps({'mode': 'plan', 'scope': 'source-context', 'root': str(root),
                              'output': str(output)}, ensure_ascii=False, indent=2))
            return 0
        from context_export import export
        output.mkdir(parents=True, mode=0o700)
        export(root, output)
        return 0
    if a.scope == 'server':
        return server(a.arguments)
    if a.scope == 'wsl':
        if platform_name() != 'windows':
            raise OpsError('wsl_adapter_is_for_native_windows_clients')
        if not a.arguments:
            raise OpsError('wsl_requires_an_explicit_server_profile')
        return run_foreground(wsl_command(a.distribution, a.linux_root, a.arguments))
    if a.scope == 'remote':
        return remote(a)
    if a.scope == 'tunnel':
        return tunnel(a)
    if a.scope == 'local':
        return local(a)
    raise OpsError('unknown_scope')


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except OpsError as exc:
        print('STOP: ' + str(exc), file=sys.stderr)
        raise SystemExit(1) from None
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print('STOP: ' + type(exc).__name__, file=sys.stderr)
        raise SystemExit(1) from None
