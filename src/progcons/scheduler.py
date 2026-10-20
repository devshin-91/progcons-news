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
    with _schedule_lock(factory) as acquired:
        if acquired:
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


def _scheduled_cycle(settings: Settings, factory, progress=None, status=None) -> dict:
    """Run complete cycles in order; a long cycle never overlaps another."""
    with _schedule_lock(factory) as acquired:
        if not acquired:
            _status(status, "schedule_job_skipped", job=JOB_NAMES["news-cycle"],
                    reason="다른 수집·분석 작업이 실행 중")
            return {"status": "skipped", "reason": "다른 수집·분석 작업이 실행 중"}
        if settings.category_agents_enabled:
            from .category_agents import run_manager_cycle
            return run_manager_cycle(settings, factory, progress=progress)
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


def _scheduled_main_publication(settings: Settings, factory, status=None) -> dict:
    """Warm published snapshots at the boundary without analysis or the cycle lock.

    Reader queries enforce main_visible_at even if this best-effort job is missed.
    A late Manager refreshes again when its snapshot is ready.
    """
    from .feed_cache import refresh_feed_cache

    _status(status, "schedule_job_start", job=JOB_NAMES["main-edition-publication"],
            at=datetime.now(ZoneInfo(settings.feed_timezone)))
    return refresh_feed_cache(factory, settings)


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
    scheduler = BlockingScheduler(timezone=settings.feed_timezone)
    triggers: dict[str, BaseTrigger] = {}
    if settings.llm_routing_mode == "free_first_batch":
        from .llm_batch import resume_waiting_releases, resume_waiting_research, tick
        def batch_tick():
            result = tick(settings)
            with _schedule_lock(factory) as acquired:
                if acquired:
                    resume_waiting_releases(settings, factory, progress=progress)
                    resume_waiting_research(settings, factory, progress=progress)
            return result
        scheduler.add_job(batch_tick, "interval", seconds=settings.llm_batch_poll_seconds,
                          id="llm-batch-tick", max_instances=1, coalesce=True,
                          misfire_grace_time=60)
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
    if settings.auto_analyze_research_topics:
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
            now = datetime.now(timezone)
            for job_id, trigger in triggers.items():
                next_run = trigger.get_next_fire_time(None, now)
                if next_run is not None:
                    _status(status, "schedule_wait", job=JOB_NAMES[job_id], at=next_run)

        def report_event(event) -> None:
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
                report_wait()

        scheduler.add_listener(
            report_event, EVENT_JOB_SUBMITTED | EVENT_JOB_EXECUTED | EVENT_JOB_ERROR,
        )
        _status(status, "schedule_ready", at=datetime.now(timezone))
        report_wait()
    scheduler.start()
