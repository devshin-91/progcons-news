import json
import re
import time
from collections import Counter
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from routing_test_support import experiment
from sqlalchemy import select
from test_opinion_service import FakeOpinionGPT

from progcons import analysis_schemas, llm_batch
from progcons.analysis_service import ArticleAnalysisWorkflow
from progcons.comment_schemas import CommentImportItem
from progcons.comments import import_comments
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.free_llm_router import FreeFirstRouter
from progcons.gpt_client import OpenAIResponsesGPT, StructuredResponseError
from progcons.llm_batch import LunaBatchWorker, resume_waiting_releases
from progcons.llm_state import BatchPending, RouterState
from progcons.models import (
    AnalysisJob,
    Article,
    ArticleAnalysisRecord,
    CategoryAgentRun,
    Comment,
    CommentAnalysisRecord,
    FeedRelease,
    ManagerCycle,
    Topic,
    TopicArticle,
)
from progcons.opinion_service import OpinionAnalysisWorkflow
from progcons.pipeline_status import pipeline_snapshot


@pytest.fixture
def environment(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, rights_profile='research', llm_routing_mode='free_first_batch',
        openai_api_key='test', llm_state_file=tmp_path/'state.db', manager_agent_log_dir=tmp_path/'logs',
        database_url=f'sqlite:///{tmp_path / "app.db"}', llm_paid_backup_enabled=False)
    # These tests cover stage dependencies; pacing has its own durable-state tests.
    monkeypatch.setattr(RouterState, 'reserve', lambda *args, **kwargs: True)
    factory = build_session_factory(settings.database_url)
    monkeypatch.setattr(FreeFirstRouter, 'catalog', lambda self, provider: [])
    monkeypatch.setattr(FreeFirstRouter, '_call', lambda *a: pytest.fail('no external inference in tests'))
    with session_scope(factory) as session:
        topic = Topic(category='international', cluster_key='test', label='정부 협상 제안', article_count=3,
            publisher_count=3, volume_score=1, growth_score=1, diversity_score=1, engagement_score=0, issue_score=1)
        session.add(topic)
        session.flush()
        ids = []
        for i in range(3):
            article = Article(source_id='demo', source_kind='rss', publisher=f'언론사 {i}',
                category='international', title=f'정부 협상 제안 {i}', summary='협상을 제안했다.',
                body='정부는 협상을 제안했다. 안보 대책도 검토한다.', url=f'https://example.com/{i}',
                canonical_url=f'https://example.com/{i}', content_hash=str(i)*64, published_at=datetime.now(UTC))
            session.add(article)
            session.flush()
            ids.append(article.id)
            session.add(TopicArticle(topic_id=topic.id, article_id=article.id))
        topic_id = topic.id
    return settings, factory, topic_id, ids


class BatchServer:
    """Run real submission/harvesting with a deterministic remote test double."""
    def __init__(self):
        self.uploads, self.groups, self.sent = {}, {}, []
        self.fake = FakeOpinionGPT()
        self.files = SimpleNamespace(create=self.upload, content=self.content)
        self.batches = SimpleNamespace(create=self.create, retrieve=self.retrieve)

    def upload(self, *, file, purpose):
        file_id = f'input-{len(self.uploads)}'
        self.uploads[file_id] = [json.loads(line) for line in file[1].decode().splitlines()]
        return SimpleNamespace(id=file_id)

    def create(self, *, input_file_id, endpoint, completion_window, metadata):
        batch_id = f'batch-{len(self.groups)}'
        rows = self.uploads[input_file_id]
        self.groups[batch_id] = rows
        self.sent.extend(rows)
        return SimpleNamespace(id=batch_id, status='in_progress')

    def retrieve(self, batch_id):
        rows = self.groups[batch_id]
        return SimpleNamespace(status='completed', output_file_id=batch_id, error_file_id=None,
            request_counts=SimpleNamespace(total=len(rows), completed=len(rows), failed=0))

    def content(self, batch_id):
        output = []
        for row in self.groups[batch_id]:
            body = row['body']
            schema = getattr(analysis_schemas, body['text']['format']['name'])
            result = self.fake.parse(model=body['model'], system_prompt=body['input'][0]['content'],
                user_input=body['input'][1]['content'], schema=schema)
            output.append({'custom_id': row['custom_id'], 'response': {'status_code': 200,
                'body': {'status': 'completed', 'output_text': result.model_dump_json()}}})
        return SimpleNamespace(text='\n'.join(json.dumps(row) for row in output))


def harvest(worker):
    """Run the current direct paid worker against deterministic schema fixtures."""
    from progcons.paid_llm_backup import PaidBackupWorker
    report = worker.pump(include_paid_backup=False)
    assert not report['errors']
    paid = PaidBackupWorker(worker.settings)
    def call(provider, model, options, timeout):
        assert provider == 'openai_direct'
        with worker.state.db() as db:
            key = db.execute("SELECT request_key FROM llm_paid_attempts WHERE status='running' ORDER BY started DESC LIMIT 1").fetchone()[0]
        worker.client.sent.append({'custom_id': key, 'body': options})
        schema = getattr(analysis_schemas, options['text']['format']['name'])
        result = worker.client.fake.parse(model=model, system_prompt=options['input'][0]['content'],
            user_input=options['input'][1]['content'], schema=schema)
        return {'status': 'completed', 'output_text': result.model_dump_json()}
    paid._call = call
    try:
        assert paid.pump()['failed'] == 0
    finally:
        paid.close()


def test_real_workflow_fans_out_each_independent_stage_and_reuses_every_response(environment):
    settings, factory, topic_id, article_ids = environment
    import_comments(factory, article_ids[0], [CommentImportItem(platform='demo', external_id=f'c{i}',
        body=f'협상과 안보에 대한 의견 {i}', like_count=i) for i in range(25)])
    gpt = OpenAIResponsesGPT('test', settings=settings)
    workflow = OpinionAnalysisWorkflow(settings, factory, gpt)
    server = BatchServer()
    worker = LunaBatchWorker(settings, client=server)
    waves = []
    for _ in range(7):
        try:
            result = workflow.analyze_topic_with_record(topic_id)
            break
        except BatchPending:
            with worker.state.db() as db:
                queued = list(db.execute("SELECT key,options FROM llm_requests WHERE status='queued'"))
            names = [json.loads(r['options'])['text']['format']['name'] for r in queued]
            waves.append(Counter(names))
            # Replaying before remote completion must not register extra requests.
            with pytest.raises(BatchPending):
                workflow.analyze_topic_with_record(topic_id)
            with worker.state.db() as db:
                assert len(list(db.execute("SELECT key FROM llm_requests WHERE status='queued'"))) == len(queued)
            harvest(worker)
    else:
        pytest.fail('pipeline did not finish within its six dependency stages')
    assert waves == [Counter(ArticleAnalysisOutput=3), Counter(TopicAnalysisOutput=1),
        Counter(VerificationOutput=1), Counter(ArticleFramingOutput=3),
        Counter(TopicFramingOutput=1), Counter(CommentBatchAnalysisOutput=3)]
    assert result.bundle.topic_id == topic_id
    assert server.groups == {} and server.uploads == {}
    assert len(server.sent) == len({row['custom_id'] for row in server.sent}) == 12
    with worker.state.db() as db:
        meta = [dict(r) for r in db.execute("SELECT * FROM llm_request_meta WHERE schema_name='ArticleAnalysisOutput'")]
    assert {json.loads(r['context'])['article_id'] for r in meta} == set(article_ids)
    assert worker.state.summary()['requests'] == {'completed': 12}
    # Completed analysis is reusable after the final topic is cached as well.
    assert workflow.analyze_topic_with_record(topic_id).record_id == result.record_id
    assert len(server.sent) == 12
    gpt.client.close()


def test_prefetch_keeps_an_existing_submitted_request_and_queues_its_siblings(environment):
    settings, factory, topic_id, ids = environment
    gpt = OpenAIResponsesGPT('test', settings=settings)
    workflow = ArticleAnalysisWorkflow(settings, factory, gpt)
    with session_scope(factory) as session:
        first_article = session.get(Article, ids[0])
    with pytest.raises(BatchPending) as first:
        workflow.analyze_article(first_article)
    server = BatchServer()
    worker = LunaBatchWorker(settings, client=server)
    from routing_test_support import historical_batch
    historical_batch(worker)
    original = worker.state.request(first.value.key)
    with pytest.raises(BatchPending):
        workflow.analyze_topic(topic_id)
    assert worker.state.request(first.value.key)['group_id'] == original['group_id']
    assert worker.state.request(first.value.key)['status'] == 'submitted'
    assert worker.state.summary()['requests'] == {'queued': 2, 'submitted': 1}
    with worker.state.db() as db:
        queued = [json.loads(r[0]) for r in db.execute("SELECT options FROM llm_requests WHERE status='queued'")]
    assert {int(re.search(r'^article_id: (\d+)', row['input'][1]['content']).group(1)) for row in queued} == set(ids[1:])
    gpt.client.close()


def test_completed_article_is_checkpointed_before_remaining_pending_responses(environment):
    settings, factory, topic_id, _ids = environment
    gpt = OpenAIResponsesGPT('test', settings=settings)
    workflow = ArticleAnalysisWorkflow(settings, factory, gpt)
    with pytest.raises(BatchPending):
        workflow.analyze_topic(topic_id)
    state = RouterState(settings)
    with state.db() as db:
        rows = list(db.execute("SELECT key,options FROM llm_requests ORDER BY created"))
    options = json.loads(rows[0]['options'])
    output = FakeOpinionGPT().parse(model='test',system_prompt='',
        user_input=options['input'][1]['content'],schema=analysis_schemas.ArticleAnalysisOutput)
    state.result(rows[0]['key'], {'status':'completed','output_text':output.model_dump_json()})
    with pytest.raises(BatchPending):
        workflow.analyze_topic(topic_id)
    with session_scope(factory) as session:
        assert list(session.scalars(select(ArticleAnalysisRecord.article_id))) == [int(re.search(r'^article_id: (\d+)', options['input'][1]['content']).group(1))]
    assert state.summary()['requests'] == {'completed': 1, 'queued': 2}
    gpt.client.close()


def test_deadline_leaves_a_wakeup_request_and_defers_unstarted_siblings(environment, monkeypatch):
    settings, factory, topic_id, _ = environment
    gpt = OpenAIResponsesGPT('test', settings=settings, deadline=time.monotonic()+60)
    original = FreeFirstRouter.request
    def expires_after_first_wait(router, **kwargs):
        try:
            return original(router, **kwargs)
        except BatchPending:
            gpt.deadline = time.monotonic()-1
            raise
    monkeypatch.setattr(FreeFirstRouter, 'request', expires_after_first_wait)
    workflow = ArticleAnalysisWorkflow(settings, factory, gpt)
    with pytest.raises(BatchPending):
        workflow.analyze_topic(topic_id)
    assert RouterState(settings).summary()['requests'] == {'queued': 1}
    event = next(e for e in RouterState(settings).summary()['recent_events'] if e['kind']=='batch_stage_waiting')
    assert event['details']['deferred'] == 2
    gpt.client.close()


def test_comment_pending_then_safety_stop_does_not_submit_known_blocked_parts(environment):
    settings, factory, topic_id, ids = environment
    settings = settings.model_copy(update={'comment_batch_size':2,'openai_comment_request_batch_size':2})
    import_comments(factory, ids[0], [CommentImportItem(platform='demo', external_id=f'c{i}', body=f'협상 의견 {i}') for i in range(6)])
    with session_scope(factory) as session:
        topic = session.get(Topic,topic_id)
        comments = list(session.scalars(select(Comment).order_by(Comment.id)))
    calls = []
    ready = False
    def parse(**kwargs):
        calls.append([c['comment_id'] for c in json.loads(kwargs['user_input'])['comments']])
        if not ready:
            if len(calls)==1:
                raise BatchPending('pending-part')
            raise StructuredResponseError('refusal',{})
        return FakeOpinionGPT().parse(**kwargs)
    workflow = OpinionAnalysisWorkflow(settings,factory,SimpleNamespace(parse=parse),publishing_mode=True)
    framing = SimpleNamespace(neutral_claims=[],progressive_claims=[],conservative_claims=[],issue_axes=[])
    with pytest.raises(BatchPending):
        workflow._analyze_comments(topic,framing,comments,False)
    assert len(calls)==2
    ready = True
    exclusions = {}
    result = workflow._analyze_comments(topic,framing,comments,False,exclusions=exclusions)
    assert len(result)==2 and len(exclusions)==4 and len(calls)==3
    with session_scope(factory) as session:
        assert Counter(session.scalars(select(CommentAnalysisRecord.status))) == {'success':2,'safety_excluded':4}


def seed_waiting_jobs(environment):
    settings,factory,topic_id,_ = environment
    state = RouterState(settings)
    with session_scope(factory) as session:
        for i in (1,2):
            release=FeedRelease(snapshot_at=datetime.now(UTC),release_hash=f'release-{i}')
            session.add(release)
            session.flush()
            session.add(AnalysisJob(release_id=release.id,topic_id=topic_id,input_hash=f'input-{i}',
                article_set_hash='a',comment_set_hash='c',status='waiting_batch',error=f'batch_pending:key-{i}'))
            state.result(f'key-{i}',{})
    return state


def test_resume_budget_carries_queued_releases_to_the_next_tick(environment,monkeypatch):
    settings,factory,_,_ = environment
    state = seed_waiting_jobs(environment)
    clock = SimpleNamespace(value=0)
    calls=[]
    monkeypatch.setattr(llm_batch,'time',SimpleNamespace(monotonic=lambda:clock.value))
    def run(factory,settings,release_id,**kwargs):
        calls.append(release_id)
        with session_scope(factory) as session:
            session.scalar(select(AnalysisJob).where(AnalysisJob.release_id==release_id)).status='ready'
        if len(calls)==1:
            clock.value=1000
        return {'release_id':release_id}
    monkeypatch.setattr('progcons.publishing.run_release_jobs',run)
    resume_waiting_releases(settings,factory)
    assert calls==[1] and state.get('batch_resume_releases')==[2]
    resume_waiting_releases(settings,factory)
    assert calls==[1,2] and state.get('batch_resume_releases')==[]


def test_prefetch_is_explicit_and_records_remaining_work(environment,monkeypatch):
    settings,factory,topic_id,_ = environment
    state = seed_waiting_jobs(environment)
    with state.db() as db:
        db.execute("UPDATE llm_requests SET status='submitted'")
    calls=[]
    monkeypatch.setattr('progcons.publishing.run_release_jobs',lambda *a,**k:calls.append(a[2]) or {})
    assert resume_waiting_releases(settings,factory)==[] and calls==[]
    resume_waiting_releases(settings,factory,prefetch=True)
    assert calls==[1,2] and state.get('batch_resume_releases')==[1,2]
    with session_scope(factory) as session:
        cycle=ManagerCycle(window_key='test',window_end=datetime.now(UTC),status='completed')
        session.add(cycle)
        session.flush()
        session.add(CategoryAgentRun(cycle_id=cycle.id,category='international',report_json=json.dumps({'release_id':1})))
    # Legacy pending payloads can gain article IDs without losing existing context.
    opts={'model':'gpt-6-luna','input':[{}, {'content':'article_id: 99\nevidence:'}],
          'text':{'format':{'name':'ArticleAnalysisOutput'}}}
    from progcons.usage_audit import _task
    token=_task.set({'topic_id':topic_id,'workflow':'neutral_topic'})
    try:
        state.remember('meta',opts)
    finally:
        _task.reset(token)
    state.remember('meta',opts)
    state.enqueue('meta',opts)
    report=pipeline_snapshot(settings,factory)
    job=report['cycles'][0]['agents'][0]['pipeline']['jobs'][0]
    assert job['article_requests'][0]['article_id']==99
    assert job['llm_stages']=={'ArticleAnalysisOutput':{'queued':1}}


def test_publication_job_resumes_through_all_batches_and_publishes_once(environment):
    from progcons.cli import _progress_printer
    from progcons.models import TopicPublication
    from progcons.publishing import enqueue_latest_release, run_release_jobs
    settings,factory,_topic_id,ids=environment
    settings=settings.model_copy(update={'min_comments_per_article':0,'min_comments_by_category':{'international':0}})
    import_comments(factory,ids[0],[CommentImportItem(platform='demo',external_id=f'c{i}',
        body=f'협상 의견 {i}',like_count=i) for i in range(25)])
    release_id,_,_=enqueue_latest_release(factory,settings)
    server=BatchServer()
    worker=LunaBatchWorker(settings,client=server)
    report=run_release_jobs(factory,settings,release_id,generate_overviews=False,
                            progress=_progress_printer)
    assert not report['errors']
    for _ in range(6):
        with session_scope(factory) as session:
            job=session.scalar(select(AnalysisJob).where(AnalysisJob.release_id==release_id))
            assert job.status=='waiting_batch'
        harvest(worker)
        reports=resume_waiting_releases(settings,factory,progress=_progress_printer)
        assert len(reports)==1 and not reports[0]['errors']
    with session_scope(factory) as session:
        job=session.scalar(select(AnalysisJob).where(AnalysisJob.release_id==release_id))
        release=session.get(FeedRelease,release_id)
        assert job.status=='ready' and release.ready_count==1 and release.published_at is not None
        assert len(list(session.scalars(select(TopicPublication))))==1
    assert len(server.sent)==12 and len({r['custom_id'] for r in server.sent})==12
    assert resume_waiting_releases(settings,factory)==[]


def test_cli_prefetch_switch_is_passed_to_the_locked_resumer(environment,monkeypatch):
    from contextlib import contextmanager

    from typer.testing import CliRunner

    from progcons import cli
    settings,factory,_,_=environment
    monkeypatch.setattr(cli,'context',lambda:(settings,factory))
    monkeypatch.setattr(llm_batch,'tick',lambda settings:{'submitted':0})
    flags=[]
    monkeypatch.setattr(llm_batch,'resume_waiting_releases',lambda s,f,**kwargs:flags.append(kwargs['prefetch']) or [])
    monkeypatch.setattr(llm_batch,'resume_waiting_research',lambda s,f:None)
    @contextmanager
    def lock(factory):
        yield True
    monkeypatch.setattr('progcons.scheduler._schedule_lock',lock)
    result=CliRunner().invoke(cli.app,['llm-batch-tick','--prefetch'])
    assert result.exit_code==0,result.output
    assert flags==[True] and json.loads(result.output)['resume_status']=='processed'


@pytest.fixture(autouse=True)
def explicit_experiment_for_pipeline_cases(environment):
    experiment(environment[0])
