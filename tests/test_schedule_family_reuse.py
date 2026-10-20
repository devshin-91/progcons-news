from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from test_publication_dedup import _artifact, _topic

from progcons import pipeline, research_cohort
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.models import FeedRelease, ResearchCohortTopic, TopicPublication


@pytest.mark.parametrize("full_pipeline", [False, True])
def test_cycle_registers_old_publications_and_latest_snapshot_with_one_family_rebuild(
    tmp_path, monkeypatch, full_pipeline,
):
    settings = Settings(
        _env_file=None, database_url=f"sqlite:///{tmp_path / 'families.db'}",
        auto_analyze_topics=False, auto_analyze_research_topics=False,
        auto_dedupe_published_topics=False,
    )
    factory = build_session_factory(settings.database_url)
    now = datetime.now(UTC)
    with session_scope(factory) as session:
        old = _topic(now - timedelta(hours=2), "politics", "old", 1)
        latest = _topic(now, "society", "latest", 1)
        session.add_all([old, latest])
        session.flush()
        release = FeedRelease(
            snapshot_at=old.snapshot_at, release_hash="a" * 64,
            status="ready", expected_count=1, ready_count=1, published_at=now,
        )
        artifact = _artifact(old.id, "b", 10)
        session.add_all([release, artifact])
        session.flush()
        session.add(TopicPublication(
            release_id=release.id, topic_id=old.id, artifact_id=artifact.id, published_at=now,
        ))
        topic_ids = {old.id, latest.id}
    reconciliations = []
    original = research_cohort.reconcile_research_families

    def measured_reconciliation(*args, **kwargs):
        reconciliations.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(research_cohort, "reconcile_research_families", measured_reconciliation)
    monkeypatch.setattr(pipeline, "prune_source_cache", lambda *_: {})
    monkeypatch.setattr(pipeline, "collect_all", lambda *_, **__: [])
    monkeypatch.setattr(pipeline, "_comments_stage", lambda *_, **__: {
        "status": "skipped", "inserted": 0,
    })

    def unexpected_analysis(*_args, **_kwargs):
        raise AssertionError("analysis=false must not invoke publishing analysis")

    monkeypatch.setattr(pipeline, "_prepare_stage", unexpected_analysis)
    if full_pipeline:
        result = pipeline.run_full_pipeline(settings, factory, analyze=False)
        discovery = result["stages"]["discovery"]
    else:
        result = pipeline.run_discovery_pipeline(settings, factory, collect_comments=False, analyze=False)
        discovery = result["discovery"]
    assert len(reconciliations) == 1
    assert discovery["research_cohort"]["registered"] == 2
    assert discovery["published_dedup"]["published_topics"] == 1
    with factory() as session:
        assert set(session.scalars(select(ResearchCohortTopic.topic_id))) == topic_ids
        assert session.scalar(select(TopicPublication.topic_id)) in topic_ids
