from routing_test_support import historical_batch

"""Operator tool checks must never submit or mutate production work by accident."""
import importlib.util
import json
import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from progcons.config import Settings
from progcons.llm_state import RouterState

DIAGNOSTICS = Path(__file__).resolve().parents[1] / "deploy" / "diagnostics"
sys.path.insert(0, str(DIAGNOSTICS))
from batchcheck import audit as checks
from batchcheck import harvest as harvesting
from batchcheck import smoke as probes
from batchcheck.common import Report, error_details, readonly_state


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, openai_api_key="not-a-real-key",
                    llm_state_file=tmp_path / "production.sqlite3",
                    manager_agent_log_dir=tmp_path / "production-logs",
                    llm_paid_backup_enabled=True, anthropic_api_key="unused-backup",
                    llm_catalog_ttl_seconds=0)


class Remote:
    def __init__(self, *, reject=False, ambiguous=False):
        self.inputs, self.groups, self.outputs = {}, {}, {}
        self.upload_count = self.submit_count = self.download_count = 0
        self.reject, self.ambiguous = reject, ambiguous
        self.files = SimpleNamespace(create=self.upload, retrieve=self.file_info, content=self.content)
        self.batches = SimpleNamespace(create=self.create, retrieve=self.retrieve, list=self.list_batches)

    def upload(self, *, file, purpose):
        self.upload_count += 1
        assert purpose == "batch"
        file_id = "file-" + str(self.upload_count)
        self.inputs[file_id] = [json.loads(line) for line in file[1].decode().splitlines()]
        return SimpleNamespace(id=file_id)

    def create(self, **kwargs):
        self.submit_count += 1
        assert kwargs["endpoint"] == "/v1/responses" and kwargs["completion_window"] == "24h"
        batch_id = "batch-" + str(self.submit_count)
        rows = self.inputs[kwargs["input_file_id"]]
        self.groups[batch_id] = {**kwargs, "rows": rows}
        if self.ambiguous:
            raise TimeoutError("remote creation may have succeeded")
        return SimpleNamespace(id=batch_id, status="validating")

    def retrieve(self, batch_id):
        rows = self.groups[batch_id]["rows"]
        output = []
        for row in rows:
            if self.reject:
                output.append({"custom_id": row["custom_id"], "response": None,
                               "error": {"code": "invalid_model"}})
            else:
                output.append({"custom_id": row["custom_id"], "response": {
                    "status_code": 200, "body": {"model": "gpt-6-luna", "status": "completed",
                        "output_text": '{"ram_gb":8,"os":"Ubuntu"}',
                        "usage": {"input_tokens": 20, "output_tokens": 9, "total_tokens": 29}}}})
        self.outputs[batch_id] = "\n".join(json.dumps(row) for row in output)
        return SimpleNamespace(id=batch_id, status="completed", endpoint="/v1/responses",
            output_file_id=batch_id, error_file_id=None, created_at=int(time.time())-60,
            request_counts=SimpleNamespace(total=len(rows), completed=0 if self.reject else len(rows),
                                          failed=len(rows) if self.reject else 0))

    def file_info(self, file_id):
        return {"bytes": len(self.outputs[file_id].encode())}

    def content(self, file_id):
        self.download_count += 1
        return SimpleNamespace(text=self.outputs[file_id])

    def list_batches(self, **kwargs):
        return SimpleNamespace(data=[SimpleNamespace(id=key, status="in_progress", metadata=value["metadata"])
                                    for key, value in self.groups.items()])


def make_due(path):
    with sqlite3.connect(path) as db:
        db.execute("UPDATE llm_batches SET updated=0")


def test_smoke_real_worker_harvest_cache_and_restart_never_touch_production(settings, tmp_path, monkeypatch):
    production = RouterState(settings)
    production.enqueue("existing-production-request", {"model": "gpt-6-luna"})
    original = settings.llm_state_file.read_bytes()
    remote = Remote()
    monkeypatch.setattr("progcons.paid_llm_backup.PaidBackupWorker.__init__",
                        lambda *a, **k: pytest.fail("paid backup must never start"))
    report = Report(tmp_path, "smoke")
    seed_historical_smoke(settings, remote, tmp_path)
    assert probes.smoke(settings, remote, report, tmp_path) == "PASS"
    path = tmp_path / "data/batch-verification/smoke-v1/router.sqlite3"
    assert remote.submit_count == remote.upload_count == 1
    assert probes.smoke(settings, remote, report, tmp_path) == "PASS"
    assert remote.submit_count == 1
    make_due(path)
    assert probes.smoke(settings, remote, report, tmp_path) == "PASS"
    assert probes.smoke(settings, remote, report, tmp_path) == "PASS"
    assert remote.submit_count == remote.upload_count == remote.download_count == 1
    assert settings.llm_state_file.read_bytes() == original
    assert production.request("existing-production-request")["status"] == "queued"
    assert not (tmp_path / "production-logs").exists()
    usage = list((path.parent / "logs/api_usage").glob("*.jsonl"))
    assert len(usage) == 1 and '"billing_mode":"batch"' in usage[0].read_text()


def test_smoke_submission_unknown_reconciles_instead_of_resending(settings, tmp_path):
    remote = Remote(ambiguous=True)
    report = Report(tmp_path, "smoke")
    seed_historical_smoke(settings, remote, tmp_path)
    assert probes.smoke(settings, remote, report, tmp_path) == "WAIT"
    path = tmp_path / "data/batch-verification/smoke-v1/router.sqlite3"
    make_due(path)
    assert probes.smoke(settings, remote, report, tmp_path) == "PASS"
    assert remote.submit_count == remote.upload_count == 1


def test_smoke_missing_state_never_resubmits(settings, tmp_path):
    remote = Remote()
    report = Report(tmp_path, "smoke")
    seed_historical_smoke(settings, remote, tmp_path)
    (tmp_path / "data/batch-verification/smoke-v1/router.sqlite3").unlink()
    with pytest.raises(RuntimeError, match="state_missing"):
        probes.smoke(settings, remote, report, tmp_path)
    assert remote.submit_count == 1


def test_smoke_remote_failed_request_is_not_a_pass(settings, tmp_path):
    remote, report = Remote(reject=True), Report(tmp_path, "smoke")
    seed_historical_smoke(settings, remote, tmp_path)
    make_due(tmp_path / "data/batch-verification/smoke-v1/router.sqlite3")
    assert probes.smoke(settings, remote, report, tmp_path) == "FAIL"
    assert report.data["reason"] == "invalid_model"
    assert remote.submit_count == 1


def test_audit_read_only_and_checks_real_schemas(settings, tmp_path, monkeypatch):
    state = RouterState(settings)
    options = probes.probe_options()
    state.enqueue("request-1", options)
    with state.db() as db:
        db.execute("INSERT INTO llm_batches(id,status,batch_id,updated) VALUES('group-1','in_progress','batch-1',0)")
        db.execute("UPDATE llm_requests SET status='submitted',group_id='group-1'")
    remote = Remote()
    remote.groups["batch-1"] = {"rows": [{"custom_id": "request-1"}]}
    monkeypatch.setattr(checks, "schema_registry", lambda: {"BatchProbeOutput": probes.BatchProbeOutput})
    before = settings.llm_state_file.read_bytes()
    report = Report(tmp_path, "audit")
    assert checks.audit(settings, remote, report) == "PASS"
    assert settings.llm_state_file.read_bytes() == before
    assert state.request("request-1")["status"] == "submitted"
    assert remote.submit_count == remote.upload_count == 0
    assert report.data["batches"][0]["verification"]["counts"]["needs_app_harvest"] == 1
    serialized = json.dumps(report.data)
    assert "output_text" not in serialized and "Extract only" not in serialized


def test_readonly_missing_db_does_not_create_it(tmp_path):
    missing = tmp_path / "missing.sqlite3"
    with pytest.raises(FileNotFoundError), readonly_state(missing):
        pass
    assert not missing.exists()


@pytest.mark.parametrize("mode,reason", [
    ("duplicate", "unexpected_or_duplicate_custom_id"),
    ("missing", "terminal_batch_missing_results"),
    ("unknown", "unexpected_or_duplicate_custom_id"),
    ("wrong_model", "unexpected_response_model"),
])
def test_result_identity_errors_are_detected(mode, reason):
    row = {"custom_id": "a", "response": {"status_code": 200, "body": {
        "model": "gpt-6-luna", "status": "completed", "output_text": '{"ram_gb":8,"os":"Ubuntu"}'}}}
    rows = [row]
    if mode == "duplicate":
        rows.append(row)
    elif mode == "missing":
        rows = []
    elif mode == "unknown":
        row["custom_id"] = "unknown"
    else:
        row["response"]["body"]["model"] = "another-model"
    remote = Remote()
    remote.outputs["file"] = "\n".join(json.dumps(r) for r in rows)
    result = checks.check_results(remote, {"output_file_id": "file"},
        {"a": {"status": "submitted", "schema_name": "BatchProbeOutput"}},
        {"BatchProbeOutput": probes.BatchProbeOutput}, 10000)
    assert any(i.get("reason") == reason for i in result["issues"])


def test_invalid_structured_response_never_passes():
    remote = Remote()
    remote.outputs["file"] = json.dumps({"custom_id": "a", "response": {"status_code": 200,
        "body": {"status": "completed", "output_text": '{"ram_gb":32,"os":"Ubuntu"}'}}})
    result = checks.check_results(remote, {"output_file_id": "file"},
        {"a": {"status": "submitted", "schema_name": "BatchProbeOutput"}},
        {"BatchProbeOutput": probes.BatchProbeOutput}, 10000)
    assert result["issues"][0]["reason"] == "invalid_json"
    assert not result["requests"]


def test_size_limit_prevents_result_download():
    remote = Remote()
    remote.outputs["large"] = "x" * 100
    with pytest.raises(RuntimeError, match="size_limit"):
        checks.file_text(remote, "large", 10)
    assert remote.download_count == 0


def test_errors_never_serialize_raw_provider_body():
    error = RuntimeError("sensitive prompt and secret")
    error.body = {"error": {"message": "sensitive prompt", "code": "invalid_api_key"}}
    detail = json.dumps(error_details(error))
    assert "sensitive" not in detail and "secret" not in detail
    assert "invalid_api_key" in detail


@pytest.mark.parametrize("command", ["smoke", "watch-one"])
def test_cli_interrupt_records_resume_path(tmp_path, monkeypatch, command):
    spec = importlib.util.spec_from_file_location("batch_check_cli", DIAGNOSTICS / "batch_check.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    (tmp_path / "src/progcons").mkdir(parents=True)
    monkeypatch.setattr(sys, "argv", ["batch_check.py", command, "--root", str(tmp_path), "--topic", "1"])
    monkeypatch.setattr(cli, "load_environment", lambda root, **kw:
                        SimpleNamespace(llm_state_file="isolated", openai_api_key="test", database_url="sqlite:///:memory:"))
    client = SimpleNamespace(close=lambda: None)
    monkeypatch.setattr(cli, "open_client", lambda settings: client)
    monkeypatch.setattr(cli, "preflight", lambda *args: None)
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt
    monkeypatch.setattr(probes, "smoke", interrupted)
    from batchcheck import watch
    monkeypatch.setattr(watch, "watch_one", interrupted)
    assert cli.main() == 130
    reports = list((tmp_path / "logs/batch-verification").glob("*/report.json"))
    assert json.loads(reports[0].read_text())["status"] == "INTERRUPTED"


def test_real_sdk_harvests_historical_batch_without_post_requests(settings, tmp_path):
    from openai import OpenAI

    requests = []
    batch_rows = []
    def handle(request):
        requests.append((request.method, request.url.path))
        if request.method == "POST" and request.url.path == "/v1/files":
            raw = request.content
            assert b'"custom_id"' in raw and b'"gpt-6-luna"' in raw
            return httpx.Response(200, json={"id": "file-sdk", "bytes": len(raw), "object": "file",
                                           "created_at": 1, "filename": "batch.jsonl", "purpose": "batch"})
        if request.method == "POST" and request.url.path == "/v1/batches":
            payload = json.loads(request.content)
            assert payload["endpoint"] == "/v1/responses" and payload["input_file_id"] == "file-sdk"
            assert payload["completion_window"] == "24h"
            return httpx.Response(200, json={"id": "batch-sdk", "object": "batch",
                "endpoint": "/v1/responses", "status": "validating", "created_at": 1,
                "completion_window": "24h", "input_file_id": "file-sdk"})
        if request.method == "GET" and request.url.path == "/v1/batches/batch-sdk":
            return httpx.Response(200, json={"id": "batch-sdk", "object": "batch",
                "endpoint": "/v1/responses", "status": "completed", "created_at": 1,
                "completion_window": "24h", "input_file_id": "file-sdk",
                "output_file_id": "output-sdk", "request_counts": {"total": 1, "completed": 1, "failed": 0}})
        if request.method == "GET" and request.url.path == "/v1/files/output-sdk/content":
            return httpx.Response(200, text=json.dumps({"custom_id": batch_rows[0], "response": {
                "status_code": 200, "body": {"id": "resp-sdk", "status": "completed", "output": [
                    {"type": "message", "role": "assistant", "content": [
                        {"type": "output_text", "text": '{"ram_gb":8,"os":"Ubuntu"}'}]}],
                    "usage": {"input_tokens": 20, "output_tokens": 9, "total_tokens": 29}}}}))
        pytest.fail(f"unexpected network operation: {request.method} {request.url.path}")
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        client = OpenAI(api_key="test", base_url="https://api.openai.com/v1", http_client=http, max_retries=0)
        report = Report(tmp_path, "smoke")
        batch_rows.append(seed_historical_smoke(settings, client, tmp_path, remote_id="batch-sdk"))
        path = tmp_path / "data/batch-verification/smoke-v1/router.sqlite3"
        with sqlite3.connect(path) as db:
            batch_rows.append(db.execute("SELECT key FROM llm_requests").fetchone()[0])
        make_due(path)
        assert probes.smoke(settings, client, report, tmp_path) == "PASS"
        assert requests == [("GET", "/v1/batches/batch-sdk"), ("GET", "/v1/files/output-sdk/content")]


def test_active_remote_batch_is_wait_not_error(settings, tmp_path, monkeypatch):
    state = RouterState(settings)
    state.enqueue("a", probes.probe_options())
    with state.db() as db:
        db.execute("INSERT INTO llm_batches(id,status,batch_id,updated) VALUES('g','in_progress','b',0)")
        db.execute("UPDATE llm_requests SET status='submitted',group_id='g'")
    remote = SimpleNamespace(batches=SimpleNamespace(retrieve=lambda _: {
        "id": "b", "status": "in_progress", "endpoint": "/v1/responses",
        "created_at": int(time.time()), "request_counts": {"total": 1, "completed": 0, "failed": 0}}))
    monkeypatch.setattr(checks, "schema_registry", dict)
    report = Report(tmp_path, "audit")
    assert checks.audit(settings, remote, report) == "WAIT"
    assert report.data["batches"][0]["issues"] == []


def test_smoke_lock_prevents_concurrent_run(settings, tmp_path):
    _, directory = probes.isolated_settings(settings, tmp_path, "same-run")
    with (probes.run_lock(directory), pytest.raises(RuntimeError, match="another_smoke_check"),
          probes.run_lock(directory)):
        pytest.fail("second process must not enter the same smoke run")


def test_audit_detects_inconsistent_remote_success_count(settings, tmp_path, monkeypatch):
    state = RouterState(settings)
    state.enqueue("a", probes.probe_options())
    with state.db() as db:
        db.execute("INSERT INTO llm_batches(id,status,batch_id,updated) VALUES('g','in_progress','b',0)")
        db.execute("UPDATE llm_requests SET status='submitted',group_id='g'")
    remote = Remote()
    remote.groups["b"] = {"rows": [{"custom_id": "a"}]}
    original = remote.batches.retrieve
    def inconsistent(batch_id):
        batch = original(batch_id)
        batch.request_counts.completed = 0
        return batch
    remote.batches.retrieve = inconsistent
    monkeypatch.setattr(checks, "schema_registry", lambda: {"BatchProbeOutput": probes.BatchProbeOutput})
    report = Report(tmp_path, "audit")
    assert checks.audit(settings, remote, report) == "FAIL"
    assert any(i["reason"] == "remote_success_count_does_not_match_validated_results"
               for i in report.data["batches"][0]["issues"])


def existing_group(state, *, key="a", group="g", batch="b"):
    state.enqueue(key, probes.probe_options())
    state.remember(key, probes.probe_options())
    with state.db() as db:
        db.execute("INSERT INTO llm_batches(id,status,batch_id,updated) VALUES(?,'in_progress',?,0)",
                   (group, batch))
        db.execute("UPDATE llm_requests SET status='submitted',group_id=? WHERE key=?", (group, key))


def test_harvest_only_persists_completed_outputs_but_leaves_queued_and_pending(settings, tmp_path, monkeypatch):
    state = RouterState(settings)
    existing_group(state)
    existing_group(state, key="pending", group="pending-group", batch="pending-batch")
    state.enqueue("queued", probes.probe_options())
    remote = Remote()
    remote.groups["b"] = {"rows": [{"custom_id": "a"}]}
    original = remote.batches.retrieve
    def retrieve(batch_id):
        if batch_id == "pending-batch":
            return {"id": batch_id, "status": "in_progress", "endpoint": "/v1/responses",
                    "created_at": int(time.time()),
                    "request_counts": {"total": 1, "completed": 0, "failed": 0}}
        return original(batch_id)
    remote.batches.retrieve = retrieve
    monkeypatch.setattr(harvesting, "schema_registry", lambda: {"BatchProbeOutput": probes.BatchProbeOutput})
    monkeypatch.setattr("progcons.llm_batch.LunaBatchWorker.pump", lambda *a: pytest.fail("no full worker tick"))
    monkeypatch.setattr("progcons.paid_llm_backup.PaidBackupWorker.__init__",
                        lambda *a, **k: pytest.fail("no paid backup worker"))
    report = Report(tmp_path, "harvest-only")
    assert harvesting.harvest_only(settings, remote, report) == "WAIT"
    assert report.data["harvested_requests"] == 1
    assert report.data["after_request_statuses"] == {"completed": 1, "queued": 1, "submitted": 1}
    assert state.request("queued")["status"] == "queued"
    assert state.request("pending")["status"] == "submitted"
    assert state.request("a")["status"] == "completed"
    assert remote.submit_count == remote.upload_count == 0 and remote.download_count == 1
    assert settings.llm_paid_backup_enabled is True
    backup = report.path / "router-before.sqlite3"
    assert backup.stat().st_mode & 0o777 == 0o600
    with sqlite3.connect(backup) as db:
        assert db.execute("SELECT status FROM llm_requests WHERE key='a'").fetchone()[0] == "submitted"
    second = Report(tmp_path, "harvest-only")
    assert harvesting.harvest_only(settings, remote, second) == "WAIT"
    assert second.data["harvested_requests"] == 0
    assert remote.download_count == 1


def test_harvest_only_blocks_invalid_schema_before_any_db_change(settings, tmp_path, monkeypatch):
    state = RouterState(settings)
    existing_group(state)
    before = settings.llm_state_file.read_bytes()
    remote = Remote()
    remote.groups["b"] = {"rows": [{"custom_id": "a"}]}
    original = remote.batches.retrieve
    def invalid(batch_id):
        batch = original(batch_id)
        remote.outputs[batch_id] = remote.outputs[batch_id].replace('\\"ram_gb\\":8', '\\"ram_gb\\":32')
        return batch
    remote.batches.retrieve = invalid
    monkeypatch.setattr(harvesting, "schema_registry", lambda: {"BatchProbeOutput": probes.BatchProbeOutput})
    report = Report(tmp_path, "harvest-only")
    assert harvesting.harvest_only(settings, remote, report) == "FAIL"
    assert settings.llm_state_file.read_bytes() == before
    assert state.request("a")["status"] == "submitted"
    assert report.data["batches"][0]["reason"] == "result_validation_failed"


def test_harvest_only_respects_actual_worker_lock(settings, tmp_path):
    RouterState(settings)
    report = Report(tmp_path, "harvest-only")
    with (harvesting.worker_lock(settings.llm_state_file),
          pytest.raises(RuntimeError, match="batch_worker_busy")):
        harvesting.harvest_only(settings, Remote(), report)
    assert not (report.path / "router-before.sqlite3").exists()


def test_harvest_only_remote_failure_does_not_touch_request(settings, tmp_path, monkeypatch):
    state = RouterState(settings)
    existing_group(state)
    before = settings.llm_state_file.read_bytes()
    remote = SimpleNamespace(batches=SimpleNamespace(retrieve=lambda _: {
        "id": "b", "status": "failed", "endpoint": "/v1/responses", "created_at": int(time.time()),
        "request_counts": {"total": 1, "completed": 0, "failed": 1}}))
    monkeypatch.setattr(harvesting, "schema_registry", dict)
    report = Report(tmp_path, "harvest-only")
    assert harvesting.harvest_only(settings, remote, report) == "FAIL"
    assert settings.llm_state_file.read_bytes() == before
    assert state.request("a")["status"] == "submitted"


def seed_historical_smoke(settings, client, root, *, remote_id=None):
    from batchcheck.common import write_json

    from progcons.llm_batch import LunaBatchWorker
    from progcons.llm_state import digest
    isolated, directory = probes.isolated_settings(settings, root, 'smoke-v1')
    state = RouterState(isolated)
    options = probes.probe_options()
    key = digest({'routing_version': 1, 'options': options})
    state.enqueue(key, options)
    state.remember(key, options)
    if remote_id is None:
        worker = LunaBatchWorker(isolated, client=client)
        historical_batch(worker)
    else:
        with state.db() as db:
            db.execute("INSERT INTO llm_batches(id,status,batch_id,updated,submitted_at) VALUES ('historical','in_progress',?,0,?)", (remote_id, time.time()))
            db.execute("UPDATE llm_requests SET status='submitted',group_id='historical'")
    write_json(directory / 'run.json', {'request_key': key})
    return key


def test_new_batch_smoke_is_blocked_without_any_provider_or_production_change(settings, tmp_path, monkeypatch):
    production = RouterState(settings)
    production.enqueue('saved', {'model': 'gpt-6-luna'})
    before = settings.llm_state_file.read_bytes()
    remote = Remote()
    report = Report(tmp_path, 'blocked-smoke')
    monkeypatch.setattr('progcons.paid_llm_backup.PaidBackupWorker.__init__', lambda *a, **k: pytest.fail('no direct inference'))
    assert probes.smoke(settings, remote, report, tmp_path) == 'BLOCKED'
    assert report.data['reason'] == 'new_remote_batch_disabled_by_routing_policy'
    assert remote.submit_count == remote.upload_count == remote.download_count == 0
    assert settings.llm_state_file.read_bytes() == before
