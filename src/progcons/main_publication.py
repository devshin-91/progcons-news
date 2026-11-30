"""Publish ready analysis at an edition boundary, independently of inference.

Publication snapshots have their own table. They never fabricate or rewrite
Manager execution history, invoke inference, or bypass publication eligibility.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from .briefing import aware, edition_summary
from .db import advisory_lock, session_scope
from .models import (
    AnalysisJob,
    CategoryAgentRun,
    FeedRelease,
    MainEditionSnapshot,
    ManagerCycle,
    TopicPublication,
)


def cycle_has_pending_analysis(session, cycle_id):
    agents = session.scalars(select(CategoryAgentRun).where(CategoryAgentRun.cycle_id == cycle_id)).all()
    if any(agent.status in {'waiting', 'running'} for agent in agents):
        return True
    release_ids = set()
    for agent in agents:
        report = json.loads(agent.report_json)
        release = report.get('release_id') or (report.get('publishing') or {}).get('release_id')
        if isinstance(release, int):
            release_ids.add(release)
    return session.scalar(select(AnalysisJob.id).where(AnalysisJob.release_id.in_(release_ids),
        AnalysisJob.status.in_({'queued', 'running', 'waiting_batch', 'failed'})).limit(1)) is not None


def scheduled_at(cycle, report):
    value = report.get("window", {}).get("main_scheduled_at")
    if value:
        return aware(value)
    # Existing non-fixed cycles keep their original visibility semantics.
    return aware(cycle.main_visible_at) if cycle.main_visible_at else None


def refresh_main_snapshots(settings, factory, *, now=None, force=False):
    """Open due snapshots from ready publications; add later ready results.

    Collection/analysis locks deliberately do not apply: this only reads already
    published artifacts and updates the separate editorial snapshot table.
    """
    from .feed_service import category_archive

    actual = aware(now or datetime.now(UTC))
    changed, pending, changed_editions, pending_cycles = [], [], [], []
    with advisory_lock(factory, "progcons-main-snapshot") as acquired:
        if not acquired:
            return {"status": "busy", "updated_cycles": []}
        with session_scope(factory) as session:
            cycles = list(session.scalars(select(ManagerCycle).where(
                ManagerCycle.started_at >= actual - timedelta(hours=30)).order_by(ManagerCycle.id)))
            targets = {}
            for cycle in cycles:
                report = json.loads(cycle.report_json)
                planned = scheduled_at(cycle, report)
                if planned is None or planned > actual or planned < actual - timedelta(hours=24):
                    continue
                targets[planned] = (cycle, report)
            if settings.category_agents_enabled and settings.manager_fixed_briefing_schedule and settings.manager_cycle_hours == 6:
                local = actual.astimezone(ZoneInfo(settings.feed_timezone))
                boundary = local.replace(hour=local.hour//6*6, minute=0, second=0, microsecond=0)
                for offset in range(4):
                    targets.setdefault(aware(boundary - timedelta(hours=offset*6)), (None, {}))
            archives = {}
            for planned, (cycle, report) in sorted(targets.items()):
                window = report.get("window", {})
                start = aware(window["source_start"]) if window.get("source_start") else planned - timedelta(hours=9)
                # Stop this edition accepting posts from the following window.
                stop = min(actual, planned + timedelta(hours=6))
                rows = []
                day = start.astimezone(ZoneInfo(settings.feed_timezone))
                while day.date() <= stop.astimezone(day.tzinfo).date():
                    if day.date() not in archives:
                        archives[day.date()] = category_archive(session, settings, limit_per_category=0,
                            now=day, visible_at=actual)[0]
                    rows.extend(row for group in archives[day.date()].values() for row in group
                                if start <= aware(row["published_at"]) <= stop)
                    day += timedelta(days=1)
                # Same family across dates/slots appears once, using its latest artifact.
                unique = {}
                for row in sorted(rows, key=lambda r: aware(r["published_at"]), reverse=True):
                    unique.setdefault(row.get("family_key") or f"topic:{row['topic_id']}", row)
                rows = sorted(unique.values(), key=lambda r: (-r.get("display_score", 0), r["topic_id"]))
                saved = session.scalar(select(MainEditionSnapshot).where(MainEditionSnapshot.scheduled_at == planned))
                if not rows:
                    pending.append(planned.isoformat())
                    if cycle:
                        pending_cycles.append(cycle.id)
                    continue  # Preserve any previously published immutable results.
                watermark = aware(saved.updated_at) if saved else None
                latest = session.scalar(select(func.max(TopicPublication.published_at))
                    .join(FeedRelease, FeedRelease.id == TopicPublication.release_id).where(
                        TopicPublication.topic_id.in_([r['topic_id'] for r in rows]),
                        TopicPublication.published_at <= actual, FeedRelease.status == 'ready'))
                latest = aware(latest) if latest else max(aware(row["published_at"]) for row in rows)
                partial = cycle is None or cycle_has_pending_analysis(session, cycle.id)
                if saved and not force and watermark is not None and latest <= watermark and saved.partial == partial:
                    continue
                selected = rows[:5]
                summary = edition_summary(selected)
                if cycle and cycle.finished_at and cycle.status in {'completed', 'completed_with_errors'}:
                    edited = json.loads(cycle.main_rows_json)
                    if edited and latest <= aware(cycle.finished_at) and all(
                            r['topic_id'] in {candidate['topic_id'] for candidate in rows} for r in edited):
                        selected, summary = edited, cycle.main_summary
                if saved is None:
                    saved = MainEditionSnapshot(scheduled_at=planned)
                    session.add(saved)
                saved.updated_at, saved.cycle_id, saved.status, saved.partial = actual, cycle.id if cycle else None, 'published', partial
                saved.rows_json = json.dumps(selected, ensure_ascii=False, default=lambda v: v.isoformat())
                saved.summary = summary
                changed_editions.append(planned.isoformat())
                if cycle:
                    changed.append(cycle.id)
    return {"status": "updated" if changed_editions else "waiting" if pending else "unchanged",
            "updated_cycles": changed, "updated_editions": changed_editions,
            "no_ready_cycles": pending_cycles, "no_ready_editions": pending}


def publication_overview(session):
    return [{'scheduled_at': s.scheduled_at, 'snapshot_at': s.updated_at, 'state': s.status,
             'cycle_id': s.cycle_id, 'selected_count': len(json.loads(s.rows_json)), 'partial': s.partial}
            for s in session.scalars(select(MainEditionSnapshot).order_by(
                MainEditionSnapshot.scheduled_at.desc()).limit(4))]


def apply_ready_editions(session, editions, day, timezone_name, actual):
    from .briefing import slot_for
    zone = ZoneInfo(timezone_name)
    start = datetime.combine(day, datetime.min.time(), zone).astimezone(UTC)
    for saved in session.scalars(select(MainEditionSnapshot).where(
            MainEditionSnapshot.scheduled_at >= start, MainEditionSnapshot.scheduled_at < start+timedelta(days=1),
            MainEditionSnapshot.scheduled_at <= actual, MainEditionSnapshot.updated_at <= actual)):
        edition = editions[slot_for(saved.scheduled_at, timezone_name)]
        if edition.get('available') and edition.get('updated_at') and aware(edition['updated_at']) > saved.updated_at:
            continue  # A newer completed Manager edit remains authoritative.
        rows = json.loads(saved.rows_json)
        edition.update(top_issues=rows, summary=saved.summary, updated_at=saved.updated_at,
            available=bool(rows), status='ready' if rows else 'empty', managed=True,
            main_snapshot_id=saved.id, manager_cycle_id=saved.cycle_id,
            scheduled_at=saved.scheduled_at, delayed=saved.updated_at > saved.scheduled_at+timedelta(minutes=1),
            partial=saved.partial)


def edition_diagnostics(session, cycle, report, agents, *, now=None):
    """Evidence for the admin dashboard; execution and publication are separate."""
    actual = aware(now or datetime.now(UTC))
    planned = scheduled_at(cycle, report)
    rows = json.loads(cycle.main_rows_json)
    saved = session.scalar(select(MainEditionSnapshot).where(MainEditionSnapshot.scheduled_at == planned)) if planned else None
    snapshot_at = cycle.main_visible_at
    if saved:
        rows, snapshot_at = json.loads(saved.rows_json), saved.updated_at
    counts = {}
    for agent in agents:
        for status, count in agent["pipeline"].get("counts", {}).items():
            counts[status] = counts.get(status, 0) + count
    due = planned is not None and planned <= actual
    visible = due and bool(rows) and snapshot_at is not None and aware(snapshot_at) <= actual
    state = ("published" if visible else "scheduled" if planned and not due
             else "ready_not_selected" if counts.get("ready") else "waiting_analysis")
    return {"state": state, "scheduled_at": planned, "snapshot_at": snapshot_at,
            "selected_count": len(rows), "job_counts": counts,
            "partial": any(counts.get(s) for s in ("queued", "running", "waiting_batch", "failed")),
            "overdue_seconds": max(0, int((actual - planned).total_seconds())) if due and not visible else 0}
