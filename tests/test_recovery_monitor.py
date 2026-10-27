import json
import os
import shutil
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from progcons.recovery_monitor import RecoveryTracker, render_recovery


def snapshot(status="running", completed=2):
    return {"observed_at": "2026-10-21T21:35:52+00:00", "cycles": [{
        "cycle_id": 1, "finished_at": "2026-10-20T20:54:15+00:00",
        "report": {"errors": ["OPENAI_API_KEY 미설정 과거 오류"]},
        "agents": [{"category": "tech_science", "label": "IT·과학", "pipeline": {
            "jobs": [{"topic_id": 35, "status": status, "error": None,
                      "llm_stages": {"ArticleFramingOutput": {"completed": completed}},
                      "attempts": 1}]}},
            {"category": "international", "label": "국제", "pipeline": {"jobs": []}}]}],
        "llm": {"state": "available", "requests": {"completed": completed, "failed": 2},
                "events": []}, "main_publications": []}


def test_successful_substage_resets_stall_without_whole_topic_completion():
    tracker = RecoveryTracker(1)
    assert tracker.observe(snapshot(), 0)["status"] == "RUNNING"
    assert tracker.observe(snapshot(completed=3), 590)["seconds_without_completion_progress"] == 0
    assert tracker.observe(snapshot(completed=3), 1189)["status"] == "RUNNING"
    assert tracker.observe(snapshot(completed=3), 1190)["status"] == "STALLED"


def test_poll_attempts_and_running_queued_churn_do_not_hide_stall():
    tracker = RecoveryTracker(1)
    tracker.observe(snapshot(), 0)
    updated = snapshot("queued")
    job = updated["cycles"][0]["agents"][0]["pipeline"]["jobs"][0]
    job["attempts"] = 20
    job["updated_at"] = "2026-10-21T22:00:00+00:00"
    updated["llm"]["events"] = [{"at": 1792619999, "kind": "free_attempt", "details": {}}]
    updated["llm"]["requests"]["completed"] = 100  # Other workloads do not count.
    assert tracker.observe(updated, 600)["status"] == "STALLED"


def test_historical_failed_request_does_not_fail_recovered_jobs():
    report = RecoveryTracker(1).observe(snapshot("ready"), 0)
    assert report["status"] == "ANALYSIS_COMPLETE"
    assert report["counts"] == {"ready": 1}
    assert "미설정" not in render_recovery(report)


def test_terminal_job_failure_is_not_success():
    report = RecoveryTracker(1).observe(snapshot("failed"), 0)
    assert report["status"] == "FAILED"
    assert len(report["failed"]) == 1


def test_later_manager_cycle_does_not_change_watched_scope():
    tracker = RecoveryTracker(1)
    tracker.observe(snapshot(), 0)
    current = snapshot("ready")
    future = deepcopy(current["cycles"][0])
    future["cycle_id"] = 2
    future["agents"][0]["pipeline"]["jobs"][0]["status"] = "running"
    current["cycles"].insert(0, future)
    assert tracker.observe(current, 60)["status"] == "ANALYSIS_COMPLETE"


@pytest.mark.parametrize("change", ["missing_cycle", "missing_job", "unfinished", "empty"])
def test_incomplete_observation_never_false_passes(change):
    tracker = RecoveryTracker(1)
    tracker.observe(snapshot(), 0)
    report = snapshot("ready")
    if change == "missing_cycle":
        report["cycles"] = []
    elif change in {"missing_job", "empty"}:
        report["cycles"][0]["agents"][0]["pipeline"]["jobs"] = []
    else:
        report["cycles"][0]["finished_at"] = None
    with pytest.raises(ValueError):
        tracker.observe(report, 10)


def test_observation_limit_is_not_completion_even_with_recent_success():
    tracker = RecoveryTracker(1, max_seconds=60)
    tracker.observe(snapshot(), 0)
    assert tracker.observe(snapshot(completed=3), 60)["status"] == "OBSERVATION_LIMIT"


def test_replayed_old_success_counts_cannot_keep_watch_alive_forever():
    tracker = RecoveryTracker(1)
    tracker.observe(snapshot(completed=3), 0)
    tracker.observe(snapshot(completed=2), 300)
    assert tracker.observe(snapshot(completed=3), 600)["status"] == "STALLED"


def test_render_distinguishes_analysis_from_main_publication():
    sample = snapshot("ready")
    sample["main_publications"] = [{"scheduled_at": "2026-10-21T21:00:00+00:00",
                                    "state": "published", "selected_count": 5}]
    rendered = render_recovery(RecoveryTracker(1).observe(sample, 0))
    assert "10-22 06:35:52" in rendered
    assert "선택 5건 (분석 완료와 별도)" in rendered


@pytest.mark.parametrize(("job_status", "expected_status", "exit_code"), [
    ("ready", "ANALYSIS_COMPLETE", 0), ("failed", "FAILED", 2), ("running", "RUNNING", 0),
])
def test_offline_cli_persists_private_report_without_loading_worker_credentials(
        tmp_path, job_status, expected_status, exit_code):
    root = Path(__file__).resolve().parents[1]
    package = tmp_path / "src" / "progcons"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    shutil.copyfile(root / "src/progcons/recovery_monitor.py", package / "recovery_monitor.py")
    scripts = tmp_path / "deploy" / "scripts"
    scripts.mkdir(parents=True)
    script = scripts / "watch_cloud_recovery.py"
    shutil.copyfile(root / "deploy/scripts/watch_cloud_recovery.py", script)
    source = tmp_path / "input.json"
    source.write_text(json.dumps(snapshot(job_status)), encoding="utf-8")
    before = source.read_bytes()
    result = subprocess.run([sys.executable, str(script), "--cycle", "1", "--from-json", str(source)],
                            env={**os.environ, "PYTHONPATH": str(tmp_path / "src")},
                            capture_output=True, text=True, check=False)
    assert result.returncode == exit_code, result.stderr
    report_path = next((tmp_path / "logs/recovery-watch").glob("*/report.json"))
    assert json.loads(report_path.read_text())["status"] == expected_status
    assert report_path.stat().st_mode & 0o777 == 0o600
    assert report_path.parent.stat().st_mode & 0o777 == 0o700
    assert source.read_bytes() == before
