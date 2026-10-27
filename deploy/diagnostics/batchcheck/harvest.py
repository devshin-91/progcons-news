"""Validate and harvest only completed existing batches; never submit/resume."""
from __future__ import annotations

import os
import sqlite3
import time
from contextlib import contextmanager
from types import SimpleNamespace

from .audit import check_results, read_local, schema_registry
from .common import TERMINAL, batch_info, error_details, field, readonly_state


@contextmanager
def worker_lock(path):
    import fcntl

    with path.with_suffix(".worker.lock").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("batch_worker_busy_no_harvest_performed") from None
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def backup_state(source, destination):
    fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    with readonly_state(source) as src, sqlite3.connect(destination) as dst:
        src.backup(dst)


class ReadOnlyFiles:
    """Cache verified outputs for the application harvester; no upload API."""
    def __init__(self, client):
        self.client = client
        self.files = self
        self.metadata, self.contents = {}, {}

    def retrieve(self, file_id):
        if file_id not in self.metadata:
            self.metadata[file_id] = self.client.files.retrieve(file_id)
        return self.metadata[file_id]

    def content(self, file_id):
        if file_id not in self.contents:
            content = self.client.files.content(file_id)
            text = field(content, "text", "")
            self.contents[file_id] = SimpleNamespace(text=text() if callable(text) else text)
        return self.contents[file_id]


def harvest_only(settings, client, report, *, limit=20, max_bytes=25_000_000, group_ids=None):
    path = settings.llm_state_file.resolve()
    if not path.is_file():
        raise FileNotFoundError("router_state_file_missing")
    with worker_lock(path):
        backup = report.path / "router-before.sqlite3"
        backup_state(path, backup)
        report.event("state_backup_created", path=str(backup), permissions="600")
        before = read_local(path, limit, group_ids=group_ids)
        schemas, results, total_harvested = schema_registry(), [], 0
        for group in before["groups"]:
            item = {"group_id": group["id"], "batch_id": group["batch_id"]}
            if group["status"] == "completed":
                item.update(status="SKIP", reason="local_group_already_terminal")
            elif group["status"] in TERMINAL:
                item.update(status="FAIL", reason="existing_failed_group_requires_review")
            elif not group["batch_id"]:
                item.update(status="WAIT", reason="no_remote_id_no_resubmission")
            else:
                try:
                    item, count = _harvest_group(settings, client, report, group, schemas, max_bytes)
                    total_harvested += count
                except Exception as exc:  # noqa: BLE001 - preserve recoverable partial harvest
                    item.update(status="FAIL", error=error_details(exc))
            results.append(item)
            report.event("harvest_group", **item)
        after = read_local(path, limit, group_ids=group_ids)
        status = ("FAIL" if any(r["status"] == "FAIL" for r in results) else
                  "WAIT" if any(r["status"] == "WAIT" for r in results) else "PASS")
        report.save(status, harvested_requests=total_harvested, batches=results,
                    before_request_statuses=before["request_statuses"],
                    after_request_statuses=after["request_statuses"], backup=str(backup),
                    scope="existing_completed_results_only_no_submit_no_backup_provider_no_analysis_resume")
        report.event("harvest_finished", status=status, harvested_requests=total_harvested,
                     before=before["request_statuses"], after=after["request_statuses"])
        return status


def _harvest_group(settings, client, report, group, schemas, max_bytes):
    remote = client.batches.retrieve(group["batch_id"])
    item = {"group_id": group["id"], **batch_info(remote)}
    if item["remote_status"] not in TERMINAL:
        return {**item, "status": "WAIT", "reason": "remote_batch_not_terminal"}, 0
    if item["remote_status"] != "completed":
        return {**item, "status": "FAIL", "reason": "remote_terminal_failure_requires_review"}, 0
    if (not group["requests"] or item["endpoint"] != "/v1/responses"
            or item["counts"]["total"] != len(group["requests"])
            or item["counts"]["failed"] != 0):
        return {**item, "status": "FAIL", "reason": "remote_local_identity_or_count_mismatch"}, 0
    if any(r["status"] not in {"submitted", "completed"} for r in group["requests"].values()):
        return {**item, "status": "FAIL", "reason": "unexpected_local_request_status"}, 0
    reader = ReadOnlyFiles(client)
    checked = check_results(reader, remote, group["requests"], schemas, max_bytes)
    if checked["issues"] or checked["counts"].get("schema_valid", 0) != item["counts"]["completed"]:
        return {**item, "status": "FAIL", "reason": "result_validation_failed",
                "issues": checked["issues"]}, 0
    from progcons.llm_batch import LunaBatchWorker

    # Expose only files.content to the app harvester; submitting is impossible
    # through this client. Do not call pump(), tick(), or any resume function.
    restricted = SimpleNamespace(files=SimpleNamespace(content=reader.content))
    worker = LunaBatchWorker(settings.model_copy(update={"llm_paid_backup_enabled": False}),
                             client=restricted)
    try:
        counts = worker._harvest(group, remote)
        with worker.state.db() as db:
            unfinished = db.execute("SELECT count(*) FROM llm_requests "
                "WHERE group_id=? AND status<>'completed'", (group["id"],)).fetchone()[0]
            if unfinished or counts["failed"]:
                raise RuntimeError("harvest_did_not_complete_all_group_requests")
            db.execute("UPDATE llm_batches SET status='completed',updated=?,error=NULL WHERE id=?",
                       (time.time(), group["id"]))
        worker.state.set("batch_progress:" + group["id"], {
            "status": "completed", "batch_id": group["batch_id"],
            **item["counts"], "polled_at": time.time(),
        })
        worker.state.event("batch_harvest_only", group_id=group["id"],
                           batch_id=group["batch_id"], completed=counts["completed"])
        report.event("verified_results_persisted", group_id=group["id"], **counts)
        return {**item, "status": "PASS", "harvested": counts["completed"],
                "schema_valid": checked["counts"]["schema_valid"]}, counts["completed"]
    finally:
        worker.close()
