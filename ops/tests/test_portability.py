from __future__ import annotations

import importlib.util
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

OPS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OPS))
import platform_ops as platform
from common import OpsError

spec = importlib.util.spec_from_file_location('portable_ops_entry', OPS / 'ops.py')
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)
installer_path = OPS.parents[1] / 'install.py'
installer = None
if installer_path.is_file():
    spec = importlib.util.spec_from_file_location('portable_source_installer', installer_path)
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)


@pytest.fixture
def settings(tmp_path):
    identity = tmp_path / 'keys with spaces' / 'prod key.key'
    identity.parent.mkdir()
    identity.write_text('SYNTHETIC TEST FILE - NOT A REAL PRIVATE KEY')
    identity.chmod(0o600)
    return {'schema_version': 1, 'host': 'example.invalid', 'user': 'ubuntu', 'port': 22,
        'identity_file': str(identity), 'remote_root': '/home/ubuntu/progcons-news-cloud',
        'remote_socket': '/run/progcons-api/api.sock', 'local_port': 18080}


@pytest.fixture
def project(tmp_path):
    root = tmp_path / 'local project with spaces'
    (root / 'config').mkdir(parents=True)
    (root / 'pyproject.toml').write_text('[project]\nname="synthetic"\n')
    (root / 'config/sources.yaml').write_text('sources: []\n')
    (root / 'ops').mkdir()
    return root


@pytest.mark.parametrize('system,executable', [('linux', '/usr/bin/ssh'), ('windows', r'C:\Windows\System32\OpenSSH\ssh.exe')])
def test_tunnel_same_options_private_key_kept_as_one_argument(settings, system, executable):
    command = platform.tunnel_command(settings, system=system, lookup=lambda _: executable, validate_key=False)
    assert command[0] == executable
    assert command[command.index('-i') + 1] == settings['identity_file']
    assert command[command.index('-L') + 1] == '127.0.0.1:18080:/run/progcons-api/api.sock'
    assert command[-1] == 'ubuntu@example.invalid'
    assert 'StrictHostKeyChecking=no' not in command and '-g' not in command and '-f' not in command


def test_linux_key_mode_checked_but_windows_does_not_use_posix_mode(settings):
    key = Path(settings['identity_file'])
    key.chmod(0o644)
    if os.name != 'nt':
        with pytest.raises(OpsError, match='permissions_too_open'):
            platform.ssh_command(settings, system='linux', lookup=lambda _: 'ssh')
    command = platform.ssh_command(settings, system='windows', lookup=lambda _: 'ssh.exe')
    assert settings['identity_file'] in command


def test_key_contents_are_never_read_by_command_builder(settings, monkeypatch):
    monkeypatch.setattr(Path, 'read_bytes', lambda _: pytest.fail('private-key contents were read'))
    assert platform.ssh_command(settings, lookup=lambda _: 'ssh')


def test_missing_key_and_missing_openssh_produce_distinct_errors(settings):
    with pytest.raises(OpsError, match='openssh_client_missing'):
        platform.ssh_command(settings, lookup=lambda _: None)
    settings['identity_file'] += '-missing'
    with pytest.raises(OpsError, match='identity_file_missing'):
        platform.ssh_command(settings, lookup=lambda _: 'ssh')
    assert platform.ssh_command(settings, validate_key=False, lookup=lambda _: 'ssh')


def test_relative_identity_is_relative_to_client_json_and_tilde_is_client_home(project, settings):
    p = project / 'ops/client.json'
    settings['identity_file'] = 'private keys/key.key'
    p.write_text(json.dumps(settings))
    args = SimpleNamespace(ssh_config=p)
    resolved = platform.ssh_settings(project, args)
    assert resolved['identity_file'] == str((p.parent / 'private keys/key.key').resolve())
    settings['identity_file'] = '~/.ssh/progcons.key'
    p.write_text(json.dumps(settings))
    assert platform.ssh_settings(project, args)['identity_file'] == str(Path('~/.ssh/progcons.key').expanduser())


@pytest.mark.parametrize('field,value', [('host', '-oProxyCommand=bad'), ('host', 'host\nother'),
    ('user', 'ubuntu;bad'), ('port', 0), ('local_port', 22),
    ('remote_root', '/home/ubuntu/../private'), ('remote_socket', '/run/key:22')])
def test_config_rejects_option_injection_and_ambiguous_targets(project, settings, field, value):
    settings[field] = value
    path = project / 'ops/client.json'
    path.write_text(json.dumps(settings))
    with pytest.raises(OpsError):
        platform.ssh_settings(project, SimpleNamespace(ssh_config=path))


def test_remote_command_quotes_the_remote_shell_boundary_once(settings):
    filename = 'ops/space;echo never-execute.json'
    command = platform.remote_command(settings, 'status', ['--config', filename],
        lookup=lambda _: 'ssh', validate_key=False)
    words = shlex.split(command[-1])
    assert words[:3] == ['cd', settings['remote_root'], '&&']
    assert words[3:6] == [settings['remote_root'] + '/venv/bin/python',
        settings['remote_root'] + '/ops/ops.py', 'server']
    assert words[-1] == filename and words.count(filename) == 1


def test_planned_mutations_and_tunnel_never_connect_or_bind(settings, tmp_path, monkeypatch):
    path = tmp_path / 'client.json'
    path.write_text(json.dumps(settings))
    monkeypatch.setattr(platform.shutil, 'which', lambda _: 'ssh')
    monkeypatch.setattr(cli, 'run_foreground', lambda *a, **kw: pytest.fail('planned command connected'))
    monkeypatch.setattr(cli, 'check_local_port', lambda _: pytest.fail('planned command bound a port'))
    assert cli.main(['tunnel', '--ssh-config', str(path), '--plan']) == 0
    assert cli.main(['remote', 'start', '--ssh-config', str(path)]) == 0


def test_remote_status_is_read_only_but_start_requires_apply(settings, tmp_path, monkeypatch):
    path = tmp_path / 'client.json'
    path.write_text(json.dumps(settings))
    monkeypatch.setattr(platform.shutil, 'which', lambda _: 'ssh')
    calls = []
    monkeypatch.setattr(cli, 'run_foreground', lambda command: calls.append(command) or 0)
    assert cli.main(['remote', 'status', '--ssh-config', str(path)]) == 0
    assert cli.main(['remote', 'start', '--ssh-config', str(path)]) == 0
    assert len(calls) == 1
    assert cli.main(['remote', 'start', '--ssh-config', str(path), '--apply']) == 0
    assert len(calls) == 2 and '--apply' in shlex.split(calls[-1][-1])


def test_windows_never_silently_routes_legacy_or_server_commands(monkeypatch):
    monkeypatch.setattr(cli, 'platform_name', lambda: 'windows')
    with pytest.raises(OpsError, match='choose_remote_local'):
        cli.main(['status'])
    with pytest.raises(OpsError, match='requires_linux'):
        cli.main(['server', 'status'])


def test_ubuntu_legacy_command_still_uses_existing_backend(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, 'platform_name', lambda: 'linux')
    monkeypatch.setattr(cli, 'server', lambda args: calls.append(args) or 0)
    assert cli.main(['status', '--cycle', '99']) == 0
    assert calls == [['status', '--cycle', '99']]


def test_wsl_keeps_distribution_linux_root_and_argv_explicit():
    command = platform.wsl_command('Ubuntu-24.04', '/home/operator/progcons',
        ['status', '--cycle', '12'], lookup=lambda _: 'wsl.exe')
    assert command == ['wsl.exe', '--distribution', 'Ubuntu-24.04', '--cd', '/home/operator/progcons',
                       '--exec', 'bash', 'ops/run.sh', 'server', 'status', '--cycle', '12']
    with pytest.raises(OpsError):
        platform.wsl_command('Ubuntu;bad', '/home/operator/progcons', [], lookup=lambda _: 'wsl.exe')


@pytest.mark.parametrize('system,relative', [('windows', 'venv/Scripts/python.exe'), ('linux', 'venv/bin/python')])
def test_native_venv_is_selected_for_its_own_os(project, system, relative):
    p = project / relative
    p.parent.mkdir(parents=True)
    p.write_text('synthetic executable')
    assert platform.application_python(project, system=system) == p


def test_local_demo_cannot_inherit_provider_keys_or_production_database(project, monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-sensitive-key')
    monkeypatch.setenv('DATABASE_URL', 'postgresql://production.invalid/db')
    env = platform.demo_environment(project)
    assert env['OPENAI_API_KEY'] == '' and env['KAKAO_REST_API_KEY'] == ''
    assert env['RIGHTS_PROFILE'] == 'portfolio' and env['DATABASE_URL'].startswith('sqlite:///')
    assert env['PROGCONS_UI_DEMO_MODE'] == 'true' and env['REDIS_URL'] == ''
    assert os.environ['OPENAI_API_KEY'] == 'synthetic-sensitive-key'


def test_local_never_starts_a_cloud_worker_checkout(project):
    (project / '.env.worker').write_text('SYNTHETIC=preserve')
    with pytest.raises(OpsError, match='refuses_cloud_worker'):
        cli.main(['local', 'start', 'api', '--root', str(project), '--apply'])


def test_local_plan_does_not_create_venv_or_rewrite_env(project):
    path = project / '.env'
    path.write_text('SYNTHETIC=existing')
    assert cli.main(['local', 'setup', '--root', str(project)]) == 0
    assert cli.main(['local', 'start', 'api', '--root', str(project)]) == 0
    assert not (project / 'venv').exists() and path.read_text() == 'SYNTHETIC=existing'


def test_portable_snapshot_plan_and_export_exclude_client_config_and_key_file(project):
    import zipfile
    (project / 'ops/example.py').write_text('value = 1\n')
    (project / 'ops/pipeline.json').write_text('{"profiles":{"status":["status"]}}')
    (project / 'ops/client.json').write_text('{"identity_file":"private.key"}')
    (project / 'ops/private.key').write_text('SYNTHETIC PRIVATE TEST DATA')
    assert cli.main(['snapshot', '--root', str(project)]) == 0
    assert not (project / 'logs').exists()
    assert cli.main(['snapshot', '--root', str(project), '--apply']) == 0
    archive = next((project / 'logs').rglob('progcons-current-source-context.zip'))
    with zipfile.ZipFile(archive) as z:
        assert 'source/ops/example.py' in z.namelist()
        assert 'source/ops/pipeline.json' in z.namelist()
        assert not any(x.endswith(('client.json', 'private.key')) for x in z.namelist())


def test_local_start_uses_existing_native_controller_with_loopback_and_demo_env(project, monkeypatch):
    calls = []
    monkeypatch.setattr(cli, 'application_python', lambda _: Path(sys.executable))
    monkeypatch.setattr(cli, 'run_foreground', lambda command, **kwargs: calls.append((command, kwargs)) or 0)
    assert cli.main(['local', 'start', 'api', '--root', str(project), '--api-port', '18001', '--apply']) == 0
    command, kw = calls[0]
    assert command[1:7] == ['-m', 'progcons.cli', 'background', 'start', 'api', '--host']
    assert command[-3:] == ['127.0.0.1', '--port', '18001']
    assert kw['env']['RIGHTS_PROFILE'] == 'portfolio' and kw['env']['PROGCONS_BACKGROUND_LEGACY_ONLY'] == '1'


def test_local_logs_are_finite_without_native_tail_or_powershell(project):
    (project / 'logs').mkdir()
    (project / 'logs/api.log').write_text('one\ntwo\nthree\n')
    assert cli.main(['local', 'logs', 'api', '--root', str(project), '--lines', '2']) == 0


def test_occupied_loopback_tunnel_port_is_reported_without_killing_any_process():
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        with pytest.raises(OpsError, match='port_in_use'):
            platform.check_local_port(listener.getsockname()[1])


def test_doctor_runs_with_only_standard_library_and_no_posix_lock_import(tmp_path):
    code = "import runpy,sys;sys.modules['fcntl']=None;sys.argv=[sys.argv[1],'doctor'];sys.path.insert(0," + repr(str(OPS)) + ");runpy.run_path(sys.argv[0],run_name='__main__')"
    result = subprocess.run([sys.executable, '-S', '-c', code, str(OPS / 'ops.py')],
        capture_output=True, text=True, timeout=15, check=False)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['services_started'] is False


def test_installed_openssh_accepts_tcp_to_remote_unix_socket_syntax_without_connecting(tmp_path):
    executable = shutil.which('ssh.exe' if os.name == 'nt' else 'ssh')
    if not executable:
        pytest.skip('OpenSSH Client is required to check its argument parser')
    empty = tmp_path / 'empty ssh config'
    empty.write_text('')
    result = subprocess.run([executable, '-G', '-F', str(empty), '-o', 'CanonicalizeHostname=no',
        '-L', '127.0.0.1:18080:/run/progcons-api/api.sock', 'example.invalid'],
        capture_output=True, text=True, check=False, timeout=10)
    assert result.returncode == 0, result.stderr
    assert '/run/progcons-api/api.sock' in result.stdout


def copied_ops(tmp_path):
    target = tmp_path / 'folder with spaces' / 'ops'
    target.mkdir(parents=True)
    for name in ('run.sh', 'run.ps1', 'ops.py', 'platform_ops.py', 'common.py', 'pipeline.json'):
        shutil.copy2(OPS / name, target / name)
    return target


@pytest.mark.skipif(os.name == 'nt', reason='Bash launcher runs inside Ubuntu/WSL')
def test_real_bash_wrapper_with_spaces_and_forwarded_arguments(tmp_path):
    target = copied_ops(tmp_path)
    result = subprocess.run(['bash', str(target / 'run.sh'), 'tunnel', '--identity',
        str(tmp_path / 'identity with spaces.key'), '--plan'],
        env={**os.environ, 'PROGCONS_OPS_PYTHON': sys.executable},
        capture_output=True, text=True, check=False, timeout=15)
    assert result.returncode == 0, result.stderr
    command = json.loads(result.stdout)['argv']
    assert command[command.index('-i') + 1] == str(tmp_path / 'identity with spaces.key')


@pytest.mark.skipif(os.name != 'nt', reason='Native Windows/PowerShell check requires a Windows runner')
def test_real_powershell_wrapper_with_spaces_and_forwarded_arguments(tmp_path):
    target = copied_ops(tmp_path)
    powershell = shutil.which('pwsh') or shutil.which('powershell.exe')
    if not powershell or not shutil.which('ssh.exe'):
        pytest.skip('PowerShell and OpenSSH Client must be installed on this Windows runner')
    identity = str(tmp_path / 'identity with spaces.key')
    result = subprocess.run([powershell, '-NoProfile', '-File', str(target / 'run.ps1'),
        'tunnel', '--identity', identity, '--plan'],
        env={**os.environ, 'PROGCONS_OPS_PYTHON': sys.executable},
        capture_output=True, text=True, encoding='utf-8', check=False, timeout=20)
    assert result.returncode == 0, result.stderr
    command = json.loads(result.stdout)['argv']
    assert command[command.index('-i') + 1] == identity


@pytest.mark.skipif(os.name != 'nt', reason='Real FILETIME and taskkill test requires Windows')
def test_native_windows_process_identity_and_targeted_stop(tmp_path, monkeypatch):
    from progcons import windows_background
    monkeypatch.setattr(windows_background, 'LOG_DIR', tmp_path)
    process = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(30)'])
    try:
        identity = windows_background._identity(process.pid)
        assert identity is not None
        record = {'pid': process.pid, 'created': identity[0], 'python': identity[1],
                  'root': str(windows_background.PROJECT_ROOT), 'job': 'api', 'args': []}
        (tmp_path / 'api.pid.json').write_text(json.dumps(record))
        assert windows_background._running('api')['pid'] == process.pid
        windows_background.run_background('stop', 'api', [])
        process.wait(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


@pytest.mark.skipif(installer is None, reason='The source installer belongs to the delivery bundle, outside the application checkout')
def test_native_client_install_does_not_require_worker_env_or_write_cloud_config(tmp_path):
    bundle = tmp_path / 'bundle'
    p = bundle / 'app/ops/client-tool.py'
    p.parent.mkdir(parents=True)
    p.write_text('print("source only")\n')
    import hashlib
    (bundle / 'BUNDLE_MANIFEST.json').write_text(json.dumps({'app_files': {
        'ops/client-tool.py': hashlib.sha256(p.read_bytes()).hexdigest()}}))
    target = tmp_path / 'client tools with spaces'
    installer.install(bundle, target, 'client', True)
    assert (target / 'ops/client-tool.py').is_file()
    assert not (target / '.env.worker').exists() and not (target / 'ops/cloud.json').exists()
    backup = next((target / 'logs/cloud-ops-installer').iterdir())
    installer.restore(target, backup, True)
    assert not (target / 'ops/client-tool.py').exists()


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='This actual API lifecycle smoke uses the Linux background adapter')
def test_real_local_demo_api_start_readiness_and_targeted_stop(tmp_path):
    import http.client

    root = tmp_path / 'real local API'
    root.mkdir()
    shutil.copytree(OPS.parent / 'src', root / 'src', ignore=shutil.ignore_patterns('__pycache__', '*.egg-info'))
    shutil.copytree(OPS.parent / 'config', root / 'config')
    shutil.copy2(OPS.parent / 'pyproject.toml', root / 'pyproject.toml')
    (root / 'deploy/scripts').mkdir(parents=True)
    shutil.copy2(OPS.parent / 'deploy/scripts/background.sh', root / 'deploy/scripts/background.sh')
    (root / 'venv').symlink_to(Path(sys.prefix), target_is_directory=True)
    (root / '.env').write_text('OPENAI_API_KEY=synthetic-sentinel\nRIGHTS_PROFILE=research\n')
    before = (root / '.env').read_bytes()
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1', 0))
        port = reservation.getsockname()[1]
    base = [sys.executable, str(OPS / 'ops.py'), 'local']
    try:
        result = subprocess.run(base + ['start', 'api', '--root', str(root), '--api-port', str(port), '--apply'],
            capture_output=True, text=True, check=False, timeout=20)
        assert result.returncode == 0, result.stderr + result.stdout
        deadline = time.monotonic() + 15
        observed = None
        while time.monotonic() < deadline:
            try:
                connection = http.client.HTTPConnection('127.0.0.1', port, timeout=1)
                connection.request('GET', '/ready')
                response = connection.getresponse()
                observed = json.loads(response.read())
                assert response.status == 200
                connection.close()
                break
            except OSError:
                time.sleep(0.1)
        assert observed is not None and observed['mode'] == 'synthetic-demo'
        assert (root / '.env').read_bytes() == before
    finally:
        stopped = subprocess.run(base + ['stop', 'api', '--root', str(root), '--apply'],
            capture_output=True, text=True, check=False, timeout=20)
        assert stopped.returncode == 0, stopped.stderr
