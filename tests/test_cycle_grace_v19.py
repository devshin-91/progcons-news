import importlib.util
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from progcons.config import Settings
from progcons.cycle_timing import cycle_policy, cycle_timing, manager_budget

START = datetime(2026, 10, 22, 12, tzinfo=UTC)  # 21:00 KST


def settings(**kwargs):
    return Settings(_env_file=None, **kwargs)


def cycle(status='waiting_batch', *, errors=()):
    return {'cycle_id': 4, 'started_at': START, 'finished_at': START + timedelta(minutes=31),
            'status': 'completed', 'report': {'errors': list(errors)},
            'agents': [{'status': 'completed', 'pipeline': {'jobs': [
                {'topic_id': 1, 'status': status, 'finished_at': START + timedelta(hours=4) if status == 'ready' else None}]}}]}


def module(relative):
    path = Path(__file__).resolve().parents[1] / relative
    spec = importlib.util.spec_from_file_location(path.stem, path)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


def test_six_hour_policy_has_three_hour_target_and_two_and_half_hour_grace():
    p = cycle_policy(settings())
    assert (p['target_seconds'], p['grace_seconds'], p['work_budget_seconds']) == (10800, 9000, 19800)
    assert p['interval_seconds'] - p['work_budget_seconds'] == 1800
    assert not p['remote_requests_cancelled_on_cycle_expiry']


@pytest.mark.parametrize('hours,expected', [(2, 90), (3, 150), (6, 330)])
def test_budget_reserves_time_before_next_cycle_even_with_oversized_grace(hours, expected):
    s = settings(manager_cycle_hours=hours, manager_cycle_grace_minutes=360)
    assert cycle_policy(s)['work_budget_seconds'] == expected * 60


@pytest.mark.parametrize('late_minutes,expected', [(0, 330), (120, 210), (329, 1), (340, 0)])
def test_late_start_cannot_reset_full_budget_across_next_cycle(late_minutes, expected):
    p = manager_budget(settings(), START + timedelta(hours=6), now=START+timedelta(minutes=late_minutes))
    assert p['work_budget_seconds'] == expected * 60


@pytest.mark.parametrize('minutes,state', [(179, 'within_target'), (180, 'grace'), (240, 'grace'), (329, 'grace'), (330, 'carry_over')])
def test_manager_completion_does_not_stop_end_to_end_elapsed_or_pending_work(minutes, state):
    c = cycle()
    before = json.dumps(c, default=str)
    t = cycle_timing(settings(), c, now=START+timedelta(minutes=minutes))
    assert t['state'] == state and t['pending_analysis_jobs'] == 1
    assert t['manager_elapsed_seconds'] == 31*60
    assert t['wall_elapsed_seconds'] == minutes*60
    assert not t['all_work_terminal'] and t['completed_at'] is None
    assert json.dumps(c, default=str) == before  # No requeue/cancel/re-key side effects.


def test_terminal_elapsed_uses_last_analysis_finish_not_manager_finish_or_current_time():
    t = cycle_timing(settings(), cycle('ready'), now=START+timedelta(hours=10))
    assert t['state'] == 'completed' and t['wall_elapsed_seconds'] == 4*3600
    assert t['all_work_terminal']


def test_editorial_pending_keeps_timing_running_after_all_topics_ready():
    tasks = [{'status': 'waiting', 'updated': (START+timedelta(hours=4)).timestamp()}]
    t = cycle_timing(settings(), cycle('ready'), editorial=tasks, now=START+timedelta(hours=5))
    assert t['state'] == 'grace' and t['pending_editorial_tasks'] == 1
    assert not t['all_work_terminal']
    tasks[0].update(status='completed', updated=(START+timedelta(hours=5, minutes=10)).timestamp())
    t = cycle_timing(settings(), cycle('ready'), editorial=tasks, now=START+timedelta(hours=9))
    assert t['all_work_terminal'] and t['wall_elapsed_seconds'] == 310*60


def test_legacy_unlinked_batch_pending_is_not_reported_as_complete():
    t = cycle_timing(settings(), cycle('ready', errors=['BatchPending: 결과 대기']), now=START+timedelta(hours=4))
    assert t['legacy_editorial_waiting'] and not t['all_work_terminal']


def test_recorded_policy_is_not_reset_when_operator_changes_grace():
    c = cycle()
    c['report']['execution'] = {'timing_policy': cycle_policy(settings(manager_cycle_grace_minutes=60))}
    t = cycle_timing(settings(), c, now=START+timedelta(minutes=250))
    assert t['state'] == 'carry_over' and t['grace_until'] == (START+timedelta(hours=4)).isoformat()
    assert t['policy_source'] == 'recorded_at_start'


@pytest.mark.parametrize('value', [-1, 361])
def test_invalid_grace_rejected(value):
    with pytest.raises(ValidationError):
        settings(manager_cycle_grace_minutes=value)


def test_worker_configuration_backs_up_and_preserves_keys_and_is_idempotent(tmp_path):
    m = module('deploy/scripts/configure_cycle_grace.py')
    path = tmp_path / '.env.worker'
    original = b'# keep\nOPENAI_API_KEY=synthetic-secret\nexport CATEGORY_AGENT_TIMEOUT_MINUTES=165\nMANAGER_CYCLE_GRACE_MINUTES=0\n'
    path.write_bytes(original)
    path.chmod(0o600)
    assert m.update_worker(tmp_path)['mode'] == 'plan' and path.read_bytes() == original
    result = m.update_worker(tmp_path, apply=True)
    assert Path(result['backup']).read_bytes() == original
    assert Path(result['backup']).stat().st_mode & 0o777 == 0o600
    assert b'OPENAI_API_KEY=synthetic-secret' in path.read_bytes()
    assert path.read_text().count('CATEGORY_AGENT_TIMEOUT_MINUTES=') == 1
    assert path.stat().st_mode & 0o777 == 0o600
    loaded = Settings(_env_file=path)
    assert loaded.category_agent_timeout_minutes == 180 and loaded.manager_cycle_grace_minutes == 150
    assert not m.update_worker(tmp_path, apply=True)['changed']


def test_apply_configures_grace_before_recovery_and_restart(tmp_path):
    m = module('deploy/scripts/apply_provider_v19.py')
    steps = m.plan(tmp_path, tmp_path, restart=True, cycle=4, grace=120)
    names = [name for name, _ in steps]
    assert names.index('install_files') < names.index('configure_grace') < names.index('recover_cycle') < names.index('start_schedule')
    command = dict(steps)['configure_grace']
    assert command[command.index('--grace-minutes')+1] == '120'


@pytest.mark.process_integration
def test_real_manager_does_not_kill_workers_at_three_hour_target(tmp_path, monkeypatch):
    from test_category_agents import _slow_or_failed_worker

    import progcons.category_agents as agents
    from progcons.db import build_session_factory

    source = tmp_path / 'sources.yaml'
    source.write_text('sources: []\n')
    s = settings(database_url=f'sqlite:///{tmp_path / "grace.db"}', sources_file=source,
                 openai_api_key=None, agent_web_search_enabled=False, auto_collect_naver_comments=False,
                 auto_import_comment_files=False, category_collection_workers=0, category_agent_workers=2,
                 category_agent_execution_mode='parallel', manager_agent_log_dir=tmp_path/'logs')
    factory = build_session_factory(s.database_url)
    state = SimpleNamespace(terminal=set(), hanging=False, advanced=False, grace_checks=0)
    def progress(event):
        text = event.get('message', '')
        if event['event'] == 'agent_report' and text.endswith((' completed', ' failed')):
            state.terminal.add(text)
        if event['event'] == 'manager_progress' and '_test_hanging_worker_ready' in text:
            state.hanging = True
        state.advanced = state.hanging and len(state.terminal) == 6
    def monotonic():
        if not state.advanced:
            return time.monotonic()
        state.grace_checks += 1
        return time.monotonic() + (181 if state.grace_checks <= 10 else 331)*60
    monkeypatch.setattr(agents, '_category_process', _slow_or_failed_worker)
    monkeypatch.setattr(agents, 'time', SimpleNamespace(monotonic=monotonic, sleep=time.sleep))
    # Run at a logical cycle boundary, so this test is independent of wall clock.
    result = agents.run_manager_cycle(s, factory, now=START, progress=progress)
    assert state.grace_checks > 10
    details = result['report']['agent_results']['culture']['stop_detail']
    assert details['cycle_budget_seconds'] == 330*60
    assert details['cycle_elapsed_seconds'] >= 330*60


def test_legacy_record_without_start_time_has_no_invented_elapsed():
    assert cycle_timing(settings(), {"cycle_id": 4}) == {}


def test_admin_metadata_for_same_topic_stays_in_its_own_cycle_and_release(tmp_path, monkeypatch):
    from progcons.admin_status import admin_dashboard

    live = {'cycles': []}
    saved = {'version': 1, 'observed_at': datetime.now(UTC).isoformat(), 'llm': {}, 'cycles': []}
    for cid, release, stage in [(4, 18, 'current'), (3, 12, 'previous')]:
        c = cycle()
        c['cycle_id'] = cid
        c['agents'][0]['pipeline']['release_id'] = release
        live['cycles'].append(c)
        saved['cycles'].append({'cycle_id': cid, 'agents': [{'pipeline': {'release_id': release,
            'jobs': [{'topic_id': 1, 'llm_stages': {stage: {'submitted': 1}}}]}}]})
    path = tmp_path / 'status.json'
    path.write_text(json.dumps(saved))
    monkeypatch.setattr('progcons.category_agents.manager_dashboard', lambda *a, **k: live)
    result = admin_dashboard(settings(admin_pipeline_status_file=path), object())
    assert result['cycles'][0]['agents'][0]['pipeline']['jobs'][0]['llm_stages'] == {'current': {'submitted': 1}}
    assert result['cycles'][1]['agents'][0]['pipeline']['jobs'][0]['llm_stages'] == {'previous': {'submitted': 1}}
    assert not result['cycles'][0]['timing']['all_work_terminal']
