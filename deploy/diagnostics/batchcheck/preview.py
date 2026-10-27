"""Rehearse one cached job's completion using an isolated in-memory database."""
from __future__ import annotations

from sqlalchemy import select, update

from .common import readonly_state
from .inputs import readonly_application
from .resume import ensure_batch_paused


class PreviewBoundary(RuntimeError):
    def __init__(self, reason, **details):
        super().__init__(reason)
        self.reason, self.details = reason, details


def snapshot_rows(session, job, record, bundle):
    """Copy the release's completion dependencies, never a database URL or key."""
    from progcons.models import (
        AnalysisJob,
        Article,
        ArticleFramingRecord,
        FeedRelease,
        IssueDecision,
        ResearchCohortTopic,
        Topic,
        TopicAnalysisArtifact,
        TopicOpinionRecord,
        TopicPublication,
    )

    rows = {}

    def collect(model, condition):
        values = [dict(row) for row in session.execute(select(model.__table__).where(condition)).mappings()]
        rows[model.__table__.name] = values
        return values

    release = collect(FeedRelease, FeedRelease.id == job.release_id)
    if not release or release[0]["status"] not in {"building", "ready"}:
        raise PreviewBoundary("release_not_available_for_completion")
    jobs = collect(AnalysisJob, AnalysisJob.release_id == job.release_id)
    publications = collect(TopicPublication, TopicPublication.release_id == job.release_id)
    artifact_ids = {r["artifact_id"] for r in [*jobs, *publications] if r["artifact_id"] is not None}
    artifacts = collect(TopicAnalysisArtifact,
                        TopicAnalysisArtifact.id.in_(artifact_ids)
                        | (TopicAnalysisArtifact.input_hash == job.input_hash))
    opinion_ids = {record.id, *(r["opinion_record_id"] for r in artifacts if r["opinion_record_id"])}
    opinions = collect(TopicOpinionRecord, TopicOpinionRecord.id.in_(opinion_ids))
    framings = collect(ArticleFramingRecord, ArticleFramingRecord.id.in_(bundle.article_framing_ids))
    missing = sorted(set(bundle.article_framing_ids) - {r["id"] for r in framings})
    if missing:
        raise PreviewBoundary("cached_article_framing_rows_missing", missing_framing_ids=missing)
    if any(r["topic_id"] != job.topic_id for r in framings):
        raise PreviewBoundary("cached_article_framing_topic_mismatch")
    collect(ResearchCohortTopic, ResearchCohortTopic.topic_id == job.topic_id)
    decisions = collect(IssueDecision, IssueDecision.topic_id == job.topic_id)
    article_ids = {r["article_id"] for r in [*framings, *decisions] if r["article_id"] is not None}
    collect(Article, Article.id.in_(article_ids))
    topic_ids = {r["topic_id"] for r in [*jobs, *publications, *artifacts, *opinions]}
    collect(Topic, Topic.id.in_(topic_ids))
    return rows


def shadow_snapshot(factory, job_id, release_id):
    from progcons.db import session_scope
    from progcons.models import AnalysisJob, FeedRelease, TopicPublication

    with session_scope(factory) as session:
        job = session.get(AnalysisJob, job_id)
        release = session.get(FeedRelease, release_id)
        return {
            "job": {name: getattr(job, name) for name in ("id", "status", "attempts", "artifact_id")},
            "release": {"id": release.id, "status": release.status, "ready_count": release.ready_count,
                        "expected_count": release.expected_count, "has_publish_time": release.published_at is not None},
            "publications": [{"id": p.id, "topic_id": p.topic_id, "artifact_id": p.artifact_id}
                             for p in session.scalars(select(TopicPublication)
                                 .where(TopicPublication.release_id == release_id).order_by(TopicPublication.id))],
        }


def rehearse(settings, rows, job_id, release_id, bundle, record_id):
    """Run production claim/finish/finalize functions against memory only."""
    from progcons.db import build_session_factory, session_scope
    from progcons.models import AnalysisJob, Base
    from progcons.publishing import _finish_job, claim_next_job, finalize_release

    shadow = build_session_factory("sqlite:///:memory:")
    try:
        with shadow.kw["bind"].begin() as connection:
            for table in Base.metadata.sorted_tables:
                if rows.get(table.name):
                    connection.execute(table.insert(), rows[table.name])
        before = shadow_snapshot(shadow, job_id, release_id)
        # Match resume_waiting_releases' transition, restricted to this job.
        with session_scope(shadow) as session:
            session.execute(update(AnalysisJob).where(AnalysisJob.id == job_id,
                AnalysisJob.status == "waiting_batch").values(status="queued", error=None,
                    worker_id=None, started_at=None, finished_at=None))
        worker_id = "diagnostic-preview"
        claim = claim_next_job(shadow, release_id, worker_id)
        if claim is None or claim.id != job_id:
            raise PreviewBoundary("another_queued_job_precedes_target", next_job_id=claim.id if claim else None)
        artifact_id = _finish_job(shadow, settings, claim, worker_id, bundle, opinion_record_id=record_id)
        visible = finalize_release(shadow, release_id)
        after = shadow_snapshot(shadow, job_id, release_id)
        expected_status = "ready" if artifact_id is not None else "excluded"
        if after["job"]["status"] != expected_status or after["job"]["attempts"] != before["job"]["attempts"] + 1:
            raise RuntimeError("shadow_job_transition_invariant_failed")
        # Terminal work must not be claimed twice by the ordinary worker.
        second_claim = claim_next_job(shadow, release_id, worker_id)
        if second_claim is not None and second_claim.id == job_id:
            raise RuntimeError("shadow_terminal_job_claimed_twice")
        return {"before": before, "after": after, "artifact_id": artifact_id,
                "release_would_be_visible": visible, "terminal_job_claimable": False}
    finally:
        shadow.kw["bind"].dispose()


def preview_job(settings, report, factory, *, topic_id):
    from progcons.db import session_scope
    from progcons.eligibility import publication_exclusion_reason
    from progcons.models import AnalysisJob
    from progcons.opinion_service import OpinionAnalysisWorkflow
    from progcons.publishing import input_change_fields, topic_input_state

    ensure_batch_paused()
    report.save("RUNNING", topic_id=topic_id,
                scope="read_only_production_one_cached_job_completion_in_memory",
                provider_api_calls=0, production_writes=0, full_schedule_verified=False,
                limitations=["SQLite rehearsal does not test PostgreSQL concurrency or worker leases",
                             "No collection, global Batch resume, feed cache refresh or admin UI verification"])
    try:
        if settings.llm_routing_mode != "free_first_batch":
            raise PreviewBoundary("preview_requires_free_first_batch")
        with readonly_application(factory) as readers, session_scope(readers) as session:
            job = session.scalar(select(AnalysisJob).where(AnalysisJob.topic_id == topic_id)
                                 .order_by(AnalysisJob.id.desc()).limit(1))
            if job is None or job.status not in {"waiting_batch", "queued"}:
                raise PreviewBoundary("target_job_not_pending", job_status=job.status if job else None)
            if job.force_recompute:
                raise PreviewBoundary("force_recompute_job_requires_new_analysis")
            changed = input_change_fields(job, topic_input_state(session, settings, topic_id))
            if changed:
                raise PreviewBoundary("target_inputs_changed_no_automatic_refresh", changed_fields=changed)
            dependency = None
            if job.status == "waiting_batch":
                prefix = "batch_pending:"
                if not (job.error or "").startswith(prefix):
                    raise PreviewBoundary("waiting_job_dependency_key_missing")
                with readonly_state(settings.llm_state_file.resolve()) as state:
                    request = state.execute("SELECT status FROM llm_requests WHERE key=?",
                                            (job.error[len(prefix):],)).fetchone()
                dependency = request["status"] if request else None
                if dependency not in {"completed", "failed", "free_retry"}:
                    raise PreviewBoundary("batch_dependency_not_ready", dependency_status=dependency)
            workflow = OpinionAnalysisWorkflow(settings, readers, None, publishing_mode=True)
            _topic, articles, comments = workflow._load(topic_id)
            record = workflow._cached_bundle(topic_id, *workflow._hashes(articles, comments))
            if record is None:
                raise PreviewBoundary("exact_final_analysis_cache_missing_no_inference")
            # With an exact completed bundle, the production workflow returns
            # before constructing any provider. Read-only SQL also forbids writes.
            result = workflow.analyze_topic_with_record(topic_id, force=False)
            bundle = result.bundle
            rows = snapshot_rows(session, job, record, bundle)
            job_id, release_id = job.id, job.release_id
            reason = publication_exclusion_reason(bundle, settings)
            report.event("cached_job_loaded", topic_id=topic_id, job_id=job_id, release_id=release_id,
                         opinion_record_id=record.id, dependency_status=dependency,
                         comment_analysis_count=bundle.comment_analysis_count,
                         warning_count=len(bundle.warnings), exclusion_reason=reason)
        ensure_batch_paused()
        outcome = rehearse(settings, rows, job_id, release_id, bundle, result.record_id)
        report.save("PASS", job_id=job_id, release_id=release_id, opinion_record_id=result.record_id,
                    dependency_status=dependency, exclusion_reason=reason,
                    comment_analysis_count=bundle.comment_analysis_count,
                    warnings=bundle.warnings, rehearsal=outcome)
        report.event("job_preview_finished", status="PASS", topic_id=topic_id,
                     expected_job_status=outcome["after"]["job"]["status"],
                     exclusion_reason=reason, production_writes=0, provider_api_calls=0)
        return "PASS"
    except PreviewBoundary as exc:
        report.save("WAIT", reason=exc.reason, **exc.details)
        report.event("job_preview_boundary", reason=exc.reason, **exc.details)
        return "WAIT"
