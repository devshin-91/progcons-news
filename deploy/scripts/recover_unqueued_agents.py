"""Register saved candidates stranded before an analysis slot; never infer."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "diagnostics"))
from batchcheck.common import Report, load_environment, write_json


def recover(settings, factory, report, *, apply=False):
    from sqlalchemy import select

    from progcons.agent_queue import prepare_agent_release
    from progcons.db import advisory_lock, session_scope
    from progcons.models import CategoryAgentRun, ManagerCycle
    from progcons.scheduler import _schedule_lock

    candidates, results = [], []
    with _schedule_lock(factory) as schedule, advisory_lock(factory, "progcons-category-manager") as manager:
        if not schedule or not manager:
            raise RuntimeError("active_worker_lock_recovery_refused")
        with session_scope(factory) as session:
            for agent, cycle in session.execute(select(CategoryAgentRun, ManagerCycle).join(
                    ManagerCycle, CategoryAgentRun.cycle_id == ManagerCycle.id).where(
                    CategoryAgentRun.status == "timeout", ManagerCycle.status != "running")):
                detail = json.loads(agent.report_json)
                stop = detail.get("stop_detail") or {}
                if (detail.get("release_id") or not detail.get("topic_ids") or
                    stop.get("cause") != "cycle_budget_exceeded" or
                    stop.get("phase") not in {"waiting_for_analysis_turn", "waiting_for_family_registration"}):
                    continue
                candidates.append({"cycle_id": cycle.id, "category": agent.category,
                                   "topic_ids": detail["topic_ids"], "report_before": detail})
        write_json(report.path / "agents-before.json", candidates)
        if apply:
            for candidate in candidates:
                fields = prepare_agent_release(factory, settings, candidate["cycle_id"],
                                                candidate["category"], candidate["topic_ids"])
                results.append({"cycle_id": candidate["cycle_id"], "category": candidate["category"], **fields})
    return {"applied": apply, "eligible_agents": len(candidates), "results": results, "provider_calls": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    from check_scheduler_exclusive import main as ensure_idle
    from install_provider_patch import ensure_paused
    ensure_paused()
    ensure_idle()
    root = Path(__file__).resolve().parents[2]
    settings = load_environment(root, require_openai=False)
    from progcons.db import build_session_factory
    factory = build_session_factory(settings.database_url, create_schema=False)
    report = Report(root, "recover-unqueued-agents")
    try:
        result = recover(settings, factory, report, apply=args.apply)
        report.save("PASS", **result)
        report.event("recovery_finished", **result, report=str(report.path / "report.json"))
    finally:
        factory.kw["bind"].dispose()


if __name__ == "__main__":
    main()
