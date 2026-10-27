import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('install_provider_patch',
    Path(__file__).resolve().parents[1] / 'deploy/scripts/install_provider_patch.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


def bundle(tmp_path, version=7):
    root, source = tmp_path/'checkout', tmp_path/'bundle'
    (root/'src/progcons').mkdir(parents=True)
    (root/'src/progcons/existing.py').write_text('old = 1\n')
    (source/'src/progcons').mkdir(parents=True)
    files = {'src/progcons/existing.py': 'new = 2\n', 'src/progcons/new.py': 'new = 3\n'}
    for path, value in files.items():
        (source/path).write_text(value)
    (source/'deploy/diagnostics').mkdir(parents=True)
    (source/'deploy/diagnostics/manifest.json').write_text(json.dumps({'version': version,
        'files': {p: hashlib.sha256((source/p).read_bytes()).hexdigest() for p in files}}))
    return root, source


@pytest.mark.parametrize('version', [7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18])
def test_install_backups_and_restores_existing_and_new_files(tmp_path, version):
    root, source = bundle(tmp_path, version)
    backup = installer.install(root, source)
    assert (root/'src/progcons/existing.py').read_text() == 'new = 2\n'
    installer.restore(root, backup)
    assert (root/'src/progcons/existing.py').read_text() == 'old = 1\n'
    assert not (root/'src/progcons/new.py').exists()


def test_bad_checksum_prevents_any_install_write(tmp_path):
    root, source = bundle(tmp_path)
    (source/'src/progcons/new.py').write_text('corrupt\n')
    with pytest.raises(RuntimeError, match='checksum'):
        installer.install(root, source)
    assert (root/'src/progcons/existing.py').read_text() == 'old = 1\n'
    assert not (root/'logs/provider-patch').exists()


def test_restore_preserves_concurrent_user_edit(tmp_path):
    root, source = bundle(tmp_path)
    backup = installer.install(root, source)
    (root/'src/progcons/existing.py').write_text('my_edit = 3\n')
    with pytest.raises(RuntimeError, match='file_changed_after_install'):
        installer.restore(root, backup)
    assert (root/'src/progcons/existing.py').read_text() == 'my_edit = 3\n'


@pytest.mark.parametrize('states,blocked', [
    ('inactive\ninactive\ninactive\n', False),
    ('inactive\ninactive\nunknown\n', False),
    ('inactive\ninactive\nactive\n', True),
    ('active\ninactive\ninactive\n', True),
    ('inactive\nactive\ninactive\n', True),
    ('inactive\ninactive\n', True),
])
def test_installer_requires_batch_and_integrated_scheduler_paused(monkeypatch, states, blocked):
    from types import SimpleNamespace
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(stdout=states)
    monkeypatch.setattr(installer.subprocess, 'run', run)
    if blocked:
        with pytest.raises(RuntimeError, match='pause_batch_timer_and_schedule'):
            installer.ensure_paused()
    else:
        installer.ensure_paused()
    assert 'progcons-cloud-schedule.service' in calls[0]


@pytest.mark.parametrize('relative', ['frontend/.env', 'frontend/src/private.py',
    'frontend/dist-runtime/.env.worker', 'frontend/dist-runtime/../../data/private.json'])
def test_frontend_patch_allowlist_does_not_allow_private_or_unrelated_files(tmp_path, relative):
    with pytest.raises(RuntimeError, match='invalid_patch_path'):
        installer.target(tmp_path, relative)


def test_base_source_guard_prevents_overwriting_an_unseen_local_version(tmp_path):
    root, source = bundle(tmp_path, version=18)
    manifest_path = source/'deploy/diagnostics/manifest.json'
    manifest = json.loads(manifest_path.read_text())
    manifest['expected_base_files'] = {'src/progcons/existing.py': ['0'*64]}
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(RuntimeError, match='base_source_mismatch'):
        installer.install(root, source)
    assert (root/'src/progcons/existing.py').read_text() == 'old = 1\n'
    assert not (root/'logs/provider-patch').exists()
