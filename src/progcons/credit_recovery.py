"""Find billing failures without reprocessing successful analyses."""
from __future__ import annotations

from collections import Counter

from sqlalchemy import select

from .models import AnalysisJob, FeedRelease


def is_credit_failure(error: str | None) -> bool:
    message = (error or "").lower()
    return any(code in message for code in (
        "insufficient_quota", "credit_balance_exhausted", "billing_hard_limit_reached",
    ))


def credit_failure_releases(factory, *, from_release: int = 1, to_release: int | None = None):
    """Include every job's state so mixed-error releases can be reviewed first."""
    query = select(FeedRelease.id, FeedRelease.status, FeedRelease.created_at,
                   AnalysisJob.status, AnalysisJob.error).join(
        AnalysisJob, AnalysisJob.release_id == FeedRelease.id).where(
            FeedRelease.id >= from_release).order_by(FeedRelease.id, AnalysisJob.id)
    if to_release is not None:
        query = query.where(FeedRelease.id <= to_release)
    groups = {}
    with factory() as session:
        for release_id, status, created_at, job_status, error in session.execute(query):
            row = groups.setdefault(release_id, {
                "release_id": release_id, "status": status, "created_at": created_at,
                "job_status_counts": Counter(), "credit_failed_jobs": 0,
                "other_failed_jobs": 0,
            })
            row["job_status_counts"][job_status] += 1
            if job_status == "failed":
                row["credit_failed_jobs" if is_credit_failure(error) else "other_failed_jobs"] += 1
    return [row for row in groups.values() if row["credit_failed_jobs"]]
