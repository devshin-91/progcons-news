"""Publish one explicitly selected completed cache; never start a worker or LLM."""
from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import date, datetime
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select, update
from sqlalchemy.orm import sessionmaker

from .common import error_details, readonly_state, write_json
from .harvest import worker_lock
from .preview import PreviewBoundary, preview_job, shadow_snapshot, snapshot_rows
from .resume import ensure_batch_paused


@contextmanager
def atomic_factory(factory, *, before_commit=None):
    """Production helpers commit savepoints; this outer transaction owns commit."""
    with factory.kw["bind"].connect() as connection:
        if connection.dialect.name == "sqlite":
            # Explicit BEGIN is essential with sqlite3's legacy transaction mode:
            # otherwise releasing a first SAVEPOINT could commit the whole write.
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            transaction = connection.get_transaction()
        elif connection.dialect.name == "postgresql":
            connection = connection.execution_options(isolation_level="REPEATABLE READ")
            transaction = connection.begin()
            connection.exec_driver_sql("SET LOCAL lock_timeout = '5s'")
            connection.exec_driver_sql("SET LOCAL statement_timeout = '30s'")
        else:
            raise RuntimeError("single_publish_requires_postgresql_or_sqlite")
        scoped = sessionmaker(bind=connection, expire_on_commit=False,
                              join_transaction_mode="create_savepoint")
        try:
            yield scoped
            if before_commit is not None:
                before_commit()
            transaction.commit()
        except BaseException:
            if transaction.is_active:
                transaction.rollback()
            raise


def validated_url(value):
    parts = urlsplit(value)
    if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username
            or parts.password or parts.query or parts.fragment or parts.path not in {"", "/"}):
        raise ValueError("verification_url_must_be_an_http_origin_without_credentials")
    return value.rstrip("/")


def verify_http(base_url, *, topic_id, input_hash, comment_count, client=None):
    """Check the deployed snapshot identity, not just a successful HTTP status."""
    base = validated_url(base_url)
    owned = client is None
    client = client or httpx.Client(timeout=15, trust_env=False, follow_redirects=False)
    try:
        ready = client.get(base + "/api/ready")
        ready.raise_for_status()
        body = ready.json()
        if body.get("status") != "ready" or body.get("database") != "ok":
            raise RuntimeError("deployed_api_not_ready")
        response = client.get(base + f"/api/topics/{topic_id}/page")
        response.raise_for_status()
        page = response.json()
        topic, opinion = page.get("topic") or {}, page.get("opinion") or {}
        if (topic.get("topic_id") != topic_id or not topic.get("published_at")
                or opinion.get("analysis_version") != input_hash
                or opinion.get("comment_analysis_count") != comment_count):
            raise RuntimeError("deployed_page_does_not_match_committed_artifact")
        home_response = client.get(base + "/api/home?top_limit=20&category_limit=100")
        home_response.raise_for_status()
        home = home_response.json()
        categories = home.get("all_categories") or home.get("categories") or {}
        home_visible = any(row.get("topic_id") == topic_id
                           for rows in categories.values() for row in rows)
        mode = client.get(base + "/_app/mode")
        mode.raise_for_status()
        if mode.json().get("mode") != "react":
            raise RuntimeError("deployed_frontend_not_react")
        html = client.get(base + f"/?topic={topic_id}")
        html.raise_for_status()
        if "text/html" not in html.headers.get("content-type", "") or 'id="root"' not in html.text:
            raise RuntimeError("deployed_frontend_html_missing")
        return {"status": "PASS" if home_visible else "WAIT", "api_page_http_status": response.status_code,
                "topic_id": topic_id, "analysis_version": opinion["analysis_version"],
                "comment_analysis_count": comment_count, "frontend_mode": "react",
                "frontend_html_verified": True, "browser_render_verified": False,
                "home_feed_contains_topic": home_visible,
                "browser_url": base + f"/?topic={topic_id}"}
    finally:
        if owned:
            client.close()


def write_before(report, session, job, record):
    from progcons.models import FeedRelease, TopicPublication

    def values(row):
        return {column.name: getattr(row, column.name) for column in row.__table__.columns}
    data = {"job": values(job), "release": values(session.get(FeedRelease, job.release_id)),
            "publications": [values(p) for p in session.scalars(select(TopicPublication)
                              .where(TopicPublication.release_id == job.release_id,
                                     TopicPublication.topic_id == job.topic_id))],
            "opinion_record_id": record.id}
    encoded = json.dumps(data, ensure_ascii=False,
                         default=lambda v: v.isoformat() if isinstance(v, (datetime, date)) else str(v))
    write_json(report.path / "job-before.json", json.loads(encoded))


def commit_one(settings, report, factory, *, topic_id, job_id, record_id):
    """Claim and finish exactly one selected job in one database transaction."""
    from progcons.db import session_scope
    from progcons.eligibility import publication_exclusion_reason
    from progcons.models import (
        AnalysisJob,
        FeedRelease,
        TopicAnalysisArtifact,
        TopicOpinionRecord,
        TopicPublication,
    )
    from progcons.opinion_service import OpinionAnalysisWorkflow
    from progcons.publishing import (
        _finish_job,
        claim_next_job,
        finalize_release,
        input_change_fields,
        topic_input_state,
    )

    with atomic_factory(factory, before_commit=lambda: report.save("RUNNING", commit_state="committing")) as scoped:
        with session_scope(scoped) as session:
            job = session.scalar(select(AnalysisJob).where(AnalysisJob.id == job_id).with_for_update())
            latest_id = session.scalar(select(AnalysisJob.id).where(AnalysisJob.topic_id == topic_id)
                                       .order_by(AnalysisJob.id.desc()).limit(1))
            if job is None or job.topic_id != topic_id or latest_id != job_id:
                raise PreviewBoundary("explicit_job_does_not_match_latest_topic_job")
            release = session.scalar(select(FeedRelease).where(FeedRelease.id == job.release_id).with_for_update())
            if release is None or release.status not in {"building", "ready"}:
                raise PreviewBoundary("release_not_available_for_completion")
            if job.status not in {"waiting_batch", "queued", "ready"} or job.force_recompute:
                raise PreviewBoundary("target_job_not_available_for_cached_publication", job_status=job.status)
            changed = input_change_fields(job, topic_input_state(session, settings, topic_id))
            if changed:
                raise PreviewBoundary("target_inputs_changed_no_automatic_refresh", changed_fields=changed)
            # Hold the completed cache row against concurrent replacement.
            record = session.scalar(select(TopicOpinionRecord).where(TopicOpinionRecord.id == record_id).with_for_update())
            workflow = OpinionAnalysisWorkflow(settings, scoped, None, publishing_mode=True)
            _topic, articles, comments = workflow._load(topic_id)
            cached = workflow._cached_bundle(topic_id, *workflow._hashes(articles, comments))
            if record is None or cached is None or cached.id != record_id or record.topic_id != topic_id:
                raise PreviewBoundary("explicit_opinion_record_is_not_exact_current_cache")
            result = workflow.analyze_topic_with_record(topic_id, force=False)
            reason = publication_exclusion_reason(result.bundle, settings)
            if reason:
                raise PreviewBoundary("cached_bundle_no_longer_publishable", exclusion_reason=reason)
            snapshot_rows(session, job, record, result.bundle)
            existing_artifact = session.scalar(select(TopicAnalysisArtifact)
                .where(TopicAnalysisArtifact.input_hash == job.input_hash))
            if existing_artifact is not None and existing_artifact.opinion_record_id != record_id:
                raise PreviewBoundary("input_hash_has_conflicting_analysis_artifact")
            publication = session.scalar(select(TopicPublication).where(
                TopicPublication.release_id == job.release_id, TopicPublication.topic_id == topic_id))
            if publication is not None:
                artifact = session.get(TopicAnalysisArtifact, publication.artifact_id)
                if (artifact is None or artifact.input_hash != job.input_hash
                        or artifact.opinion_record_id != record_id or job.status != "ready"
                        or job.artifact_id != artifact.id):
                    raise PreviewBoundary("target_has_conflicting_publication")
                return {"already_applied": True, "job_id": job_id, "release_id": job.release_id,
                        "artifact_id": artifact.id, "input_hash": job.input_hash,
                        "comment_analysis_count": result.bundle.comment_analysis_count,
                        "after": shadow_snapshot(scoped, job_id, job.release_id)}
            if job.status == "ready":
                raise PreviewBoundary("ready_job_has_no_matching_publication")
            if job.worker_id:
                raise PreviewBoundary("target_job_has_existing_owner")
            if job.status == "waiting_batch":
                prefix = "batch_pending:"
                if not (job.error or "").startswith(prefix):
                    raise PreviewBoundary("waiting_job_dependency_key_missing")
                with readonly_state(settings.llm_state_file.resolve()) as state:
                    request = state.execute("SELECT status FROM llm_requests WHERE key=?",
                                            (job.error[len(prefix):],)).fetchone()
                if request is None or request["status"] not in {"completed", "failed", "free_retry"}:
                    raise PreviewBoundary("batch_dependency_not_ready")
            write_before(report, session, job, record)
            release_id, input_hash = job.release_id, job.input_hash
            old_attempts = job.attempts
            if job.status == "waiting_batch":
                session.execute(update(AnalysisJob).where(AnalysisJob.id == job_id,
                    AnalysisJob.status == "waiting_batch").values(status="queued", error=None,
                        worker_id=None, started_at=None, finished_at=None))
        worker_id = "cached-publish:" + uuid.uuid4().hex
        claim = claim_next_job(scoped, release_id, worker_id, job_id=job_id)
        if claim is None or claim.id != job_id:
            raise RuntimeError("explicit_target_claim_failed")
        artifact_id = _finish_job(scoped, settings, claim, worker_id, result.bundle, opinion_record_id=record_id)
        if artifact_id is None or not finalize_release(scoped, release_id):
            raise RuntimeError("cached_publication_not_finalized")
        after = shadow_snapshot(scoped, job_id, release_id)
        if (after["job"]["status"] != "ready" or after["job"]["artifact_id"] != artifact_id
                or after["job"]["attempts"] != old_attempts + 1
                or not any(p["topic_id"] == topic_id and p["artifact_id"] == artifact_id
                           for p in after["publications"])):
            raise RuntimeError("single_publication_invariant_failed")
        ensure_batch_paused()
        outcome = {"already_applied": False, "job_id": job_id, "release_id": release_id,
                   "artifact_id": artifact_id, "input_hash": input_hash,
                   "comment_analysis_count": result.bundle.comment_analysis_count, "after": after}
    return outcome


def publish_one(settings, report, factory, *, topic_id, job_id, record_id, base_url, apply=False):
    from progcons.feed_cache import refresh_feed_cache
    from progcons.scheduler import _schedule_lock

    base_url = validated_url(base_url)
    ensure_batch_paused()
    report.save("RUNNING", topic_id=topic_id, job_id=job_id, opinion_record_id=record_id,
                scope="one_explicit_cached_job_publication_no_inference_no_worker_start",
                mode="apply" if apply else "plan", production_committed=False,
                provider_api_calls=0, full_schedule_verified=False, browser_render_verified=False)
    if not apply:
        # Plan uses the established read-only rehearsal, never a writable claim.
        status = preview_job(settings, report, factory, topic_id=topic_id)
        if status == "PASS" and (report.data["job_id"] != job_id or report.data["opinion_record_id"] != record_id):
            report.save("WAIT", reason="explicit_ids_do_not_match_preview",
                        expected_job_id=job_id, expected_opinion_record_id=record_id)
            return "WAIT"
        return status
    if settings.llm_routing_mode != "free_first_batch":
        raise RuntimeError("single_publish_requires_free_first_batch")
    try:
        with worker_lock(settings.llm_state_file.resolve()), _schedule_lock(factory) as acquired:
            if not acquired:
                raise PreviewBoundary("schedule_or_analysis_busy")
            outcome = commit_one(settings, report, factory, topic_id=topic_id,
                                 job_id=job_id, record_id=record_id)
            report.save("RUNNING", production_committed=True, commit_state="committed", publication=outcome)
            report.event("single_publication_committed", topic_id=topic_id,
                         artifact_id=outcome["artifact_id"], already_applied=outcome["already_applied"])
            try:
                cache = refresh_feed_cache(factory, settings)
                report.save("RUNNING", feed_cache=cache)
                verified = verify_http(base_url, topic_id=topic_id, input_hash=outcome["input_hash"],
                                       comment_count=outcome["comment_analysis_count"])
                status = "PASS" if (cache.get("status") in {"warmed", "disabled"}
                                    and verified.get("status") == "PASS") else "WAIT"
                report.save(status, verification=verified,
                            reason=None if status == "PASS" else "published_feed_visibility_needs_review")
            except Exception as exc:  # noqa: BLE001 - preserve the committed result and safe diagnostic evidence
                # The publication remains committed. Retry verifies the same
                # artifact without another claim, inference or duplicate insert.
                status = "WAIT"
                details = error_details(exc)
                if str(exc) in {"deployed_api_not_ready", "deployed_page_does_not_match_committed_artifact",
                                "deployed_frontend_not_react", "deployed_frontend_html_missing"}:
                    details["reason"] = str(exc)
                report.save(status, reason="published_verification_pending", verification_error=details)
            report.event("single_publication_finished", status=status, production_committed=True,
                         browser_url=base_url + f"/?topic={topic_id}")
            return status
    except PreviewBoundary as exc:
        report.save("WAIT", reason=exc.reason, **exc.details)
        report.event("single_publication_boundary", reason=exc.reason, **exc.details)
        return "WAIT"
    except Exception as exc:
        if report.data.get("commit_state") == "committing":
            report.save("WAIT", production_committed=None, commit_state="unknown",
                        reason="commit_outcome_unknown_retry_same_explicit_ids_to_reconcile",
                        commit_error=error_details(exc))
            return "WAIT"
        raise
