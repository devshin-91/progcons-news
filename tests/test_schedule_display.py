import importlib.util
import json
import os
import sys
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from progcons.schedule_display import attach_agent_progress, render_schedule
from progcons.schedule_status import schedule_observation

START = datetime.fromisoformat("2026-10-22T09:00:00+09:00")
PUBLICATION = datetime.fromisoformat("2026-10-22T12:00:00+09:00")


def snapshot():
    return {"observed_at": "2026-10-22T00:15:34+00:00", "cycles": [
        {"cycle_id": 2, "window_key": START.isoformat(), "status": "running",
         "phase": "parallel_collection_and_discovery", "report": {"errors": []}, "agents": [
             {"category": "society", "label": "사회", "status": "running", "phase": "comments",
              "updated_at": "2026-10-22T00:15:30+00:00", "pipeline": {"jobs": []},
              "report": {"active_step": {"event": "naver_comments_progress", "index": 475,
                         "total": 530, "updated_at": "2026-10-22T00:15:30+00:00",
                         "prompt": "private prompt"}, "search": {"input": "private input"},
                         "collection": [{"source_id": "naver-society", "status": "success",
                                         "fetched": 927, "inserted": 741, "error": None}]}}
         ]}, {"cycle_id": 1, "window_key": "2026-10-21T03:00:00+09:00", "agents": [
             {"category": "politics", "status": "failed", "report": {"errors": ["old key error"]}}]}]}


def report(source=None):
    source = source or snapshot()
    state = schedule_observation(source, START, PUBLICATION,
                                 now=datetime.fromisoformat(source["observed_at"]))
    return attach_agent_progress(state, source)


def test_live_collection_is_visible_before_any_analysis_jobs_are_registered():
    value = report()
    assert value["counts"] == {} and len(value["agents"]) == 1
    text = render_schedule(value)
    assert "분석 작업 등록 0건 · 아직 수집·탐지 단계" in text
    assert "사회: 진행 · 댓글 수집 · 갱신 09:15:30" in text
    assert "댓글 대상 기사 조회 475/530" in text
    assert "수신 927건 · 신규 저장 741건 (소스 합계)" in text


def test_projection_omits_search_inputs_and_old_cycle_errors():
    value = report()
    assert "private" not in json.dumps(value)
    assert "old key error" not in render_schedule(value)
    assert [a["category"] for a in value["agents"]] == ["society"]


def test_waiting_agent_and_completed_comments_are_distinguished():
    source = snapshot()
    agent = source["cycles"][0]["agents"][0]
    agent["phase"] = "waiting_for_family_registration"
    agent["report"]["comments"] = {"status": "completed", "checked": 294, "eligible": 23, "inserted": 2020}
    agent["report"]["topic_ids"] = [91, 92]
    text = render_schedule(report(source))
    assert "수집·탐지 후 분야 간 등록 대기" in text
    assert "기준 충족 기사 23건 · 댓글 저장 2020건" in text
    assert "토픽 후보 2개 (분석 작업 등록과 별도)" in text


def test_future_slot_does_not_show_old_agents():
    source = snapshot()
    state = schedule_observation(source, PUBLICATION, None, now=START)
    value = attach_agent_progress(state, source)
    assert value["agents"] == []


def test_current_manager_and_source_errors_remain_visible():
    source = snapshot()
    source["cycles"][0]["report"]["errors"] = ["current manager error"]
    source["cycles"][0]["agents"][0]["report"]["collection"][0]["error"] = "source timeout"
    text = render_schedule(report(source))
    assert "Manager 이번 회차 오류: current manager error" in text
    assert "이번 회차 오류: source timeout" in text


def test_projection_never_mutates_original_snapshot():
    source = snapshot()
    before = deepcopy(source)
    report(source)
    assert source == before


def test_free_discovery_provider_and_model_are_visible():
    source = snapshot()
    source["cycles"][0]["agents"][0]["report"]["active_step"] = {
        "event": "free_attempt", "provider": "openrouter", "model": "example:free", "schema": "DiscoveryPlan"}
    assert "최근 호출 openrouter / example:free · DiscoveryPlan" in render_schedule(report(source))


def test_analysis_jobs_still_display_after_collection():
    source = snapshot()
    source["cycles"][0]["agents"][0]["pipeline"]["jobs"] = [
        {"topic_id": 100, "status": "waiting_batch", "error": None,
         "llm_stages": {"ArticleAnalysisOutput": {"submitted": 3}}}]
    text = render_schedule(report(source))
    assert "분석 작업 등록 1건" in text
    assert "토픽 100 · Batch 응답 대기" in text


def test_cli_once_saves_agent_progress_using_read_only_factory(tmp_path, monkeypatch, capsys):
    from progcons import config, db, pipeline_status, schedule_status
    script = Path(__file__).resolve().parents[1] / "deploy/scripts/watch_cloud_schedule.py"
    spec = importlib.util.spec_from_file_location("detail_watch", script)
    watch = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(watch)
    monkeypatch.setattr(watch, "__file__", str(tmp_path / "deploy/scripts/watch_cloud_schedule.py"))
    credentials = tmp_path / ".env.worker"
    credentials.write_text("")
    credentials.chmod(0o600)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PROGCONS_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["watch", "--once", "--start-at", START.isoformat(),
                                     "--publish-at", PUBLICATION.isoformat()])
    disposed = []
    factory = SimpleNamespace(kw={"bind": SimpleNamespace(dispose=lambda: disposed.append(True))})
    def open_factory(url, *, create_schema):
        assert create_schema is False
        return factory
    monkeypatch.setattr(db, "build_session_factory", open_factory)
    monkeypatch.setattr(config, "Settings", lambda: SimpleNamespace(database_url="unused", feed_timezone="Asia/Seoul"))
    monkeypatch.setattr(pipeline_status, "pipeline_snapshot", lambda *args: snapshot())
    monkeypatch.setattr(schedule_status, "schedule_status", lambda *args: {"next_cycle_at": START.isoformat(), "fixed_schedule": True})
    previous_mask = os.umask(0o077)
    try:
        assert watch.main() == 0
    finally:
        os.umask(previous_mask)
    saved = next((tmp_path / "logs/schedule-watch").glob("*/report.json"))
    assert json.loads(saved.read_text())["agents"][0]["active_step"]["index"] == 475
    assert "댓글 대상 기사 조회 475/530" in capsys.readouterr().out
    assert disposed == [True]
