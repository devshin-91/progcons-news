from routing_test_support import historical_batch, fallbacks
from routing_test_support import experiment
"""Real durable queues + fake providers: deadlines, priority, preservation and admission."""
import importlib.util
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from progcons.analysis_admission import admission_reason, article_evidence, category_cap
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.dispatch_policy import (
    DispatchDeferred,
    DispatchPolicy,
    build_index,
    grant_resume,
)
from progcons.free_llm_router import FreeFirstRouter
from progcons.llm_batch import LunaBatchWorker, resume_waiting_releases
from progcons.llm_state import RouterState, request_context
from progcons.models import (
    AnalysisJob,
    Article,
    CategoryAgentRun,
    FeedRelease,
    ManagerCycle,
    Topic,
    TopicArticle,
)
from progcons.paid_llm_backup import PaidBackupWorker
from progcons.publishing import (
    NoPublishableTopics,
    claim_next_job,
    enqueue_latest_release,
    run_release_jobs,
)
from sqlalchemy import select
from test_free_llm_router import Answer, FakeBatchClient, options, response


@pytest.fixture
def setup(tmp_path):
    settings = Settings(_env_file=None, database_url=f'sqlite:///{tmp_path / "app.db"}',
        openai_api_key='test', llm_routing_mode='free_first_batch',
        llm_state_file=tmp_path/'state.db', manager_agent_log_dir=tmp_path/'logs',
        analysis_dispatch_cutoff_enabled=True, secondary_analysis_gate_enabled=True,
        min_comments_per_article=0, decision_ledger_enabled=False)
    experiment(settings)
    factory = build_session_factory(settings.database_url)
    now = datetime.now(UTC)
    with session_scope(factory) as db:
        for cid, offset in [(5, 400), (6, 20)]:
            start = now - timedelta(minutes=offset)
            db.add(ManagerCycle(id=cid, window_key=str(cid), started_at=start,
                window_end=start+timedelta(hours=6), status='completed', finished_at=start+timedelta(minutes=10)))
        db.flush()
        for rid, cid, category in [(50,5,'politics'),(60,6,'politics'),(61,6,'culture')]:
            db.add(FeedRelease(id=rid, snapshot_at=now, release_hash=str(rid), status='building'))
            db.add(CategoryAgentRun(cycle_id=cid, category=category, report_json=json.dumps({'release_id':rid})))
    state = RouterState(settings)
    state.set('dispatch_policy_v21', build_index(settings, factory))
    yield settings, factory, state
    factory.kw['bind'].dispose()


def queued(state, key, cid, category='politics', status='queued'):
    with request_context(cycle_id=cid, category=category):
        state.remember(key, {**options(), 'model':'gpt-6-luna'})
        state.enqueue(key, {**options(), 'model':'gpt-6-luna'})
    if status == 'backup_queued':
        state.backup(key, 'server_error')


def topic(db, tid, category='culture', *, score=1):
    row = Topic(id=tid, snapshot_at=datetime.now(UTC), category=category, cluster_key=str(tid),
        label=f'issue {tid}', article_count=99, publisher_count=99, volume_score=1,
        growth_score=1, diversity_score=1, engagement_score=1, issue_score=score)
    db.add(row)
    db.flush()
    return row


def article(db, tid, i, *, publisher=None, title=None, content_hash=None):
    row = Article(source_id='test', source_kind='test', publisher=publisher or f'publisher{i%3}',
        category='culture', title=title or f'distinct report {i}', url=f'https://example.com/{tid}/{i}',
        canonical_url=f'https://example.com/{tid}/{i}', content_hash=content_hash or f'{tid}-hash-{i}',
        published_at=datetime.now(UTC))
    db.add(row)
    db.flush()
    db.add(TopicArticle(topic_id=tid, article_id=row.id))


def test_deadline_blocks_at_boundary_without_resetting_after_restart(setup):
    settings, factory, state = setup
    policy = DispatchPolicy(settings,state,factory=factory)
    until = policy.decision({'cycle_id':6})['until']
    assert policy.decision({'cycle_id':6},now=until-.001)['allowed']
    assert not policy.decision({'cycle_id':6},now=until)['allowed']
    assert not DispatchPolicy(settings,state,factory=factory).decision({'cycle_id':5})['allowed']


def test_old_queued_rows_are_held_while_current_rows_route_to_direct(setup):
    settings, _, state = setup
    queued(state, 'expired', 5)
    queued(state, 'secondary', 6, 'culture')
    queued(state, 'main', 6)
    before = state.request('expired')
    fake = FakeBatchClient()
    report = LunaBatchWorker(settings, client=fake).pump(include_paid_backup=False)
    assert report['submitted'] == 0 and fake.creates == [] and fake.uploads == []
    assert state.request('expired') == before
    assert state.request('main')['status'] == 'backup_queued'
    assert state.request('secondary')['status'] == 'backup_queued'


def test_paid_worker_never_preflights_or_calls_expired_request(setup):
    settings, _, state = setup
    settings.anthropic_api_key = 'test'
    queued(state,'expired',5,status='backup_queued')
    before = state.request('expired')
    client = httpx.Client(transport=httpx.MockTransport(lambda r: pytest.fail('no external call after grace')))
    worker = PaidBackupWorker(settings,http=client)
    assert worker.pump()['completed']==0
    assert worker._reserve('expired','anthropic','test') is None
    assert state.request('expired') == before
    with state.db() as db:
        assert db.execute('SELECT COUNT(*) FROM llm_paid_attempts').fetchone()[0]==0


def test_harvesting_after_grace_preserves_result_and_does_not_resubmit(setup):
    settings, _, state = setup
    queued(state,'remote',6)
    fake = FakeBatchClient()
    worker = LunaBatchWorker(settings,client=fake)
    assert historical_batch(worker)==1
    index=state.get('dispatch_policy_v21');index['cycles']['6']['until']=time.time()-1
    state.set('dispatch_policy_v21',index)
    with state.db() as db:
        db.execute('UPDATE llm_batches SET updated=0')
    fake.batch.status='completed';fake.batch.output_file_id='out'
    fake.body=[{'custom_id':'remote','response':{'status_code':200,'body':response('saved')}}]
    assert worker.pump(include_paid_backup=False)['completed']==1
    saved=state.request('remote')['result']
    worker.pump(include_paid_backup=False)
    assert state.request('remote')['result']==saved
    assert len(fake.creates)==1


def test_free_completed_result_reused_after_grace_without_any_provider_call(setup,monkeypatch):
    settings, _, state=setup
    router=FreeFirstRouter(settings)
    calls=[]
    monkeypatch.setattr(router,'catalog',lambda p: ['free'] if p=='openrouter' else [])
    monkeypatch.setattr(router.state,'reserve',lambda *a: True)
    monkeypatch.setattr(router,'_call',lambda *a: calls.append(a) or response())
    with request_context(cycle_id=6,category='politics'):
        assert router.request(schema=Answer,options=options(),deadline=time.monotonic()+20).value=='ok'
        index=state.get('dispatch_policy_v21');index['cycles']['6']['until']=time.time()-1
        state.set('dispatch_policy_v21',index)
        assert router.request(schema=Answer,options=options(),deadline=time.monotonic()+20).value=='ok'
    assert len(calls)==1
    router.close()


def test_new_free_request_after_grace_is_not_claimed_or_sent(setup,monkeypatch):
    settings, _, state=setup
    router=FreeFirstRouter(settings)
    monkeypatch.setattr(router,'catalog',lambda *a: pytest.fail('catalog must not run'))
    with request_context(cycle_id=5,category='politics'),pytest.raises(DispatchDeferred):
        router.request(schema=Answer,options=options(),deadline=time.monotonic()+20)
    with state.db() as db:
        assert db.execute('SELECT COUNT(*) FROM llm_requests').fetchone()[0]==0
    router.close()


def test_expiry_during_catalog_does_not_send_free_request(setup,monkeypatch):
    settings, _, _state=setup
    router=FreeFirstRouter(settings)
    def catalog(p):
        # The cached policy object still checks the actual deadline on every call.
        return ['free'] if p=='openrouter' else []
    monkeypatch.setattr(router,'catalog',catalog)
    monkeypatch.setattr(router.state,'reserve',lambda *a: True)
    original=DispatchPolicy.decision
    count=[]
    def decision(self,context,**kwargs):
        count.append(context)
        if len(count)>1:
            return {'allowed':False,'reason':'cycle_grace_expired'}
        return original(self,context,**kwargs)
    monkeypatch.setattr(DispatchPolicy,'decision',decision)
    monkeypatch.setattr(router,'_call',lambda *a: pytest.fail('must not dispatch'))
    from progcons.llm_state import FreeBudgetDeferred
    with request_context(cycle_id=6),pytest.raises(FreeBudgetDeferred):
        router.request(schema=Answer,options=options(),deadline=time.monotonic()+20)
    router.close()


def test_missing_cycle_or_unavailable_policy_fails_closed(setup,monkeypatch):
    settings,factory,state=setup
    policy=DispatchPolicy(settings,state,factory=factory)
    assert policy.decision({'cycle_id':404})['reason']=='cycle_owner_unresolved'
    monkeypatch.setattr(policy,'_index',lambda **kw: (_ for _ in ()).throw(RuntimeError('offline')))
    assert policy.decision({'cycle_id':6})['reason']=='dispatch_policy_unavailable'
    queued(state,'legacy',6)
    with state.db() as db:
        db.execute("DELETE FROM llm_request_meta WHERE key='legacy'")
    assert DispatchPolicy(settings,state,factory=factory).for_key('legacy')['reason']=='cycle_owner_unresolved'


def test_resume_grant_is_scoped_bounded_and_never_rekeys_queue(setup):
    settings,factory,state=setup
    queued(state,'old',5)
    original=state.request('old')
    grant=grant_resume(settings,5,10,factory=factory)
    policy=DispatchPolicy(settings,state,factory=factory)
    assert policy.for_key('old')['allowed']
    assert not policy.decision({'cycle_id':5},now=grant['until'])['allowed']
    assert state.request('old')==original
    assert not grant['scheduler_started']
    with pytest.raises(ValueError):
        grant_resume(settings,5,61,factory=factory)


def test_real_index_uses_recorded_budget_and_links_release_and_topic(setup):
    settings,factory,state=setup
    with session_scope(factory) as db:
        cycle=db.get(ManagerCycle,6)
        cycle.report_json=json.dumps({'execution':{'timing_policy':{'work_budget_seconds':60,'reserve_seconds':1800}}})
        topic(db,600,'politics')
        db.add(AnalysisJob(release_id=60,topic_id=600,input_hash='x',article_set_hash='a',comment_set_hash='c'))
    state.set('dispatch_policy_v21',build_index(settings,factory))
    policy=DispatchPolicy(settings,state,factory=factory)
    assert policy.context({'release_id':60})['cycle_id']==6
    assert policy.context({'topic_id':600})['category']=='politics'
    assert policy.decision({'release_id':60})['reason']=='cycle_grace_expired'


def test_article_gate_counts_rows_not_inflated_topic_counts_and_deduplicates(setup):
    settings,factory,_=setup
    with session_scope(factory) as db:
        t=topic(db,610)
        for i in range(5):
            article(db,610,i,title='identical syndicated headline')
        assert article_evidence(db,610)==(1,1)
        assert admission_reason(db,settings,t)
        t.category='politics'
        assert admission_reason(db,settings,t) is None
        assert category_cap(settings,'culture')==2
        assert category_cap(settings,'politics')==settings.published_topics_per_category


def test_five_distinct_articles_and_three_publishers_pass_before_inference(setup):
    settings,factory,_=setup
    with session_scope(factory) as db:
        t=topic(db,611)
        for i in range(5):
            article(db,611,i)
        assert admission_reason(db,settings,t) is None


def test_existing_secondary_jobs_are_ranked_and_completed_jobs_remain_untouched(setup):
    settings,factory,state=setup
    with session_scope(factory) as db:
        for tid,score,status in [(611,1,'queued'),(612,2,'queued'),(613,3,'queued')]:
            topic(db,tid,score=score)
            for i in range(5):
                article(db,tid,i)
            db.add(AnalysisJob(release_id=61,topic_id=tid,input_hash=str(tid),article_set_hash='a',comment_set_hash='c',status=status))
    index=build_index(settings,factory)
    assert index['held_topics']=={'611':'secondary_cycle_cap'}
    state.set('dispatch_policy_v21',index)
    assert claim_next_job(factory,61,'test',blocked_topic_ids=[611]).topic_id==612
    with session_scope(factory) as db:
        assert db.scalar(select(AnalysisJob).where(AnalysisJob.topic_id==611)).status=='queued'


def test_new_admission_rejects_before_workflow_and_leaves_candidates_available(setup,monkeypatch):
    settings,factory,_=setup
    with session_scope(factory) as db:
        topic(db,614)
        article(db,614,0)
    with pytest.raises(NoPublishableTopics):
        enqueue_latest_release(factory,settings,topic_ids=[614])
    with session_scope(factory) as db:
        assert db.get(Topic,614) is not None
        assert not list(db.scalars(select(AnalysisJob).where(AnalysisJob.topic_id==614)))


def test_expired_release_does_not_claim_or_call_workflow(setup,monkeypatch):
    settings,factory,_=setup
    with session_scope(factory) as db:
        topic(db,500,'politics')
        db.add(AnalysisJob(release_id=50,topic_id=500,input_hash='x',article_set_hash='a',comment_set_hash='c'))
    monkeypatch.setattr('progcons.publishing.OpenAIResponsesGPT',lambda *a,**k: SimpleNamespace())
    class Workflow:
        def __init__(self,*a,**kw):
            self.gpt=SimpleNamespace()
        def analyze_topic_with_record(self,*a,**kw):
            pytest.fail('expired release must not be analyzed')
    monkeypatch.setattr('progcons.publishing.OpinionAnalysisWorkflow',Workflow)
    result=run_release_jobs(factory,settings,50,generate_overviews=False)
    assert result['job_status_counts']=={'queued':1}
    with session_scope(factory) as db:
        job=db.scalar(select(AnalysisJob).where(AnalysisJob.release_id==50))
        assert job.attempts==0 and job.worker_id is None


def test_expired_waiting_batch_is_not_requeued_on_recovery(setup):
    settings,factory,state=setup
    queued(state,'done',5)
    state.result('done',response())
    with session_scope(factory) as db:
        topic(db,501,'politics')
        db.add(AnalysisJob(release_id=50,topic_id=501,input_hash='x',article_set_hash='a',comment_set_hash='c',status='waiting_batch',error='batch_pending:done'))
    assert resume_waiting_releases(settings,factory)==[]
    with session_scope(factory) as db:
        assert db.scalar(select(AnalysisJob.status).where(AnalysisJob.topic_id==501))=='waiting_batch'
    assert state.request('done')['status']=='completed'


def test_configure_policy_is_private_idempotent_and_preserves_other_keys(tmp_path):
    p=Path(__file__).resolve().parents[1]/'deploy/scripts/configure_dispatch_policy.py'
    spec=importlib.util.spec_from_file_location('configure_v21',p);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    env=tmp_path/'.env.worker';env.write_text('KEEP=unchanged\n');env.chmod(0o600)
    assert m.configure(tmp_path)['mode']=='plan' and env.read_text()=='KEEP=unchanged\n'
    assert m.configure(tmp_path,apply=True)['changed']
    saved=env.read_bytes()
    assert not m.configure(tmp_path,apply=True)['changed']
    assert env.read_bytes()==saved and 'KEEP=unchanged' in env.read_text()
    assert env.stat().st_mode&0o077==0


def test_idle_control_poll_is_quiet_but_errors_and_real_cycles_remain_visible(setup,monkeypatch):
    from apscheduler.events import (
        EVENT_JOB_ERROR,
        EVENT_JOB_EXECUTED,
        EVENT_JOB_SUBMITTED,
    )
    from progcons.scheduler import run_scheduler
    settings,_,_=setup
    class Scheduler:
        def __init__(self,**kw):
            pass
        def add_job(self,*a,**kw):
            pass
        def add_listener(self,listener,*a):
            self.listener=listener
        def start(self):
            for code in (EVENT_JOB_SUBMITTED,EVENT_JOB_EXECUTED):
                self.listener(SimpleNamespace(job_id='pipeline-control',code=code,
                    scheduled_run_times=[datetime.now(UTC)]))
            self.listener(SimpleNamespace(job_id='pipeline-control',code=EVENT_JOB_ERROR))
            self.listener(SimpleNamespace(job_id='news-cycle',code=EVENT_JOB_EXECUTED))
    monkeypatch.setattr('progcons.scheduler.BlockingScheduler',Scheduler)
    events=[]
    run_scheduler(settings,status=events.append)
    control=[e for e in events if e.get('job')=='현재 회차 즉시 실행 요청']
    assert len(control)==1 and control[0]['failed']
    assert any(e.get('job')=='수집·이슈 탐지·분석·게시' and e['event']=='schedule_job_end' for e in events)


def test_new_routing_never_enters_retired_upload_path(setup):
    settings, _, state = setup
    queued(state, 'current-direct', 6)
    fake = FakeBatchClient()
    fake.files.create = lambda **kwargs: pytest.fail('new work must never upload a Batch file')
    report = LunaBatchWorker(settings, client=fake).pump(include_paid_backup=False)
    assert report['submitted'] == 0 and fake.creates == []
    assert state.request('current-direct')['status'] == 'backup_queued'


def test_paid_backup_prioritizes_main_and_completed_receipt_survives_repeat(setup):
    from test_paid_llm_backup import claude, transport
    settings,_,state=setup
    fallbacks(settings)
    settings.anthropic_api_key='test'
    settings.llm_paid_backup_jobs_per_tick=1
    queued(state,'side',6,'culture',status='backup_queued')
    queued(state,'main',6,'politics',status='backup_queued')
    seen=[]
    worker=PaidBackupWorker(settings,http=transport(lambda r: httpx.Response(200,json=claude('main')),seen))
    assert worker.pump()['completed']==1
    assert state.request('side')['status']=='backup_queued'
    result=state.request('main')['result']
    index=state.get('dispatch_policy_v21');index['cycles']['6']['until']=time.time()-1
    state.set('dispatch_policy_v21',index)
    assert worker.pump()['completed']==0
    assert state.request('main')['result']==result
    assert len([r for r in seen if r.method=='POST'])==1


def test_old_release_cannot_borrow_a_new_runtime_cycle_budget(setup):
    settings, factory, state = setup
    policy = DispatchPolicy(settings, state, factory=factory)
    decision = policy.decision({'release_id': 50, 'cycle_id': 6, 'category': 'culture'})
    assert decision['cycle_id'] == 5
    assert decision['reason'] == 'cycle_grace_expired'
    assert policy.context({'release_id': 50, 'cycle_id': 6})['category'] == 'politics'
