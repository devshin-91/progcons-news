import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from test_publishing import _seed_topics

from progcons.briefing import build_editions
from progcons.category_agents import apply_manager_editions
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.main_publication import refresh_main_snapshots
from progcons.models import (
    CategoryAgentRun,
    FeedRelease,
    MainEditionSnapshot,
    ManagerCycle,
    TopicAnalysisArtifact,
    TopicPublication,
)
from progcons.ui_support import demo_payload

TZ = ZoneInfo('Asia/Seoul')
OPEN = datetime(2026, 10, 22, tzinfo=TZ)


def seed(tmp_path, status='running'):
    settings = Settings(_env_file=None, rights_profile='research',
                        database_url=f'sqlite:///{tmp_path / "main.db"}')
    factory = build_session_factory(settings.database_url)
    _seed_topics(factory)
    with session_scope(factory) as session:
        report = {'window': {'source_start': (OPEN - timedelta(hours=9)).isoformat(),
                            'main_scheduled_at': OPEN.isoformat()}}
        cycle = ManagerCycle(window_key='evening-21', started_at=OPEN - timedelta(hours=3),
            window_end=OPEN + timedelta(hours=3), status=status, phase='analysis',
            report_json=json.dumps(report))
        session.add(cycle)
        session.flush()
        release = FeedRelease(snapshot_at=(OPEN-timedelta(hours=2)).astimezone(UTC), release_hash='snapshot',
            status='ready', expected_count=2, ready_count=1,
            published_at=(OPEN-timedelta(hours=2)).astimezone(UTC))
        session.add(release)
        session.flush()
        session.add(CategoryAgentRun(cycle_id=cycle.id, category='politics', status='running',
                                    report_json=json.dumps({'release_id': release.id})))
        for tid in (1, 2):
            bundle = {k:v for k,v in demo_payload()[2][9001].items() if k not in {'status','model'}}
            bundle['topic_id'] = tid
            artifact = TopicAnalysisArtifact(topic_id=tid, input_hash=str(tid)*64,
                bundle_json=json.dumps(bundle), article_framings_json='[]')
            session.add(artifact)
            session.flush()
            if tid == 1:
                session.add(TopicPublication(release_id=release.id, topic_id=tid,
                    artifact_id=artifact.id, published_at=(OPEN-timedelta(hours=2)).astimezone(UTC)))
    return settings, factory


def edition(factory, at):
    with session_scope(factory) as session:
        editions = build_editions([], OPEN.date(), 'Asia/Seoul', at)
        apply_manager_editions(session, editions, OPEN.date(), 'Asia/Seoul', at, manager_only=True)
        return editions['dawn']


def test_midnight_opens_ready_result_without_waiting_for_manager_or_inference(tmp_path):
    settings, factory = seed(tmp_path)
    assert refresh_main_snapshots(settings, factory, now=OPEN-timedelta(seconds=1))['updated_cycles'] == []
    assert edition(factory, OPEN-timedelta(seconds=1))['top_issues'] == []
    result = refresh_main_snapshots(settings, factory, now=OPEN)
    assert result['updated_cycles'] == [1]
    main = edition(factory, OPEN)
    assert [r['topic_id'] for r in main['top_issues']] == [1]
    assert main['partial'] and main['manager_cycle_id'] == 1
    with session_scope(factory) as session:
        cycle = session.get(ManagerCycle, 1)
        assert cycle.status == 'running' and cycle.phase == 'analysis' and cycle.finished_at is None


def test_late_result_same_release_uses_publication_ledger_time_and_is_idempotent(tmp_path):
    settings, factory = seed(tmp_path, status='completed')
    assert refresh_main_snapshots(settings, factory, now=OPEN)['updated_cycles'] == [1]
    later = OPEN + timedelta(minutes=20)
    with session_scope(factory) as session:
        artifact = session.scalar(select(TopicAnalysisArtifact).where(TopicAnalysisArtifact.topic_id == 2))
        session.add(TopicPublication(release_id=1, topic_id=2, artifact_id=artifact.id,
                                     published_at=later.astimezone(UTC)))
        session.get(FeedRelease, 1).ready_count = 2
    assert refresh_main_snapshots(settings, factory, now=later)['updated_cycles'] == [1]
    assert {r['topic_id'] for r in edition(factory, later)['top_issues']} == {1,2}
    assert refresh_main_snapshots(settings, factory, now=later+timedelta(minutes=1))['updated_cycles'] == []
    with session_scope(factory) as session:
        assert session.get(FeedRelease, 1).published_at.replace(tzinfo=TZ) != later
        assert session.get(ManagerCycle, 1).main_visible_at is None
        assert session.scalar(select(MainEditionSnapshot).where(
            MainEditionSnapshot.scheduled_at == OPEN)).updated_at == later


def test_no_ready_analysis_does_not_invent_or_publish_main_items(tmp_path):
    settings, factory = seed(tmp_path)
    with session_scope(factory) as session:
        session.delete(session.scalar(select(TopicPublication)))
    assert refresh_main_snapshots(settings, factory, now=OPEN)['no_ready_cycles'] == [1]
    assert not edition(factory, OPEN)['top_issues']


def test_missed_manager_cycle_still_publishes_ready_results_without_fabricating_history(tmp_path):
    settings, factory = seed(tmp_path)
    with session_scope(factory) as session:
        for agent in session.scalars(select(CategoryAgentRun)):
            session.delete(agent)
        session.delete(session.get(ManagerCycle, 1))
    assert refresh_main_snapshots(settings, factory, now=OPEN)['updated_editions']
    main = edition(factory, OPEN)
    assert main['top_issues'][0]['topic_id'] == 1
    assert main['main_snapshot_id'] and main['manager_cycle_id'] is None
    with session_scope(factory) as session:
        assert session.scalar(select(ManagerCycle)) is None


def test_completed_manager_edit_is_preserved_when_no_new_publication_arrives(tmp_path):
    settings, factory = seed(tmp_path, status='completed')
    from progcons.feed_service import category_archive
    with session_scope(factory) as session:
        rows = category_archive(session, settings, limit_per_category=0,
                                now=OPEN-timedelta(hours=1), visible_at=OPEN)[0]['politics']
        cycle = session.get(ManagerCycle, 1)
        cycle.finished_at = OPEN-timedelta(minutes=30)
        cycle.main_visible_at = OPEN
        cycle.main_rows_json = json.dumps(rows, default=lambda v:v.isoformat())
        cycle.main_summary = '완료된 Manager가 검증된 사실을 연결하여 작성한 브리핑이다.'
    refresh_main_snapshots(settings, factory, now=OPEN)
    assert edition(factory, OPEN)['summary'] == '완료된 Manager가 검증된 사실을 연결하여 작성한 브리핑이다.'
