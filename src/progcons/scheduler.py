from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from threading import Lock
from zoneinfo import ZoneInfo

from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED, EVENT_JOB_SUBMITTED
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.base import BaseTrigger
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from .config import Settings
from .db import advisory_lock, build_session_factory
from .pipeline import run_collection_pipeline, run_discovery_pipeline
from .progress import ProgressCallback
from .research_worker import run_research_worker

JOB_NAMES = {
    "llm-batch-tick": "Luna Batch 제출·회수·분석 재개",
    "pipeline-control": "현재 회차 즉시 실행 요청",
    "analysis-recovery": "완료 결과 분석 재개",
    "paid-backup": "기존 정책의 유료 비상 백업",
    "admin-status": "운영 상태 저장",
    "main-snapshot-refresh": "주요 이슈 완료 결과 반영",
    "news-cycle": "수집·이슈 탐지·분석·게시",
    "immediate-cycle": "수집·이슈 탐지·분석·게시",
    "hourly-collection": "기사·댓글 수집",
    "immediate-collection": "기사·댓글 수집",
    "topic-discovery-and-public-analysis": "이슈 탐지·공개 분석",
    "bounded-research-worker": "연구 코호트 분석",
    "main-edition-publication": "주요 이슈 정시 공개",
}
SCHEDULE_LOCK = "progcons-scheduled-collection-analysis"
SCHEDULE_MUTEX = Lock()


def _status(callback: ProgressCallback | None, event: str, **details) -> None:
    if callback is not None:
        callback({"event": event, **details})


@contextmanager
def _schedule_lock(factory, *, wait: bool = False):
    """Prevent collection and analysis overlap in this process and across PostgreSQL workers."""
    if not SCHEDULE_MUTEX.acquire(blocking=wait):
        yield False
        return
    try:
        with advisory_lock(factory, SCHEDULE_LOCK, wait=wait) as acquired:
            yield acquired
    finally:
        SCHEDULE_MUTEX.release()


def _scheduled_collection(
    settings: Settings,
    factory,
    progress: ProgressCallback | None = None,
    status: ProgressCallback | None = None,
) -> dict:
    from .recovery_mode import hold_new_work
    held = hold_new_work(settings, status, job='hourly-collection')
    if held:
        return held
    with _schedule_lock(factory) as acquired:
        if acquired:
            held = hold_new_work(settings, status, job='hourly-collection')
            if held:
                return held
            _status(
                status, "schedule_job_start", job=JOB_NAMES["hourly-collection"],
                at=datetime.now(ZoneInfo(settings.feed_timezone)),
            )
            return run_collection_pipeline(settings, factory, progress=progress)
        else:
            _status(
                status, "schedule_job_skipped", job=JOB_NAMES["hourly-collection"],
                reason="다른 수집·분석 작업이 실행 중",
            )
            return {"status": "skipped", "reason": "다른 수집·분석 작업이 실행 중"}


def _scheduled_discovery(
    settings: Settings,
    factory,
    progress: ProgressCallback | None = None,
    status: ProgressCallback | None = None,
) -> None:
    def analyze_stored_data() -> None:
        from .recovery_mode import hold_new_work
        if hold_new_work(settings, status, job='topic-discovery-and-public-analysis'):
            return
        _status(
            status, "schedule_job_start", job=JOB_NAMES["topic-discovery-and-public-analysis"],
            at=datetime.now(ZoneInfo(settings.feed_timezone)),
        )
        result = run_discovery_pipeline(
            settings, factory, collect_comments=False, analyze=True, progress=progress
        )
        publishing = result.get("publishing", {})
        if publishing.get("status") in {"skipped", "blocked"}:
            _status(
                status,
                "schedule_publishing_result",
                status=publishing["status"],
                reason=publishing.get("reason", "분석 대상 없음"),
            )

    with _schedule_lock(factory) as acquired:
        if acquired:
            analyze_stored_data()
            return
    _status(status, "schedule_job_wait", job=JOB_NAMES["topic-discovery-and-public-analysis"])
    with _schedule_lock(factory, wait=True) as acquired:
        if acquired:
            analyze_stored_data()
        else:
            _status(
                status, "schedule_job_skipped",
                job=JOB_NAMES["topic-discovery-and-public-analysis"],
                reason="다른 수집·분석 작업이 실행 중",
            )


def _scheduled_cycle(settings: Settings, factory, progress=None, status=None,
                     expected_window=None, request_expires_at=None, resume_collection=None) -> dict:
    """Run complete cycles in order; a long cycle never overlaps another."""
    from .recovery_mode import hold_new_work
    held = hold_new_work(settings, status, job='news-cycle')
    if held:
        return held
    with _schedule_lock(factory, wait=True) as acquired:
        held = hold_new_work(settings, status, job='news-cycle')
        if held:
            return held
        if not acquired:
            _status(status, "schedule_job_skipped", job=JOB_NAMES["news-cycle"],
                    reason="다른 수집·분석 작업이 실행 중")
            return {"status": "skipped", "reason": "다른 수집·분석 작업이 실행 중"}
        if expected_window is not None:
            from .briefing import aware
            from .category_agents import CycleWindow
            actual = datetime.now(ZoneInfo(settings.feed_timezone))
            from .fresh_policy import manager_window
            window = manager_window(settings, actual) or CycleWindow.at(actual, settings.feed_timezone, settings.manager_cycle_hours,
                fixed_briefing=settings.manager_fixed_briefing_schedule and settings.manager_cycle_hours == 6)
            if (aware(window.start) != aware(expected_window) or
                    request_expires_at is not None and actual >= request_expires_at):
                return {"status": "expired", "reason": "requested_window_or_time_budget_expired"}
        if settings.category_agents_enabled:
            from .category_agents import run_manager_cycle
            return run_manager_cycle(settings, factory, progress=progress,
                **({'resume_collection': resume_collection} if resume_collection else {}))
        _status(status, "schedule_job_start", job="기사·댓글 수집",
                at=datetime.now(ZoneInfo(settings.feed_timezone)))
        collection = run_collection_pipeline(settings, factory, progress=progress)
        _status(status, "schedule_job_start", job="이슈 탐지·공개 분석",
                at=datetime.now(ZoneInfo(settings.feed_timezone)))
        result = run_discovery_pipeline(settings, factory, collect_comments=False,
                                        analyze=True, progress=progress)
        publishing = result.get("publishing", {})
        if publishing.get("status") in {"skipped", "blocked"}:
            _status(status, "schedule_publishing_result", status=publishing["status"],
                    reason=publishing.get("reason", "분석 대상 없음"))
        return {"collection": collection, "discovery": result}


def _scheduled_research(
    settings: Settings,
    factory,
    progress: ProgressCallback | None = None,
    status: ProgressCallback | None = None,
) -> None:
    from .recovery_mode import hold_new_work
    held = hold_new_work(settings, status, job='bounded-research-worker')
    if held:
        return held
    _status(
        status, "schedule_job_start", job=JOB_NAMES["bounded-research-worker"],
        at=datetime.now(ZoneInfo(settings.feed_timezone)),
    )
    run_research_worker(
        settings,
        factory,
        limit=settings.research_topics_per_run,
        progress=progress,
    )


def _scheduled_main_publication(settings: Settings, factory, status=None, *, refresh_unchanged=True) -> dict:
    """Warm published snapshots at the boundary without analysis or the cycle lock.

    Reader queries enforce main_visible_at even if this best-effort job is missed.
    A late Manager refreshes again when its snapshot is ready.
    """
    from .feed_cache import refresh_feed_cache
    from .main_publication import refresh_main_snapshots

    _status(status, "schedule_job_start", job=JOB_NAMES["main-edition-publication"],
            at=datetime.now(ZoneInfo(settings.feed_timezone)))
    snapshot = refresh_main_snapshots(settings, factory)
    cache = (refresh_feed_cache(factory, settings) if refresh_unchanged or snapshot.get('updated_editions') or snapshot.get('updated_cycles')
             else {'status': 'unchanged'})
    return {"snapshot": snapshot, "cache": cache}


def run_scheduler(
    settings: Settings,
    progress: ProgressCallback | None = None,
    status: ProgressCallback | None = None,
    run_now_at: datetime | None = None,
) -> None:
    from .rights import require_live_data

    require_live_data(settings)
    if run_now_at is not None and run_now_at.tzinfo is None:
        raise ValueError("run_now_at은 시간대가 포함되어야 합니다.")
    factory = build_session_factory(settings.database_url)
    from .admin_status import update_admin_status
    update_admin_status(settings, factory)
    scheduler = BlockingScheduler(timezone=settings.feed_timezone)
    triggers: dict[str, BaseTrigger] = {}
    from .control_requests import consume
    scheduler.add_job(consume, "interval", seconds=2,
        kwargs={"settings": settings, "factory": factory, "progress": progress},
        id="pipeline-control", max_instances=1, coalesce=True, misfire_grace_time=60)
    if settings.llm_routing_mode == "free_first_batch":
        from .llm_batch import run_analysis_recovery, run_batch_cycle, run_paid_backups
        from .operations_policy import current as operations_policy
        operations = operations_policy(settings)
        continuation_poll = operations['recovery_poll_seconds'] if operations else settings.llm_batch_poll_seconds
        def batch_tick():
            return run_batch_cycle(settings, factory, progress=progress, resume=False, lightweight=True)
        scheduler.add_job(batch_tick, "interval", seconds=settings.llm_batch_poll_seconds,
                          id="llm-batch-tick", max_instances=1, coalesce=True,
                          misfire_grace_time=60)
        scheduler.add_job(run_analysis_recovery, "interval", seconds=continuation_poll,
                          kwargs={"settings": settings, "factory": factory, "progress": progress},
                          id="analysis-recovery", max_instances=1, coalesce=True, misfire_grace_time=60)
        scheduler.add_job(run_paid_backups, "interval", seconds=continuation_poll,
                          args=[settings], id="paid-backup", max_instances=1, coalesce=True)
    scheduler.add_job(update_admin_status, "interval", seconds=15,
                      args=[settings, factory], id="admin-status", max_instances=1, coalesce=True)
    scheduler.add_job(_scheduled_main_publication, "interval", seconds=60,
                      kwargs={"settings": settings, "factory": factory, "refresh_unchanged": False},
                      id="main-snapshot-refresh", max_instances=1, coalesce=True)
    fixed = settings.category_agents_enabled and settings.manager_fixed_briefing_schedule and settings.manager_cycle_hours == 6
    cycle_trigger = CronTrigger(hour="3,9,15,21" if fixed else f"*/{settings.manager_cycle_hours}",
                               minute=0, timezone=settings.feed_timezone)
    triggers["news-cycle"] = cycle_trigger
    scheduler.add_job(
        _scheduled_cycle, cycle_trigger,
        kwargs={"settings": settings, "factory": factory, "progress": progress, "status": status},
        id="news-cycle", max_instances=1, coalesce=True, misfire_grace_time=300,
    )
    if fixed:
        main_trigger = CronTrigger(hour="0,6,12,18", minute=0, timezone=settings.feed_timezone)
        triggers["main-edition-publication"] = main_trigger
        scheduler.add_job(_scheduled_main_publication, main_trigger,
            kwargs={"settings": settings, "factory": factory, "status": status},
            id="main-edition-publication", max_instances=1, coalesce=True, misfire_grace_time=300)
    if run_now_at is not None:
        scheduler.add_job(
            _scheduled_cycle, DateTrigger(run_date=run_now_at, timezone=settings.feed_timezone),
            kwargs={"settings": settings, "factory": factory, "progress": progress, "status": status},
            id="immediate-cycle", max_instances=1, coalesce=True, misfire_grace_time=None,
        )
    from .operations_policy import current as operations_policy
    if settings.auto_analyze_research_topics and not operations_policy(settings):
        research_trigger = CronTrigger(
            hour=f"*/{settings.research_refresh_hours}",
            minute=settings.research_schedule_minute,
            timezone=settings.feed_timezone,
        )
        triggers["bounded-research-worker"] = research_trigger
        scheduler.add_job(
            _scheduled_research,
            research_trigger,
            kwargs={
                "settings": settings,
                "factory": factory,
                "progress": progress,
                "status": status,
            },
            id="bounded-research-worker",
            max_instances=1,
            coalesce=True,
        )
    if status is not None:
        timezone = ZoneInfo(settings.feed_timezone)

        def report_wait() -> None:
            from .recovery_mode import current
            mode = current(settings)
            now = datetime.now(timezone)
            for job_id, trigger in triggers.items():
                if mode and mode.get('enabled') and job_id in {'news-cycle','bounded-research-worker'}:
                    continue
                next_run = trigger.get_next_fire_time(None, now)
                if next_run is not None:
                    _status(status, "schedule_wait", job=JOB_NAMES[job_id], at=next_run)

        def report_event(event) -> None:
            from .recovery_mode import current
            mode = current(settings)
            if (mode and mode.get('enabled') and event.job_id in
                    {'news-cycle','immediate-cycle','bounded-research-worker'} and event.code != EVENT_JOB_ERROR):
                return
            # Idle 2-second request polling must not look like repeated analysis.
            if event.job_id in {"admin-status", "pipeline-control"} and event.code != EVENT_JOB_ERROR:
                return
            maintenance = event.job_id in {'llm-batch-tick', 'analysis-recovery', 'paid-backup', 'main-snapshot-refresh'}
            if maintenance and event.code == EVENT_JOB_SUBMITTED:
                return
            if maintenance and event.code == EVENT_JOB_EXECUTED and not maintenance_changed(getattr(event, 'retval', None)):
                return
            if event.code == EVENT_JOB_SUBMITTED:
                for scheduled_at in event.scheduled_run_times:
                    _status(
                        status, "schedule_job_due", job=JOB_NAMES[event.job_id],
                        at=scheduled_at.astimezone(timezone),
                    )
            elif event.code in (EVENT_JOB_EXECUTED, EVENT_JOB_ERROR):
                _status(
                    status, "schedule_job_end", job=JOB_NAMES[event.job_id],
                    at=datetime.now(timezone), failed=event.code == EVENT_JOB_ERROR,
                )
                if not maintenance:
                    report_wait()

        scheduler.add_listener(
            report_event, EVENT_JOB_SUBMITTED | EVENT_JOB_EXECUTED | EVENT_JOB_ERROR,
        )
        _status(status, "schedule_ready", at=datetime.now(timezone))
        report_wait()
    scheduler.start()


def maintenance_changed(value):
    """Only observable progress/errors deserve a successful maintenance log line."""
    if not isinstance(value, dict):
        return False
    keys={'submitted','completed','failed','unknown','errors','ready','updated_editions','updated_cycles'}
    if any(value.get(key) for key in keys):
        return True
    return any(maintenance_changed(item) for key,item in value.items()
               if key in {'paid_backup','editorial_resume','snapshot','editorial_refresh'}) or any(
        maintenance_changed(item) for item in value.get('resumed',[]) if isinstance(item,dict))
