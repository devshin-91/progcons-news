import importlib.util
import json
import sys
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from progcons import control_requests as requests
from progcons import pipeline_control as control
from progcons.config import Settings
from progcons.control_cli import app

NOW = datetime(2026, 10, 23, 0, tzinfo=UTC)  # 09:00 KST


@pytest.fixture
def setup(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path/'logs')
    monkeypatch.setattr(control, 'bootstrap', lambda root: (tmp_path, settings))
    monkeypatch.setattr(control, 'operation_lock', lambda root: nullcontext())
    monkeypatch.setattr(control, 'helper', lambda *a: SimpleNamespace(local_workers=lambda root: {}))
    return tmp_path, settings


def test_start_is_idempotent_and_does_not_create_another_scheduler(setup, monkeypatch):
    root, _ = setup
    monkeypatch.setattr(control, 'service_state', lambda: {'state': 'active', 'pid': 123})
    monkeypatch.setattr(control, 'run_script', lambda *a, **k: pytest.fail('already running'))
    result = control.operate(root, 'start')
    assert result['status'] == 'already_running' and result['run_now_request'] is None
    assert not list(requests.directory(root).glob('*.json'))


def test_run_now_on_running_service_only_queues_once_and_returns_request_identity(setup, monkeypatch):
    root, _ = setup
    monkeypatch.setattr(control, 'service_state', lambda: {'state': 'active', 'pid': 123})
    monkeypatch.setattr(control, 'run_script', lambda *a, **k: pytest.fail('must not create another scheduler'))
    result = control.operate(root, 'start', run_now=True)
    assert result['run_now_request']['status'] == 'queued'
    assert len(list(requests.directory(root).glob('*.json'))) == 1


def test_start_recovers_only_interrupted_work_before_starting_managed_service(setup, monkeypatch):
    root, _ = setup
    monkeypatch.setattr(control, 'service_state', lambda: {'state': 'inactive', 'pid': 0})
    calls = []
    monkeypatch.setattr(control, 'run_script', lambda root, name, **kw: calls.append((name, kw)))
    result = control.operate(root, 'start')
    assert result['status'] == 'started'
    assert [n for n, _ in calls] == ['check_scheduler_exclusive', 'recover_stopped_analysis', 'start_cloud_schedule']
    assert calls[1][1]['args'] == ('--apply',)
    assert calls[2][1]['privileged']


def test_stop_failure_prevents_restart(setup, monkeypatch):
    root, _ = setup
    calls = []
    def run(root, name, **kwargs):
        calls.append(name)
        raise RuntimeError('stop failed')
    monkeypatch.setattr(control, 'run_script', run)
    monkeypatch.setattr(control, '_start', lambda *a, **k: pytest.fail('unsafe restart'))
    with pytest.raises(RuntimeError):
        control.operate(root, 'restart')
    assert calls == ['pause_cloud_workers']


def test_restart_stops_before_starting_and_passes_run_now(setup, monkeypatch):
    root, _ = setup
    calls = []
    monkeypatch.setattr(control, '_stop', lambda *a, **k: calls.append('stop'))
    monkeypatch.setattr(control, '_start', lambda *a, **k: calls.append(('start', k['run_now'])) or {'status': 'started'})
    control.operate(root, 'restart', run_now=True)
    assert calls == ['stop', ('start', True)]


def test_manual_worker_blocks_start_without_implicit_termination(setup, monkeypatch):
    root, _ = setup
    monkeypatch.setattr(control, 'service_state', lambda: {'state': 'inactive', 'pid': 0})
    monkeypatch.setattr(control, 'helper', lambda *a: SimpleNamespace(local_workers=lambda root: {22: {'job': 'schedule'}}))
    monkeypatch.setattr(control, 'run_script', lambda *a, **k: pytest.fail('must not kill on start'))
    with pytest.raises(RuntimeError, match='manual_worker'):
        control.operate(root, 'start', run_now=True)
    assert not list(requests.directory(root).glob('*.json'))


def test_failed_service_start_does_not_leave_a_future_run_now_request(setup, monkeypatch):
    root, _ = setup
    monkeypatch.setattr(control, 'service_state', lambda: {'state': 'inactive', 'pid': 0})
    def run(root, name, **kwargs):
        if name == 'start_cloud_schedule':
            raise RuntimeError('start failed')
    monkeypatch.setattr(control, 'run_script', run)
    with pytest.raises(RuntimeError):
        control.operate(root, 'start', run_now=True)
    assert not list(requests.directory(root).glob('*.json'))
    assert json.loads(next(requests.directory(root).glob('*.receipt')).read_text())['status'] == 'start_failed'


def test_competing_control_operation_is_rejected(tmp_path):
    # Real local file lock; no process/service mutation.
    with control.operation_lock(tmp_path), pytest.raises(RuntimeError, match='another_control'), control.operation_lock(tmp_path):
        pytest.fail('second owner')


def test_service_scripts_use_the_active_python_not_a_hardcoded_venv(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(control.os, 'geteuid', lambda: 1000)
    monkeypatch.setattr(control.subprocess, 'run', lambda command, **kw: calls.append(command))
    control.run_script(tmp_path, 'pause_cloud_workers', privileged=True)
    assert calls[0][:2] == ['sudo', sys.executable]


@pytest.mark.parametrize('status', ['completed', 'completed_with_errors', 'skipped'])
def test_run_now_request_is_consumed_once_and_does_not_claim_full_completion(tmp_path, monkeypatch, status):
    settings = Settings(_env_file=None)
    request = requests.enqueue(tmp_path, settings, now=NOW)
    calls = []
    monkeypatch.setattr('progcons.scheduler._scheduled_cycle', lambda *a, **kw: calls.append(kw) or {'status': status, 'cycle_id': 5})
    result = requests.consume(settings, object(), root=tmp_path, now=NOW)
    assert result['status'] == ('manager_finished' if status.startswith('completed') else 'skipped')
    assert not result['all_analysis_complete']
    assert result['id'] == request['id'] and len(calls) == 1
    assert calls[0]['expected_window'].hour == 9
    assert requests.consume(settings, object(), root=tmp_path, now=NOW)['status'] == 'idle'
    assert len(calls) == 1


def test_expired_request_does_not_start_a_later_cycle(tmp_path, monkeypatch):
    settings = Settings(_env_file=None)
    requests.enqueue(tmp_path, settings, now=NOW)
    monkeypatch.setattr('progcons.scheduler._scheduled_cycle', lambda *a, **kw: pytest.fail('expired'))
    result = requests.consume(settings, object(), root=tmp_path, now=NOW+timedelta(minutes=6))
    assert result['status'] == 'expired'


def test_unknown_execution_failure_is_recorded_without_automatic_replay(tmp_path, monkeypatch):
    settings = Settings(_env_file=None)
    requests.enqueue(tmp_path, settings, now=NOW)
    calls = []
    def fail(*a, **kw):
        calls.append(1)
        raise RuntimeError('sensitive exception text must not be written')
    monkeypatch.setattr('progcons.scheduler._scheduled_cycle', fail)
    assert requests.consume(settings, object(), root=tmp_path, now=NOW)['status'] == 'failed'
    assert requests.consume(settings, object(), root=tmp_path, now=NOW)['status'] == 'idle'
    assert calls == [1]
    assert 'sensitive' not in next(requests.directory(tmp_path).glob('*.receipt')).read_text()


def test_stop_cancels_only_local_unconsumed_control_requests(tmp_path):
    settings = Settings(_env_file=None)
    requests.enqueue(tmp_path, settings, now=NOW)
    retained = tmp_path / 'remote-result.json'
    retained.write_text('completed result')
    requests.cancel_pending(tmp_path)
    assert not list(requests.directory(tmp_path).glob('*.json'))
    assert retained.read_text() == 'completed result'
    assert json.loads(next(requests.directory(tmp_path).glob('*.receipt')).read_text())['status'] == 'cancelled_by_stop'


def test_expiration_is_rechecked_after_waiting_for_schedule_lock(monkeypatch):
    from progcons import scheduler
    from progcons.category_agents import CycleWindow
    settings = Settings(_env_file=None)
    now = datetime.now(UTC)
    window = CycleWindow.at(now, settings.feed_timezone, 6, fixed_briefing=True)
    monkeypatch.setattr(scheduler, '_schedule_lock', lambda *a, **kw: nullcontext(True))
    monkeypatch.setattr('progcons.category_agents.run_manager_cycle', lambda *a, **kw: pytest.fail('expired after lock'))
    assert scheduler._scheduled_cycle(settings, object(), expected_window=window.start,
        request_expires_at=now-timedelta(seconds=1))['status'] == 'expired'


@pytest.mark.parametrize('action', ['start', 'stop', 'restart'])
def test_cli_subcommands_use_shared_backend(tmp_path, monkeypatch, action):
    calls = []
    monkeypatch.setattr(control, 'operate', lambda root, verb, **kw: calls.append((verb, kw)) or {'status': 'ok'})
    args = [action, '--root', str(tmp_path), '--json']
    if action != 'stop':
        args.append('--run-now')
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert calls[0][0] == action
    assert calls[0][1]['run_now'] == (action != 'stop')
    assert json.loads(result.output)['status'] == 'ok'


def test_cli_status_selects_a_cycle_and_is_read_only(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(control, 'status', lambda root, **kw: calls.append(kw) or {'cycles': [], 'service': {'state': 'active', 'pid': 1}, 'workers': []})
    monkeypatch.setattr(control, 'operate', lambda *a, **kw: pytest.fail('read-only'))
    result = CliRunner().invoke(app, ['status', '--cycle', '4', '--json'])
    assert result.exit_code == 0, result.output
    assert calls == [{'cycle': 4}]


def test_top_level_cli_exposes_control_group():
    from progcons.cli import app as main_app
    result = CliRunner().invoke(main_app, ['control', '--help'])
    assert result.exit_code == 0, result.output
    for word in ('start', 'stop', 'restart', 'status', 'logs'):
        assert word in result.output


def test_standalone_wrappers_delegate_to_the_same_main(tmp_path, monkeypatch):
    import runpy
    calls = []
    monkeypatch.setattr(control, 'main', lambda argv=None: calls.append(argv) or 0)
    root = Path(__file__).resolve().parents[1]
    for action in ('start', 'stop', 'restart'):
        monkeypatch.setattr(sys, 'argv', [action+'.py', '--root', str(tmp_path)])
        with pytest.raises(SystemExit) as result:
            runpy.run_path(root/'deploy/scripts'/f'{action}.py', run_name='__main__')
        assert result.value.code == 0
    assert [call[0] for call in calls] == ['start', 'stop', 'restart']


def test_logs_do_not_start_workers(monkeypatch):
    calls = []
    monkeypatch.setattr(control.subprocess, 'run', lambda command, **kw: calls.append(command) or SimpleNamespace(returncode=0))
    assert control.logs(lines=50, follow=True) == 0
    assert calls == [['journalctl', '-u', control.SERVICE, '--no-pager', '--lines', '50', '--follow']]


def test_repeated_immediate_start_for_same_window_reuses_request_id(tmp_path):
    settings = Settings(_env_file=None)
    first = requests.enqueue(tmp_path, settings, now=NOW)
    second = requests.enqueue(tmp_path, settings, now=NOW+timedelta(seconds=10))
    assert first['id'] == second['id']
    assert len(list(requests.directory(tmp_path).glob('*.json'))) == 1


def test_child_diagnostics_do_not_corrupt_json_stdout(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(control.subprocess, 'run', lambda *a, **kw: SimpleNamespace(stdout='child output\n', stderr='child detail\n'))
    control.run_script(tmp_path, 'check_scheduler_exclusive')
    captured = capsys.readouterr()
    assert captured.out == '' and '[control]' in captured.err
    path = tmp_path/'logs/pipeline-control/last-operation.log'
    assert 'child output' in path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600


def test_apply_uses_the_current_virtual_environment_interpreter(tmp_path):
    path = Path(__file__).resolve().parents[1]/'deploy/scripts/apply_provider_v20.py'
    spec = importlib.util.spec_from_file_location('apply20', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name, command in module.plan(tmp_path, tmp_path):
        if name == 'stop_workers':
            assert command[:2] == ['sudo', sys.executable]
        if name in {'ensure_idle', 'install_files', 'migrate_context', 'compile', 'refresh_status'}:
            assert command[0] == sys.executable
