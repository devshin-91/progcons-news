import json
import subprocess
from datetime import UTC, datetime
from types import SimpleNamespace

from progcons import schedule_status as module


def settings():
    return SimpleNamespace(category_agents_enabled=True, manager_fixed_briefing_schedule=True,
                           manager_cycle_hours=6, feed_timezone="Asia/Seoul")


def moment(value):
    return datetime.fromisoformat(value)


START = moment("2026-10-22T09:00:00+09:00")
PUBLICATION = moment("2026-10-22T12:00:00+09:00")


def test_expected_slot_and_observed_service_are_separate():
    value = module.schedule_status(settings(), now=moment("2026-10-22T07:00:00+09:00"),
                                   probe=lambda: {"state": "inactive", "enabled": True})
    assert moment(value["next_cycle_at"]) == START
    assert moment(value["next_publication_at"]) == PUBLICATION
    assert value["service"]["state"] == "inactive"
    assert value["timing_source"] == "configured_cron_not_completion_prediction"


def test_next_slot_does_not_keep_claiming_a_past_start():
    result = module.schedule_status(settings(), now=START, probe=dict)
    assert moment(result["next_cycle_at"]) == moment("2026-10-22T15:00:00+09:00")


def test_midnight_publication_crosses_date_boundary():
    result = module.schedule_status(settings(), now=moment("2026-10-22T20:00:00+09:00"), probe=dict)
    assert moment(result["next_cycle_at"]) == moment("2026-10-22T21:00:00+09:00")
    assert moment(result["next_publication_at"]) == moment("2026-10-23T00:00:00+09:00")


def test_old_completed_recovery_is_not_the_new_scheduled_cycle():
    snapshot = {"cycles": [{"cycle_id": 1, "window_key": "2026-10-21T03:00:00+09:00",
                            "status": "completed", "agents": []}]}
    before = module.schedule_observation(snapshot, START, PUBLICATION,
                                         now=moment("2026-10-22T07:00:00+09:00"))
    assert before["state"] == "SCHEDULED_WAIT" and before["cycle_id"] is None
    late = module.schedule_observation(snapshot, START, PUBLICATION,
                                       now=moment("2026-10-22T09:05:01+09:00"))
    assert late["state"] == "START_UNCONFIRMED"


def test_target_manager_jobs_are_observed_as_they_are_registered():
    snapshot = {"cycles": [{"cycle_id": 2, "window_key": START.isoformat(), "status": "running",
        "phase": "analysis", "agents": [{"category": "politics", "pipeline": {
            "jobs": [{"topic_id": 100, "status": "running", "llm_stages": {}}]}}]}]}
    report = module.schedule_observation(snapshot, START, PUBLICATION, now=START)
    assert report["cycle_id"] == 2 and report["counts"] == {"running": 1}
    assert report["state"] == "CYCLE_OBSERVED"


def test_publication_exists_does_not_hide_absent_manager_or_assert_full_cycle_success():
    snapshot = {"cycles": [], "main_publications": [{"scheduled_at": PUBLICATION.isoformat(),
                                                      "state": "published", "selected_count": 5}]}
    report = module.schedule_observation(snapshot, START, PUBLICATION,
                                         now=moment("2026-10-22T12:01:00+09:00"))
    assert report["state"] == "START_UNCONFIRMED"
    assert report["publication_state"] == "PUBLICATION_OBSERVED"
    assert report["full_cycle_verified"] is False


def test_previous_edition_does_not_pass_current_publication_check():
    snapshot = {"cycles": [], "main_publications": [{"scheduled_at": "2026-10-22T06:00:00+09:00",
                                                      "state": "published", "selected_count": 5}]}
    result = module.schedule_observation(snapshot, START, PUBLICATION,
                                         now=moment("2026-10-22T12:05:00+09:00"))
    assert result["publication_state"] == "PUBLICATION_UNCONFIRMED"


def test_service_probe_reads_only_selected_unit_properties(monkeypatch):
    def run(command, **kwargs):
        assert command[:3] == ["systemctl", "show", "progcons-cloud-schedule.service"]
        assert kwargs["timeout"] == 2
        return SimpleNamespace(returncode=0, stdout="ActiveState=active\nSubState=running\nMainPID=123\nUnitFileState=enabled\n")
    monkeypatch.setattr(module.subprocess, "run", run)
    assert module.service_status() == {"state": "active", "substate": "running", "pid": 123, "enabled": True}


def test_probe_timeout_is_unknown_not_inactive_or_active(monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("systemctl", 2)
    monkeypatch.setattr(module.subprocess, "run", timeout)
    assert module.service_status()["state"] == "unknown"


def test_api_uses_saved_service_state_without_running_systemctl(tmp_path, monkeypatch):
    from progcons import category_agents
    from progcons.admin_status import admin_dashboard
    monkeypatch.setattr(category_agents, "manager_dashboard", lambda *a, **k: {"cycles": []})
    monkeypatch.setattr(module, "service_status", lambda: (_ for _ in ()).throw(AssertionError("web probe")))
    path = tmp_path / "status.json"
    path.write_text(json.dumps({"version": 1, "observed_at": datetime.now(UTC).isoformat(), "llm": {},
                               "schedule": {"service": {"state": "active", "pid": 123}}}))
    result = admin_dashboard(SimpleNamespace(admin_pipeline_status_file=path, llm_batch_poll_seconds=60), None)
    assert result["schedule"]["service"]["pid"] == 123
    assert result["schedule"]["stale"] is False
