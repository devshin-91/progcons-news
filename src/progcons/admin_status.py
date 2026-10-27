"""Worker-published, sanitized status; the web account never reads router SQLite."""
from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path


def publish_admin_status(settings, factory):
    path = settings.admin_pipeline_status_file
    if path is None:
        return {"status": "disabled"}
    from .pipeline_status import pipeline_snapshot

    payload = {"version": 1, **pipeline_snapshot(settings, factory)}
    # An explicitly configured parent must be prepared by deployment. Do not
    # create a world-readable fallback directory or grant raw SQLite access.
    if not path.parent.is_dir() or path.is_symlink():
        raise RuntimeError("admin_status_parent_not_prepared_or_symlink")
    fd, name = tempfile.mkstemp(prefix=".pipeline-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(payload, output, ensure_ascii=False, default=lambda v: v.isoformat())
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        temporary.chmod(0o640)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return {"status": "saved", "observed_at": payload["observed_at"]}


def update_admin_status(settings, factory):
    """A monitoring failure must be visible without stopping analysis recovery."""
    try:
        return publish_admin_status(settings, factory)
    except Exception as exc:  # noqa: BLE001 - no raw settings or error bodies in operation logs
        import logging
        logging.getLogger(__name__).warning("admin_status_update_failed: %s", type(exc).__name__)
        return {"status": "failed", "error_type": type(exc).__name__}


def admin_dashboard(settings, factory):
    from .category_agents import manager_dashboard
    from .dashboard_progress import selected_ids
    path = settings.admin_pipeline_status_file
    stored = None
    try:
        if path and not path.is_symlink() and path.stat().st_size <= 5_000_000:
            candidate = json.loads(path.read_text(encoding="utf-8"))
            if candidate.get('version') == 1 and isinstance(candidate.get('llm'), dict):
                stored = candidate
    except (OSError, ValueError, AttributeError):
        pass
    mode = (stored or {}).get('recovery_only_mode')
    dashboard = manager_dashboard(factory, limit=10, cycle_ids=selected_ids(mode))
    dashboard['recovery_only_mode'] = mode
    dashboard['dashboard_version'] = 47
    dashboard['database_observed_at'] = datetime.now(UTC).isoformat()
    from .cycle_timing import cycle_timing
    for cycle in dashboard['cycles']:
        cycle['timing'] = cycle_timing(settings, cycle)
    path = settings.admin_pipeline_status_file
    if path is None:
        return {**dashboard, "llm": {"state": "not_configured"}}
    try:
        if path.is_symlink() or path.stat().st_size > 5_000_000:
            raise ValueError("invalid_admin_status_file")
        stored = stored or json.loads(path.read_text(encoding="utf-8"))
        if stored.get("version") != 1 or not isinstance(stored.get("llm"), dict):
            raise ValueError("invalid_admin_status_format")
        stamp = datetime.fromisoformat(stored["observed_at"])
        if stamp.tzinfo is None:
            raise ValueError("admin_status_timestamp_requires_timezone")
        age = max(0, int((datetime.now(UTC) - stamp).total_seconds()))
        dashboard["llm"] = {**stored["llm"], "source": "worker_snapshot",
                            "observed_at": stored["observed_at"], "age_seconds": age,
                            "stale": age > 60}
        if isinstance(stored.get("schedule"), dict):
            dashboard["schedule"] = {**stored["schedule"], "age_seconds": age,
                                     "stale": age > 120}
        # PostgreSQL remains live; merge only saved LLM stage metadata, never
        # replace today's job status with a stale Manager/Agent execution row.
        jobs = {(c['cycle_id'], a.get('pipeline', {}).get('release_id'), j['topic_id']): j
                for c in stored.get("cycles", []) for a in c.get("agents", [])
                for j in a.get("pipeline", {}).get("jobs", [])}
        for cycle in dashboard["cycles"]:
            tasks = [t for t in stored['llm'].get('editorial', []) if t['cycle_id'] == cycle['cycle_id']]
            # Elapsed time and live PostgreSQL jobs are recomputed; stale snapshots
            # can only keep an editorial task pending until the worker refreshes.
            cycle['timing'] = cycle_timing(settings, cycle, editorial=tasks)
            cycle['timing']['editorial_snapshot_stale'] = dashboard['llm']['stale']
            for agent in cycle["agents"]:
                for job in agent.get("pipeline", {}).get("jobs", []):
                    saved = jobs.get((cycle["cycle_id"], agent.get("pipeline", {}).get("release_id"), job["topic_id"]), {})
                    # Do not attach an old job/input/request's progress to a changed live job.
                    if saved.get('job_id') != job.get('job_id') or saved.get('input_hash') != job.get('input_hash'):
                        continue
                    if saved.get('request_key') != job.get('request_key'):
                        continue
                    for field in ("llm", "llm_stages", "article_requests", "analysis_progress", "pending_reason"):
                        if field in saved:
                            job[field] = saved[field]
        from .fresh_policy import annotate_cycles
        annotate_cycles(dashboard, dashboard['llm'].get('fresh_canary'))
        return dashboard
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {**dashboard, "llm": {"state": "snapshot_unavailable", "source": "worker_snapshot"}}
