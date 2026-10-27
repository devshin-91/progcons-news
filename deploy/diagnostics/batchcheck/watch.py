"""Watch existing batches for one topic, harvest, then resume its caches once."""
from __future__ import annotations

import time
from datetime import datetime
from zoneinfo import ZoneInfo

from . import resume
from .common import TERMINAL, Report, batch_info, error_details, readonly_state
from .harvest import harvest_only
from .inputs import readonly_application


def kst(timestamp):
    return datetime.fromtimestamp(timestamp, ZoneInfo("Asia/Seoul")).isoformat(timespec="seconds") if timestamp else None


def validate_target(settings, factory, topic_id):
    from sqlalchemy import select

    from progcons.db import session_scope
    from progcons.models import AnalysisJob
    from progcons.publishing import input_change_fields, topic_input_state

    with readonly_application(factory) as readers, session_scope(readers) as session:
        job = session.scalar(select(AnalysisJob).where(AnalysisJob.topic_id == topic_id)
                             .order_by(AnalysisJob.id.desc()).limit(1))
        if job is None or job.status not in {"waiting_batch", "queued", "ready", "excluded"}:
            raise RuntimeError("target_analysis_job_not_available")
        if input_change_fields(job, topic_input_state(session, settings, topic_id)):
            raise RuntimeError("target_inputs_changed_no_automatic_refresh")


def pending_groups(path, topic_id):
    with readonly_state(path) as db:
        rows = list(db.execute(
            "SELECT r.key,r.status,r.group_id,b.batch_id,b.status AS group_status "
            "FROM llm_requests r JOIN llm_request_meta m ON m.key=r.key "
            "LEFT JOIN llm_batches b ON b.id=r.group_id "
            "WHERE json_extract(m.context,'$.topic_id')=? AND r.status<>'completed'", (topic_id,)))
        groups, boundaries = {}, []
        for row in rows:
            if row["group_status"] in TERMINAL:
                boundaries.append({"request_key": row["key"], "request_status": row["status"],
                                   "reason": "local_terminal_group_has_unfinished_requests_requires_review"})
                continue
            if row["status"] != "submitted" or not row["group_id"] or not row["batch_id"]:
                boundaries.append({"request_key": row["key"], "request_status": row["status"],
                                   "reason": "request_not_in_existing_remote_batch_no_automatic_submission"})
                continue
            group_id = row["group_id"]
            count = db.execute("SELECT count(*) FROM llm_requests WHERE group_id=?", (group_id,)).fetchone()[0]
            groups[group_id] = {"id": group_id, "batch_id": row["batch_id"], "status": row["group_status"],
                                "local_total": count}
    return list(groups.values()), boundaries


def watch_one(settings, client, report, factory, *, topic_id, interval=30, seconds=300,
              max_wait=86400, clock=None, sleep=None):
    clock, sleep = clock or time.monotonic, sleep or time.sleep
    if settings.llm_routing_mode != "free_first_batch":
        raise RuntimeError("resume_check_requires_free_first_batch_mode")
    resume.ensure_batch_paused()
    validate_target(settings, factory, topic_id)
    started, observations, transient_errors = clock(), {}, 0
    report.save("RUNNING", topic_id=topic_id, phase="waiting_existing_batches", interval_seconds=interval,
                max_wait_seconds=max_wait, child_reports=[],
                scope="watch_existing_topic_batches_harvest_then_one_cache_resume_no_publication")
    report.event("watch_started", topic_id=topic_id, interval_seconds=interval, max_wait_seconds=max_wait,
                 resume_inference_seconds=seconds, stop="Ctrl+C", eta_available=False)
    while True:
        resume.ensure_batch_paused()
        groups, boundaries = pending_groups(settings.llm_state_file.resolve(), topic_id)
        if boundaries:
            report.save("WAIT", phase="stopped", reason="local_requests_require_review_no_submission",
                        boundaries=boundaries)
            return "WAIT"
        if not groups:
            child = Report(report.path, "resume-one", parent=report.path / "steps")
            report.data["child_reports"].append(str(child.path))
            report.save("RUNNING", phase="resuming_one_topic")
            report.event("watch_resume_started", topic_id=topic_id, report=str(child.path))
            status = resume.resume_one(settings, child, factory, topic_id=topic_id, seconds=seconds)
            report.save(status, phase="finished", reason="one_topic_resume_finished",
                        resume_report=str(child.path / "report.json"),
                        resume_result={key: child.data[key] for key in (
                            "reason", "opinion_record_id", "comment_analysis_count", "newsworthy", "warnings",
                            "keyword_impact_count", "keyword_relation_count", "comment_orientation_counts")
                            if key in child.data})
            report.event("watch_finished", status=status, topic_id=topic_id, resume_report=str(child.path))
            return status
        completed, progress, failure = [], [], None
        try:
            for group in groups:
                remote = client.batches.retrieve(group["batch_id"])
                info = {"group_id": group["id"], **batch_info(remote)}
                if (info["batch_id"] != group["batch_id"] or info["endpoint"] != "/v1/responses"
                        or info["counts"]["total"] != group["local_total"]):
                    raise RuntimeError("remote_local_identity_or_count_mismatch")
                signature = (info["remote_status"], *info["counts"].values())
                previous = observations.get(group["id"])
                changed_at = clock() if previous is None or previous[0] != signature else previous[1]
                observations[group["id"]] = (signature, changed_at)
                info.update(created_at_kst=kst(info["created_at"]), expires_at_kst=kst(info["expires_at"]),
                            unchanged_since_watch_seconds=int(clock()-changed_at),
                            watch_elapsed_seconds=int(clock()-started), eta_available=False)
                progress.append(info)
                report.event("watch_batch_progress", **info)
                if info["remote_status"] == "completed":
                    completed.append(group["id"])
                elif info["remote_status"] in TERMINAL:
                    failure = "remote_terminal_failure_requires_review"
            transient_errors = 0
        except Exception as exc:  # noqa: BLE001 - retry reads only, bounded and observable
            transient_errors += 1
            details = error_details(exc)
            if type(exc) is RuntimeError and str(exc).replace("_", "").isalnum():
                details["reason"] = str(exc)
            retryable = (getattr(exc, "status_code", None) == 429
                         or (getattr(exc, "status_code", 0) or 0) >= 500
                         or type(exc).__name__ in {"APITimeoutError", "APIConnectionError"})
            report.event("watch_query_error", **details, consecutive_errors=transient_errors,
                         retrying=retryable and transient_errors < 3)
            if not retryable or transient_errors >= 3:
                report.save("FAIL", phase="stopped", reason="remote_status_query_failed", error=details)
                return "FAIL"
            completed = []
        if failure:
            report.save("FAIL", phase="stopped", reason=failure, batches=progress)
            return "FAIL"
        if completed:
            child = Report(report.path, "harvest-only", parent=report.path / "steps")
            report.data["child_reports"].append(str(child.path))
            report.save("RUNNING", phase="harvesting_existing_results", batches=progress)
            report.event("watch_harvest_started", group_ids=completed, report=str(child.path))
            status = harvest_only(settings, client, child, group_ids=completed)
            if status != "PASS":
                report.save(status, phase="stopped", reason="harvest_requires_review", harvest_report=str(child.path))
                return status
            continue
        elapsed = clock()-started
        if elapsed >= max_wait:
            report.save("WAIT", phase="stopped", reason="watch_time_budget_reached_remote_job_preserved",
                        batches=progress, watch_elapsed_seconds=int(elapsed))
            report.event("watch_stopped", status="WAIT", reason="watch_time_budget_reached_remote_job_preserved")
            return "WAIT"
        report.save("RUNNING", phase="waiting_existing_batches", batches=progress,
                    watch_elapsed_seconds=int(elapsed), consecutive_query_errors=transient_errors)
        sleep(min(interval, max_wait-elapsed))
