"""Expected schedule and observed systemd service state; no job execution."""
from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta

from apscheduler.triggers.cron import CronTrigger


def service_status():
    try:
        result = subprocess.run(
            ["systemctl", "show", "progcons-cloud-schedule.service", "--no-pager",
             "--property=ActiveState,SubState,MainPID,UnitFileState"],
            capture_output=True, text=True, timeout=2, check=False)
        if result.returncode:
            return {"state": "unknown", "reason": "systemctl_unavailable"}
        values = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        return {"state": values.get("ActiveState", "unknown"),
                "substate": values.get("SubState"), "pid": int(values.get("MainPID", 0)),
                "enabled": values.get("UnitFileState") in {"enabled", "enabled-runtime"}}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {"state": "unknown", "reason": "systemctl_unavailable"}


def schedule_status(settings, *, now=None, probe=None):
    actual = now or datetime.now(UTC)
    if actual.tzinfo is None:
        raise ValueError("schedule_time_requires_timezone")
    fixed = (settings.category_agents_enabled and settings.manager_fixed_briefing_schedule
             and settings.manager_cycle_hours == 6)
    trigger = CronTrigger(hour="3,9,15,21" if fixed else f"*/{settings.manager_cycle_hours}",
                          minute=0, timezone=settings.feed_timezone)
    start = trigger.get_next_fire_time(None, actual + timedelta(microseconds=1))
    publication = (CronTrigger(hour="0,6,12,18", minute=0, timezone=settings.feed_timezone)
                   .get_next_fire_time(None, start)) if fixed else None
    from .recovery_mode import current
    mode = current(settings)
    paused = bool(mode and mode.get('enabled'))
    return {"observed_at": actual.isoformat(), "timezone": settings.feed_timezone,
            "service": (probe or service_status)(), "fixed_schedule": fixed,
            "next_cycle_at": None if paused else start.isoformat(),
            "configured_next_cycle_at": start.isoformat(),
            "recovery_only": mode if paused else None,
            "regular_cycles_paused": paused,
            "next_publication_at": publication.isoformat() if publication else None,
            "timing_source": "configured_cron_not_completion_prediction",
            "note": ("정규 회차 보류 · 선택 회차 복구 전용. 정규 재개는 명시적으로 요청하세요." if paused else
                     "설정상 예정 시각입니다. 실제 시작·분석 완료·게시 결과는 각각 확인해야 합니다.")}


def schedule_observation(snapshot, start_at, publish_at, *, now=None):
    """Watch a particular future slot; never mistake old recovery for its execution."""
    actual = now or datetime.now(UTC)
    cycle = None
    for candidate in snapshot.get("cycles", []):
        try:
            key = datetime.fromisoformat(candidate["window_key"])
        except (KeyError, TypeError, ValueError):
            continue
        if key == start_at:
            cycle = candidate
            break
    counts, jobs = {}, []
    if cycle:
        for agent in cycle.get("agents", []):
            for job in agent.get("pipeline", {}).get("jobs", []):
                counts[job["status"]] = counts.get(job["status"], 0) + 1
                if job["status"] not in {"ready", "excluded"}:
                    jobs.append({"topic_id": job["topic_id"], "category": agent["category"],
                                 "label": agent.get("label", agent["category"]),
                                 "status": job["status"], "error": job.get("error"),
                                 "stages": job.get("llm_stages", {})})
    publication = None
    if publish_at:
        publication = next((p for p in snapshot.get("main_publications", [])
                            if datetime.fromisoformat(str(p["scheduled_at"])) == publish_at), None)
    state = ("REGULAR_CYCLE_HELD" if snapshot.get("schedule", {}).get("regular_cycles_paused") and not cycle else
             "SCHEDULED_WAIT" if actual < start_at and not cycle else
             "START_UNCONFIRMED" if not cycle and actual >= start_at + timedelta(minutes=5) else
             "AWAITING_START_RECORD" if not cycle else "CYCLE_OBSERVED")
    publication_state = ("NOT_FIXED" if not publish_at else "SCHEDULED_WAIT" if actual < publish_at else
                         "PUBLICATION_OBSERVED" if publication and publication.get("state") == "published"
                         and publication.get("selected_count", 0) else
                         "PUBLICATION_UNCONFIRMED")
    return {"observed_at": snapshot.get("observed_at", actual.isoformat()), "state": state,
            "target_cycle_at": start_at.isoformat(),
            "target_publication_at": publish_at.isoformat() if publish_at else None,
            "cycle_id": cycle.get("cycle_id") if cycle else None,
            "cycle_status": cycle.get("status") if cycle else None,
            "cycle_phase": cycle.get("phase") if cycle else None,
            "counts": counts, "pending": jobs, "publication": publication,
            "publication_state": publication_state,
            "schedule": snapshot.get("schedule", {}),
            "full_cycle_verified": False,
            "note": "게시 존재·새 회차 실행을 따로 관찰합니다. 이 상태만으로 정시 전체 완료를 판정하지 않습니다."}
