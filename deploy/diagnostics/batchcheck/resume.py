"""Resume one topic's analysis caches, with cached articles and free-only inference.

Publication/job orchestration stays paused. New paid fallbacks can be queued locally
by the real router, but this command never submits them.
"""
from __future__ import annotations

import json
import subprocess
import time
from collections import Counter

from .common import MODEL, error_details, readonly_state
from .harvest import backup_state, worker_lock


class ResumeBoundary(RuntimeError):
    def __init__(self, reason, schema, key, status):
        self.reason = reason
        self.details = {"reason": reason, "schema": schema, "request_key": key, "request_status": status}
        super().__init__(reason)


def ensure_batch_paused():
    result = subprocess.run(
        ["systemctl", "is-active", "progcons-cloud-batch.timer", "progcons-cloud-batch.service"],
        capture_output=True, text=True, timeout=10, check=False,
    )
    states = result.stdout.split()
    if len(states) != 2:
        raise RuntimeError("cannot_confirm_batch_services_paused")
    if any(state not in {"inactive", "failed", "unknown"} for state in states):
        raise RuntimeError("pause_batch_timer_and_service_before_resume_check")


def analysis_snapshot(factory, topic_id, article_ids):
    from sqlalchemy import select

    from progcons.db import session_scope
    from progcons.models import (
        AnalysisJob,
        ArticleAnalysisRecord,
        ArticleFramingRecord,
        CommentAnalysisRecord,
        TopicAnalysisRecord,
        TopicOpinionRecord,
        TopicPublication,
    )

    with session_scope(factory) as session:
        snapshot = {}
        for name, model in (("article_analysis", ArticleAnalysisRecord),
                            ("article_framing", ArticleFramingRecord)):
            snapshot[name] = list(session.scalars(select(model.id).where(model.article_id.in_(article_ids))))
        for name, model in (("topic_analysis", TopicAnalysisRecord), ("topic_opinion", TopicOpinionRecord),
                            ("comment_analysis", CommentAnalysisRecord)):
            snapshot[name] = list(session.scalars(select(model.id).where(model.topic_id == topic_id)))
        snapshot["jobs"] = [{"id": j.id, "topic_id": j.topic_id, "status": j.status,
                             "attempts": j.attempts, "worker_id": j.worker_id}
                            for j in session.scalars(select(AnalysisJob).order_by(AnalysisJob.id))]
        snapshot["publication_ids"] = list(session.scalars(select(TopicPublication.id).order_by(TopicPublication.id)))
    return snapshot


def request_snapshot(path, topic_id):
    with readonly_state(path) as db:
        rows = list(db.execute(
            "SELECT r.key,r.status,m.schema_name FROM llm_requests r JOIN llm_request_meta m ON m.key=r.key "
            "WHERE json_extract(m.context,'$.topic_id')=? ORDER BY r.created", (topic_id,)))
        summary = {}
        for row in rows:
            summary.setdefault(row["schema_name"], Counter())[row["status"]] += 1
    return {"stages": {key: dict(value) for key, value in summary.items()},
            "requests": [dict(row) for row in rows]}


def guarded_gpt(settings, report, seconds):
    from progcons.free_llm_router import FreeFirstRouter
    from progcons.gpt_client import OpenAIResponsesGPT
    from progcons.llm_state import RouterState, digest

    class ResumeGPT(OpenAIResponsesGPT):
        def __init__(self):
            super().__init__(settings.openai_api_key, settings=settings,
                             deadline=time.monotonic()+seconds)
            self.state = RouterState(settings)

        def _request(self, *, schema, budget, reduce_batch=False, **options):
            canonical = {**options, "model": MODEL, "reasoning": {"effort": "none"}}
            key = digest({"routing_version": 1, "options": canonical})
            saved = self.state.request(key)
            if saved and saved["status"] == "completed":
                self.state.remember(key, canonical)
                result = FreeFirstRouter._validate(json.loads(saved["result"]), schema, options, {})
                report.event("completed_response_reused", schema=schema.__name__, request_key=key)
                return result
            if schema.__name__ == "ArticleAnalysisOutput":
                boundary = ResumeBoundary("article_request_not_completed_no_new_article_inference",
                                          schema.__name__, key, saved["status"] if saved else "missing")
                boundary.details["evidence_repair_request"] = (
                    "이전 결과에 존재하지 않는 evidence_id가 포함됐다" in options["input"][0]["content"])
                raise boundary
            report.event("next_analysis_stage", schema=schema.__name__, request_key=key)
            def observe(event):
                report.event("llm_event", kind=event["event"],
                             **{name: value for name, value in event.items() if name != "event"})
            router = FreeFirstRouter(settings, on_event=observe)
            try:
                return router.request(schema=schema, options=options, deadline=budget.deadline)
            finally:
                router.close()

    return ResumeGPT()


def resume_one(settings, report, factory, *, topic_id, seconds=120):
    from sqlalchemy import select

    from progcons.analysis_service import ArticleAnalysisWorkflow
    from progcons.db import session_scope
    from progcons.llm_state import BatchPending
    from progcons.models import AnalysisJob
    from progcons.opinion_service import OpinionAnalysisWorkflow
    from progcons.publishing import input_change_fields, topic_input_state
    from progcons.scheduler import _schedule_lock

    if settings.llm_routing_mode != "free_first_batch":
        raise RuntimeError("resume_check_requires_free_first_batch_mode")
    ensure_batch_paused()
    path = settings.llm_state_file.resolve()
    if not path.is_file():
        raise FileNotFoundError("router_state_file_missing")
    with worker_lock(path), _schedule_lock(factory) as acquired:
        if not acquired:
            raise RuntimeError("schedule_or_analysis_busy")
        with session_scope(factory) as session:
            job = session.scalar(select(AnalysisJob).where(AnalysisJob.topic_id == topic_id)
                                 .order_by(AnalysisJob.id.desc()).limit(1))
            if job is None or job.status not in {"waiting_batch", "queued", "ready", "excluded"}:
                raise RuntimeError("target_analysis_job_not_available")
            changed = input_change_fields(job, topic_input_state(session, settings, topic_id))
            if changed:
                report.event("input_fingerprint_mismatch", topic_id=topic_id, changed_fields=changed)
                raise RuntimeError("target_inputs_changed_no_automatic_refresh")
            release_id = job.release_id
        scoped = settings.model_copy(update={"llm_paid_backup_enabled": False})
        _, articles = ArticleAnalysisWorkflow(scoped, factory, None)._load_topic(topic_id)
        article_ids = [a.id for a in articles]
        before = analysis_snapshot(factory, topic_id, article_ids)
        backup_state(path, report.path / "router-before.sqlite3")
        report.save("RUNNING", topic_id=topic_id, release_id=release_id, article_ids=article_ids,
                    before=before, request_before=request_snapshot(path, topic_id),
                    scope="one_topic_analysis_caches_only_no_publication_no_paid_submission")
        report.event("single_topic_resume", topic_id=topic_id, release_id=release_id,
                     article_ids=article_ids, seconds=seconds, paid_backup_enabled=False)
        report.event("request_stage_snapshot", topic_id=topic_id, source="current_local_sqlite",
                     stages=report.data["request_before"]["stages"], remote_batch_poll_performed=False)
        gpt = guarded_gpt(scoped, report, seconds)
        try:
            def progress(event):
                report.event("analysis_progress", **{name: event[name] for name in (
                    "topic_id", "stage", "status", "total", "completed", "waiting", "deferred",
                    "article_id", "message") if name in event})
            workflow = OpinionAnalysisWorkflow(scoped, factory, gpt, progress=progress, publishing_mode=True)
            status, details = "PASS", {}
            try:
                result = workflow.analyze_topic_with_record(topic_id, force=False)
                details = {"opinion_record_id": result.record_id,
                           "comment_analysis_count": result.bundle.comment_analysis_count,
                           "newsworthy": result.bundle.framing.issue_assessment.newsworthy,
                           "warning_count": len(result.bundle.warnings),
                           "warnings": result.bundle.warnings,
                           "keyword_impact_count": len(result.bundle.keyword_impacts),
                           "keyword_relation_count": len(result.bundle.keyword_relations),
                           "comment_orientation_counts": result.bundle.comment_orientation_counts,
                           "article_input_coverage": [item.model_dump(mode="json")
                                                      for item in result.bundle.article_input_coverage],
                           "comment_exclusion_counts": result.bundle.comment_exclusion_counts}
                report.event("topic_analysis_cache_complete", topic_id=topic_id, **details)
            except BatchPending as exc:
                status, details = "WAIT", {"reason": "next_stage_queued_locally_not_submitted", "request_key": exc.key}
            except ResumeBoundary as exc:
                status, details = "WAIT", exc.details
            except Exception as exc:  # noqa: BLE001 - persist precise safe failure metadata
                status, details = "FAIL", {"error": error_details(exc)}
                if type(exc).__name__ == "EvidenceValidationError":
                    details["error"]["message"] = str(exc)[:1500]
                diagnostics = getattr(exc, "diagnostics", {})
                if isinstance(diagnostics, dict):
                    details["error"]["validation"] = {name: diagnostics[name] for name in (
                        "validation", "json_truncated", "status", "http_status", "provider_error_code")
                        if name in diagnostics}
            after = analysis_snapshot(factory, topic_id, article_ids)
            if before["jobs"] != after["jobs"] or before["publication_ids"] != after["publication_ids"]:
                status = "FAIL"
                details["invariant_error"] = "job_or_publication_changed_unexpectedly"
            report.save(status, after=after, request_after=request_snapshot(path, topic_id), **details)
            report.event("single_topic_resume_finished", topic_id=topic_id, status=status, **details)
            return status
        finally:
            gpt.client.close()
