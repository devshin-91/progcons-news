"""Interrupted pre-analysis recovery: durable identity, checkpoints and truthful state."""
import json
import queue
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from progcons.category_agents import (
    CATEGORIES,
    CycleWindow,
    _run_category,
    run_manager_cycle,
)
from progcons.collection_resume import (
    capture_cycle_evidence,
    claim_collection_resume,
    enqueue_collection_resume,
    inspect_collection_resume,
)
from progcons.config import Settings
from progcons.control_requests import consume, directory, save
from progcons.cycle_timing import cycle_timing
from progcons.db import build_session_factory, session_scope
from progcons.dispatch_policy import DispatchPolicy, build_index
from progcons.llm_state import RouterState
from progcons.models import (
    AnalysisJob,
    CategoryAgentRun,
    FeedRelease,
    ManagerCycle,
    Topic,
)
from progcons.runtime_logs import RuntimeLog
from progcons.scheduler import maintenance_changed

NOW = datetime(2026,10,23,19,7,tzinfo=ZoneInfo('Asia/Seoul'))


def permit():
    sem = threading.Semaphore(1)
    return SimpleNamespace(acquire=lambda block=False: sem.acquire(blocking=block), release=sem.release)


def search_result():
    return {'issues': [],'errors': [],'unverified': [],'reason': 'saved_search'}


@pytest.fixture
def env(tmp_path):
    sources=tmp_path/'sources.yaml';sources.write_text('sources: []\n')
    settings=Settings(_env_file=None,database_url=f'sqlite:///{tmp_path/"app.db"}',
        sources_file=sources,llm_state_file=tmp_path/'state.db',manager_agent_log_dir=tmp_path/'logs',
        manager_cycle_hours=6,manager_fixed_briefing_schedule=True,
        analysis_dispatch_cutoff_enabled=True,secondary_analysis_gate_enabled=True,
        auto_import_comment_files=False,auto_collect_naver_comments=False,agent_web_search_enabled=False,
        openai_api_key=None)
    factory=build_session_factory(settings.database_url)
    window=CycleWindow.at(NOW,settings.feed_timezone,6,fixed_briefing=True)
    with session_scope(factory) as db:
        db.add(ManagerCycle(id=7,window_key=window.start.isoformat(),started_at=window.start,
            window_end=window.end,status='interrupted',phase='stopped',finished_at=window.start+timedelta(minutes=7),
            report_json=json.dumps({'search':search_result(),'errors':['historical stop'],
                'window':{k:getattr(window,k).isoformat() for k in ('start','end','source_start','main_scheduled_at')}})))
        db.flush()
        for category in CATEGORIES:
            db.add(CategoryAgentRun(cycle_id=7,category=category,status='interrupted',phase='stopped',
                report_json=json.dumps({'search':search_result(),'category':category,
                    'collection':[{'source_id':'saved','status':'success','inserted':1}],
                    'comments':{'errors':[],'inserted':0},'active_step':{'event':'naver_comments_progress'},'errors':[]})))
    yield tmp_path,settings,factory,window
    factory.kw['bind'].dispose()


def request(window,*,until=None,cid=7):
    return {'id':'request-seven','kind':'resume_collection','cycle_id':cid,'status':'queued',
        'window_key':window.start.isoformat(),'requested_at':NOW.isoformat(),
        'expires_at':(NOW+timedelta(minutes=5)).isoformat(),
        'work_until':(until or NOW+timedelta(minutes=30)).isoformat()}


def add_topic(db,window,tid=70):
    row=Topic(id=tid,snapshot_at=window.start.astimezone(UTC),category='politics',cluster_key=str(tid),
        label='saved issue',article_count=1,publisher_count=1,volume_score=1,growth_score=1,
        diversity_score=1,engagement_score=1,issue_score=1)
    db.add(row);db.flush();return row


def test_resume_claim_keeps_cycle_identity_start_and_original_grace(env):
    _,settings,factory,window=env
    with session_scope(factory) as db:
        cycle=db.get(ManagerCycle,7);started=cycle.started_at
        seed=claim_collection_resume(db,settings,cycle,request(window),now=NOW)
        assert cycle.id==7 and cycle.started_at==started and cycle.window_key==window.start.isoformat()
        assert cycle.status=='running' and cycle.finished_at is None
        assert seed['remaining_seconds']==1800 and seed['previous_report']['errors']==['historical stop']
    state=RouterState(settings);state.set('dispatch_policy_v21',build_index(settings,factory))
    policy=DispatchPolicy(settings,state,factory=factory)
    end=(NOW+timedelta(minutes=30)).timestamp()
    assert policy.decision({'cycle_id':7},now=end-.01)['allowed']
    assert not policy.decision({'cycle_id':7},now=end)['allowed']
    with session_scope(factory) as db:
        assert len(list(db.scalars(select(ManagerCycle))))==1
        assert not list(db.scalars(select(AnalysisJob)))


@pytest.mark.parametrize('status',['running','completed','completed_with_errors'])
def test_live_or_completed_cycles_cannot_be_reopened(env,status):
    _,settings,factory,window=env
    with session_scope(factory) as db:
        cycle=db.get(ManagerCycle,7);cycle.status=status
        with pytest.raises(ValueError,match='only_interrupted'):
            inspect_collection_resume(db,settings,cycle,request(window),now=NOW)


def test_old_window_and_expired_budget_rejected_without_state_change(env):
    _,settings,factory,window=env
    with session_scope(factory) as db:
        cycle=db.get(ManagerCycle,7);before=(cycle.status,cycle.started_at,cycle.report_json)
        with pytest.raises(ValueError,match='current_window'):
            inspect_collection_resume(db,settings,cycle,request(window),now=NOW+timedelta(hours=6))
        with pytest.raises(ValueError,match='budget_expired'):
            inspect_collection_resume(db,settings,cycle,request(window,until=NOW),now=NOW)
        assert (cycle.status,cycle.started_at,cycle.report_json)==before


def test_original_reserve_deadline_is_not_extended_by_resume_request(env):
    _,settings,factory,window=env
    with session_scope(factory) as db:
        seed=inspect_collection_resume(db,settings,db.get(ManagerCycle,7),
            request(window,until=NOW+timedelta(hours=4)),now=NOW)
        assert datetime.fromisoformat(seed['receipt']['work_until'])==window.end-timedelta(minutes=30)


@pytest.mark.parametrize('status',['queued','running','waiting_batch','ready','failed'])
def test_any_frozen_analysis_job_blocks_collection_replay_and_is_preserved(env,status):
    _,settings,factory,window=env
    with session_scope(factory) as db:
        add_topic(db,window)
        db.add(FeedRelease(id=70,snapshot_at=window.start,release_hash='release70',status='building'));db.flush()
        db.add(AnalysisJob(release_id=70,topic_id=70,input_hash='keep',article_set_hash='a',comment_set_hash='c',status=status));db.flush()
        with pytest.raises(ValueError,match='already_frozen'):
            inspect_collection_resume(db,settings,db.get(ManagerCycle,7),request(window),now=NOW)
        assert db.scalar(select(AnalysisJob.status))==status
        assert db.scalar(select(AnalysisJob.input_hash))=='keep'


def test_queue_reuses_live_request_and_does_not_extend_or_duplicate_it(env,monkeypatch):
    root,settings,factory,_=env
    monkeypatch.setattr('progcons.collection_resume.capture_cycle_evidence',lambda *a:'saved-evidence')
    first=enqueue_collection_resume(root,settings,7,30,factory=factory,now=NOW)
    second=enqueue_collection_resume(root,settings,7,60,factory=factory,now=NOW+timedelta(minutes=1))
    assert first==second
    assert len(list(directory(root).glob('*.json')))==1
    with session_scope(factory) as db:
        assert db.get(ManagerCycle,7).status=='interrupted'


def test_collection_request_is_consumed_once_with_exact_cycle_not_new_run_now(env,monkeypatch):
    root,settings,factory,window=env
    path=directory(root);path.mkdir(parents=True)
    value=request(window);save(path/'request-seven.json',value)
    calls=[]
    monkeypatch.setattr('progcons.scheduler._scheduled_cycle',lambda *a,**k:calls.append(k) or {'status':'completed','cycle_id':7})
    result=consume(settings,factory,root=root,now=NOW)
    assert result['status']=='manager_finished' and calls[0]['resume_collection']['cycle_id']==7
    assert not result['all_analysis_complete']
    assert consume(settings,factory,root=root,now=NOW)['status']=='idle' and len(calls)==1


def test_stale_collection_request_never_starts_a_later_window(env,monkeypatch):
    root,settings,factory,window=env
    path=directory(root);path.mkdir(parents=True);save(path/'request-seven.json',request(window))
    monkeypatch.setattr('progcons.scheduler._scheduled_cycle',lambda *a,**k:pytest.fail('expired request'))
    assert consume(settings,factory,root=root,now=NOW+timedelta(minutes=6))['status']=='expired'


def test_interrupted_zero_job_cycle_is_not_reported_as_success(env):
    _,settings,_,window=env
    cycle={'status':'interrupted','started_at':window.start,'finished_at':window.start+timedelta(minutes=7),
        'report':{},'agents':[{'status':'interrupted','pipeline':{'jobs':[]}}]}
    value=cycle_timing(settings,cycle,now=NOW)
    assert value['state']=='interrupted' and value['all_work_terminal']
    assert not value['all_analysis_complete']


def test_checkpointed_agent_skips_saved_search_collection_comments_and_topics(env,monkeypatch):
    _,settings,factory,window=env
    with session_scope(factory) as db:
        add_topic(db,window)
    for target in ['progcons.category_agents.search_issues','progcons.collection.collect_all',
                   'progcons.naver_comments.sync_naver_comments','progcons.topics.discover_topics']:
        monkeypatch.setattr(target,lambda *a,**k:pytest.fail('completed stage replayed'))
    mailbox=queue.Queue();resume=threading.Event();resume.set()
    semaphore=permit();lock=threading.Lock();owned=SimpleNamespace(value=False)
    _run_category(settings,7,'politics',window,[],mailbox,resume,semaphore,lock,owned,
        RuntimeLog(settings,'agent',category='politics',cycle_id=7),resume_collection=True)
    with session_scope(factory) as db:
        row=db.scalar(select(CategoryAgentRun).where(CategoryAgentRun.category=='politics'))
        assert json.loads(row.report_json).get('topic_ids')==[70], json.loads(row.report_json)
        assert row.status in {'completed','completed_with_errors'}
        assert len(list(db.scalars(select(Topic))))==1


def test_incomplete_comment_stage_uses_ttl_resume_without_refreshing_all_articles(env,monkeypatch):
    _,settings,factory,window=env
    with session_scope(factory) as db:
        add_topic(db,window)
        row=db.scalar(select(CategoryAgentRun).where(CategoryAgentRun.category=='politics'))
        report=json.loads(row.report_json);report.pop('comments');row.report_json=json.dumps(report)
    calls=[]
    monkeypatch.setattr('progcons.naver_comments.sync_naver_comments',lambda *a,**kw:calls.append(kw) or {'errors':[]})
    resume=threading.Event();resume.set()
    _run_category(settings,7,'politics',window,[],queue.Queue(),resume,permit(),
        threading.Lock(),SimpleNamespace(value=False),RuntimeLog(settings,'agent',category='politics',cycle_id=7),
        resume_collection=True)
    with session_scope(factory) as db:
        detail=db.scalar(select(CategoryAgentRun.report_json).where(CategoryAgentRun.category=='politics'))
    assert len(calls)==1 and calls[0]['refresh_existing'] is False, detail


def test_evidence_captures_interruption_range_and_redacts_credentials(env,monkeypatch):
    root,settings,factory,_window=env
    settings.openrouter_api_key='sensitive-secret'
    calls=[]
    def run(command,**kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0,stdout='sensitive-secret stopped',stderr='')
    monkeypatch.setattr('progcons.collection_resume.subprocess.run',run)
    target=capture_cycle_evidence(root,settings,factory,7)
    assert '--utc' in calls[0] and '--since' in calls[0] and '--until' in calls[0]
    assert 'sensitive-secret' not in (Path(target)/'journal.json').read_text()
    before=json.loads((Path(target)/'cycle-before.json').read_text())
    assert before['status']=='interrupted' and len(before['agents'])==7
    assert Path(target+'.zip').is_file()
    assert Path(target+'.zip').stat().st_mode & 0o077 == 0
    with session_scope(factory) as db:
        assert db.get(ManagerCycle,7).status=='interrupted'


def test_idle_maintenance_is_distinct_from_real_progress():
    assert not maintenance_changed({'submitted':0,'completed':0,'failed':0,'errors':[],
        'resume_status':'processed','resumed':[],'admin_snapshot':{'status':'saved'}})
    assert maintenance_changed({'completed':1})
    assert maintenance_changed({'paid_backup':{'completed':1}})
    assert maintenance_changed({'resumed':[{'ready':[1]}]})
    assert maintenance_changed({'errors':[{'type':'TimeoutError'}]})


@pytest.mark.process_integration
def test_resume_manager_reuses_same_cycle_id_and_saved_search_with_real_spawn(env,monkeypatch):
    _,settings,factory,window=env
    settings.analysis_dispatch_cutoff_enabled=False
    monkeypatch.setattr('progcons.category_agents.search_issues',lambda *a,**kw:pytest.fail('saved Manager search replay'))
    result=run_manager_cycle(settings,factory,now=NOW,resume_collection=request(window))
    assert result['cycle_id']==7 and result['status'] in {'completed','completed_with_errors'}
    with session_scope(factory) as db:
        assert len(list(db.scalars(select(ManagerCycle))))==1
        assert db.get(ManagerCycle,7).started_at==window.start.astimezone(UTC)
        rows=list(db.scalars(select(CategoryAgentRun)))
        assert len(rows)==7 and all(row.status in {'completed','completed_with_errors'} for row in rows)
        report=json.loads(db.get(ManagerCycle,7).report_json)
        assert report['historical_errors']==['historical stop']
        assert report['recovery_history'][0]['request_id']=='request-seven'


@pytest.mark.parametrize('minutes',[0,61])
def test_invalid_resume_duration_creates_no_request(env,minutes):
    root,settings,factory,_=env
    with pytest.raises(ValueError,match='resume_minutes'):
        enqueue_collection_resume(root,settings,7,minutes,factory=factory,now=NOW)
    assert not list(directory(root).glob('*.json'))


def test_rejected_collection_request_records_safe_actionable_reason(env,monkeypatch):
    root,settings,factory,window=env
    path=directory(root);path.mkdir(parents=True);save(path/'request-seven.json',request(window))
    def fail(*a,**kw):
        raise ValueError('analysis_inputs_already_frozen_use_analysis_resume')
    monkeypatch.setattr('progcons.scheduler._scheduled_cycle',fail)
    events=[]
    result=consume(settings,factory,root=root,now=NOW,progress=events.append)
    assert result['status']=='failed'
    assert result['reason']=='analysis_inputs_already_frozen_use_analysis_resume'
    assert any('analysis_inputs_already_frozen' in e['message'] for e in events)
    assert not list(path.glob('*.json'))
