import importlib.util
import json
import os
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_batch_fanout as fanout
from fastapi import FastAPI
from fastapi.testclient import TestClient

from progcons import admin_status, llm_batch, scheduler
from progcons.admin import admin_router
from progcons.config import Settings
from progcons.llm_state import RouterState

environment = fanout.environment
path = Path(__file__).resolve().parents[1] / "deploy/scripts/configure_cloud_admin.py"
spec = importlib.util.spec_from_file_location("cloud_admin_setup", path)
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


def test_secret_file_preserves_literal_password_and_other_private_settings(tmp_path, monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD_FILE", raising=False)
    root, report = tmp_path / "repo", tmp_path / "report"
    root.mkdir()
    report.mkdir()
    (root / ".env").write_text("OPENAI_API_KEY=private-api-key\nADMIN_PASSWORD=old\n")
    (root / ".env.worker").write_text("GROQ_API_KEY=private-groq-key\nexport ADMIN_PASSWORD=old\n")
    owner = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
    password = "literal${HOME}'密码:secure123"
    setup.configure_files(root, report, password, operator=owner, web_gid=os.getgid())
    settings = Settings(_env_file=root / ".env")
    assert settings.admin_password == password
    assert "OPENAI_API_KEY=private-api-key" in (root / ".env").read_text()
    assert "GROQ_API_KEY=private-groq-key" in (root / ".env.worker").read_text()
    assert password not in (root / ".env").read_text()
    assert password not in repr(settings)
    assert (root / ".env.worker").stat().st_mode & 0o777 == 0o600
    assert (root / ".admin-password").stat().st_mode & 0o777 == 0o640
    assert (report / "before/.env").stat().st_mode & 0o777 == 0o600


def test_bad_password_or_symlink_does_not_change_configuration(tmp_path):
    (tmp_path / ".env").write_text("ADMIN_PASSWORD=old\n")
    (tmp_path / ".env.worker").write_text("KEY=private\n")
    report = tmp_path / "report"
    report.mkdir()
    owner = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
    with pytest.raises(RuntimeError, match="12_characters"):
        setup.configure_files(tmp_path, report, "short", operator=owner, web_gid=os.getgid())
    (tmp_path / ".admin-password").symlink_to(tmp_path / ".env")
    with pytest.raises(RuntimeError, match="symlink"):
        setup.configure_files(tmp_path, report, "long-enough-password", operator=owner, web_gid=os.getgid())
    assert (tmp_path / ".env").read_text() == "ADMIN_PASSWORD=old\n"


def test_password_file_world_readability_is_rejected_without_echoing_secret(tmp_path):
    path = tmp_path / "secret"
    path.write_text("private-password")
    path.chmod(0o644)
    with pytest.raises(RuntimeError, match="world_accessible") as error:
        Settings(_env_file=None, admin_password_file=path)
    assert "private-password" not in str(error.value)


def test_child_error_records_safe_reason_without_raw_child_output():
    error = setup.AdminCommandError(["runuser", "-u", "progcons-web", "--", "check_admin_local.py"],
                                   "PRIVATE_API_KEY\nRuntimeError: admin_pipeline_snapshot_not_available\n")
    assert error.child_reason == "admin_pipeline_snapshot_not_available"
    assert error.child_error_type == "RuntimeError"
    assert "check_admin_local" in error.reason and "PRIVATE_API_KEY" not in str(error)


def test_blank_optional_admin_files_keep_legacy_configuration_disabled():
    settings = Settings(_env_file=None, admin_password_file="", admin_pipeline_status_file="")
    assert settings.admin_password_file is None and settings.admin_pipeline_status_file is None


def test_worker_publishes_safe_snapshot_and_admin_auth_reads_only_that_snapshot(environment, tmp_path, monkeypatch):
    settings, factory, _topic, _articles = environment
    snapshot = tmp_path / "pipeline.json"
    secret_file = tmp_path / "password"
    password = "管理者${HOME}secure-123"
    secret_file.write_text(password)
    secret_file.chmod(0o640)
    settings = settings.model_copy(update={"admin_pipeline_status_file": snapshot,
                                          "admin_password": password})
    state = RouterState(settings)
    with state.db() as db:
        db.execute("INSERT INTO llm_requests(key,status,options,error,created,updated) VALUES(?,?,?,?,?,?)",
                   ("request", "failed", json.dumps({"input": "RAW_PRIVATE_PROMPT", "model": "test-model"}),
                    "failure with " + password, 1, 1))
    assert admin_status.publish_admin_status(settings, factory)["status"] == "saved"
    assert snapshot.stat().st_mode & 0o777 == 0o640
    assert password not in snapshot.read_text() and "RAW_PRIVATE_PROMPT" not in snapshot.read_text()
    monkeypatch.setattr("progcons.pipeline_status.pipeline_snapshot", lambda *a: pytest.fail("web cannot read raw router state"))
    app = FastAPI()
    app.include_router(admin_router(settings, factory))
    with TestClient(app) as client:
        assert client.get("/admin").status_code == 401
        assert client.get("/admin/status", auth=("admin", "wrong")).status_code == 401
        response = client.get("/admin/status", auth=("admin", password))
        assert response.status_code == 200
        body = response.json()
        assert body["llm"]["requests"] == {"failed": 1}
        assert body["llm"]["source"] == "worker_snapshot" and body["llm"]["stale"] is False
        assert password not in response.text and "RAW_PRIVATE_PROMPT" not in response.text


def test_stale_and_broken_snapshot_are_reported_without_provider_calls(environment, tmp_path):
    settings, factory, _topic, _articles = environment
    path = tmp_path / "snapshot.json"
    settings = settings.model_copy(update={"admin_pipeline_status_file": path})
    path.write_text(json.dumps({"version": 1, "observed_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
                                "cycles": [], "llm": {"state": "available", "requests": {"submitted": 9}}}))
    assert admin_status.admin_dashboard(settings, factory)["llm"]["stale"] is True
    path.write_text("broken")
    assert admin_status.admin_dashboard(settings, factory)["llm"]["state"] == "snapshot_unavailable"


@pytest.mark.parametrize("busy", [False, True])
def test_shared_batch_cycle_always_updates_admin_and_does_not_resume_when_busy(environment, monkeypatch, busy):
    settings, factory, *_ = environment
    calls = []
    monkeypatch.setattr(llm_batch, "tick", lambda *a: calls.append("tick") or {"completed": 3})
    monkeypatch.setattr(llm_batch, "resume_waiting_releases", lambda *a, **kw: calls.append("release") or [])
    monkeypatch.setattr(llm_batch, "resume_waiting_research", lambda *a, **kw: calls.append("research") or None)
    monkeypatch.setattr(admin_status, "update_admin_status", lambda *a: calls.append("snapshot") or {"status": "saved"})
    @contextmanager
    def lock(*a):
        yield not busy
    monkeypatch.setattr(scheduler, "_schedule_lock", lock)
    result = llm_batch.run_batch_cycle(settings, factory)
    assert calls == (["tick", "snapshot"] if busy else ["tick", "release", "research", "snapshot"])
    assert result["resume_status"] == ("busy" if busy else "processed")
    assert result["admin_snapshot"]["status"] == "saved"


def test_batch_failure_still_publishes_error_state(environment, monkeypatch):
    settings, factory, *_ = environment
    calls = []
    def fail(*a):
        raise RuntimeError("injected_batch_failure")
    monkeypatch.setattr(llm_batch, "tick", fail)
    monkeypatch.setattr(admin_status, "update_admin_status", lambda *a: calls.append("snapshot"))
    with pytest.raises(RuntimeError, match="injected"):
        llm_batch.run_batch_cycle(settings, factory)
    assert calls == ["snapshot"]


def test_scheduler_registers_one_integrated_batch_callback_without_firing_it(environment, monkeypatch):
    settings, _factory, *_ = environment
    jobs, calls = [], []
    class FakeScheduler:
        def __init__(self, **kwargs):
            pass
        def add_job(self, fn, trigger, **kwargs):
            jobs.append((fn, trigger, kwargs))
        def start(self):
            pass
    monkeypatch.setattr(scheduler, "BlockingScheduler", FakeScheduler)
    monkeypatch.setattr(llm_batch, "run_batch_cycle", lambda *a, **kw: calls.append("common") or {})
    scheduler.run_scheduler(settings)
    batches = [job for job in jobs if job[2]["id"] == "llm-batch-tick"]
    assert len(batches) == 1 and batches[0][2]["seconds"] == settings.llm_batch_poll_seconds
    assert batches[0][2]["max_instances"] == 1
    assert calls == []
    batches[0][0]()
    assert calls == ["common"]
