import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from typer.testing import CliRunner

from progcons.cli import _progress_printer, app


@pytest.mark.parametrize("metrics", [{}, {"index": 1, "total": 2,
    "duration_seconds": 120, "eta_seconds": None}])
def test_batch_wait_progress_accepts_sparse_or_full_event_without_false_eta(capsys, metrics):
    _progress_printer({"event": "topic_done", "topic_id": 24, "status": "waiting_batch",
                       "message": "완료 후 이어서 처리합니다.", **metrics})
    output = capsys.readouterr().err
    assert "topic_id=24 waiting_batch" in output
    assert "완료 시각 미정" in output
    assert "완료 후 이어서 처리합니다." in output
    assert "예상 남은 시간" not in output


def test_completed_topic_progress_preserves_local_duration_and_eta(capsys):
    _progress_printer({"event": "topic_done", "topic_id": 24, "status": "ready",
                       "index": 1, "total": 2, "duration_seconds": 62, "eta_seconds": 65})
    assert "[분석 1/2] topic_id=24 ready (1분 2초) · 예상 남은 시간 1분 5초" in capsys.readouterr().err


def test_collection_success_progress_accepts_empty_error(capsys):
    _progress_printer(
        {
            "event": "collection_source_done",
            "source_id": "naver-politics",
            "index": 1,
            "total": 6,
            "status": "success",
            "fetched": 300,
            "inserted": 12,
            "error": None,
        }
    )

    output = capsys.readouterr().err
    assert "naver-politics success" in output
    assert "조회 300, 신규 12" in output
    assert "error=" not in output


def test_scheduler_status_messages_show_wait_and_actual_time(capsys):
    at = datetime(2026, 9, 25, 12, 0, tzinfo=ZoneInfo("Asia/Seoul"))
    _progress_printer({"event": "schedule_wait", "job": "기사·댓글 수집", "at": at})
    _progress_printer({"event": "schedule_job_start", "job": "기사·댓글 수집", "at": at})
    _progress_printer({"event": "schedule_run_now", "at": at})

    output = capsys.readouterr().err
    assert "대기: 기사·댓글 수집 다음 예약 2026-09-25 12:00:00 KST" in output
    assert "실행 시작: 기사·댓글 수집 실제 2026-09-25 12:00:00 KST" in output
    assert "--run-now 즉시 수집·분석 주기: 2026-09-25 12:00:00 KST" in output


def test_scheduled_discovery_phase_is_visible_after_comment_collection(capsys):
    _progress_printer({
        "event": "naver_comments_done", "checked": 3, "eligible": 1,
        "inserted": 20, "errors": 0,
    })
    _progress_printer({"event": "schedule_phase_start", "stage": "이슈 탐지"})
    _progress_printer({
        "event": "schedule_phase_wait", "stage": "이슈 탐지", "duration_seconds": 30,
    })
    _progress_printer({
        "event": "schedule_phase_done", "stage": "이슈 탐지", "duration_seconds": 62,
    })

    output = capsys.readouterr().err
    assert output.index("NAVER 댓글 처리 완료") < output.index("이슈 탐지 시작")
    assert "이슈 탐지 처리 중 (30초 경과)" in output
    assert "이슈 탐지 완료 (1분 2초)" in output


def test_run_now_passes_immediate_cycle_start_time(monkeypatch):
    from progcons.config import Settings

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 10, 10, 15, 10, tzinfo=ZoneInfo("Asia/Seoul")).astimezone(tz)

    settings = Settings(_env_file=None, database_url="sqlite:///:memory:")
    monkeypatch.setattr("progcons.cli.context", lambda: (settings, object()))
    monkeypatch.setattr("progcons.cli.datetime", FrozenDatetime)
    calls = []
    monkeypatch.setattr(
        "progcons.cli.run_scheduler",
        lambda *args, **kwargs: calls.append(kwargs["run_now_at"].minute),
    )

    result = CliRunner().invoke(app, ["schedule", "--run-now"])

    assert result.exit_code == 0, result.output
    assert "--run-now 즉시 수집·분석 주기: 2026-10-10 15:10:00 KST" in result.output
    assert calls == [10]


def test_collection_failure_progress_prints_first_error_line(capsys):
    _progress_printer(
        {
            "event": "collection_source_done",
            "source_id": "naver-politics",
            "index": 1,
            "total": 6,
            "status": "failed",
            "fetched": 0,
            "inserted": 0,
            "error": "IntegrityError: duplicate key\nSQL: INSERT ...",
        }
    )

    output = capsys.readouterr().err
    assert "naver-politics failed" in output
    assert "error=IntegrityError: duplicate key" in output
    assert "SQL: INSERT" not in output


def test_source_coverage_runs_on_empty_database(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'coverage.db'}")

    result = CliRunner().invoke(app, ["source-coverage"])

    assert result.exit_code == 0
    assert json.loads(result.stdout) == {
        "article_source_counts": {},
        "platform_exposure_counts": {},
        "multi_platform_articles": 0,
    }


def test_pipeline_flags_override_environment_only_when_given(monkeypatch):
    received = []
    monkeypatch.setattr(
        "progcons.cli._run_pipeline_command", lambda **kwargs: received.append(kwargs["analyze"]),
    )
    runner = CliRunner()
    for args in ([], ["--no-analyze"], ["--analyze"]):
        result = runner.invoke(app, ["pipeline", *args])
        assert result.exit_code == 0, result.output
    assert received == [None, False, True]


def test_bench_db_measures_first_and_reused_connections_without_creating_schema(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'probe.db'}")
    result = CliRunner().invoke(app, ["bench-db", "--rounds", "2"])
    assert result.exit_code == 0, result.output
    measurements = json.loads(result.stdout)
    assert measurements["samples"] == 2
    assert measurements["first_query_ms"] >= 0
    assert measurements["warm_query_median_ms"] >= 0
    assert "uncached_home_ms" not in measurements
