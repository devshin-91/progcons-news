"""Exercise delivery failure paths on disposable files; never contact a real service."""
import importlib.util
import json
import os
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / 'deploy/cicd/cicd.py'
SPEC = importlib.util.spec_from_file_location('delivery_under_test', TOOL)
cicd = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cicd)
COMMIT = 'a' * 40


@pytest.mark.parametrize('project_name', ['progcons-news', 'progcons-news-poc'])
def test_capture_lock_excludes_editable_app_under_both_distribution_names(
        tmp_path, monkeypatch, project_name):
    class Distribution:
        def __init__(self, name, direct):
            self.metadata = {'Name': name}
            self.version = '1.0'
            self.direct = direct

        def read_text(self, name):
            return self.direct

    monkeypatch.setattr(cicd.sys, 'prefix', '/synthetic-venv')
    monkeypatch.setattr(cicd.metadata, 'version', lambda name: '1.0')
    monkeypatch.setattr(cicd.metadata, 'distributions', lambda: [
        Distribution(project_name, '{"dir_info":{"editable":true}}'),
        Distribution('reviewed-dependency', None)])
    monkeypatch.setattr(cicd, 'run', lambda args: '')
    cicd.capture_lock(tmp_path)
    lock = (tmp_path / 'ci/constraints.txt').read_text()
    assert 'reviewed-dependency==1.0' in lock
    assert project_name not in lock


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root = tmp_path / 'app'
    root.mkdir()
    for name in cicd.PROTECTED:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('# baseline\n' if name.endswith('.py') else '{}\n')
    for name in ('src/progcons/api.py', 'src/progcons/__init__.py'):
        (root / name).write_text('VALUE = 1\n')
    for name, value in {'index.html': 'old index', 'assets/old.js': 'old asset'}.items():
        path = root / 'frontend/dist-runtime' / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)
    state = tmp_path / 'state'
    state.mkdir(mode=0o700)
    config = {'project': str(root), 'service': 'progcons-api.service'}
    before = {'schema': 1, 'commit': None, 'files': cicd.snapshot(root), 'protected': cicd.protected(root)}
    cicd.private_json(state / 'current.json', before)
    calls = []
    monkeypatch.setattr(cicd, 'load_config', lambda path: (config, root, state))
    monkeypatch.setattr(cicd, 'verify_dependencies', lambda root: None)
    monkeypatch.setattr(cicd, 'service_state', lambda config, root: 123)
    monkeypatch.setattr(cicd, 'maintenance', lambda config, expected_frontend=None: None)
    monkeypatch.setattr(cicd, 'probes', lambda config, expected_frontend=None: None)
    monkeypatch.setattr(cicd, 'control', lambda config, verb: calls.append(verb))
    monkeypatch.setattr(cicd, 'wait_ready', lambda config, expected_frontend=None: None)
    return root, state, config, before, calls


def release(root, output, commit=COMMIT, mutate=None):
    payload = {name: (root / name).read_bytes() for name in cicd.snapshot(root)}
    payload['src/progcons/api.py'] = b'VALUE = 2\n'
    payload['frontend/dist-runtime/index.html'] = b'new index'
    payload['frontend/dist-runtime/assets/new.js'] = b'new asset'
    if mutate:
        mutate(payload)
    manifest = {'schema': 1, 'commit': commit, 'protected': cicd.protected(root),
                'files': {name: cicd.sha(data) for name, data in payload.items()}}
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr('manifest.json', json.dumps(manifest))
        for name, data in payload.items():
            archive.writestr('payload/' + name, data)
    return output


def test_plan_does_not_write_or_restart(setup, tmp_path):
    root, state, _config, before, calls = setup
    package = release(root, tmp_path / 'release.zip')
    cicd.deploy(Path('unused'), package, COMMIT)
    assert cicd.snapshot(root) == before['files']
    assert not list((state / 'transactions').glob('*'))
    assert calls == []


def test_delivery_preserves_inode_mode_mount_root_and_old_assets(setup, tmp_path):
    root, state, _config, _before, calls = setup
    source = root / 'src/progcons/api.py'
    source.chmod(0o640)
    old = source.stat()
    directory_inode = (root / 'frontend/dist-runtime').stat().st_ino
    cicd.deploy(Path('unused'), release(root, tmp_path / 'release.zip'), COMMIT, True)
    assert source.read_bytes() == b'VALUE = 2\n'
    assert source.stat().st_ino == old.st_ino
    assert source.stat().st_uid == old.st_uid
    assert stat.S_IMODE(source.stat().st_mode) == 0o640
    assert (root / 'frontend/dist-runtime').stat().st_ino == directory_inode
    assert (root / 'frontend/dist-runtime/assets/old.js').read_text() == 'old asset'
    assert calls == ['stop', 'start']
    assert json.loads((state / 'current.json').read_text())['commit'] == COMMIT


def test_partial_write_failure_restores_every_touched_file(setup, tmp_path, monkeypatch):
    root, state, _config, before, calls = setup
    real = cicd.write_target
    attempts = 0
    def fail_once(root, name, data):
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b'PARTIAL')
            raise OSError('simulated disk write failure')
        real(root, name, data)
    monkeypatch.setattr(cicd, 'write_target', fail_once)
    with pytest.raises(RuntimeError, match='previous app restored'):
        cicd.deploy(Path('unused'), release(root, tmp_path / 'release.zip'), COMMIT, True)
    assert cicd.snapshot(root) == before['files']
    assert json.loads((state / 'current.json').read_text()) == before
    assert calls[-1] == 'start'
    assert json.loads(next((state / 'transactions').glob('*/journal.json')).read_text())['phase'] == 'rolled-back'


def test_health_failure_restores_old_release(setup, tmp_path, monkeypatch):
    root, _state, _config, before, _calls = setup
    attempts = 0
    def readiness(config, expected_frontend=None):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError('new release not ready')
    monkeypatch.setattr(cicd, 'wait_ready', readiness)
    with pytest.raises(RuntimeError, match='previous app restored'):
        cicd.deploy(Path('unused'), release(root, tmp_path / 'release.zip'), COMMIT, True)
    assert cicd.snapshot(root) == before['files']
    assert attempts == 2


def test_explicit_rollback_and_newer_release_guard(setup, tmp_path):
    root, state, config, before, _calls = setup
    cicd.deploy(Path('unused'), release(root, tmp_path / 'release.zip'), COMMIT, True)
    transaction = next((state / 'transactions').iterdir()).name
    current = json.loads((state / 'current.json').read_text())
    cicd.private_json(state / 'current.json', {**current, 'commit': 'b' * 40})
    with pytest.raises(RuntimeError, match='current release'):
        cicd.recover(config, root, state, transaction, explicit=True)
    cicd.private_json(state / 'current.json', current)
    cicd.recover(config, root, state, transaction, explicit=True)
    assert cicd.snapshot(root) == before['files']


@pytest.mark.parametrize('change', ['dependency', 'schema', 'local-drift', 'added-module', 'symlink'])
def test_unsafe_rollout_refused_before_stop(setup, tmp_path, change):
    root, _state, _config, _before, calls = setup
    mutate = None
    if change == 'added-module':
        mutate = lambda payload: payload.update({'src/progcons/new_module.py': b'VALUE=3\n'})
    package = release(root, tmp_path / 'release.zip', mutate=mutate)
    if change == 'dependency':
        (root / 'pyproject.toml').write_text('changed')
    elif change == 'schema':
        (root / 'src/progcons/models.py').write_text('VALUE=4\n')
    elif change == 'local-drift':
        (root / 'src/progcons/api.py').write_text('VALUE=5\n')
    elif change == 'symlink':
        (root / 'src/progcons/api.py').unlink()
        (root / 'src/progcons/api.py').symlink_to(tmp_path / 'outside.py')
    with pytest.raises(RuntimeError):
        cicd.deploy(Path('unused'), package, COMMIT, True)
    assert calls == []


@pytest.mark.parametrize('path', ['../outside.py', '/tmp/out.py', 'src/progcons/../../.env',
                                  '.env', 'frontend/dist-runtime/fixtures/home.json',
                                  'src/progcons/x.py/../evil.py', 'frontend/dist-runtime/.env'])
def test_release_path_allowlist(path):
    assert not cicd.allowed(path)


def test_archive_rejects_duplicate_unmanifested_and_wrong_sha(setup, tmp_path):
    root, *_ = setup
    package = release(root, tmp_path / 'release.zip')
    with pytest.raises(RuntimeError, match='commit mismatch'):
        cicd.read_release(package, 'b' * 40)
    with zipfile.ZipFile(package, 'a') as archive:
        archive.writestr('payload/.env', 'secret')
    with pytest.raises(RuntimeError, match='Unmanifested'):
        cicd.read_release(package, COMMIT)


def test_release_payload_hash_is_verified(setup, tmp_path):
    root, *_ = setup
    package = release(root, tmp_path / 'release.zip')
    with zipfile.ZipFile(package) as archive:
        files = {i.filename: archive.read(i) for i in archive.infolist()}
    files['payload/src/progcons/api.py'] = b'TAMPERED=1\n'
    with zipfile.ZipFile(package, 'w') as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    with pytest.raises(RuntimeError, match='checksum mismatch'):
        cicd.read_release(package, COMMIT)


def test_refuse_pending_recovery(setup, tmp_path):
    root, state, *_ = setup
    cicd.private_json(state / 'transactions/x/journal.json', {'phase': 'writing'})
    with pytest.raises(RuntimeError, match='Unfinished transaction'):
        cicd.deploy(Path('unused'), release(root, tmp_path / 'release.zip'), COMMIT, True)


def test_real_dependency_mismatch_is_not_suppressed(tmp_path):
    root = tmp_path
    (root / 'venv/bin').mkdir(parents=True)
    (root / 'venv/bin/python').symlink_to(sys.executable)
    (root / 'ci').mkdir()
    (root / 'ci/constraints.txt').write_text('pip==0.0.0\n')
    # Fixture did not patch verify_dependencies in this test.
    with pytest.raises(subprocess.CalledProcessError):
        cicd.verify_dependencies(root)


@pytest.mark.parametrize('field,value', [('conclusion', 'failure'), ('head_sha', 'b' * 40),
                                        ('head_branch', 'feature'), ('event', 'pull_request'),
                                        ('path', '.github/workflows/other.yml')])
def test_untrusted_ci_cannot_reach_artifact_download(tmp_path, monkeypatch, field, value):
    response = {'status': 'completed', 'conclusion': 'success', 'head_sha': COMMIT,
                'head_branch': 'main', 'event': 'push', 'path': '.github/workflows/ci.yml',
                'repository': {'full_name': 'owner/repo'}, 'head_repository': {'full_name': 'owner/repo'}}
    response[field] = value
    calls = []
    def gh(command, **kwargs):
        calls.append(command)
        return json.dumps(response)
    monkeypatch.setattr(cicd, 'run', gh)
    with pytest.raises(RuntimeError):
        cicd.fetch('owner/repo', '123', COMMIT, tmp_path / 'output')
    assert len(calls) == 1


def test_active_writer_and_expired_declaration_are_refused(tmp_path, monkeypatch):
    marker = tmp_path / 'maintenance.json'
    marker.write_text(json.dumps({'writers_stopped': True, 'expires_at': '2000-01-01T00:00:00+00:00'}))
    marker.chmod(0o600)
    with pytest.raises(RuntimeError, match='expiry'):
        cicd.maintenance({'maintenance_file': str(marker)})
    monkeypatch.setattr(cicd, 'run', lambda *args, **kwargs: 'active\n')
    import datetime as dt
    marker.write_text(json.dumps({'writers_stopped': True, 'expires_at':
                                  (dt.datetime.now(dt.UTC) + dt.timedelta(minutes=10)).isoformat()}))
    with pytest.raises(RuntimeError, match='not inactive'):
        cicd.maintenance({'maintenance_file': str(marker), 'writer_units': ['writer.timer'],
                          'systemctl': '/usr/bin/systemctl'})


def test_new_public_assets_are_readable_under_private_umask(setup):
    root, *_ = setup
    old_umask = os.umask(0o077)
    try:
        cicd.write_target(root, 'frontend/dist-runtime/assets/chunk/new.js', b'asset')
    finally:
        os.umask(old_umask)
    path = root / 'frontend/dist-runtime/assets/chunk/new.js'
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o755


def test_hardlinked_backend_is_refused_before_service_stop(setup, tmp_path):
    root, _state, _config, _before, calls = setup
    package = release(root, tmp_path / 'release.zip')
    os.link(root / 'src/progcons/api.py', tmp_path / 'hardlink.py')
    with pytest.raises(RuntimeError, match='non-hardlinked'):
        cicd.deploy(Path('unused'), package, COMMIT, True)
    assert calls == []


def test_build_excludes_secrets_database_and_frontend_fixtures(setup, tmp_path, monkeypatch):
    root, *_ = setup
    for name in cicd.SECURITY_FILES:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text('# security prerequisite\n')
    (root / '.env').write_text('SECRET=must-not-ship')
    (root / 'database.sqlite').write_bytes(b'must-not-ship')
    fixtures = root / 'frontend/dist-runtime/fixtures'
    fixtures.mkdir()
    (fixtures / 'home.json').write_text('{"synthetic":true}')
    monkeypatch.setattr(cicd, 'run', lambda *args, **kwargs: '\n'.join(cicd.source_files(root)))
    cicd.build_release(root, COMMIT, tmp_path / 'output')
    manifest, payload = cicd.read_release(tmp_path / 'output/release.zip', COMMIT)
    assert '.env' not in payload and 'database.sqlite' not in payload
    assert not any('/fixtures/' in name for name in payload)
    assert manifest['commit'] == COMMIT


def test_probe_checks_the_html_actually_served_and_refuses_redirects(tmp_path):
    import http.server
    import threading
    import urllib.error
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == '/redirect':
                self.send_response(302)
                self.send_header('Location', '/index')
                self.end_headers()
                return
            body = b'{"status":"ready"}' if self.path == '/ready' else b'actual served index'
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *args):
            pass
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        config = {'probes': [{'url': base + '/ready', 'kind': 'ready'}],
                  'frontend_url': base + '/index'}
        cicd.probes(config, cicd.sha(b'actual served index'))
        with pytest.raises(RuntimeError, match='different frontend'):
            cicd.probes(config, cicd.sha(b'a different file on disk'))
        config['probes'][0]['url'] = base + '/redirect'
        with pytest.raises(urllib.error.HTTPError):
            cicd.probes(config)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_fetch_uses_successful_run_exact_attempt_and_validated_payload(setup, tmp_path, monkeypatch):
    root, *_ = setup
    package = release(root, tmp_path / 'release.zip')
    outer = tmp_path / 'artifact.zip'
    with zipfile.ZipFile(outer, 'w') as archive:
        archive.writestr('release.zip', package.read_bytes())
        archive.writestr('release.sha256', cicd.sha_file(package) + '\n')
    response = {'status': 'completed', 'conclusion': 'success', 'head_sha': COMMIT,
                'head_branch': 'main', 'event': 'push', 'path': '.github/workflows/ci.yml',
                'repository': {'full_name': 'owner/repo'}, 'head_repository': {'full_name': 'owner/repo'},
                'run_attempt': 2}
    calls = []
    def gh(command, **kwargs):
        calls.append(command)
        if '/artifacts?' in command[-1]:
            return json.dumps({'artifacts': [
                {'name': f'progcons-release-{COMMIT}-1', 'expired': False, 'id': 1, 'size_in_bytes': 100},
                {'name': f'progcons-release-{COMMIT}-2', 'expired': False, 'id': 2, 'size_in_bytes': 100}]})
        return json.dumps(response)
    def download(command, **kwargs):
        assert command[-1].endswith('/artifacts/2/zip')
        kwargs['stdout'].write(outer.read_bytes())
    monkeypatch.setattr(cicd, 'run', gh)
    monkeypatch.setattr(cicd.subprocess, 'run', download)
    output = tmp_path / 'downloaded'
    cicd.fetch('owner/repo', '123', COMMIT, output)
    assert (output / 'release.zip').read_bytes() == package.read_bytes()
    assert len(calls) == 2
