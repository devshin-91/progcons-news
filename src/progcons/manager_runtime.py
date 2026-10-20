"""Manager liveness and state reconciliation after a verified process-tree stop."""
from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy import select, update

from .api_limits import _alive
from .config import Settings
from .db import advisory_lock, build_session_factory, session_scope
from .models import AnalysisJob, CategoryAgentRun, ManagerCycle
from .runtime_logs import RuntimeLog


def owner_stopped(cycle):
    owner = json.loads(cycle.report_json).get("runtime", {}).get("manager_pid")
    return cycle.status == "running" and owner is not None and not _alive(owner)


def manager_heartbeat(factory):
    """Small read-only payload; report bodies remain on the 60-second refresh."""
    with session_scope(factory) as session:
        cycles = list(session.scalars(select(ManagerCycle).order_by(ManagerCycle.id.desc()).limit(10)))
        output = []
        for cycle in cycles:
            stopped = owner_stopped(cycle)
            agents = session.execute(select(CategoryAgentRun.category, CategoryAgentRun.status,
                CategoryAgentRun.phase, CategoryAgentRun.updated_at).where(CategoryAgentRun.cycle_id == cycle.id))
            output.append({"cycle_id": cycle.id, "status": "interrupted" if stopped else cycle.status,
                "phase": "stopped" if stopped else cycle.phase,
                "agents": [{"category": category,
                    "status": "interrupted" if stopped and status in {"waiting", "running"} else status,
                    "phase": "stopped" if stopped and status in {"waiting", "running"} else phase,
                    "updated_at": updated_at} for category, status, phase, updated_at in agents]})
    return {"cycles": output}


def interrupt_manager_cycles(factory, settings, manager_pid, *, reason="백그라운드 작업 중지"):
    """Persist a confirmed stopped owner's state; never interrupt a live Manager."""
    from .category_agents import CATEGORIES
    from .feed_cache import refresh_feed_cache
    from .publishing import finalize_release
    if _alive(manager_pid):
        raise ValueError("Manager 프로세스가 아직 실행 중이므로 DB 중지 상태를 기록하지 않았습니다.")
    releases, affected = set(), []
    with advisory_lock(factory, "progcons-category-manager") as acquired:
        if not acquired:
            return {"status": "busy", "cycles": []}
        with session_scope(factory) as session:
            for cycle in session.scalars(select(ManagerCycle).where(ManagerCycle.status == "running")):
                report = json.loads(cycle.report_json)
                owner = report.get("runtime", {}).get("manager_pid")
                # Acquiring the PostgreSQL lock also proves a legacy owner has exited.
                if owner != manager_pid and (owner is not None or factory.kw["bind"].dialect.name != "postgresql"):
                    continue
                cycle.status, cycle.phase = "interrupted", "stopped"
                cycle.finished_at = datetime.now(UTC)
                report.setdefault("events", []).append({"event": "manager_stopped", "actor": "manager", "message": reason})
                report.setdefault("errors", []).append(reason)
                cycle.report_json = json.dumps(report, ensure_ascii=False)
                affected.append(cycle.id)
                for agent in session.scalars(select(CategoryAgentRun).where(CategoryAgentRun.cycle_id == cycle.id)):
                    if agent.status not in {"waiting", "running"}:
                        continue
                    agent.status, agent.phase = "interrupted", "stopped"
                    agent.finished_at = agent.updated_at = datetime.now(UTC)
                    detail = json.loads(agent.report_json)
                    detail.setdefault("errors", []).append(reason)
                    release_id = detail.get("release_id")
                    if release_id:
                        releases.add(release_id)
                        session.execute(update(AnalysisJob).where(AnalysisJob.release_id == release_id,
                            AnalysisJob.status.in_({"queued", "running"})).values(status="failed",
                                error=reason, finished_at=datetime.now(UTC)))
                    agent.report_json = json.dumps(detail, ensure_ascii=False)
                    RuntimeLog(settings, "agent", category=agent.category, cycle_id=cycle.id).write(
                        "agent_stopped", message=reason, actor="manager", status="interrupted", level="WARNING")
                RuntimeLog(settings, "manager", cycle_id=cycle.id).write(
                    "manager_stopped", message=reason, actor="manager", status="interrupted", level="WARNING")
            session.execute(update(AnalysisJob).where(
                AnalysisJob.worker_id.in_([f"agent:{cycle}:{category}" for cycle in affected for category in CATEGORIES]),
                AnalysisJob.status == "running").values(status="failed", error=reason, finished_at=datetime.now(UTC)))
        for release in releases:
            finalize_release(factory, release)
        if affected:
            refresh_feed_cache(factory, settings)
    return {"status": "interrupted", "cycles": affected}


def sync_background_stop(manager_pid, job):
    settings = Settings()
    factory = build_session_factory(settings.database_url, create_schema=False)
    try:
        return interrupt_manager_cycles(factory, settings, manager_pid,
            reason=f"background stop {job}: 운영자가 작업을 중지했습니다.")
    finally:
        factory.kw["bind"].dispose()
