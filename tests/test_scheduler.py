from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from apscheduler.events import EVENT_JOB_EXECUTED, EVENT_JOB_SUBMITTED

import progcons.scheduler as scheduler_module
from progcons.config import Settings
from progcons.db import build_session_factory
from progcons.scheduler import run_scheduler


def test_scheduler_registers_research_as_an_independent_bounded_job(tmp_path, monkeypatch):
    jobs = []

    class FakeScheduler:
        def __init__(self, *, timezone):
            self.timezone = timezone

        def add_job(self, function, trigger, **kwargs):
            jobs.append((function, trigger, kwargs))

        def start(self):
            return None

    monkeypatch.setattr("progcons.scheduler.BlockingScheduler", FakeScheduler)
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'scheduler.db'}",
        auto_analyze_research_topics=True,
        research_topics_per_run=2,
        research_refresh_hours=6,
        research_schedule_minute=20,
    )

    run_scheduler(settings)

    by_id = {job[2]["id"]: job for job in jobs}
    assert set(by_id) == {
        "news-cycle",
        "main-edition-publication",
        "bounded-research-worker",
        "admin-status",
        "main-snapshot-refresh",
        "pipeline-control",
    }
    assert by_id["news-cycle"][2]["misfire_grace_time"] == 300
    assert by_id["news-cycle"][2]["max_instances"] == 1
    research_kwargs = by_id["bounded-research-worker"][2]
    assert research_kwargs["max_instances"] == 1
    assert research_kwargs["coalesce"] is True


def test_wait_and_due_messages_report_seoul_schedule_not_silent_idle(tmp_path, monkeypatch):
    timezone = ZoneInfo("Asia/Seoul")
    started_at = datetime(2026, 9, 25, 11, 38, tzinfo=timezone)
    due_at = datetime(2026, 9, 25, 15, 0, tzinfo=timezone)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return started_at.astimezone(tz)

    class FakeScheduler:
        def __init__(self, *, timezone):
            self.listener = None

        def add_job(self, function, trigger, **kwargs):
            return None

        def add_listener(self, listener, mask):
            assert mask & EVENT_JOB_SUBMITTED
            self.listener = listener

        def start(self):
            self.listener(SimpleNamespace(
                code=EVENT_JOB_SUBMITTED,
                job_id="news-cycle",
                scheduled_run_times=[due_at],
            ))
            self.listener(SimpleNamespace(
                code=EVENT_JOB_EXECUTED,
                job_id="news-cycle",
            ))

    monkeypatch.setattr(scheduler_module, "BlockingScheduler", FakeScheduler)
    monkeypatch.setattr(scheduler_module, "datetime", FrozenDatetime)
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'scheduler-status.db'}",
    )
    events = []

    run_scheduler(settings, status=events.append)

    waits = {event["job"]: event["at"] for event in events if event["event"] == "schedule_wait"}
    assert waits["수집·이슈 탐지·분석·게시"] == due_at
    assert any(
        event["event"] == "schedule_job_due" and event["at"] == due_at
        for event in events
    )
    assert any(event["event"] == "schedule_job_end" for event in events)


def test_run_now_does_not_shift_fixed_briefing_clock(tmp_path, monkeypatch):
    jobs = {}
    class FakeScheduler:
        def __init__(self, **kwargs):
            pass
        def add_job(self, function, trigger, **kwargs):
            jobs[kwargs["id"]] = trigger
        def start(self):
            pass
    monkeypatch.setattr(scheduler_module, "BlockingScheduler", FakeScheduler)
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'cron.db'}")
    tz = ZoneInfo("Asia/Seoul")
    start = datetime(2026, 10, 10, 15, 10, tzinfo=tz)
    run_scheduler(settings, run_now_at=start)
    assert set(jobs) == {"news-cycle", "immediate-cycle", "main-edition-publication",
                         "admin-status", "main-snapshot-refresh", "pipeline-control"}
    assert jobs["immediate-cycle"].get_next_fire_time(None, start) == start
    assert jobs["news-cycle"].get_next_fire_time(None, start) == datetime(2026, 10, 10, 21, tzinfo=tz)
    assert jobs["news-cycle"].get_next_fire_time(None, datetime(2026, 10, 10, 23, tzinfo=tz)) == datetime(2026, 10, 11, 3, tzinfo=tz)


def test_two_hour_cycle_collects_then_analyzes_under_one_lock(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, category_agents_enabled=False, database_url=f"sqlite:///{tmp_path / 'cycle.db'}")
    calls = []
    monkeypatch.setattr(scheduler_module, "run_collection_pipeline", lambda *a, **k: calls.append("collection") or {})
    monkeypatch.setattr(scheduler_module, "run_discovery_pipeline", lambda *a, **k: calls.append((k["collect_comments"], k["analyze"])) or {})
    scheduler_module._scheduled_cycle(settings, build_session_factory(settings.database_url))
    assert calls == ["collection", (False, True)]


def test_scheduled_collection_and_analysis_do_not_repeat_each_others_work(
    tmp_path, monkeypatch
):
    settings = Settings(
        _env_file=None, database_url=f"sqlite:///{tmp_path / 'separate-jobs.db'}",
        auto_analyze_topics=False,
    )
    factory = build_session_factory(settings.database_url)
    calls = []
    monkeypatch.setattr(
        scheduler_module, "run_collection_pipeline",
        lambda *_args, **_kwargs: calls.append("collect") or {"status": "completed"},
    )

    def analyze(*_args, **kwargs):
        calls.append((kwargs["collect_comments"], kwargs["analyze"]))
        return {"publishing": {"status": "completed"}}

    monkeypatch.setattr(scheduler_module, "run_discovery_pipeline", analyze)

    scheduler_module._scheduled_collection(settings, factory)
    scheduler_module._scheduled_discovery(settings, factory)

    assert calls == ["collect", (False, True)]


def test_collection_and_analysis_share_a_nonblocking_schedule_lock(monkeypatch):
    settings = Settings(_env_file=None)
    lock_names = []
    events = []

    @contextmanager
    def busy_lock(_factory, name, **_kwargs):
        lock_names.append(name)
        yield False

    monkeypatch.setattr(scheduler_module, "advisory_lock", busy_lock)
    collection = scheduler_module._scheduled_collection(
        settings, object(), status=events.append
    )
    scheduler_module._scheduled_discovery(settings, object(), status=events.append)

    assert collection["status"] == "skipped"
    assert lock_names == [scheduler_module.SCHEDULE_LOCK] * 3
    assert [event["event"] for event in events] == [
        "schedule_job_skipped", "schedule_job_wait", "schedule_job_skipped",
    ]


def test_two_am_analysis_waits_for_collection_then_analyzes(monkeypatch):
    settings = Settings(_env_file=None, auto_analyze_topics=False)
    lock_modes = []
    calls = []
    events = []

    @contextmanager
    def busy_then_free(_factory, *, wait=False):
        lock_modes.append(wait)
        yield wait

    monkeypatch.setattr(scheduler_module, "_schedule_lock", busy_then_free)
    monkeypatch.setattr(
        scheduler_module, "run_discovery_pipeline",
        lambda *_args, **kwargs: calls.append(kwargs) or {"publishing": {"status": "completed"}},
    )
    scheduler_module._scheduled_discovery(settings, object(), status=events.append)

    assert lock_modes == [False, True]
    assert calls[0]["collect_comments"] is False
    assert calls[0]["analyze"] is True
    assert [event["event"] for event in events] == ["schedule_job_wait", "schedule_job_start"]


def test_scheduler_reports_why_publication_was_skipped(tmp_path, monkeypatch):
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'skipped.db'}",
    )
    monkeypatch.setattr(scheduler_module, "run_discovery_pipeline", lambda *_, **__: {
        "publishing": {"status": "skipped", "reason": "기존 게시 family만 남았습니다."}
    })
    events = []

    scheduler_module._scheduled_discovery(
        settings, build_session_factory(settings.database_url), status=events.append
    )

    assert any(
        event["event"] == "schedule_publishing_result"
        and event["status"] == "skipped"
        and "기존 게시 family" in event["reason"]
        for event in events
    )
