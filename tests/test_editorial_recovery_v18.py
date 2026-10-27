import json
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from progcons.analysis_schemas import EditionBriefing
from progcons.briefing import edition_fingerprint
from progcons.category_agents import CycleWindow, MainSelection, _main_snapshot
from progcons.config import Settings
from progcons.cycle_recovery import (
    InputReconstructionMismatch,
    SavedOnlyGPT,
    recover_cycle,
    seed_editorial,
)
from progcons.db import build_session_factory, session_scope
from progcons.editorial_queue import editorial_parse, resume_editorial_tasks
from progcons.gpt_client import OpenAIResponsesGPT
from progcons.llm_state import BatchPending, RouterState, digest, request_context
from progcons.models import (
    AnalysisJob,
    CategoryAgentRun,
    EditionReaderBriefing,
    FeedRelease,
    ManagerCycle,
)
from progcons.reader_briefing_service import generate_day_overviews

TZ = ZoneInfo('Asia/Seoul')
NOW = datetime(2026, 10, 22, 21, 30, tzinfo=TZ)


@pytest.fixture
def env(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, openai_api_key='test', llm_routing_mode='free_first_batch',
        llm_state_file=tmp_path/'control.db', manager_agent_log_dir=tmp_path/'logs',
        database_url=f'sqlite:///{tmp_path / "application.db"}')
    factory = build_session_factory(settings.database_url)
    monkeypatch.setattr('progcons.feed_cache.refresh_feed_cache', lambda *a, **k: {})
    rows = [{'topic_id': i, 'label': f'쟁점 {i}', 'brief': '확인된 사실이다.', 'briefing_lead': '정책을 논의했다.',
             'category': 'politics', 'published_at': NOW-timedelta(minutes=30), 'display_score': 1,
             'publisher_count': 2} for i in (1, 2)]
    monkeypatch.setattr('progcons.feed_service.home_payload', lambda *a, **k: {'all_categories': {'politics': rows}})
    monkeypatch.setattr('progcons.feed_service.category_archive', lambda *a, **k: ({'politics': rows}, {}))
    monkeypatch.setattr('progcons.feed_service._topic_family_keys', lambda *a, **k: {})
    with session_scope(factory) as session:
        session.add(ManagerCycle(id=4, window_key='cycle4', status='completed_with_errors', phase='done',
            started_at=NOW, finished_at=NOW+timedelta(minutes=1), window_end=NOW+timedelta(hours=6),
            report_json=json.dumps({'window': {'start': NOW.isoformat(), 'end': (NOW+timedelta(hours=6)).isoformat(),
                'source_start': (NOW-timedelta(hours=6)).isoformat(),
                'main_scheduled_at': (NOW+timedelta(hours=3)).isoformat()}, 'errors': []})))
    yield settings, factory, rows
    factory.kw['bind'].dispose()


def overview():
    return EditionBriefing(summary='정책 논의가 이어지는 가운데, 비용과 적용 범위가 주요 쟁점으로 제시됐다.', source_topic_ids=[1, 2])


def main():
    return MainSelection(topic_ids=[2, 1], summary=overview().summary)


def saved(state, key, value):
    state.enqueue(key, {'model': 'gpt-6-luna'})
    state.result(key, {'status': 'completed', 'output_text': value.model_dump_json()})


class PendingGPT:
    def __init__(self, key='a'*64):
        self.key = key
        self.calls = 0
    def parse(self, **kwargs):
        self.calls += 1
        raise BatchPending(self.key)


def test_category_batch_pending_is_waiting_not_a_failure_and_has_durable_task(env):
    settings, factory, rows = env
    state = RouterState(settings)
    state.enqueue('a'*64, {})
    with request_context(cycle_id=4):
        result = generate_day_overviews(factory, settings, PendingGPT(), NOW.date(), main=False)
    assert result['failed'] == 0 and result['errors'] == [] and result['waiting'] == 1
    assert result['pending'][0]['request_key'] == 'a'*64
    with state.db() as db:
        task = dict(db.execute('SELECT * FROM llm_editorial_tasks').fetchone())
    assert task['cycle_id'] == 4 and task['status'] == 'waiting' and task['call_args']
    assert json.loads(task['payload'])['fingerprint'] == edition_fingerprint(rows)


def test_main_batch_pending_preserves_fallback_and_records_wait_instead_of_error(env):
    settings, factory, _ = env
    report = {'errors': [], 'editing_categories': ['politics']}
    with request_context(cycle_id=4):
        _, selected, summary = _main_snapshot(factory, settings, CycleWindow.at(NOW, 'Asia/Seoul', 6,
            fixed_briefing=True), report, gpt=PendingGPT(), now=NOW)
    assert len(selected) == 2 and summary
    assert report['errors'] == [] and report['editorial_pending'][0]['request_key'] == 'a'*64


def test_saved_overview_applies_once_after_restart_without_model_call(env, monkeypatch):
    settings, factory, rows = env
    state = RouterState(settings)
    state.enqueue('a'*64, {})
    with request_context(cycle_id=4):
        generate_day_overviews(factory, settings, PendingGPT(), NOW.date(), main=False)
    state.result('a'*64, {'status': 'completed', 'output_text': overview().model_dump_json()})
    monkeypatch.setattr(OpenAIResponsesGPT, 'parse', lambda *a, **k: pytest.fail('completed response must be local'))
    assert resume_editorial_tasks(settings, factory, cycle_id=4)['completed'] == 1
    with session_scope(factory) as session:
        copy = session.get(EditionReaderBriefing, edition_fingerprint(rows))
        assert copy.result_json == overview().model_dump_json()
    assert resume_editorial_tasks(settings, factory, cycle_id=4)['completed'] == 0
    with state.db() as db:
        assert db.execute('SELECT call_args FROM llm_editorial_tasks').fetchone()[0] is None


def test_existing_overview_is_never_overwritten_by_late_result(env):
    settings, factory, rows = env
    state = RouterState(settings)
    with request_context(cycle_id=4), pytest.raises(BatchPending):
        editorial_parse(PendingGPT(), settings, kind='overview',
                payload={'fingerprint': edition_fingerprint(rows), 'topic_ids': [1, 2], 'model': 'old'},
                model='old', system_prompt='system', user_input='input', schema=EditionBriefing)
    with session_scope(factory) as session:
        session.add(EditionReaderBriefing(fingerprint=edition_fingerprint(rows), result_json='newer-existing-copy', model='new'))
    saved(state, 'a'*64, overview())
    assert resume_editorial_tasks(settings, factory)['completed'] == 1
    with session_scope(factory) as session:
        assert session.get(EditionReaderBriefing, edition_fingerprint(rows)).result_json == 'newer-existing-copy'


def test_invalid_reference_never_writes_editorial_copy(env):
    settings, factory, rows = env
    state = RouterState(settings)
    state.enqueue('a'*64, {})
    with request_context(cycle_id=4):
        generate_day_overviews(factory, settings, PendingGPT(), NOW.date(), main=False)
    state.result('a'*64, {'status': 'completed', 'output_text': json.dumps({
        'summary': overview().summary, 'source_topic_ids': [999]})})
    assert resume_editorial_tasks(settings, factory)['failed'] == 1
    with session_scope(factory) as session:
        assert session.get(EditionReaderBriefing, edition_fingerprint(rows)) is None


def test_waiting_batch_is_not_replayed_even_when_cached_only_is_false(env, monkeypatch):
    settings, factory, _ = env
    state = RouterState(settings)
    state.enqueue('a'*64, {})
    with state.db() as db:
        db.execute("UPDATE llm_requests SET status='submitted' WHERE key=?", ('a'*64,))
    with request_context(cycle_id=4):
        generate_day_overviews(factory, settings, PendingGPT(), NOW.date(), main=False)
    monkeypatch.setattr(OpenAIResponsesGPT, 'parse', lambda *a, **k: pytest.fail('remote submitted must be awaited'))
    assert resume_editorial_tasks(settings, factory)['waiting'] == 1


class RecordGPT(OpenAIResponsesGPT):
    def __init__(self, settings, state, value):
        super().__init__(settings.openai_api_key, settings=settings,
                         reasoning_effort=settings.manager_reasoning_effort, max_attempts=2)
        self.state, self.value, self.key = state, value, None
    def _request(self, *, schema, budget=None, reduce_batch=False, **options):
        canonical = {**options, 'model': 'gpt-6-luna', 'reasoning': {'effort': 'none'}}
        self.key = digest({'routing_version': 1, 'options': canonical})
        self.state.enqueue(self.key, canonical)
        self.state.remember(self.key, canonical)
        self.state.result(self.key, {'status': 'completed', 'output_text': self.value.model_dump_json()})
        raise BatchPending(self.key)


def seed_legacy(env):
    settings, factory, _ = env
    state = RouterState(settings)
    config = settings.model_copy(update={'llm_routing_mode': 'openai'})
    editor = RecordGPT(settings, state, overview())
    with request_context(cycle_id=4):
        result = generate_day_overviews(factory, config, editor, NOW.date(), categories=['politics'], main=False)
    key = editor.key
    editor.client.close()
    with state.db() as db:
        db.execute('UPDATE llm_requests SET created=? WHERE key=?', (NOW.timestamp(), key))
    with session_scope(factory) as session:
        cycle = session.get(ManagerCycle, 4)
        report = json.loads(cycle.report_json)
        report['category_overviews'] = {'politics': {'generated': 0, 'failed': 1,
            'errors': [{'slot': 'live:politics', 'reason': 'Luna Batch 결과 대기: ' + key}]}}
        report['errors'] = ['정치 브리핑: ' + report['category_overviews']['politics']['errors'][0]['reason']]
        cycle.report_json = json.dumps(report, ensure_ascii=False)
    assert result['waiting'] == 1
    return key


def test_legacy_completed_response_is_hash_verified_and_recovered_without_options(env):
    settings, factory, rows = env
    key = seed_legacy(env)
    state = RouterState(settings)
    assert state.request(key)['options'] is None
    preview = seed_editorial(settings, factory, 4)
    assert preview['targets'][0]['verified'] and preview['provider_calls'] == 0
    with session_scope(factory) as session:
        assert session.get(EditionReaderBriefing, edition_fingerprint(rows)) is None
        original = session.get(ManagerCycle, 4).report_json
    result = seed_editorial(settings, factory, 4, apply=True)
    assert result['targets'][0]['attached']
    with session_scope(factory) as session:
        assert session.get(EditionReaderBriefing, edition_fingerprint(rows)) is not None
        assert session.get(ManagerCycle, 4).report_json == original
    assert seed_editorial(settings, factory, 4, apply=True)['result_application']['completed'] == 0


def test_changed_historical_input_cannot_start_a_new_request_or_attach_wrong_copy(env):
    settings, factory, rows = env
    seed_legacy(env)
    state = RouterState(settings)
    before = state.summary()['requests']
    rows[0]['brief'] = '변경된 분석 입력이다.'
    result = seed_editorial(settings, factory, 4, apply=True)
    assert not result['targets'][0]['verified']
    assert state.summary()['requests'] == before
    with session_scope(factory) as session:
        assert session.scalar(select(EditionReaderBriefing)) is None


def test_exact_saved_only_key_mismatch_raises_before_any_request_is_created(env):
    settings, _, _ = env
    state = RouterState(settings)
    client = SavedOnlyGPT(settings, state, 'f'*64, 4)
    try:
        with pytest.raises(InputReconstructionMismatch):
            client.parse(model=settings.manager_model, system_prompt='different', user_input='input', schema=EditionBriefing)
    finally:
        client.client.close()
    assert state.summary()['requests'] == {}


def test_cycle_recovery_requeues_only_running_and_preserves_waiting_and_ready(env, monkeypatch):
    settings, factory, _ = env
    from test_publishing import _seed_topics
    _seed_topics(factory)
    with session_scope(factory) as session:
        session.add(FeedRelease(id=18, snapshot_at=NOW, release_hash='rel18', status='building'))
        session.add(FeedRelease(id=99, snapshot_at=NOW, release_hash='rel99', status='building'))
        session.flush()
        session.add(CategoryAgentRun(cycle_id=4, category='politics', status='completed',
                                    report_json='{"release_id":18}'))
        for i, (release, status, error) in enumerate([(18, 'running', None), (18, 'waiting_batch', 'batch_pending:'+'a'*64),
                                                   (18, 'ready', None), (99, 'running', None)], 1):
            session.add(AnalysisJob(id=i, release_id=release, topic_id=1, status=status,
                input_hash=str(i)*64, article_set_hash='a'*64, comment_set_hash='b'*64, error=error, attempts=7))
    monkeypatch.setattr('progcons.cycle_recovery.seed_editorial', lambda *a, **k: {'provider_calls': 0})
    result = recover_cycle(settings, factory, 4, apply=True)
    assert result['running_requeued'] == 1 and result['waiting_batch_preserved'] == 1
    with session_scope(factory) as session:
        assert [session.get(AnalysisJob, i).status for i in range(1, 5)] == ['queued', 'waiting_batch', 'ready', 'running']
        assert session.get(AnalysisJob, 2).error == 'batch_pending:'+'a'*64
        assert session.get(AnalysisJob, 3).attempts == 7
        assert session.get(ManagerCycle, 4).status == 'completed_with_errors'
    assert RouterState(settings).get('batch_resume_releases') == [18]


def queue_main(env):
    settings, factory, _ = env
    state = RouterState(settings)
    state.enqueue('a'*64, {})
    timing = CycleWindow.at(NOW, 'Asia/Seoul', 6, fixed_briefing=True)
    with request_context(cycle_id=4):
        _main_snapshot(factory, settings, timing, {'errors': [], 'editing_categories': ['politics']},
                       gpt=PendingGPT(), now=NOW)
    state.result('a'*64, {'status': 'completed', 'output_text': main().model_dump_json()})
    return state, timing


def test_main_ready_result_waits_for_publication_time_and_never_changes_cycle_history(env):
    settings, factory, _ = env
    from progcons.models import MainEditionSnapshot
    _state, timing = queue_main(env)
    with session_scope(factory) as session:
        before = session.get(ManagerCycle, 4).report_json
    assert resume_editorial_tasks(settings, factory, now=NOW)['waiting'] == 1
    with session_scope(factory) as session:
        assert session.scalar(select(MainEditionSnapshot)) is None
    actual = timing.main_scheduled_at+timedelta(minutes=1)
    assert resume_editorial_tasks(settings, factory, now=actual)['completed'] == 1
    with session_scope(factory) as session:
        saved = session.scalar(select(MainEditionSnapshot))
        assert [r['topic_id'] for r in json.loads(saved.rows_json)] == [2, 1]
        assert saved.summary == main().summary
        assert session.get(ManagerCycle, 4).report_json == before
        stamp = saved.updated_at
    assert resume_editorial_tasks(settings, factory, now=actual+timedelta(minutes=1))['completed'] == 0
    with session_scope(factory) as session:
        assert session.scalar(select(MainEditionSnapshot)).updated_at == stamp


def test_older_main_result_cannot_overwrite_a_newer_manager_owner(env):
    settings, factory, _ = env
    from progcons.models import MainEditionSnapshot
    _, timing = queue_main(env)
    with session_scope(factory) as session:
        session.add(ManagerCycle(id=5, window_key='replacement', status='completed', phase='done',
            started_at=NOW, finished_at=NOW, window_end=NOW+timedelta(hours=6),
            report_json=json.dumps({'window': {'main_scheduled_at': timing.main_scheduled_at.isoformat()}})))
        session.flush()
        session.add(MainEditionSnapshot(scheduled_at=timing.main_scheduled_at, cycle_id=5,
            rows_json='[]', summary='새 편집 결과', status='published'))
    assert resume_editorial_tasks(settings, factory, now=timing.main_scheduled_at+timedelta(minutes=1))['superseded'] == 1
    with session_scope(factory) as session:
        assert session.scalar(select(MainEditionSnapshot)).summary == '새 편집 결과'


def test_new_ready_publication_supersedes_an_old_main_input(env):
    settings, factory, _ = env
    from test_publishing import _seed_topics

    from progcons.models import (
        MainEditionSnapshot,
        TopicAnalysisArtifact,
        TopicPublication,
    )
    _seed_topics(factory)
    _, timing = queue_main(env)
    with session_scope(factory) as session:
        release = FeedRelease(snapshot_at=NOW, published_at=(NOW+timedelta(minutes=1)).astimezone(UTC),
                              release_hash='new-post', status='ready')
        artifact = TopicAnalysisArtifact(topic_id=1, input_hash='x'*64, bundle_json='{}', article_framings_json='[]')
        session.add_all([release, artifact]);session.flush()
        session.add(TopicPublication(topic_id=1, release_id=release.id, artifact_id=artifact.id,
                                    published_at=(NOW+timedelta(minutes=1)).astimezone(UTC)))
    assert resume_editorial_tasks(settings, factory, now=timing.main_scheduled_at+timedelta(minutes=1))['superseded'] == 1
    with session_scope(factory) as session:
        assert session.scalar(select(MainEditionSnapshot)) is None


def test_expected_request_guard_blocks_a_changed_replay_before_new_request(env):
    settings, _, _ = env
    state = RouterState(settings)
    with request_context(cycle_id=4, expected_request_key='f'*64), pytest.raises(ValueError, match='identity_changed'):
        state.request_key('a'*64)
    with state.db() as db:
        assert db.execute('SELECT count(*) FROM llm_request_bindings').fetchone()[0] == 0


def test_local_editorial_budget_is_deferred_and_retains_exact_arguments(env):
    settings, factory, _ = env
    class Exhausted:
        def parse(self, **kwargs):
            raise TimeoutError('local deadline')
    with request_context(cycle_id=4):
        result = generate_day_overviews(factory, settings, Exhausted(), NOW.date(), main=False)
    assert result['waiting'] == 1 and result['failed'] == 0
    state = RouterState(settings)
    with state.db() as db:
        task = dict(db.execute('SELECT * FROM llm_editorial_tasks').fetchone())
    assert task['status'] == 'queued' and task['request_key'] is None and task['call_args']


def test_crash_after_response_before_task_checkpoint_reuses_metadata_link(env, monkeypatch):
    settings, factory, rows = env
    state = RouterState(settings)
    with request_context(cycle_id=4):
        generate_day_overviews(factory, settings, PendingGPT(), NOW.date(), main=False)
    with state.db() as db:
        task_id = db.execute('SELECT id FROM llm_editorial_tasks').fetchone()[0]
        db.execute("UPDATE llm_editorial_tasks SET status='queued',request_key=NULL")
    with request_context(cycle_id=4, editorial_task_id=task_id):
        state.remember('a'*64, {'model': 'gpt-6-luna'})
    saved(state, 'a'*64, overview())
    monkeypatch.setattr(OpenAIResponsesGPT, 'parse', lambda *a, **k: pytest.fail('must recover durable request link'))
    assert resume_editorial_tasks(settings, factory)['completed'] == 1
    with session_scope(factory) as session:
        assert session.get(EditionReaderBriefing, edition_fingerprint(rows)) is not None


def test_scheduler_recovery_continues_editing_only_after_new_ready_analysis(env, monkeypatch):
    settings, factory, _ = env
    from progcons import llm_batch
    calls = []
    monkeypatch.setattr(llm_batch, 'resume_waiting_releases', lambda *a, **k: [
        {'release_id': 18, 'ready': [1]}, {'release_id': 19, 'ready': []}])
    monkeypatch.setattr(llm_batch, 'resume_waiting_research', lambda *a, **k: None)
    monkeypatch.setattr('progcons.admin_status.update_admin_status', lambda *a, **k: {})
    monkeypatch.setattr('progcons.editorial_queue.continue_published_editing',
                        lambda s, f, ids: calls.append(ids) or [])
    monkeypatch.setattr('progcons.editorial_queue.resume_editorial_tasks', lambda *a, **k: {'completed': 1})
    result = llm_batch.run_analysis_recovery(settings, factory)
    assert calls == [{18}]
    assert result['editorial_resume']['completed'] == 1


def test_pipeline_stages_are_scoped_by_release_and_recovery_history(env, monkeypatch):
    settings, factory, _ = env
    from progcons.pipeline_status import pipeline_snapshot
    state = RouterState(settings)
    def seed(key, cycle, release, status):
        state.enqueue(key, {})
        with request_context(cycle_id=cycle, release_id=release, topic_id=1):
            state.remember(key, {'model': 'test', 'text': {'format': {'name': 'VerificationOutput'}}})
        with state.db() as db:
            db.execute('UPDATE llm_requests SET status=? WHERE key=?', (status, key))
    seed('a'*64, 4, 18, 'failed')
    seed('b'*64, 4, 18, 'completed')
    seed('c'*64, 3, 12, 'failed')
    with state.db() as db:
        db.execute('INSERT INTO llm_request_recoveries VALUES (?,?,?)', ('a'*64, 'b'*64, time.time()))
    snapshot = {'cycles': [{'cycle_id': cid, 'agents': [{'pipeline': {'release_id': rel,
        'jobs': [{'topic_id': 1, 'request_key': None}]}}]} for cid, rel in ((4,18), (3,12))]}
    monkeypatch.setattr('progcons.pipeline_status.manager_dashboard', lambda *a, **k: snapshot)
    monkeypatch.setattr('progcons.schedule_status.schedule_status', lambda *a: {})
    result = pipeline_snapshot(settings, factory)
    current = result['cycles'][0]['agents'][0]['pipeline']['jobs'][0]
    previous = result['cycles'][1]['agents'][0]['pipeline']['jobs'][0]
    assert current['llm_stages'] == {'VerificationOutput': {'completed': 1}}
    assert current['historical_llm_stages'] == {'VerificationOutput': {'failed': 1}}
    assert previous['llm_stages'] == {'VerificationOutput': {'failed': 1}}
