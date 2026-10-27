#!/usr/bin/env python3
"""Read deployment metadata without changing services, databases or credentials.

Only the generated JSON report is written. No full URLs, passwords, environment
values or command lines are included. Run with the project's activated Python
via sudo to read the live API's process metadata and the local Docker socket.
"""
from __future__ import annotations

import argparse
import grp
import hashlib
import http.client
import json
import os
import re
import socket
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

UNITS = {'api': 'progcons-api.service', 'worker': 'progcons-cloud-schedule.service'}
DB_KEYS = ('POSTGRES_USER', 'POSTGRES_PASSWORD', 'POSTGRES_DB')
SOCKET = '/var/run/docker.sock'


def probe(command, timeout=8):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
        return {'returncode': result.returncode, 'stdout': result.stdout, 'stderr': result.stderr}
    except FileNotFoundError:
        return {'returncode': None, 'error': 'command_not_found'}
    except subprocess.TimeoutExpired:
        return {'returncode': None, 'error': 'command_timeout'}
    except OSError as exc:
        return {'returncode': None, 'error': type(exc).__name__}


def backend(value):
    if not value:
        return None
    # This intentionally never returns an authority, username, password or URL.
    match = re.match(r'^([a-zA-Z][a-zA-Z0-9+.-]*)://', str(value).strip())
    return match[1].split('+', 1)[0].lower() if match else 'unresolved_or_invalid'


def pg_port(value):
    if backend(value) not in {'postgres', 'postgresql'}:
        return None
    try:
        return urlsplit(value).port or 5432
    except (TypeError, ValueError):
        return None


def read_dotenv(path):
    if not path.is_file():
        return {}, {'exists': False}
    try:
        from dotenv import dotenv_values
        # Avoid expanding values against sudo's environment, which is not the
        # environment of either running service. Templates remain unresolved.
        values = dict(dotenv_values(path, interpolate=False))
        present = lambda key: isinstance(values.get(key), str) and bool(values[key].strip())
        return values, {'exists': True, 'database_backend_candidate': backend(values.get('DATABASE_URL')),
                        'postgres_variables_present': {key: present(key) for key in DB_KEYS}}
    except (ImportError, OSError, ValueError) as exc:
        return {}, {'exists': True, 'read_error_type': type(exc).__name__}


def process_environment(pid, proc=Path('/proc')):
    try:
        raw = (proc/str(pid)/'environ').read_bytes()
        return dict(item.decode(errors='replace').split('=', 1) for item in raw.split(b'\0') if b'=' in item), None
    except OSError as exc:
        return {}, type(exc).__name__


def live_connections(pid, port, proc=Path('/proc')):
    """Observe only sockets owned by this PID, not a newly opened DB connection."""
    sockets, files = set(), []
    try:
        for fd in (proc/str(pid)/'fd').iterdir():
            try:
                value = os.readlink(fd)
            except OSError:
                continue
            match = re.fullmatch(r'socket:\[(\d+)\]', value)
            if match:
                sockets.add(match[1])
            elif value.endswith(('.db', '.sqlite', '.sqlite3')):
                # Distinguish LLM/API routing SQLite from a possible app DB.
                name = Path(value).name
                files.append({'name': name, 'role': 'routing_or_api_limit_state' if
                    any(token in name.lower() for token in ('llm', 'router', 'limit', 'api_state')) else 'unclassified_sqlite_file'})
    except OSError as exc:
        return {'read_error_type': type(exc).__name__}
    count = 0
    for name in ('tcp', 'tcp6'):
        try:
            for line in (proc/str(pid)/'net'/name).read_text().splitlines()[1:]:
                words = line.split()
                if len(words) < 10 or words[9] not in sockets or words[3] != '01':
                    continue
                remote_port = int(words[2].rsplit(':', 1)[1], 16)
                if port is not None and remote_port == port:
                    count += 1
        except (OSError, ValueError):
            continue
    return {'configured_pg_port': port, 'established_tcp_sockets_to_that_port': count,
            'sqlite_files_open': files, 'scope': 'live_pid_fds; port_match_is_not_a_database_identity_proof',
            'zero_connections_does_not_prove_sqlite': True}


def service(root, role, dotfiles):
    result = probe(['systemctl', 'show', UNITS[role], '--no-pager',
        '--property=ActiveState,MainPID,WorkingDirectory,EnvironmentFiles'])
    if result.get('returncode') != 0:
        return {'state': 'unknown', 'probe_error': result.get('error', 'systemctl_failed')}
    fields = dict(line.split('=', 1) for line in result['stdout'].splitlines() if '=' in line)
    try:
        pid = int(fields.get('MainPID') or 0)
    except ValueError:
        pid = 0
    info = {'state': fields.get('ActiveState'), 'pid': pid,
            'working_directory': fields.get('WorkingDirectory'),
            'environment_files': fields.get('EnvironmentFiles', '')}
    if not pid:
        return info
    values, error = process_environment(pid)
    if error:
        info['process_environment_error'] = error
    url = values.get('DATABASE_URL')
    # Only the process's startup environment is authoritative here. Python
    # dotenv mutations need not be visible through /proc/PID/environ.
    info['startup_environment_database_backend'] = backend(url)
    working = fields.get('WorkingDirectory')
    info['working_directory_matches_root'] = bool(working) and Path(working).resolve() == root
    candidate_file = '.env' if role == 'api' else '.env.worker'
    candidate = dotfiles.get(candidate_file, {}).get('DATABASE_URL') if info['working_directory_matches_root'] else None
    info['dotenv_database_backend_candidate'] = backend(candidate)
    info['dotenv_candidate_is_not_live_interpreter_confirmation'] = True
    info['live_connections'] = live_connections(pid, pg_port(url or candidate))
    return info


class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__('localhost', timeout=8)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def api_readiness(path='/run/progcons-api/api.sock'):
    connection = UnixHTTP(path)
    try:
        connection.request('GET', '/ready')
        response = connection.getresponse()
        body = response.read(32768)
        info = {'http_status': response.status,
                'scope': 'running_API_ready_handler; only_non_demo_database_ok_checks_its_current_factory'}
        try:
            value = json.loads(body)
            if not isinstance(value, dict):
                raise ValueError('unexpected_response')
            info['response'] = {key: value[key] for key in ('status', 'database', 'mode', 'version') if key in value}
        except (ValueError, TypeError):
            info['response_format'] = 'unavailable_or_non_json'
        return info
    except (OSError, http.client.HTTPException) as exc:
        return {'error_type': type(exc).__name__}
    finally:
        connection.close()


def docker_inventory():
    # This is exactly the local socket in the reported error; no Compose model
    # or environment-file interpolation is involved in this read-only request.
    template = ('{"name":{{json .Names}},"status":{{json .Status}},'
                '"project":{{json (.Label "com.docker.compose.project")}},'
                '"service":{{json (.Label "com.docker.compose.service")}}}')
    result = probe(['docker', '--host', 'unix://'+SOCKET, 'ps', '-a', '--format', template])
    info = {'returncode': result.get('returncode'), 'socket': SOCKET}
    if result.get('returncode') != 0:
        error = result.get('stderr', '').lower()
        info['error'] = ('permission_denied' if 'permission denied' in error else
                         'daemon_unavailable' if 'cannot connect' in error or 'is the docker daemon running' in error
                         else result.get('error', 'docker_command_failed'))
        return info
    info['infrastructure_containers'] = []
    for line in result['stdout'].splitlines():
        try:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError('unexpected_container_row')
            if row.get('service') in {'db', 'postgres', 'postgresql', 'redis', 'nginx'} or row.get('name') == 'progcons-postgres':
                info['infrastructure_containers'].append({key: row.get(key) for key in ('name','status','project','service')})
        except (ValueError, TypeError):
            info['parse_error'] = True
    return info


def compose_metadata(root):
    output = []
    for path in sorted(root.glob('*compose*.y*ml')):
        if not path.is_file() or path.stat().st_size > 500_000:
            continue
        try:
            content = path.read_bytes()
            text = content.decode(errors='replace')
            output.append({'file': path.name, 'sha256': hashlib.sha256(content).hexdigest(),
                'required_environment_variables': sorted(set(re.findall(r'\$\{([A-Za-z_][A-Za-z0-9_]*):?\?', text))),
                'mentions_dotenv_compose': '.env.compose' in text})
        except OSError as exc:
            output.append({'file': path.name, 'read_error_type': type(exc).__name__})
    return output


def collect(root):
    root = root.resolve()
    dotfiles, environment = {}, {}
    for name in ('.env', '.env.worker', '.env.compose'):
        dotfiles[name], environment[name] = read_dotenv(root/name)
    report = {'schema': 1, 'mode': 'read_only_deployment_diagnostic',
        'observed_at_utc': datetime.now(UTC).isoformat(), 'root': str(root),
        'effective_uid': os.geteuid(), 'environment_file_metadata': environment,
        'services': {role: service(root, role, dotfiles) for role in UNITS},
        'api_readiness': api_readiness(), 'docker': docker_inventory(),
        'compose_file_metadata': compose_metadata(root),
        'limitations': ['dotenv candidates are not proof of a running Python Settings object',
            'a ready database response does not itself name PostgreSQL versus SQLite',
            'an open routing SQLite file does not imply that the application DB is SQLite',
            'no database connection, credentials, container or service setting was changed']}
    try:
        meta = Path(SOCKET).stat()
        report['docker_socket_permissions'] = {'mode': oct(meta.st_mode & 0o777),
                                                'group': grp.getgrgid(meta.st_gid).gr_name}
    except (OSError, KeyError) as exc:
        report['docker_socket_permissions'] = {'error_type': type(exc).__name__}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('/home/ubuntu/progcons-news-cloud'))
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error('run_with_sudo_using_the_activated_python; required_to_read_API_process_metadata')
    report = collect(args.root)
    output = args.output or args.root/'logs/deployment-diagnostics'/f'{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}.json'
    if output.parent.is_symlink():
        raise RuntimeError('diagnostic_directory_symlink_refused')
    try:
        output.parent.mkdir(parents=True, mode=0o700)
        created_parent = True
    except FileExistsError:
        created_parent = False
    content = json.dumps(report, ensure_ascii=False, indent=2)+'\n'
    # Never follow or overwrite an existing report path.
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as stream:
        stream.write(content)
    operator = os.environ.get('SUDO_UID'), os.environ.get('SUDO_GID')
    if all(value and value.isdecimal() for value in operator):
        uid, gid = map(int, operator)
        os.chown(output, uid, gid)
        # Only this newly created diagnostics directory is made readable by
        # the operator; no service, secret or Docker socket permissions change.
        if created_parent and output.parent.name == 'deployment-diagnostics':
            os.chown(output.parent, uid, gid)
    print(content, end='')
    print('REPORT_FILE='+str(output))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
