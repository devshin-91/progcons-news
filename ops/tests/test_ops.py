from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import sqlite3
from unittest.mock import patch
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

OPS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OPS))
import cloud_ops
import common
import configure
import context_export
import db_tools
import providers

spec = importlib.util.spec_from_file_location('kit_installer', OPS.parents[1] / 'install.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


@pytest.fixture
def project(tmp_path):
    root = tmp_path / 'project'
    (root / 'src/progcons').mkdir(parents=True)
    (root / 'ops').mkdir()
    shutil.copy2(OPS.parent / '.env.example', root / '.env.example')
    cfg = json.loads((OPS / 'cloud.example.json').read_text())
    cfg['project_root'] = str(root)
    (root / 'ops/cloud.json').write_text(json.dumps(cfg))
    return root, cfg


def test_new_split_credentials_and_policy_match_current_settings(project, monkeypatch):
    root, cfg = project
    configure.make_files(root, cfg)
    values = {name: common.private_env(root, name) for name in ('.env', '.env.worker', '.env.compose')}
    assert 'OPENAI_API_KEY' not in values['.env']
    assert len({values['.env']['DATABASE_URL'], values['.env.worker']['DATABASE_URL']}) == 2
    for name in values:
        assert (root / name).stat().st_mode & 0o777 == 0o600
    from progcons.config import Settings
    for key, value in common.worker_environment(root).items():
        monkeypatch.setenv(key, value)
    settings = Settings(_env_file=None)
    assert settings.llm_latency_policy_enabled and settings.llm_openai_direct_enabled
    assert settings.llm_free_total_seconds == 30 and settings.llm_free_total_attempts == 2
    assert settings.llm_comment_part_size == 4 and settings.llm_paid_backup_enabled
    assert settings.manager_cycle_grace_minutes == 150


def test_repeated_configuration_preserves_current_environment_bytes(project):
    root, cfg = project
    configure.make_files(root, cfg)
    worker = root / '.env.worker'
    worker.write_text(worker.read_text() + '\nMANAGER_CUSTOM_SENTINEL=keep-me\n')
    before = {p: (root / p).read_bytes() for p in ('.env', '.env.worker', '.env.compose')}
    configure.make_files(root, cfg)
    assert before == {p: (root / p).read_bytes() for p in before}


def test_partial_environment_is_refused_without_creating_other_files(project):
    root, cfg = project
    (root / '.env').write_text('KEEP=existing\n')
    with pytest.raises(common.OpsError, match='partial_environment'):
        configure.make_files(root, cfg)
    assert not (root / '.env.compose').exists()
    assert (root / '.env').read_text() == 'KEEP=existing\n'


def test_config_rejects_secrets_and_target_mismatch(project):
    root, cfg = project
    cfg['api_key'] = 'synthetic-only'
    (root / 'ops/cloud.json').write_text(json.dumps(cfg))
    with pytest.raises(common.OpsError, match='secrets_belong'):
        common.config(root, 'ops/cloud.json')
    del cfg['api_key']
    cfg['project_root'] += '-other'
    (root / 'ops/cloud.json').write_text(json.dumps(cfg))
    with pytest.raises(common.OpsError, match='root_mismatch'):
        common.config(root, 'ops/cloud.json')


def test_compose_uses_fixed_project_and_all_current_overlays(project):
    root, cfg = project
    configure.make_files(root, cfg)
    (root / 'ops/state/compose.identity.json').write_text('{}')
    command = common.compose(root, 'ps', '-a')
    assert command[command.index('-p') + 1] == 'progcons-cloud'
    assert sum(x == '-f' for x in command) == 5
    assert str(root / '.env.compose') in command
    assert sum(x == '-f' for x in common.compose(root, 'up', http=True)) == 3


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    root = tmp_path / 'bundle'
    for rel, value in {'ops/tool.py': 'print("test")\n',
                       'ops/cloud.example.json': (OPS / 'cloud.example.json').read_text(),
                       'src/progcons/worker_settings.py': '# preserved current runtime\n'}.items():
        p = root / 'app' / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(value)
    files = {p.relative_to(root / 'app').as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in (root / 'app').rglob('*') if p.is_file()}
    (root / 'BUNDLE_MANIFEST.json').write_text(json.dumps({'app_files': files}))
    monkeypatch.setattr(installer.os, 'geteuid', lambda: 1000)
    return root


def current_target(tmp_path):
    root = tmp_path / 'target'
    (root / 'src/progcons').mkdir(parents=True)
    (root / 'src/progcons/worker_settings.py').write_text('USER RUNTIME MUST STAY\n')
    (root / '.env.worker').write_text('PRIVATE_SENTINEL=keep\n')
    (root / '.env.worker').chmod(0o600)
    return root


def test_fresh_installer_refuses_nonempty_target(bundle, tmp_path):
    target = current_target(tmp_path)
    with pytest.raises(RuntimeError, match='empty_target'):
        installer.install(bundle, target, 'fresh', True)
    assert (target / '.env.worker').read_text() == 'PRIVATE_SENTINEL=keep\n'


def test_fresh_plan_never_creates_target(bundle, tmp_path):
    target = tmp_path / 'new'
    installer.install(bundle, target, 'fresh', False)
    assert not target.exists()


def test_fresh_installs_complete_source_and_sets_actual_root(bundle, tmp_path):
    target = tmp_path / 'new'
    installer.install(bundle, target, 'fresh', True)
    assert (target / 'src/progcons/worker_settings.py').is_file()
    assert json.loads((target / 'ops/cloud.json').read_text())['project_root'] == str(target)
    assert not (target / '.env.worker').exists()


def test_tools_install_reinstall_restore_never_changes_runtime_or_secrets(bundle, tmp_path):
    target = current_target(tmp_path)
    before = {p: (target / p).read_bytes() for p in ('.env.worker', 'src/progcons/worker_settings.py')}
    installer.install(bundle, target, 'tools', True)
    installer.install(bundle, target, 'tools', True)
    backups = sorted((target / 'logs/cloud-ops-installer').iterdir())
    installer.restore(target, backups[-1], True)
    installer.restore(target, backups[0], True)
    assert before == {p: (target / p).read_bytes() for p in before}
    assert not (target / 'ops/tool.py').exists()


def test_tools_refuses_unseen_edits_before_writing(bundle, tmp_path):
    target = current_target(tmp_path)
    (target / 'ops').mkdir()
    (target / 'ops/tool.py').write_text('custom operator code')
    with pytest.raises(RuntimeError, match='unknown_existing_ops'):
        installer.install(bundle, target, 'tools', True)
    assert not (target / 'ops/cloud.example.json').exists()


def test_restore_refuses_postinstall_edits(bundle, tmp_path):
    target = current_target(tmp_path)
    installer.install(bundle, target, 'tools', True)
    backup = next((target / 'logs/cloud-ops-installer').iterdir())
    (target / 'ops/tool.py').write_text('operator edited after install')
    with pytest.raises(RuntimeError, match='changed_after_install'):
        installer.restore(target, backup, True)


def test_tampered_bundle_is_refused_before_target_creation(bundle, tmp_path):
    (bundle / 'app/ops/tool.py').write_text('tampered')
    target = tmp_path / 'new'
    with pytest.raises(RuntimeError, match='checksum_mismatch'):
        installer.install(bundle, target, 'fresh', True)
    assert not target.exists()


def test_symlink_target_is_refused(bundle, tmp_path):
    actual = tmp_path / 'actual'
    actual.mkdir()
    target = tmp_path / 'link'
    target.symlink_to(actual, target_is_directory=True)
    with pytest.raises(RuntimeError, match='symlink'):
        installer.install(bundle, target, 'fresh', True)


def test_pipeline_plan_has_no_process_or_log_side_effects(project, monkeypatch):
    root, _ = project
    monkeypatch.setattr(cloud_ops, 'execute', lambda *a, **k: pytest.fail('plan launched a process'))
    assert cloud_ops.main(['install', '--root', str(root)]) == 0
    assert not (root / 'logs').exists()


def test_pipeline_failure_stops_all_later_stages(project, monkeypatch):
    root, _ = project
    monkeypatch.setattr(cloud_ops.os, 'geteuid', lambda: 1000)
    called = []
    def fail(command, **kwargs):
        called.append(command[2])
        return SimpleNamespace(returncode=7)
    monkeypatch.setattr(cloud_ops, 'execute', fail)
    assert cloud_ops.main(['install', '--root', str(root), '--apply']) == 7
    assert called == ['preflight']
    report = json.loads(next((root / 'logs/cloud-ops-v28').rglob('report.json')).read_text())
    assert report['status'] == 'failed' and len(report['steps']) == 1


@pytest.mark.parametrize('profile', ['evidence', 'resume-collection', 'resume-analysis'])
def test_recovery_never_defaults_to_historical_cycle_numbers(profile, project):
    root, _ = project
    with pytest.raises(common.OpsError, match='explicit_positive_cycle'):
        cloud_ops.main([profile, '--root', str(root)])


def test_nonempty_database_stops_before_any_role_or_schema_change(project, monkeypatch):
    root, cfg = project
    configure.make_files(root, cfg)
    queries = []
    class Database:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def execute(self, query, *args):
            queries.append(str(query))
            return SimpleNamespace(fetchone=lambda: (3,))
    import psycopg
    monkeypatch.setattr(psycopg, 'connect', lambda **kwargs: Database())
    with pytest.raises(common.OpsError, match='nonempty_database'):
        db_tools.prepare(root, cfg)
    assert len(queries) == 1 and 'SELECT count(*)' in queries[0]


def test_v27_deployed_html_and_assets_match_original_manifest():
    kit = OPS.parents[1]
    import zipfile
    archive = kit / 'history/original-artifacts/progcons-ui-typography-v27.zip'
    with zipfile.ZipFile(archive) as z:
        manifest = json.loads(z.read('manifest.json'))
        # Check exact artifact payload, including source CSS and every compiled asset.
        for rel in z.namelist():
            if rel.startswith('frontend/'):
                assert (OPS.parent / rel).read_bytes() == z.read(rel)
        assert manifest


def test_router_restore_preserves_unknown_paid_outcomes_and_refuses_overwrite(project, monkeypatch, tmp_path):
    root, cfg = project
    configure.make_files(root, cfg)
    target = root / 'data/router.sqlite3'
    monkeypatch.setattr(db_tools, 'router_path', lambda _: target)
    saved = tmp_path / 'router-backup.sqlite3'
    with sqlite3.connect(saved) as db:
        db.execute('CREATE TABLE llm_requests (key TEXT PRIMARY KEY,status TEXT)')
        db.execute("INSERT INTO llm_requests VALUES ('paid-once','backup_unknown')")
        db.execute('CREATE TABLE llm_paid_attempts (request_key TEXT,status TEXT)')
        db.execute("INSERT INTO llm_paid_attempts VALUES ('paid-once','running')")
    db_tools.restore_router(root, saved)
    with sqlite3.connect(target) as db:
        assert db.execute('SELECT status FROM llm_requests').fetchone()[0] == 'backup_unknown'
        assert db.execute('SELECT status FROM llm_paid_attempts').fetchone()[0] == 'running'
    with pytest.raises(common.OpsError, match='absent_destination'):
        db_tools.restore_router(root, saved)


def test_database_restore_requires_ledger_backup_before_any_action(project):
    root, cfg = project
    cfg.update(database_mode='restore', database_backup='/tmp/synthetic.dump')
    (root / 'ops/cloud.json').write_text(json.dumps(cfg))
    with pytest.raises(common.OpsError, match='router_ledger_backup'):
        common.config(root, 'ops/cloud.json')


def test_context_export_contains_actual_source_but_excludes_secrets_state_and_symlinks(project):
    root, _ = project
    (root / 'src/progcons/one.py').write_text('value = 1\n')
    (root / '.env.worker').write_text('OPENAI_API_KEY=private-synthetic-value')
    (root / 'ops/state').mkdir()
    (root / 'ops/state/private.py').write_text('do not export state')
    entries = context_export.source_entries(root)
    assert entries == {'src/progcons/one.py': b'value = 1\n'}
    (root / 'src/progcons/link.py').symlink_to(root / '.env.worker')
    with pytest.raises(common.OpsError, match='symlink'):
        context_export.source_entries(root)


def test_explicit_provider_probe_uses_one_synthetic_direct_request_and_no_automatic_retries(project, monkeypatch, tmp_path):
    root, cfg = project
    monkeypatch.setattr(providers, 'worker_environment', lambda _: {'OPENAI_API_KEY': 'synthetic-test-key'})
    monkeypatch.setattr(providers, 'python', lambda _: sys.executable)
    monkeypatch.setattr(providers.subprocess, 'run', lambda *args, **kwargs: SimpleNamespace(returncode=0))
    calls = []
    class Client:
        def __init__(self, **kwargs):
            assert kwargs['max_retries'] == 0
            self.responses = SimpleNamespace(create=self.create)
        def create(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(status='completed', output_text='{"ram_gb":8,"os":"Ubuntu"}', _request_id='synthetic')
        def close(self): pass
    import openai
    monkeypatch.setattr(openai, 'OpenAI', Client)
    monkeypatch.syspath_prepend(str(OPS.parent / 'deploy/diagnostics'))
    with patch.dict(os.environ, clear=False):
        providers.probe(root, cfg, tmp_path)
    assert len(calls) == 1 and calls[0]['model'] == 'gpt-6-luna'
    assert calls[0]['store'] is False and calls[0]['max_output_tokens'] == 256
    assert json.loads((tmp_path / 'provider-probe.json').read_text())['production_state_changed'] is False


def test_enabled_collector_credentials_are_checked_without_calling_collectors(project):
    root, _ = project
    (root / 'config').mkdir()
    path = root / 'config/sources.yaml'
    path.write_text('sources:\n  - kind: naver\n    enabled: true\n  - kind: daum\n    enabled: false\n')
    assert configure.missing_collector_credentials(root, {}) == ['NAVER_CLIENT_ID', 'NAVER_CLIENT_SECRET']
    values = {'NAVER_CLIENT_ID': 'synthetic', 'NAVER_CLIENT_SECRET': 'synthetic'}
    assert not configure.missing_collector_credentials(root, values)
    path.write_text('sources:\n  - kind: daum\n    enabled: true\n')
    assert configure.missing_collector_credentials(root, values) == ['KAKAO_REST_API_KEY']
