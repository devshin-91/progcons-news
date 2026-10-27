"""Fixed editions preserve publication dates and never call an analysis model."""
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from progcons import scheduler as scheduling
from progcons.briefing import build_editions
from progcons.category_agents import CycleWindow, apply_manager_editions, runtime_info
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.models import ManagerCycle

TZ = ZoneInfo("Asia/Seoul")


@pytest.mark.parametrize("hour,slot", [(3, "morning"), (9, "afternoon"), (15, "evening"), (21, "dawn")])
def test_work_window_and_publication_are_independent(hour, slot):
    request = datetime(2026, 10, 7, hour, 4, tzinfo=TZ)
    window = CycleWindow.at(request.astimezone(UTC), "Asia/Seoul", 6, fixed_briefing=True)
    start = request.replace(minute=0)
    target = start + timedelta(hours=3)
    assert window.start == start
    assert window.end == start + timedelta(hours=6)
    assert window.source_start == start - timedelta(hours=6)
    assert window.main_scheduled_at == target
    assert window.visible_at(start + timedelta(minutes=90)) == target
    assert window.visible_at(target + timedelta(minutes=7)) == target + timedelta(minutes=7)
    from progcons.briefing import slot_for
    assert slot_for(target) == slot
    if hour == 21:
        assert target.date().isoformat() == "2026-10-08"


def test_restart_before_three_am_reuses_previous_evening_window():
    window = CycleWindow.at(datetime(2026, 10, 8, 1, tzinfo=TZ), "Asia/Seoul", 6, fixed_briefing=True)
    assert window.start == datetime(2026, 10, 7, 21, tzinfo=TZ)
    assert window.main_scheduled_at == datetime(2026, 10, 8, 0, tzinfo=TZ)


@pytest.mark.parametrize("enabled,hours,expected", [(True, 6, [3, 9, 15, 21]), (False, 6, [0, 6, 12, 18]), (True, 3, list(range(0, 24, 3)))])
def test_cron_jobs_use_four_starts_and_four_publications(tmp_path, monkeypatch, enabled, hours, expected):
    jobs = {}
    class FakeScheduler:
        def __init__(self, **kwargs):
            pass
        def add_job(self, fn, trigger, **kwargs):
            jobs[kwargs["id"]] = trigger
        def start(self):
            pass
    monkeypatch.setattr(scheduling, "BlockingScheduler", FakeScheduler)
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'clock.db'}",
                        manager_fixed_briefing_schedule=enabled, manager_cycle_hours=hours)
    scheduling.run_scheduler(settings)
    current = datetime(2026, 10, 7, tzinfo=TZ)
    fires = []
    while True:
        following = jobs["news-cycle"].get_next_fire_time(None, current)
        if following.day != 7:
            break
        fires.append(following.hour)
        current = following + timedelta(seconds=1)
    assert fires == expected
    assert ("main-edition-publication" in jobs) == (enabled and hours == 6)
    if enabled and hours == 6:
        current = datetime(2026, 10, 7, tzinfo=TZ)
        for hour in [0, 6, 12, 18]:
            following = jobs["main-edition-publication"].get_next_fire_time(None, current)
            assert following == datetime(2026, 10, 7, hour, tzinfo=TZ)
            current = following + timedelta(seconds=1)
        assert runtime_info(settings)["cycle_start_hours"] == expected


def test_opening_job_selects_ready_snapshots_and_refreshes_cache_while_analysis_is_busy(monkeypatch):
    from progcons import feed_cache
    calls = []
    def forbidden(*args, **kwargs):
        raise AssertionError("Publication must not run a pipeline or acquire the analysis lock")
    monkeypatch.setattr(scheduling, "_schedule_lock", forbidden)
    monkeypatch.setattr(scheduling, "run_collection_pipeline", forbidden)
    monkeypatch.setattr(scheduling, "run_discovery_pipeline", forbidden)
    monkeypatch.setattr('progcons.main_publication.refresh_main_snapshots',
        lambda *args: calls.append('snapshot') or {'status':'updated','updated_editions':['midnight']})
    monkeypatch.setattr(feed_cache, "refresh_feed_cache", lambda *args: calls.append("cache") or {"status": "disabled"})
    events = []
    result = scheduling._scheduled_main_publication(Settings(_env_file=None), object(), events.append)
    assert result['cache'] == {"status": "disabled"} and result['snapshot']['status'] == 'updated'
    assert calls == ["snapshot", "cache"]
    assert events[0]["event"] == "schedule_job_start"


@pytest.mark.parametrize("start_hour", [3, 21])
def test_early_main_is_hidden_but_agent_post_is_visible_and_midnight_has_correct_day(tmp_path, start_hour):
    factory = build_session_factory(f"sqlite:///{tmp_path / 'editions.db'}")
    window = CycleWindow.at(datetime(2026, 10, 7, start_hour, tzinfo=TZ), "Asia/Seoul", 6, fixed_briefing=True)
    prepared = window.start + timedelta(hours=1)
    target = window.main_scheduled_at
    row = {"topic_id": 77, "category": "culture", "label": "새 작품",
           "published_at": prepared.isoformat()}
    with session_scope(factory) as session:
        session.add(ManagerCycle(window_key=window.start.isoformat(), window_end=window.end,
            status="completed", finished_at=prepared, main_visible_at=target,
            main_rows_json=json.dumps([row]), main_summary="저장 분석에 근거한 주요 이슈입니다.",
            report_json=json.dumps({"window": {"main_scheduled_at": target.isoformat()}})))
    before = target - timedelta(seconds=1)
    with session_scope(factory) as session:
        editions = build_editions([row], before.date(), "Asia/Seoul", before)
        apply_manager_editions(session, editions, before.date(), "Asia/Seoul", before, manager_only=True)
        assert not any(e["top_issues"] for e in editions.values())
        assert any(row in e["categories"].get("culture", []) for e in editions.values())
        editions = build_editions([row], target.date(), "Asia/Seoul", target)
        apply_manager_editions(session, editions, target.date(), "Asia/Seoul", target, manager_only=True)
        from progcons.briefing import slot_for
        shown = editions[slot_for(target)]
        assert shown["top_issues"] == [row]
        assert not shown["delayed"] and not shown["partial"]


def test_late_partial_snapshot_keeps_intended_day_and_slot_without_backdating(tmp_path):
    factory = build_session_factory(f"sqlite:///{tmp_path / 'late.db'}")
    planned = datetime(2026, 10, 7, 18, tzinfo=TZ)
    completed = datetime(2026, 10, 8, 0, 5, tzinfo=TZ)
    row = {"topic_id": 78, "category": "society", "published_at": completed.isoformat()}
    with session_scope(factory) as session:
        session.add(ManagerCycle(window_key="synthetic-late", window_end=completed,
            status="completed_with_errors", finished_at=completed, main_visible_at=completed,
            main_rows_json=json.dumps([row]), main_summary="완료된 분야의 부분 결과입니다.",
            report_json=json.dumps({"window": {"main_scheduled_at": planned.isoformat()}})))
    with session_scope(factory) as session:
        before = completed - timedelta(seconds=1)
        editions = build_editions([], planned.date(), "Asia/Seoul", before)
        apply_manager_editions(session, editions, planned.date(), "Asia/Seoul", before, manager_only=True)
        assert not editions["evening"]["top_issues"]
        editions = build_editions([], planned.date(), "Asia/Seoul", completed)
        apply_manager_editions(session, editions, planned.date(), "Asia/Seoul", completed, manager_only=True)
        evening = editions["evening"]
        assert evening["top_issues"] == [row]
        assert evening["updated_at"] == completed
        assert evening["scheduled_at"] == planned
        assert evening["delayed"] and evening["partial"]
        next_day = build_editions([], completed.date(), "Asia/Seoul", completed)
        apply_manager_editions(session, next_day, completed.date(), "Asia/Seoul", completed, manager_only=True)
        assert not next_day["dawn"]["top_issues"]


def test_schedule_only_configuration_preserves_models_research_and_secrets(tmp_path):
    env = tmp_path / ".env"
    original = ('# 유지\nOPENAI_API_KEY=synthetic-private\nDATABASE_URL=sqlite:///custom.db\n'
                'RESEARCH_JUDGE_MODEL=gpt-6-luna\nRESEARCH_COHORT_TARGET=200\n'
                'SOURCE_CACHE_RETENTION_HOURS=720\nMIN_COMMENTS_BY_CATEGORY={"culture":0}\n'
                'MANAGER_MODEL=gpt-6-sol\nMANAGER_CYCLE_HOURS=3\n')
    env.write_text(original, encoding="utf-8")
    script = Path(__file__).resolve().parents[1] / "scripts/configure_category_agents.py"
    result = subprocess.run([sys.executable, str(script), "--briefing-schedule-only", "--write", "--env-file", str(env)],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    updated = env.read_text(encoding="utf-8")
    assert all(line in updated for line in original.splitlines()[:-1])
    assert "MANAGER_CYCLE_HOURS=6" in updated
    assert "MANAGER_FIXED_BRIEFING_SCHEDULE=true" in updated
    assert "synthetic-private" not in result.stdout
    assert env.with_name(".env.before-category-agents").read_text(encoding="utf-8") == original


def test_analysis_and_research_defaults_remain_luna():
    settings = Settings(_env_file=None)
    assert all(getattr(settings, key) == "gpt-6-luna" for key in (
        "openai_extract_model", "openai_synthesis_model", "openai_verify_model",
        "openai_stance_model", "openai_comment_model", "agent_search_model", "research_judge_model"))
    assert settings.manager_model == "gpt-6-sol"
    assert settings.research_cohort_target == 200
