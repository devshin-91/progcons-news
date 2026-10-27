"""App-only delivery for the SEC-patched host API / React deployment. No shell eval."""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import http.client
import ipaddress
import json
import os
import re
import signal
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from importlib import metadata
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

SCHEMA = 1
MAX_BYTES = 128 * 1024 * 1024
PROTECTED = (
    'pyproject.toml', 'ci/constraints.txt', 'config/sources.yaml',
    'src/progcons/db.py', 'src/progcons/models.py', 'src/progcons/migration.py',
    'deploy/nginx/runtime-react.conf', 'compose.yaml', 'compose.runtime-react.yaml',
)
SECURITY_FILES = (
    'src/progcons/write_auth.py', 'src/progcons/public_http.py',
    'tests/test_write_api_security.py', 'tests/test_public_read_security.py',
    'tests/test_public_http_security.py', 'tests/_security_api_support.py',
    'tests/test_security_api_isolation.py',
)


def require(value, message):
    if not value:
        raise RuntimeError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def sha_file(path):
    return sha(path.read_bytes())


def validate_sha(value):
    require(re.fullmatch(r'[0-9a-f]{40}', value), 'Expected a full lowercase 40-character commit SHA')
    return value


def normalize(name):
    return re.sub(r'[-_.]+', '-', name).lower()


def checked(root, name):
    part = PurePosixPath(name)
    require(part.as_posix() == name and not part.is_absolute() and '..' not in part.parts
            and '\\' not in name and bool(part.parts), 'Unsafe relative path')
    target = root / name
    for candidate in (target, *target.parents):
        require(not candidate.is_symlink(), f'Symlink refused: {name}')
        if candidate == root:
            break
    require(target.resolve().is_relative_to(root.resolve()), 'Path leaves configured root')
    return target


def private_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    require(not path.is_symlink(), 'State symlink refused')
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    tmp = Path(temporary)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as output:
            json.dump(value, output, indent=2, ensure_ascii=False)
            output.write('\n')
            output.flush()
            os.fsync(output.fileno())
        os.replace(tmp, path)
        fd_dir = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd_dir)
        finally:
            os.close(fd_dir)
    finally:
        tmp.unlink(missing_ok=True)


def run(args, **kwargs):
    return subprocess.run(args, check=True, capture_output=True, text=True, **kwargs).stdout


def source_files(root):
    return sorted(str(p.relative_to(root)) for p in (root / 'src/progcons').rglob('*.py'))


def static_files(root):
    return sorted(str(p.relative_to(root)) for p in (root / 'frontend/dist-runtime').rglob('*')
                  if p.is_file())


def snapshot(root):
    names = source_files(root) + static_files(root)
    require(names and 'frontend/dist-runtime/index.html' in names, 'Build runtime frontend first')
    return {name: sha_file(checked(root, name)) for name in names}


def protected(root):
    return {name: sha_file(checked(root, name)) for name in PROTECTED}


def capture_lock(root):
    require(sys.version_info[:2] == (3, 12), 'Capture using the tested Python 3.12 project venv')
    require(sys.prefix != sys.base_prefix, 'Activate the tested project venv; system Python refused')
    for name in ('pytest', 'ruff', 'fastapi', 'uvicorn', 'streamlit', 'networkx', 'plotly'):
        metadata.version(name)
    run([sys.executable, '-m', 'pip', 'check'])
    packages = {}
    for item in metadata.distributions():
        name = normalize(item.metadata['Name'])
        if name in {'progcons-news', 'progcons-news-poc', 'pip', 'setuptools', 'wheel'}:
            continue
        require(re.fullmatch(r'[a-z0-9][a-z0-9-]*', name), 'Invalid distribution name')
        require(re.fullmatch(r'[A-Za-z0-9.+!_-]+', item.version), 'Invalid distribution version')
        direct = item.read_text('direct_url.json')
        require(not direct, f'Local/VCS dependency needs a reviewed lock strategy: {name}')
        packages[name] = item.version
    target = root / 'ci/constraints.txt'
    require(not target.exists(), 'Lock already exists; review changes before replacing it')
    target.parent.mkdir(exist_ok=True)
    with target.open('x', encoding='utf-8') as output:
        output.write('# Captured from the post-security-patch Python 3.12 venv. Exact versions.\n')
        output.writelines(f'{name}=={version}\n' for name, version in sorted(packages.items()))
    print(f'LOCK CAPTURED: {len(packages)} distributions; no application settings read')


def allowed(name):
    p = PurePosixPath(name)
    if p.as_posix() != name or p.is_absolute() or '..' in p.parts or '\\' in name:
        return False
    if any(x.startswith('.') for x in p.parts):
        return False
    if name.startswith('src/progcons/'):
        return name.endswith('.py')
    if name.startswith('frontend/dist-runtime/'):
        rel = p.parts[2:]
        return bool(rel) and p.suffix.lower() in {
            '.html', '.js', '.css', '.json', '.svg', '.png', '.jpg', '.jpeg', '.webp',
            '.ico', '.woff', '.woff2', '.ttf', '.txt', '.webmanifest', '.avif', '.gif',
        } and 'fixtures' not in rel
    return False


def build_release(root, commit, destination):
    validate_sha(commit)
    for name in SECURITY_FILES:
        require(checked(root, name).is_file(), f'Security/CI fix prerequisite missing: {name}')
    # Only versioned backend source is eligible. Generated frontend is built in this job.
    tracked = set(run(['git', 'ls-files'], cwd=root).splitlines())
    names = source_files(root) + [n for n in static_files(root)
                                 if not n.startswith('frontend/dist-runtime/fixtures/')]
    require('frontend/dist-runtime/index.html' in names, 'npm run build:runtime required')
    for name in names:
        require(allowed(name), f'Forbidden release file: {name}')
        require(not name.startswith('src/') or name in tracked, f'Untracked backend file: {name}')
    manifest = {'schema': SCHEMA, 'commit': commit, 'protected': protected(root),
                'files': {name: sha_file(checked(root, name)) for name in names}}
    require(sum(checked(root, n).stat().st_size for n in names) <= MAX_BYTES, 'Release too large')
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination / 'release.zip', 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('manifest.json', json.dumps(manifest, sort_keys=True))
        for name in names:
            archive.write(checked(root, name), 'payload/' + name)
    (destination / 'release.sha256').write_text(sha_file(destination / 'release.zip') + '\n')
    print('RELEASE BUILT: source + runtime static assets; no venv, data, .env or infrastructure')


def read_release(path, expected_sha):
    validate_sha(expected_sha)
    require(path.stat().st_size <= MAX_BYTES, 'Compressed release too large')
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        require(len(infos) <= 10000 and sum(i.file_size for i in infos) <= MAX_BYTES,
                'Expanded release too large')
        names = [i.filename for i in infos]
        require(len(names) == len(set(names)), 'Duplicate archive members')
        for info in infos:
            require(not stat.S_ISLNK(info.external_attr >> 16), 'Archive symlink refused')
            require(not info.is_dir(), 'Directory entries not accepted')
        require('manifest.json' in names, 'Missing release manifest')
        manifest = json.loads(archive.read('manifest.json'))
        require(manifest.get('schema') == SCHEMA and manifest.get('commit') == expected_sha,
                'Release schema or commit mismatch')
        files = manifest.get('files')
        require(isinstance(files, dict) and files, 'Empty/invalid release')
        require(set(manifest.get('protected', {})) == set(PROTECTED), 'Protected contract differs')
        require(set(names) == {'manifest.json'} | {'payload/' + n for n in files},
                'Unmanifested archive members')
        payload = {}
        for name, digest in files.items():
            require(allowed(name), f'Forbidden release path: {name}')
            data = archive.read('payload/' + name)
            require(sha(data) == digest, f'Payload checksum mismatch: {name}')
            if name.startswith('src/'):
                compile(data, name, 'exec')
            payload[name] = data
        require('frontend/dist-runtime/index.html' in files, 'Missing frontend entry')
        for name in ('src/progcons/db.py', 'src/progcons/models.py', 'src/progcons/migration.py'):
            require(files.get(name) == manifest['protected'][name], 'Protected payload mismatch')
    return manifest, payload


def load_config(path):
    require(path.is_file() and not path.is_symlink(), 'Regular config file required')
    mode = path.stat().st_mode
    require(not mode & 0o022, 'Config must not be group/world writable')
    config = json.loads(path.read_text())
    for key in ('project', 'state_dir', 'maintenance_file', 'service', 'systemctl', 'sudo', 'probes', 'frontend_url'):
        require(key in config, f'Missing config: {key}')
    root = Path(config['project'])
    require(root.is_absolute() and root.resolve() == root and root.is_dir(), 'Canonical project required')
    require(root.stat().st_uid == os.getuid() and os.getuid() != 0,
            'Run as existing project owner; root and API account are refused')
    state = Path(config['state_dir'])
    require(state.is_absolute() and not state.is_relative_to(root), 'State must be outside project')
    checked(state.parent.resolve(), state.name)
    require(re.fullmatch(r'[a-zA-Z0-9_.@-]+\.service', config['service']), 'Invalid service name')
    for key in ('systemctl', 'sudo'):
        require(Path(config[key]).is_absolute() and Path(config[key]).is_file(), 'Absolute tool path required')
    require(config['probes'] and any(p.get('kind') == 'ready' for p in config['probes']),
            'A database readiness probe is required')
    validate_probe_url(config, config['frontend_url'])
    for probe in config['probes']:
        validate_probe_url(config, probe['url'], probe.get('unix_socket'))
        require(probe['kind'] in {'ready', 'status', 'json', 'contains'}, 'Invalid probe kind')
    return config, root, state


def validate_probe_url(config, url, unix_socket=None):
    require(isinstance(url, str) and not re.search(r'[\s\x00-\x1f\x7f]', url), 'Invalid probe URL')
    parsed = urlsplit(url)
    require(parsed.username is None and parsed.password is None and not parsed.fragment
            and parsed.path.startswith('/'), 'Probe URL must have a path and no credentials or fragment')
    if unix_socket is not None:
        require(parsed.scheme == 'http' and parsed.hostname == 'localhost' and parsed.port is None,
                'Unix probe must use http://localhost/path')
        path = Path(unix_socket)
        require(path.is_absolute() and path.resolve() == path and path.is_socket(),
                'Canonical local Unix socket required')
    elif parsed.hostname in {'127.0.0.1', 'localhost'}:
        require(parsed.scheme in {'http', 'https'}, 'Local HTTP(S) probe required')
    else:
        hostname = config.get('https_hostname')
        require(isinstance(hostname, str), 'Invalid HTTPS hostname')
        try:
            valid_host = str(ipaddress.ip_address(hostname)) == hostname
        except ValueError:
            valid_host = bool(re.fullmatch(
                r'(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+'
                r'[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?', hostname))
        require(valid_host, 'Invalid HTTPS hostname')
        require(parsed.scheme == 'https' and parsed.hostname == hostname,
                'HTTPS probe must match the configured hostname')
    require(parsed.port is None or 1 <= parsed.port <= 65535, 'Invalid probe port')


@contextlib.contextmanager
def state_lock(state):
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(state.stat().st_uid == os.getuid() and stat.S_IMODE(state.stat().st_mode) == 0o700,
            'State directory must be owner-only mode 0700')
    fd = os.open(state / 'lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def verify_dependencies(root):
    code = """import importlib.metadata as m,importlib.util,json,re,sys
from pathlib import Path
origin=importlib.util.find_spec("progcons").origin
if Path(origin).resolve()!=Path(sys.argv[2])/"src/progcons/__init__.py":raise SystemExit("venv imports a different checkout")
rows={}
for line in open(sys.argv[1]):
 line=line.strip()
 if not line or line.startswith('#'):continue
 if not re.fullmatch(r'[a-z0-9-]+==[A-Za-z0-9.+!_-]+',line):raise SystemExit('invalid lock')
 name,version=line.split('==');rows[name]=version
bad=[n for n,v in rows.items() if m.version(n)!=v]
if bad:raise SystemExit('runtime dependency mismatch: '+','.join(bad))
print(json.dumps({'matched':len(rows)}))
"""
    python = root / 'venv/bin/python'
    require(python.is_file(), 'Existing venv/bin/python required')
    run([str(python), '-I', '-c', code, str(root / 'ci/constraints.txt'), str(root)], cwd='/')


def service_state(config, root):
    output = run([config['systemctl'], 'show', config['service'],
                  '--property=WorkingDirectory,User,ActiveState,MainPID,ExecStart'])
    fields = dict(line.split('=', 1) for line in output.splitlines() if '=' in line)
    require(fields.get('WorkingDirectory') == str(root), 'Service points at another project')
    require(fields.get('User') == config.get('api_user', 'progcons-web'), 'Service account differs')
    require(str(root / 'venv/bin/python') in fields.get('ExecStart', '')
            and 'uvicorn progcons.api:app' in fields.get('ExecStart', ''),
            'Service executable differs from the reviewed host API')
    require(fields.get('ActiveState') == 'active', 'API service must be active before delivery')
    return int(fields['MainPID'])


def maintenance(config):
    path = Path(config['maintenance_file'])
    require(path.is_file() and not path.is_symlink(), 'Operator maintenance declaration required')
    require(path.stat().st_uid == os.getuid() and not path.stat().st_mode & 0o077,
            'Maintenance declaration must be owner-only')
    marker = json.loads(path.read_text())
    expires = dt.datetime.fromisoformat(marker['expires_at'])
    seconds = (expires - dt.datetime.now(dt.UTC)).total_seconds()
    require(marker.get('writers_stopped') is True and 0 < seconds <= 1800,
            'Declare stopped writers with expiry within 30 minutes')
    # This declaration is not a scheduler lock. Operators must stop future triggers too.
    for unit in config.get('writer_units', []):
        require(re.fullmatch(r'[A-Za-z0-9_.@-]+\.(?:service|timer)', unit), 'Invalid writer unit')
        active = run([config['systemctl'], 'show', unit, '--property=ActiveState', '--value']).strip()
        require(active == 'inactive', f'Writer unit is not inactive: {unit}')
    for directory in Path('/proc').iterdir():
        if not directory.name.isdigit():
            continue
        try:
            command = (directory / 'cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace')
        except FileNotFoundError:
            continue
        except PermissionError:
            raise RuntimeError('Cannot inspect process list; review deployment-host proc permissions') from None
        # Conservative: any CLI process in the host is a possible writer, including another checkout.
        if 'progcons.cli' in command or 'progcons/cli.py' in command:
            raise RuntimeError(f'Possible collector/scheduler/writer is running (PID {directory.name})')


def read_probe(config, url, unix_socket=None):
    validate_probe_url(config, url, unix_socket)
    parsed = urlsplit(url)
    # Raw sockets avoid DNS and proxy routing for the Oracle TLS virtual host.
    # TLS still verifies the system CA chain and the configured DNS hostname.
    if unix_socket is not None or parsed.hostname not in {'127.0.0.1', 'localhost'}:
        port = 80 if unix_socket is not None else parsed.port or 443
        connection = http.client.HTTPConnection(parsed.hostname, port, timeout=5)
        if unix_socket is not None:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(5)
            try:
                sock.connect(unix_socket)
            except OSError:
                sock.close()
                raise
            connection.sock = sock
        else:
            context = ssl.create_default_context()
            context.set_alpn_protocols(['http/1.1'])
            sock = socket.create_connection(('127.0.0.1', parsed.port or 443), timeout=5)
            try:
                connection.sock = context.wrap_socket(sock, server_hostname=parsed.hostname)
            except (OSError, ValueError):
                sock.close()
                raise
        try:
            target = parsed.path + ('?' + parsed.query if parsed.query else '')
            connection.request('GET', target, headers={'Cache-Control': 'no-cache', 'Connection': 'close'})
            response = connection.getresponse()
            return response.status, response.read(2 * 1024 * 1024 + 1)
        finally:
            connection.close()
    # Proxy environment variables must not send local readiness requests off the host.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    request = urllib.request.Request(url, headers={'Cache-Control': 'no-cache'})
    with opener.open(request, timeout=5) as response:
        return response.status, response.read(2 * 1024 * 1024 + 1)


def probes(config, expected_frontend=None):
    for probe in config['probes']:
        status, data = read_probe(config, probe['url'], probe.get('unix_socket'))
        require(len(data) <= 2 * 1024 * 1024 and status == probe.get('status', 200),
                'Probe response/status differs')
        if probe['kind'] == 'ready':
            require(json.loads(data).get('status') == 'ready', 'API is not ready')
        elif probe['kind'] == 'json':
            value = json.loads(data)
            for key, wanted in probe.get('equals', {}).items():
                require(value.get(key) == wanted, f'Probe JSON field differs: {key}')
        elif probe['kind'] == 'contains':
            require(probe['value'].encode() in data, 'Probe content differs')
    if expected_frontend is not None:
        # Verify what Nginx serves, not merely the file written on disk.
        status, data = read_probe(config, config['frontend_url'])
        require(len(data) <= 2 * 1024 * 1024 and status == 200 and sha(data) == expected_frontend,
                'Nginx serves a different frontend entry')


def control(config, verb):
    require(verb in {'stop', 'start'}, 'Invalid service control')
    run([config['sudo'], '-n', config['systemctl'], verb, config['service']])


def wait_ready(config, expected_frontend=None):
    for attempt in range(15):
        try:
            probes(config, expected_frontend)
            return
        except Exception:  # noqa: BLE001 - bounded HTTP/JSON readiness retry
            if attempt == 14:
                raise RuntimeError('Post-deploy probes failed; response bodies are not logged') from None
            time.sleep(1)


def initialize(config_path, apply=False):
    config, root, state = load_config(config_path)
    for name in SECURITY_FILES:
        require(checked(root, name).is_file(), f'Security fix prerequisite missing: {name}')
    verify_dependencies(root)
    service_state(config, root)
    probes(config, sha_file(root / 'frontend/dist-runtime/index.html'))
    value = {'schema': SCHEMA, 'commit': None, 'files': snapshot(root), 'protected': protected(root)}
    if apply:
        with state_lock(state):
            require(not (state / 'current.json').exists(), 'Baseline already initialized')
            private_json(state / 'current.json', value)
    print('BASELINE INITIALIZED' if apply else 'BASELINE CHECK PASS; no state changed')


def preflight(config, root, state, manifest, payload, require_maintenance=False):
    current = json.loads((state / 'current.json').read_text())
    require(current['schema'] == SCHEMA, 'State schema differs')
    require(protected(root) == current['protected'] == manifest['protected'],
            'Dependency/schema/Compose/Nginx/source-config change: manual rollout required')
    require(snapshot(root) == current['files'], 'Live app drift; no files changed')
    require(set(source_files(root)) == {n for n in payload if n.startswith('src/')},
            'Backend module additions/deletions need reviewed ACL provisioning')
    for name in payload:
        target = checked(root, name)
        if target.exists():
            require(target.is_file() and target.stat().st_nlink == 1 and os.access(target, os.W_OK),
                    'Target is not a writable, non-hardlinked regular file: ' + name)
    verify_dependencies(root)
    service_state(config, root)
    probes(config)
    if require_maintenance:
        maintenance(config)
    return current


def write_target(root, name, data):
    target = checked(root, name)
    missing_parents = []
    parent = target.parent
    while not parent.exists():
        missing_parents.append(parent)
        parent = parent.parent
    for parent in reversed(missing_parents):
        parent.mkdir(mode=0o755)
        parent.chmod(0o755)
    existed = target.exists()
    if existed:
        require(target.is_file() and target.stat().st_nlink == 1, 'Regular non-hardlinked file required')
        flags = os.O_RDWR | os.O_NOFOLLOW
    else:
        require(name.startswith('frontend/dist-runtime/'), 'New backend files refused')
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(target, flags, 0o644)
    if not existed:
        os.fchmod(fd, 0o644)
    with os.fdopen(fd, 'wb') as output:
        output.write(data)
        output.truncate()
        output.flush()
        os.fsync(output.fileno())


def recover(config, root, state, transaction, explicit=False):
    backup = checked(state / 'transactions', transaction)
    journal = json.loads((backup / 'journal.json').read_text())
    require(journal['phase'] in {'writing', 'failed', 'committed', 'recovering'}, 'Transaction not recoverable')
    if explicit:
        maintenance(config)
        require(json.loads((state / 'current.json').read_text()) == journal['after'],
                'Rollback is not the current release; refusing to erase newer deployment')
        require(snapshot(root) == journal['after']['files'], 'Live drift blocks rollback')
    for name in journal['touched']:
        copy = checked(backup / 'original', name)
        if name in journal['before']['files']:
            require(copy.is_file() and sha_file(copy) == journal['before']['files'][name],
                    'Backup checksum differs')
    journal['phase'] = 'recovering'
    private_json(backup / 'journal.json', journal)
    control(config, 'stop')
    for name in journal['touched']:
        if name in journal['before']['files']:
            write_target(root, name, checked(backup / 'original', name).read_bytes())
        else:
            checked(root, name).unlink(missing_ok=True)
    private_json(state / 'current.json', journal['before'])
    control(config, 'start')
    wait_ready(config, journal['before']['files']['frontend/dist-runtime/index.html'])
    journal['phase'] = 'rolled-back'
    private_json(backup / 'journal.json', journal)
    print(f'ROLLED BACK: {transaction}')


def deploy(config_path, release, expected_sha, apply=False):
    config, root, state = load_config(config_path)
    manifest, payload = read_release(release, expected_sha)
    with state_lock(state):
        for journal_path in (state / 'transactions').glob('*/journal.json'):
            require(json.loads(journal_path.read_text())['phase'] not in {'writing', 'failed', 'recovering'},
                    'Unfinished transaction: use recover before a new deployment')
        before = preflight(config, root, state, manifest, payload, require_maintenance=apply)
        changed = [name for name, data in payload.items() if before['files'].get(name) != sha(data)]
        print(f'PLAN: {len(changed)} changed files; DB/Redis/settings/firewall untouched')
        if not apply or not changed:
            print('PLAN ONLY' if not apply else 'ALREADY CURRENT')
            return
        transaction = dt.datetime.now(dt.UTC).strftime('%Y%m%dT%H%M%S%fZ') + '-' + expected_sha[:12]
        backup = state / 'transactions' / transaction
        backup.mkdir(parents=True, mode=0o700)
        # Retain old hashed assets for already-open browser sessions. Never replace the mount root.
        after_files = {**before['files'], **manifest['files']}
        after = {'schema': SCHEMA, 'commit': expected_sha, 'protected': manifest['protected'], 'files': after_files}
        journal = {'phase': 'prepared', 'before': before, 'after': after, 'touched': []}
        for name in changed:
            if name in before['files']:
                dest = checked(backup / 'original', name)
                dest.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                with dest.open('xb') as output:
                    output.write(checked(root, name).read_bytes())
                    output.flush()
                    os.fsync(output.fileno())
        # Make original bytes and directory entries durable before stopping the API.
        directories = [p for p in backup.rglob('*') if p.is_dir()] + [backup, backup.parent, state]
        for directory in sorted(directories, key=lambda p: len(p.parts), reverse=True):
            fd_dir = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd_dir)
            finally:
                os.close(fd_dir)
        private_json(backup / 'journal.json', journal)
        # A second check immediately before stopping limits races with local edits.
        preflight(config, root, state, manifest, payload, require_maintenance=True)
        journal['phase'] = 'writing'
        private_json(backup / 'journal.json', journal)
        try:
            control(config, 'stop')
            # Assets first and index last: preserve the Nginx bind-mount directory inode.
            for name in sorted(changed, key=lambda n: (n.endswith('/index.html'), n)):
                journal['touched'].append(name)
                private_json(backup / 'journal.json', journal)
                write_target(root, name, payload[name])
            require(snapshot(root) == after_files, 'Post-write checksums differ')
            control(config, 'start')
            wait_ready(config, manifest['files']['frontend/dist-runtime/index.html'])
            private_json(state / 'current.json', after)
            journal['phase'] = 'committed'
            private_json(backup / 'journal.json', journal)
            print(f'DEPLOYED: {expected_sha}; TRANSACTION={transaction}')
        except BaseException:  # noqa: BLE001 - restore on cancellation as well as write errors
            journal['phase'] = 'failed'
            private_json(backup / 'journal.json', journal)
            recover(config, root, state, transaction)
            raise RuntimeError('Delivery failed; previous app restored and probed') from None


def fetch(repository, run_id, commit, destination):
    validate_sha(commit)
    require(re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository), 'Invalid repository')
    require(re.fullmatch(r'[0-9]+', run_id), 'Invalid CI run ID')
    require(not destination.exists(), 'Download destination already exists')
    base = f'repos/{repository}/actions'
    value = json.loads(run(['gh', 'api', f'{base}/runs/{run_id}']))
    require(value['status'] == 'completed' and value['conclusion'] == 'success', 'CI is not successful')
    require(value['head_sha'] == commit and value['head_branch'] == 'main', 'CI commit/branch differs')
    require(value['event'] in {'push', 'workflow_dispatch'}, 'PR/untrusted CI releases refused')
    require(value['repository']['full_name'].lower() == repository.lower()
            and value['head_repository']['full_name'].lower() == repository.lower(), 'Repository differs')
    require(value['path'] == '.github/workflows/ci.yml', 'Wrong CI workflow path')
    attempt = int(value['run_attempt'])
    name = f'progcons-release-{commit}-{attempt}'
    artifacts = json.loads(run(['gh', 'api', f'{base}/runs/{run_id}/artifacts?per_page=100']))
    matches = [item for item in artifacts['artifacts'] if item['name'] == name and not item['expired']]
    require(len(matches) == 1, 'Expected one exact release artifact from the latest CI attempt')
    require(matches[0]['size_in_bytes'] <= MAX_BYTES, 'Artifact too large')
    with tempfile.TemporaryDirectory(prefix='progcons-fetch-') as temporary:
        outer = Path(temporary) / 'artifact.zip'
        with outer.open('wb') as output:
            subprocess.run(['gh', 'api', f"{base}/artifacts/{int(matches[0]['id'])}/zip"],
                           check=True, stdout=output, stderr=subprocess.PIPE)
        require(outer.stat().st_size <= MAX_BYTES, 'Downloaded artifact too large')
        with zipfile.ZipFile(outer) as archive:
            infos = archive.infolist()
            require(len(infos) == 2 and {i.filename for i in infos} == {'release.zip', 'release.sha256'},
                    'Unexpected artifact contents')
            require(sum(i.file_size for i in infos) <= MAX_BYTES, 'Expanded artifact too large')
            data = archive.read('release.zip')
            digest = archive.read('release.sha256').decode().strip()
            require(sha(data) == digest, 'Artifact checksum differs')
        destination.mkdir(parents=True, mode=0o700)
        (destination / 'release.zip').write_bytes(data)
        read_release(destination / 'release.zip', commit)
    print('FETCH VERIFIED: repository, workflow, run attempt, branch, commit and checksums')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    capture = commands.add_parser('capture-lock')
    capture.add_argument('--project', type=Path, required=True)
    build = commands.add_parser('build')
    build.add_argument('--project', type=Path, required=True)
    build.add_argument('--commit', required=True)
    build.add_argument('--output', type=Path, required=True)
    init = commands.add_parser('initialize')
    init.add_argument('--config', type=Path, required=True)
    init.add_argument('--apply', action='store_true')
    delivery = commands.add_parser('deploy')
    delivery.add_argument('--config', type=Path, required=True)
    delivery.add_argument('--release', type=Path, required=True)
    delivery.add_argument('--commit', required=True)
    delivery.add_argument('--apply', action='store_true')
    for action in ('rollback', 'recover'):
        item = commands.add_parser(action)
        item.add_argument('--config', type=Path, required=True)
        item.add_argument('--transaction', required=True)
        item.add_argument('--apply', action='store_true', required=True)
    download = commands.add_parser('fetch')
    download.add_argument('--repository', required=True)
    download.add_argument('--run-id', required=True)
    download.add_argument('--commit', required=True)
    download.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.action == 'capture-lock':
        capture_lock(args.project.resolve())
    elif args.action == 'build':
        build_release(args.project.resolve(), args.commit, args.output)
    elif args.action == 'initialize':
        initialize(args.config, args.apply)
    elif args.action == 'deploy':
        deploy(args.config, args.release, args.commit, args.apply)
    elif args.action in {'rollback', 'recover'}:
        require(re.fullmatch(r'[A-Za-z0-9-]+', args.transaction), 'Invalid transaction ID')
        config, root, state = load_config(args.config)
        with state_lock(state):
            maintenance(config)
            recover(config, root, state, args.transaction, explicit=args.action == 'rollback')
    elif args.action == 'fetch':
        fetch(args.repository, args.run_id, args.commit, args.output)


if __name__ == '__main__':
    def interrupted(signum, frame):
        raise RuntimeError('Interrupted; attempting app rollback')
    signal.signal(signal.SIGTERM, interrupted)
    try:
        main()
    except Exception as error:  # noqa: BLE001 - CLI boundary reports failure with nonzero exit
        print(f'STOP: {error}', file=sys.stderr)
        raise SystemExit(1) from None
