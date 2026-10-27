"""Read only, project-scoped service owners shared by both command surfaces."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

UNITS = {'schedule': 'progcons-cloud-schedule.service', 'api': 'progcons-api.service'}


def unit_state(root, job):
    unit = UNITS[job]
    try:
        result = subprocess.run(['systemctl', 'show', unit, '--no-pager',
            '--property=LoadState,ActiveState,SubState,MainPID,WorkingDirectory'],
            capture_output=True, text=True, timeout=3, check=False)
        if result.returncode:
            raise ValueError('systemctl_unavailable')
        values = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
        loaded = values.get('LoadState') == 'loaded'
        working = values.get('WorkingDirectory')
        owned = loaded and bool(working) and Path(working).resolve() == Path(root).resolve()
        return {'owner': 'systemd' if owned else 'other' if loaded and working else 'unknown',
                'unit': unit, 'configured': loaded, 'state': values.get('ActiveState', 'unknown'),
                'substate': values.get('SubState'), 'pid': int(values.get('MainPID') or 0),
                'reason': None if owned else 'different_checkout' if loaded and working else 'unconfirmed'}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {'owner': 'unknown', 'unit': unit, 'configured': False,
                'state': 'unknown', 'pid': 0, 'reason': 'systemctl_unavailable'}


def _docker_read(arguments, *, privileged=False):
    """Only ps/inspect/log metadata; never grant Docker membership or change a unit."""
    command = ['docker', *arguments]
    if privileged:
        command = ['sudo', '-n', '--', 'docker', '--host', 'unix:///var/run/docker.sock', *arguments]
    try:
        value = subprocess.run(command, capture_output=True, text=True, timeout=8, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, privileged, 'docker_timeout' if isinstance(exc, subprocess.TimeoutExpired) else 'docker_cli_unavailable'
    if value.returncode == 0:
        return value, privileged, None
    error = (value.stderr or '').lower()
    # Elevate only for the local socket that actually returned permission denied.
    # A remote Docker authentication failure must not select root's context.
    if not privileged and 'permission denied' in error and '/var/run/docker.sock' in error:
        return _docker_read(arguments, privileged=True)
    reason = ('docker_privileged_read_unavailable' if privileged else
              'docker_socket_permission_denied' if 'permission denied' in error else 'docker_query_failed')
    return None, privileged, reason


def docker_components(root):
    unknown = lambda reason: {job: {'owner': 'unknown', 'state': 'unknown', 'reason': reason}
                              for job in ('db', 'redis', 'nginx', 'ui')}
    value, privileged, error = _docker_read(['ps', '-aq', '--filter', 'label=com.docker.compose.project'])
    if error:
        return unknown(error)
    ids = [item for item in value.stdout.split() if re.fullmatch('[0-9a-f]{12,64}', item)]
    if not ids:
        return {job: {'owner': 'unmanaged', 'state': 'not_found'} for job in ('db','redis','nginx','ui')}
    if len(ids) > 128:
        return unknown('docker_inventory_too_large')
    template = ('{"id":{{json .Id}},"name":{{json .Name}},"running":{{json .State.Running}},'
                '"status":{{json .State.Status}},"labels":{{json .Config.Labels}},"mounts":{{json .Mounts}}}')
    value, privileged, error = _docker_read(['inspect', '--format', template, *ids], privileged=privileged)
    if error:
        return unknown(error)
    rows = []
    try:
        for line in value.stdout.splitlines():
            row = json.loads(line)
            if not isinstance(row, dict) or not re.fullmatch('[0-9a-f]{12,64}', str(row.get('id', ''))):
                raise ValueError('invalid_container_metadata')
            rows.append(row)
    except (ValueError, TypeError):
        return unknown('docker_inventory_parse_failed')
    actual = Path(root).resolve()

    def bound(row):
        working = (row.get('labels') or {}).get('com.docker.compose.project.working_dir')
        return bool(working) and Path(working).resolve() == actual or any(
            mount.get('Source') and (Path(mount['Source']).resolve() in {actual, actual/'frontend/dist-runtime'} or
                Path(mount['Source']).resolve().is_relative_to(actual/'deploy/nginx'))
            for mount in row.get('mounts') or [])

    projects = {(row.get('labels') or {}).get('com.docker.compose.project') for row in rows if bound(row)} - {None, ''}
    owned = [row for row in rows if bound(row) or (row.get('labels') or {}).get('com.docker.compose.project') in projects]
    result = {}
    for job in ('db', 'redis', 'nginx'):
        selected = [row for row in owned if (row.get('labels') or {}).get('com.docker.compose.service') == job]
        if len(selected) != 1:
            result[job] = {'owner': 'unknown' if selected else 'unmanaged', 'state': 'unknown' if selected else 'not_found',
                           'reason': 'multiple_project_containers' if selected else 'no_project_container'}
            continue
        row = selected[0]
        result[job] = {'owner': 'docker', 'state': row.get('status') or ('running' if row.get('running') else 'stopped'),
            'container_id': row['id'], 'container': str(row.get('name', '')).lstrip('/'),
            'project': (row.get('labels') or {}).get('com.docker.compose.project'),
            'service': job, 'read_method': 'sudo_noninteractive_local_socket' if privileged else 'current_user'}
    nginx = result['nginx']
    result['ui'] = {'owner': 'unmanaged', 'state': 'not_found'}
    if nginx['owner'] == 'docker':
        row = next(row for row in owned if row['id'] == nginx['container_id'])
        static = any(mount.get('Destination') == '/usr/share/nginx/progcons-runtime' and
            mount.get('Source') and Path(mount['Source']).resolve() == actual/'frontend/dist-runtime'
            for mount in row.get('mounts') or [])
        if static:
            result['ui'] = {**nginx, 'owner': 'docker_static', 'mode': 'react', 'component_kind': 'static_files',
                'served_by': 'nginx', 'shared_api_proxy': True, 'separate_python_process': False,
                'separate_ui_container': False, 'http_health_checked': False}
        else:
            result['ui'] = {'owner': 'unknown', 'state': 'unknown', 'reason': 'frontend_serving_mode_unconfirmed'}
    return result


def frontend_state(root):
    return docker_components(root)['ui']


def inventory(root):
    containers = docker_components(root)
    return {**{job: unit_state(root, job) for job in UNITS}, **containers}


def render_component(job, item):
    if item['owner'] == 'systemd':
        return f"[{job}] {item['state']} | systemd {item['unit']} | PID {item['pid']}"
    if item['owner'] == 'docker_static':
        return (f"[ui] React 정적 파일 | 전달: nginx {item['container']} ({item['state']}) | "
                '별도 UI 프로세스·컨테이너 없음 · HTTP 응답 미검사')
    if item['owner'] == 'docker':
        return (f"[{job}] {item['state']} | Docker {item['container']} | "
                f"Compose {item.get('project') or '확인 불가'}")
    return f"[{job}] 상태 확인 불가 | {item.get('reason', item['state'])}"
