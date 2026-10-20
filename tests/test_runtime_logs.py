from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from typer.testing import CliRunner

from progcons import runtime_logs
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.models import ManagerCycle
from progcons.runtime_logs import RuntimeLog, runtime_log_path, runtime_logging, show_runtime_log


def _records(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_independent_logs_capture_output_errors_and_mask_credentials(tmp_path):
    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path,
        openai_api_key="secret-openai-key", admin_password="secret-admin-password",
        database_url="postgresql+psycopg://user:secret-db-password@localhost/news")
    root = logging.getLogger()
    before = list(root.handlers)
    with runtime_logging(settings, "agent", category="politics", cycle_id=9, capture_output=True) as output:
        print("정치 기사 수집 중")
        output.progress({"event": "agent_phase", "message": "analysis", "topic_id": 5})
        output.write("api_budget", message="TPM 예산 180000 · 생성 상한 12000")
        logging.getLogger("dependency").warning("예시 경고")
        try:
            raise RuntimeError("secret-openai-key secret-admin-password secret-db-password")
        except RuntimeError as exc:
            output.exception("agent_failed", exc)
        print("마지막 부분 출력", end="")
    assert root.handlers == before
    RuntimeLog(settings, "agent", category="culture", cycle_id=9).write("agent_done", status="completed")
    RuntimeLog(settings, "manager", cycle_id=9).write("manager_done", errors={"authorization": "hidden"})
    politics = _records(tmp_path / "agents/politics/cycle-9.log")
    assert all(row["role"] == "agent" and row["category"] == "politics" and row["cycle_id"] == 9 for row in politics)
    assert any(row["event"] == "stdout" and row["message"] == "정치 기사 수집 중" for row in politics)
    assert any(row["event"] == "python_log" for row in politics)
    budget = next(row for row in politics if row["event"] == "api_budget")
    assert "180000" in budget["message"] and "12000" in budget["message"]
    failure = next(row for row in politics if row["event"] == "agent_failed")
    assert "Traceback" in failure["traceback"] and "[REDACTED]" in failure["message"]
    assert politics[-1]["message"] == "마지막 부분 출력"
    assert [row["event"] for row in _records(tmp_path / "agents/culture.log")] == ["agent_done"]
    for path in tmp_path.rglob("*.log"):
        assert "secret-" not in path.read_text(encoding="utf-8")
    assert _records(tmp_path / "manager/events.log")[0]["errors"]["authorization"] == "[REDACTED]"


def test_cli_reads_specific_cycle_without_database_and_accepts_korean_category(tmp_path, monkeypatch):
    from progcons import cli

    monkeypatch.setenv("MANAGER_AGENT_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'must-not-create.db'}")
    monkeypatch.setattr(cli, "context", lambda: pytest.fail("log read opened the database"))
    monkeypatch.setattr(cli, "read_context", lambda: pytest.fail("log read opened the database"))
    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path / "logs")
    for cycle in (4, 5):
        RuntimeLog(settings, "manager", cycle_id=cycle).write("manager_done", message=f"회차 {cycle}")
        RuntimeLog(settings, "agent", category="politics", cycle_id=cycle).write("agent_done", message=f"정치 {cycle}")
    runner = CliRunner()
    manager = runner.invoke(cli.app, ["manager-logs", "--cycle-id", "4", "--lines", "1"])
    assert manager.exit_code == 0, manager.output
    assert "회차 4" in manager.output and "회차 5" not in manager.output
    agent = runner.invoke(cli.app, ["agent-logs", "정치", "--cycle-id", "5"])
    assert agent.exit_code == 0, agent.output
    assert "정치 5" in agent.output and "정치 4" not in agent.output
    assert not (tmp_path / "must-not-create.db").exists()
    invalid = runner.invoke(cli.app, ["agent-logs", "../../secret"])
    assert invalid.exit_code == 2
    missing = runner.invoke(cli.app, ["agent-logs", "sports"])
    assert missing.exit_code == 1 and "새 버전" in missing.output


def test_follow_waits_for_creation_and_follows_appends_and_rotation(tmp_path, monkeypatch, capsys):
    path = tmp_path / "test.log"
    calls = 0

    def advance(_):
        nonlocal calls
        calls += 1
        if calls == 1:
            path.write_text("첫 줄\n두 번째 줄\n", encoding="utf-8")
        elif calls == 2:
            with path.open("a", encoding="utf-8") as output:
                output.write("추가 줄\n")
        elif calls == 3:
            path.rename(tmp_path / "archive.log")
            path.write_text("회전 후 줄\n", encoding="utf-8")
        else:
            raise KeyboardInterrupt

    monkeypatch.setattr(runtime_logs, "time", SimpleNamespace(sleep=advance))
    show_runtime_log(path, lines=1, follow=True)
    output = capsys.readouterr().out
    assert "로그 생성 대기" in output
    assert "첫 줄" not in output
    assert "두 번째 줄" in output and "추가 줄" in output and "회전 후 줄" in output


def test_manager_failure_before_workers_is_logged_and_reported(tmp_path, monkeypatch):
    from progcons import category_agents, comment_candidates

    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path / "logs",
        database_url=f"sqlite:///{tmp_path / 'failure.db'}", rights_profile="research",
        agent_web_search_enabled=False, openai_api_key=None)
    factory = build_session_factory(settings.database_url)

    def failed_candidates(*args, **kwargs):
        raise RuntimeError("예시 공통 후보 수집 실패")

    monkeypatch.setattr(comment_candidates, "collect_naver_comment_candidates", failed_candidates)
    with pytest.raises(RuntimeError, match="예시 공통 후보 수집 실패"):
        category_agents.run_manager_cycle(settings, factory, now=datetime.now(UTC) + timedelta(hours=2))
    records = _records(tmp_path / "logs/manager/cycle-1.log")
    failure = next(row for row in records if row["event"] == "manager_failed")
    assert "Traceback" in failure["traceback"]
    with session_scope(factory) as session:
        assert session.scalar(select(ManagerCycle)).status == "failed"
    factory.kw["bind"].dispose()


def test_relative_log_directory_is_anchored_to_project_root(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_logs, "PROJECT_ROOT", tmp_path)
    settings = Settings(_env_file=None, manager_agent_log_dir="custom-logs")
    assert runtime_log_path(settings, "manager") == tmp_path / "custom-logs/manager/events.log"
    with pytest.raises(ValueError, match="1 이상"):
        runtime_log_path(settings, "manager", cycle_id=0)


def test_cli_reads_individual_stored_reports_and_exports_utf8(tmp_path, monkeypatch):
    from progcons import cli
    from progcons.models import CategoryAgentRun
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'reports.db'}")
    factory = build_session_factory(settings.database_url)
    with session_scope(factory) as session:
        for number in (1, 2):
            cycle = ManagerCycle(window_key=f"test-{number}", window_end=datetime.now(UTC),
                report_json=json.dumps({"manager_note": f"관리자 {number}"}, ensure_ascii=False))
            session.add(cycle)
            session.flush()
            session.add_all([CategoryAgentRun(cycle_id=cycle.id, category=category,
                report_json=json.dumps({"agent_note": f"{category} {number}"}, ensure_ascii=False))
                for category in ("politics", "sports")])
    monkeypatch.setattr(cli, "read_context", lambda: (settings, factory))
    monkeypatch.setattr(cli, "context", lambda: pytest.fail("report command must not upgrade the database"))
    runner = CliRunner()
    result = runner.invoke(cli.app, ["manager-report"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["report"] == {"manager_note": "관리자 2"}
    result = runner.invoke(cli.app, ["agent-report", "정치", "--cycle-id", "1"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["report"] == {"agent_note": "politics 1"}
    target = tmp_path / "export/politics.json"
    result = runner.invoke(cli.app, ["agent-report", "정치", "--output", str(target)])
    assert result.exit_code == 0, result.output
    assert json.loads(target.read_text(encoding="utf-8"))["category"] == "politics"
    missing = runner.invoke(cli.app, ["manager-report", "--cycle-id", "999"])
    assert missing.exit_code == 2 and "보고서가 없습니다" in missing.output


def _windows_reader_api(monkeypatch, path):
    """Exercise Windows API parameters and ownership on any test host."""
    import ctypes
    import os
    import sys

    calls, descriptors, closed = [], [], []
    class NativeCall:
        def __init__(self, callback):
            self.callback = callback
        def __call__(self, *args):
            return self.callback(*args)
    kernel = SimpleNamespace(CreateFileW=NativeCall(lambda *args: calls.append(args) or 42),
        CloseHandle=NativeCall(lambda handle: closed.append(handle) or 1))
    def convert(handle, flags):
        assert handle == 42 and flags & 0x8000
        descriptor = os.open(path, os.O_RDONLY)
        descriptors.append(descriptor)
        return descriptor
    monkeypatch.setattr(ctypes, "WinDLL", lambda name, **kwargs: kernel, raising=False)
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(open_osfhandle=convert))
    monkeypatch.setattr(os, "O_BINARY", 0x8000, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    return kernel, calls, descriptors, closed


def test_windows_reader_allows_append_and_rotation_with_utf8(tmp_path, monkeypatch, capsys):
    import os
    import sys
    path = tmp_path / "한글.log"
    path.write_text("이전 로그\n", encoding="utf-8")
    emulated = sys.platform != "win32"
    if emulated:
        _, calls, descriptors, closed = _windows_reader_api(monkeypatch, path)
    else:
        # Use real shared handles on Windows; a CRT-only mock would itself
        # prohibit rename and invalidate this cross-platform regression.
        calls, descriptors, closed = [], [], []
        original = runtime_logs._open_log_reader
        def traced_reader(path):
            stream = original(path)
            descriptors.append(stream.fileno())
            return stream
        monkeypatch.setattr(runtime_logs, "_open_log_reader", traced_reader)
    step = 0
    def advance(_):
        nonlocal step
        step += 1
        if step == 1:
            with path.open("a", encoding="utf-8") as handle:
                handle.write("추가 로그\n")
        elif step == 2:
            # A simulated Windows sharing check makes this regression meaningful
            # on Linux too: a reader that omits FILE_SHARE_DELETE must fail.
            if emulated:
                assert calls[-1][2] == 0x7
            path.rename(tmp_path / "보관.log")
            path.write_text("새 로그\n", encoding="utf-8")
        else:
            raise KeyboardInterrupt
    monkeypatch.setattr(runtime_logs, "time", SimpleNamespace(sleep=advance))
    show_runtime_log(path, lines=1, follow=True)
    assert capsys.readouterr().out == "이전 로그\n추가 로그\n새 로그\n"
    assert len(descriptors) == 2 and not closed
    for call in calls:
        assert call[0] == str(path) and call[1] == 0x80000000
        assert call[4] == 3  # OPEN_EXISTING, never truncate or create a log
    for descriptor in descriptors:
        with pytest.raises(OSError):
            os.fstat(descriptor)


@pytest.mark.parametrize("failure", ["convert", "wrap"])
def test_windows_reader_releases_handle_when_opening_fails(tmp_path, monkeypatch, failure):
    import os
    import sys
    path = tmp_path / "test.log"
    path.write_text("existing log\n", encoding="utf-8")
    _, _, descriptors, closed = _windows_reader_api(monkeypatch, path)
    def fail(*args, **kwargs):
        raise OSError("synthetic opening failure")
    if failure == "convert":
        monkeypatch.setattr(sys.modules["msvcrt"], "open_osfhandle", fail)
    else:
        monkeypatch.setattr(runtime_logs.os, "fdopen", fail)
    with pytest.raises(OSError, match="synthetic opening failure"):
        runtime_logs._open_log_reader(path)
    if failure == "convert":
        assert closed == [42] and not descriptors
    else:
        assert closed == [] and len(descriptors) == 1
        with pytest.raises(OSError):
            os.fstat(descriptors[0])
    assert path.read_text(encoding="utf-8") == "existing log\n"


def test_numeric_token_metrics_remain_visible_but_credentials_are_redacted(tmp_path):
    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path)
    output = RuntimeLog(settings, "agent", category="politics", cycle_id=12)
    output.write("api_waiting", estimated_tokens=18000, reserved_tokens=175000,
                 token_budget=180000, access_token="private-access-token",
                 refresh_token=12345, input_tokens="secret-string", output_tokens=12000)
    record = _records(output.path)[-1]
    assert record["estimated_tokens"] == 18000 and record["token_budget"] == 180000
    assert record["output_tokens"] == 12000 and record["reserved_tokens"] == 175000
    assert all(record[key] == "[REDACTED]" for key in ("access_token", "refresh_token", "input_tokens"))
