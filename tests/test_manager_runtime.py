import json
import os
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from typer.testing import CliRunner

from progcons import manager_runtime
from progcons.admin import admin_router
from progcons.category_agents import CATEGORIES, CycleWindow, _main_snapshot, manager_dashboard
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.models import (
    AnalysisJob,
    CategoryAgentRun,
    FeedRelease,
    ManagerCycle,
    Topic,
    TopicAnalysisArtifact,
    TopicPublication,
)
from progcons.reader_briefing_service import generate_day_overviews
from progcons.runtime_logs import runtime_logging
from progcons.ui_support import demo_payload


def test_restart_same_window_reconciles_dead_manager_before_duplicate_skip(tmp_path, monkeypatch):
    from progcons.api_limits import _alive
    from progcons.category_agents import run_manager_cycle

    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'restart.db'}",
        rights_profile="research", redis_url=None, manager_agent_log_dir=tmp_path / 'logs')
    factory = build_session_factory(settings.database_url)
    now = datetime.now(UTC)
    window = CycleWindow.at(now, settings.feed_timezone, settings.manager_cycle_hours,
                           fixed_briefing=settings.manager_fixed_briefing_schedule and settings.manager_cycle_hours == 6)
    monkeypatch.setattr("progcons.api_limits._alive", lambda pid: False if pid == 999999 else _alive(pid))
    with session_scope(factory) as session:
        cycle = ManagerCycle(window_key=window.start.isoformat(), window_end=window.end,
            report_json=json.dumps({"runtime": {"manager_pid": 999999}}))
        session.add(cycle)
        session.flush()
        cycle_id = cycle.id
        session.add(CategoryAgentRun(cycle_id=cycle_id, category="politics", status="running", phase="analysis"))
    result = run_manager_cycle(settings, factory, now=now)
    assert result["status"] == "skipped" and result["cycle_id"] == cycle_id
    with session_scope(factory) as session:
        assert session.get(ManagerCycle, cycle_id).status == "interrupted"
        agent = session.scalar(select(CategoryAgentRun))
        assert (agent.status, agent.phase) == ("interrupted", "stopped")
        assert agent.finished_at is not None and agent.updated_at == agent.finished_at


def _setup(tmp_path, monkeypatch):
    settings = Settings(_env_file=None,database_url=f"sqlite:///{tmp_path / 'stop.db'}",rights_profile="research",
                        redis_url=None,manager_agent_log_dir=tmp_path / 'logs',admin_password='synthetic-password')
    factory = build_session_factory(settings.database_url)
    monkeypatch.setattr(manager_runtime,'_alive',lambda pid:pid == 2121)
    now = datetime.now(UTC)
    with session_scope(factory) as session:
        cycle = ManagerCycle(window_key='stopped-window',window_end=now+timedelta(hours=1),
            report_json=json.dumps({'runtime':{'manager_pid':9090}}))
        other = ManagerCycle(window_key='other-window',window_end=now+timedelta(hours=1),
            report_json=json.dumps({'runtime':{'manager_pid':2121}}))
        session.add_all([cycle,other]);session.flush()
        for c in reversed(CATEGORIES):
            session.add(CategoryAgentRun(cycle_id=cycle.id,category=c,
                status='completed' if c == 'culture' else 'running' if c == 'politics' else 'waiting'))
        session.add(CategoryAgentRun(cycle_id=other.id,category='politics',status='running'))
        ids=(cycle.id,other.id)
    return settings,factory,ids


def test_stop_preserves_ready_posts_marks_pending_jobs_and_does_not_touch_other_owner(tmp_path,monkeypatch):
    settings,factory,(cycle_id,other_id)=_setup(tmp_path,monkeypatch)
    with session_scope(factory) as session:
        release=FeedRelease(snapshot_at=datetime.now(UTC),release_hash='stop-partial',expected_count=2)
        session.add(release);session.flush()
        for i,status in enumerate(('ready','running')):
            topic=Topic(snapshot_at=datetime.now(UTC),category='politics',cluster_key=f'stop-{i}',label='안전 조치 검증',
                keywords='안전',article_count=1,publisher_count=1,volume_score=.5,growth_score=.5,diversity_score=.5,engagement_score=.5,issue_score=.5)
            session.add(topic);session.flush()
            snapshot={k:v for k,v in demo_payload()[2][9001].items() if k not in {'model','status'}}
            snapshot['topic_id']=topic.id
            artifact=TopicAnalysisArtifact(topic_id=topic.id,input_hash=f'stop-artifact-{i}',bundle_json=json.dumps(snapshot),article_framings_json='[]')
            session.add(artifact);session.flush()
            session.add(AnalysisJob(release_id=release.id,topic_id=topic.id,input_hash=f'stop-input-{i}',
                article_set_hash=f'article-{i}',comment_set_hash=f'comment-{i}',status=status,
                worker_id=f'agent:{cycle_id}:politics',artifact_id=artifact.id if status=='ready' else None))
            if status=='ready':session.add(TopicPublication(release_id=release.id,topic_id=topic.id,artifact_id=artifact.id))
        agent=session.scalar(select(CategoryAgentRun).where(CategoryAgentRun.cycle_id==cycle_id,CategoryAgentRun.category=='politics'))
        agent.report_json=json.dumps({'release_id':release.id,'events':[{'event':'analysis'}]})
        release_id=release.id
    result=manager_runtime.interrupt_manager_cycles(factory,settings,9090)
    assert result['cycles']==[cycle_id]
    with session_scope(factory) as session:
        assert session.get(ManagerCycle,cycle_id).status=='interrupted'
        assert session.get(ManagerCycle,other_id).status=='running'
        rows={a.category:a for a in session.scalars(select(CategoryAgentRun).where(CategoryAgentRun.cycle_id==cycle_id))}
        assert rows['culture'].status=='completed'
        assert all(a.status=='interrupted' and a.finished_at is not None for c,a in rows.items() if c!='culture')
        assert set(session.scalars(select(AnalysisJob.status)))=={'ready','failed'}
        assert session.get(FeedRelease,release_id).status=='ready'
        assert session.get(FeedRelease,release_id).ready_count==1
        assert len(list(session.scalars(select(TopicPublication))))==1
    log=json.loads((tmp_path/'logs/agents/politics/cycle-1.log').read_text(encoding="utf-8").splitlines()[-1])
    assert log['actor']=='manager' and log['status']=='interrupted'
    from progcons.feed_service import home_payload
    with session_scope(factory) as session:
        home = home_payload(session,settings)
        assert home['all_categories']['politics']
        assert home['top_issues'] == []
        assert not any(e['top_issues'] for e in home['briefings'].values())


def test_live_manager_cannot_be_marked_stopped(tmp_path,monkeypatch):
    settings,factory,_=_setup(tmp_path,monkeypatch)
    with pytest.raises(ValueError,match='아직 실행 중'):
        manager_runtime.interrupt_manager_cycles(factory,settings,2121)


def test_heartbeat_is_authenticated_small_read_only_and_shows_dead_owner(tmp_path,monkeypatch):
    settings,factory,(cycle_id,_)=_setup(tmp_path,monkeypatch)
    app=FastAPI();app.include_router(admin_router(settings,factory))
    with TestClient(app) as client:
        assert client.get('/admin/heartbeat').status_code==401
        response=client.get('/admin/heartbeat',auth=('admin','synthetic-password'))
        assert response.status_code==200 and response.headers['cache-control']=='no-store'
        cycle=next(c for c in response.json()['cycles'] if c['cycle_id']==cycle_id)
        assert cycle['status']=='interrupted'
        assert all('report' not in a for a in cycle['agents']) and 'report' not in cycle
        assert next(a for a in cycle['agents'] if a['category']=='politics')['status']=='interrupted'
    with session_scope(factory) as session:
        assert session.get(ManagerCycle,cycle_id).status=='running'  # GET does not mutate history.
    cycle=next(c for c in manager_dashboard(factory)['cycles'] if c['cycle_id']==cycle_id)
    assert [a['category'] for a in cycle['agents']]==list(CATEGORIES)


def test_agent_cannot_edit_main_or_menu_briefing(tmp_path):
    settings=Settings(_env_file=None,manager_agent_log_dir=tmp_path)
    with runtime_logging(settings,'agent',category='politics',cycle_id=1):
        with pytest.raises(RuntimeError,match='Manager만'):
            generate_day_overviews(None,settings,None,datetime.now(UTC).date())
        with pytest.raises(RuntimeError,match='Manager만'):
            _main_snapshot(None,settings,CycleWindow.at(datetime.now(UTC),'Asia/Seoul'),{})


def test_runtime_info_cli_reports_effective_order_without_secrets(monkeypatch):
    from progcons import cli
    monkeypatch.setenv('OPENAI_API_KEY','sk-synthetic-private-key')
    monkeypatch.setenv('ADMIN_PASSWORD','synthetic-private-password')
    result=CliRunner().invoke(cli.app,['runtime-info'])
    assert result.exit_code==0,result.output
    data=json.loads(result.output)
    assert data['cycle_hours']==6 and data['max_parallel_agents']==2
    assert data['execution_groups']==[list(CATEGORIES)] and data['execution_mode']=='rolling_two'
    assert data['api_concurrency']==2 and data['api_rpm_budget']==60
    assert data['manager_pid']==os.getpid()
    assert 'sk-synthetic-private-key' not in result.output and 'synthetic-private-password' not in result.output
