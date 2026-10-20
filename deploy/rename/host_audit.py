"""Read-only inventory for the SEC-patched Prog & Cons host path migration.

Never prints environment values, Docker environment, credentials or command lines.
No services, files, containers, firewall rules or delivery state are changed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pwd
import re
import subprocess
from pathlib import Path


def command(args):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def path_references(path, old):
    """Only line numbers and assignment names are exportable, never values."""
    if not path.is_file() or path.is_symlink():
        return []
    rows = []
    try:
        text = path.read_text(errors='replace')
    except OSError:
        return [{'unreadable': True}]
    for number, line in enumerate(text.splitlines(), 1):
        if str(old) not in line:
            continue
        match = re.match(r'\s*(?:export\s+)?([A-Za-z_][A-Za-z_0-9]*)\s*=', line)
        rows.append({'line': number, 'key': match.group(1) if match else None})
    return rows


def selected_container(item):
    labels = item.get('Config', {}).get('Labels') or {}
    state = item.get('State') or {}
    return {
        'name': item['Name'].lstrip('/'),
        'id': item['Id'],
        'running': state.get('Running'),
        'service': labels.get('com.docker.compose.service'),
        'project': labels.get('com.docker.compose.project'),
        'working_dir': labels.get('com.docker.compose.project.working_dir'),
        'config_files': labels.get('com.docker.compose.project.config_files'),
        'env_file': labels.get('com.docker.compose.project.environment_file'),
        'mounts': [{key: mount.get(key) for key in ('Type', 'Name', 'Source', 'Destination', 'RW')}
                   for mount in item.get('Mounts', [])],
    }


def processes(proc=Path('/proc')):
    rows = []
    for folder in proc.iterdir():
        if not folder.name.isdigit():
            continue
        try:
            args = (folder / 'cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace')
            # Match writers without copying private command arguments into the report.
            if 'progcons.cli' in args or 'progcons/cli.py' in args:
                rows.append({'pid': int(folder.name), 'uid': folder.stat().st_uid,
                             'kind': 'possible-cli-writer'})
        except FileNotFoundError:
            continue
        except PermissionError:
            rows.append({'pid': int(folder.name), 'kind': 'unreadable'})
    return rows


def audit(home, proc=Path('/proc')):
    old = home / 'progcons-news-poc'
    new = home / 'progcons-news'
    report = {'schema': 1, 'mode': 'READ ONLY', 'old': str(old), 'new': str(new),
              'old_exists': old.is_dir(), 'new_exists': new.exists(),
              'old_is_symlink': old.is_symlink(), 'new_is_symlink': new.is_symlink(),
              'blockers': []}
    if not old.is_dir() or old.is_symlink() or new.exists() or new.is_symlink():
        report['blockers'].append('Expected real old directory and absent new directory')
    if old.is_dir():
        info = old.stat()
        report['directory'] = {'inode': info.st_ino, 'device': info.st_dev,
                               'uid': info.st_uid, 'gid': info.st_gid, 'mode': oct(info.st_mode & 0o7777)}
        report['acl'] = command(['getfacl', '-cp', '--', str(old)])
    config_path = Path('/etc/progcons-cicd.json')
    if config_path.is_file():
        config = json.loads(config_path.read_text())
        report['delivery'] = {key: config.get(key) for key in (
            'project', 'state_dir', 'maintenance_file', 'service', 'api_user', 'writer_units')}
        if config.get('project') != str(old):
            report['blockers'].append('CD project path differs from the expected old directory')
        report['delivery']['config_sha256'] = digest(config_path)
        state = Path(config['state_dir'])
        current = state / 'current.json'
        if current.is_file():
            value = json.loads(current.read_text())
            report['delivery']['current'] = {
                'commit': value.get('commit'), 'file_count': len(value.get('files', {})),
                'protected': value.get('protected'), 'sha256': digest(current)}
            for name, expected in {**value.get('files', {}), **value.get('protected', {})}.items():
                relative = Path(name)
                if relative.is_absolute() or '..' in relative.parts:
                    report['blockers'].append('Unsafe relative path in delivery state')
                    continue
                target = old / relative
                if not target.is_file() or target.is_symlink() or digest(target) != expected:
                    report['blockers'].append('Live drift: ' + name)
        else:
            report['blockers'].append('Delivery baseline not found')
        report['delivery']['unfinished_transactions'] = []
        for path in (state / 'transactions').glob('*/journal.json'):
            phase = json.loads(path.read_text()).get('phase')
            if phase in {'writing', 'failed', 'recovering'}:
                report['delivery']['unfinished_transactions'].append(path.parent.name)
        if report['delivery']['unfinished_transactions']:
            report['blockers'].append('Unfinished delivery transaction')
    else:
        report['blockers'].append('Delivery configuration not found')
    for unit in ('progcons-api.service', 'progcons-api-firewall.service',
                 'progcons-api-firewall-refresh.service', 'progcons-api-firewall-refresh.timer'):
        text = command(['systemctl', 'show', unit, '--no-pager',
                        '-p', 'ActiveState', '-p', 'SubState', '-p', 'User', '-p', 'MainPID',
                        '-p', 'WorkingDirectory', '-p', 'FragmentPath', '-p', 'DropInPaths',
                        '-p', 'EnvironmentFiles'])
        report.setdefault('units', {})[unit] = dict(
            row.split('=', 1) for row in (text or '').splitlines() if '=' in row)
    api = report['units']['progcons-api.service']
    if api.get('ActiveState') != 'active' or api.get('User') != 'progcons-web':
        report['blockers'].append('Expected active API service running as progcons-web')
    ids = command(['docker', 'ps', '-aq'])
    report['containers'] = []
    if ids and ids.split():
        raw = command(['docker', 'inspect', *ids.split()])
        if raw is not None:
            for item in json.loads(raw):
                labels = item.get('Config', {}).get('Labels') or {}
                mounts = item.get('Mounts') or []
                if (labels.get('com.docker.compose.project.working_dir') == str(old)
                        or any(str(old) in m.get('Source', '') for m in mounts)
                        or item['Name'].lstrip('/') == 'progcons-postgres'):
                    report['containers'].append(selected_container(item))
    if not any(row.get('service') == 'nginx' and row.get('running')
               for row in report['containers']):
        report['blockers'].append('Running Compose Nginx inventory unavailable')
    firewall = Path('/etc/progcons-api-firewall.json')
    if firewall.is_file():
        value = json.loads(firewall.read_text())
        report['firewall'] = {key: value.get(key) for key in ('container', 'network', 'port')}
    files = [old / '.env', old / '.streamlit/secrets.toml',
             home / '.bashrc', home / '.profile', home / 'poc.sh', home / 'news.sh',
             home / 'actions-runner-progcons/.runner']
    for root in (Path('/etc/systemd/system'), Path('/etc/cron.d'),
                 Path('/usr/local/bin'), Path('/usr/local/sbin')):
        if root.is_dir():
            files.extend(p for p in root.rglob('*') if p.is_file() and not p.is_symlink())
    report['path_reference_files'] = []
    for path in sorted(set(files)):
        rows = path_references(path, old)
        if rows:
            info = path.stat()
            report['path_reference_files'].append({
                'path': str(path), 'references': rows, 'sha256': digest(path),
                'uid': info.st_uid, 'gid': info.st_gid, 'mode': oct(info.st_mode & 0o7777)})
    # Read crontabs as root without exporting schedules or private command text.
    report['crontab_path_reference_counts'] = {}
    for owner in (home.owner(), 'root'):
        text = command(['crontab', '-u', owner, '-l'])
        report['crontab_path_reference_counts'][owner] = (
            None if text is None else sum(str(old) in line for line in text.splitlines()))
    report['possible_writers'] = processes(proc)
    if report['possible_writers']:
        report['blockers'].append('Possible writers or unreadable processes')
    report['next_action'] = 'Review inventory and prepare host-specific move/restore commands; no move performed'
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--owner', default=os.environ.get('SUDO_USER') or pwd.getpwuid(os.getuid()).pw_name)
    args = parser.parse_args()
    home = Path(pwd.getpwnam(args.owner).pw_dir)
    print(json.dumps(audit(home), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
