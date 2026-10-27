"""Legacy background CLI syntax reconnects to credentials without loading secrets."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from progcons import background_bridge as bridge
from progcons.secret_settings import SecretStoreError


@pytest.fixture
def migrated(tmp_path, monkeypatch):
    root = tmp_path / 'project'
    (root / 'deploy/scripts').mkdir(parents=True)
    (root / 'venv/bin').mkdir(parents=True)
    (root / 'config').mkdir()
    (root / 'src/progcons').mkdir(parents=True)
    (root / 'src/progcons/background_bridge.py').write_text('# installed bridge marker\n')
    (root / 'config/sources.yaml').write_text('sources: []\n')
    (root / 'pyproject.toml').write_text('[project]\nname="test-project"\n')
    (root / '.env').write_text('PROGCONS_SECRET_BACKEND=systemd\nPROGCONS_SECRET_PROFILE=operations.api\n')
    (root / 'venv/bin/python').symlink_to(sys.executable)
    (root / 'deploy/scripts/secrets_run.py').write_text('# test stub\n')
    for name in ('CREDENTIALS_DIRECTORY', 'PROGCONS_SECRET_BACKEND', 'PROGCONS_SECRET_PROFILE'):
        monkeypatch.delenv(name, raising=False)
    return root


@pytest.mark.parametrize('action,job,args', [
    ('logs','schedule',[]), ('logs','schedule',['--no-follow','--lines','25']),
    ('status','schedule',[]), ('fresh','schedule',['--brief']),
    ('start','schedule',['--run-now']), ('status','all',[]),
])
def test_original_background_arguments_are_forwarded_before_inventory(migrated, monkeypatch, action, job, args):
    monkeypatch.setattr(bridge.os, 'geteuid', lambda: 1000)
    monkeypatch.setattr(bridge, 'inventory', lambda *a: pytest.fail('no inventory outside credentials'))
    seen = []
    def run(command, **kwargs):
        seen.append((command, kwargs))
        return subprocess.CompletedProcess(command, 37)
    monkeypatch.setattr(bridge.subprocess, 'run', run)
    assert bridge.dispatch(migrated, action, job, args) == 37
    command, kwargs = seen[0]
    assert command[0] == 'sudo'
    assert str(migrated / 'deploy/scripts/secrets_run.py') in command
    assert command[command.index('progcons.cli') + 1:] == ['background', action, job, *args]
    assert kwargs == {'cwd': migrated, 'check': False}
    assert '--promote' not in command


def test_no_secret_value_is_forwarded_or_exported(migrated, monkeypatch):
    with (migrated / '.env').open('a') as stream:
        stream.write('OPENAI_API_KEY=DOTENV_TEST_SECRET\n')
    monkeypatch.setenv('OPENAI_API_KEY', 'ENV_TEST_SECRET')
    command = bridge.credential_command(migrated, 'logs', 'schedule', [])
    assert 'SECRET' not in ' '.join(command)
    assert os.environ['OPENAI_API_KEY'] == 'ENV_TEST_SECRET'


def test_mounted_context_never_reexecutes_or_bypasses_store_errors(migrated, monkeypatch):
    monkeypatch.setenv('CREDENTIALS_DIRECTORY', '/nonexistent-mounted-context')
    assert bridge.credential_command(migrated, 'logs', 'schedule', []) is None


@pytest.mark.parametrize('backend', ['legacy', 'keyring'])
def test_local_backends_keep_existing_execution(migrated, monkeypatch, backend):
    monkeypatch.setenv('PROGCONS_SECRET_BACKEND', backend)
    assert bridge.credential_command(migrated, 'logs', 'schedule', []) is None


def test_missing_runner_fails_without_plaintext_fallback(migrated):
    (migrated / 'deploy/scripts/secrets_run.py').unlink()
    with pytest.raises(SecretStoreError, match='systemd_credential_runner_missing'):
        bridge.credential_command(migrated, 'logs', 'schedule', [])


def test_worker_selector_is_honored_when_api_dotenv_has_no_selector(migrated):
    (migrated / '.env').write_text('# ordinary API options only\n')
    (migrated / '.env.worker').write_text('PROGCONS_SECRET_BACKEND=systemd\nPROGCONS_SECRET_PROFILE=operations.worker\n')
    assert bridge.credential_command(migrated, 'status', 'schedule', []) is not None


def test_experiment_profile_is_not_redirected_to_operations(migrated, monkeypatch):
    monkeypatch.setenv('PROGCONS_SECRET_PROFILE', 'experiment.worker')
    with pytest.raises(SecretStoreError, match='requires_operations_profile'):
        bridge.credential_command(migrated, 'status', 'schedule', [])


def test_invalid_actions_and_infrastructure_do_not_request_credentials(migrated):
    assert bridge.credential_command(migrated, 'unknown', 'schedule', []) is None
    assert bridge.credential_command(migrated, 'logs', 'nginx', []) is None


@pytest.mark.parametrize('exit_code', [0, 37])
def test_real_python_cli_and_shell_reach_the_credential_runner(migrated, tmp_path, exit_code):
    # Executes the real Typer -> background.sh -> bridge chain. The credential
    # runner is a test stub, so neither sudo, systemd nor a provider is invoked.
    source = Path(bridge.__file__).resolve().parents[1]
    real_shell = Path(__file__).resolve().parents[1] / 'deploy/scripts/background.sh'
    shutil.copy2(real_shell, migrated / 'deploy/scripts/background.sh')
    receipt = tmp_path / 'forwarded.json'
    runner = migrated / 'deploy/scripts/secrets_run.py'
    runner.write_text('import json,os,sys\nfrom pathlib import Path\n'
        'Path(os.environ["TEST_RECEIPT"]).write_text(json.dumps(sys.argv[1:]))\n'
        'raise SystemExit(int(os.environ["TEST_EXIT_CODE"]))\n')
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    sudo = fake_bin / 'sudo'
    sudo.write_text('#!/bin/sh\nexec "$@"\n')
    sudo.chmod(0o700)
    env = os.environ.copy()
    for name in ('CREDENTIALS_DIRECTORY','PROGCONS_SECRET_BACKEND','PROGCONS_SECRET_PROFILE'):
        env.pop(name, None)
    env.update(PROGCONS_PROJECT_ROOT=str(migrated), PYTHONPATH=str(source),
               TEST_RECEIPT=str(receipt), TEST_EXIT_CODE=str(exit_code),
               PATH=str(fake_bin) + os.pathsep + env['PATH'])
    result = subprocess.run([sys.executable, '-m', 'progcons.cli', 'background', 'logs',
        'schedule', '--no-follow'], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=20,
        check=False)
    assert result.returncode == exit_code, result.stdout + result.stderr
    args = json.loads(receipt.read_text())
    assert args[args.index('progcons.cli') + 1:] == ['background','logs','schedule','--no-follow']
    assert '--promote' not in args and '--run-now' not in args
