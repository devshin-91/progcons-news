"""Durable category registration before scarce inference slots are assigned."""
from __future__ import annotations

import json
import time

from sqlalchemy import select, update

from .db import session_scope
from .models import AnalysisJob, CategoryAgentRun


def preserve_registration(saved, incoming):
    """A child's older progress report cannot erase the Manager's durable queue."""
    result = dict(incoming)
    if type(saved.get('release_id')) is int:
        if type(result.get('release_id')) is int and result['release_id'] != saved['release_id']:
            raise ValueError('registered_release_reassignment_refused')
        result['release_id'] = saved['release_id']
        if 'selection' in saved:
            result.setdefault('selection', saved['selection'])
    return result


def prepare_agent_release(factory, settings, cycle_id, category, topic_ids):
    from .free_budget import wake_release
    from .publishing import NoPublishableTopics, enqueue_latest_release

    def load(session):
        return session.scalar(select(CategoryAgentRun).where(
            CategoryAgentRun.cycle_id == cycle_id, CategoryAgentRun.category == category))

    with session_scope(factory) as session:
        agent = load(session)
        if agent is None:
            raise ValueError("category_agent_record_missing")
        saved = json.loads(agent.report_json)
    if isinstance(saved.get("release_id"), int):
        fields = {k: saved[k] for k in ("release_id", "selection") if k in saved}
    elif (saved.get("publishing") or {}).get("status") == "skipped":
        return {k: saved[k] for k in ("selection", "publishing") if k in saved}
    elif not topic_ids:
        return {}
    else:
        try:
            from .fresh_policy import bind_release, input_scope
            with input_scope(settings, cycle_id):
                release_id, _, selection = enqueue_latest_release(
                    factory, settings, topic_ids=topic_ids, allow_family_updates=True)
            bind_release(settings, cycle_id, release_id)
            fields = {"release_id": release_id, "selection": selection}
        except NoPublishableTopics as exc:
            fields = {"selection": exc.selection, "publishing": {
                "status": "skipped", "reason": str(exc), "selection": exc.selection}}
    if fields.get("release_id") and settings.llm_routing_mode == "free_first_batch":
        wake_release(settings, fields["release_id"])
    with session_scope(factory) as session:
        agent = load(session)
        # Re-read so a progress/heartbeat update is not discarded.
        latest = json.loads(agent.report_json)
        latest.update(fields)
        agent.report_json = json.dumps(latest, ensure_ascii=False)
    return fields


def analysis_deadline(settings, cycle_deadline, *, now=None):
    if settings.llm_routing_mode != "free_first_batch":
        return cycle_deadline
    return min(cycle_deadline, (time.monotonic() if now is None else now) + settings.llm_batch_resume_seconds)


def record_deferral(report, settings, cycle_deadline, *, now=None):
    queued = report.get("publishing", {}).get("job_status_counts", {}).get("queued", 0)
    if not queued:
        return
    expired = (time.monotonic() if now is None else now) >= cycle_deadline
    report.setdefault("deferred", []).append({"queued": queued,
        "reason": "cycle_budget_exceeded" if expired else "analysis_slice_or_free_budget",
        "resume": "scheduled_analysis_recovery"})
    # Queued work is a durable continuation, not a failed request.
    report["publishing"]["deferred_count"] = queued


def checkpoint_owned_jobs(session, settings, cycle_id, category, outcome, reason):
    """After terminating the Agent, preserve only its own running jobs for continuation."""
    from datetime import UTC, datetime

    from .free_budget import wake_release

    owned = (AnalysisJob.worker_id == f"agent:{cycle_id}:{category}", AnalysisJob.status == "running")
    if outcome == "timeout" and settings.llm_routing_mode == "free_first_batch":
        for release_id in set(session.scalars(select(AnalysisJob.release_id).where(*owned))):
            wake_release(settings, release_id)
        values = {"status": "queued", "error": None, "worker_id": None,
                  "started_at": None, "finished_at": None}
    else:
        values = {"status": "failed", "error": reason, "finished_at": datetime.now(UTC)}
    return session.execute(update(AnalysisJob).where(*owned).values(**values)).rowcount
