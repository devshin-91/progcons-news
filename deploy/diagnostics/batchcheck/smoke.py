"""One tiny paid Batch in isolated state, using the actual application worker."""
from __future__ import annotations

import json
import re
import time
from contextlib import contextmanager
from typing import Literal

from pydantic import BaseModel, ConfigDict

from .common import MODEL, error_details, stamp, write_json


class BatchProbeOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ram_gb: Literal[8]
    os: Literal["Ubuntu"]


def probe_options():
    from progcons.gpt_client import OpenAIResponsesGPT

    return {
        "model": MODEL, "reasoning": {"effort": "none"}, "max_output_tokens": 256,
        "store": False, "text": OpenAIResponsesGPT._format(BatchProbeOutput),
        "input": [
            {"role": "system", "content": "Extract only the requested facts as JSON."},
            {"role": "user", "content": "The server has 8 GB RAM and runs Ubuntu."},
        ],
    }


def isolated_settings(settings, root, run):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", run):
        raise ValueError("invalid_smoke_run_name")
    directory = root / "data" / "batch-verification" / run
    resolved = directory.resolve()
    if resolved != directory.absolute():
        raise RuntimeError("smoke_path_must_not_use_symlinks")
    state = directory / "router.sqlite3"
    if state.resolve() == settings.llm_state_file.resolve() or state.is_symlink():
        raise RuntimeError("smoke_state_must_be_separate_from_production")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    return settings.model_copy(update={
        "llm_state_file": state, "manager_agent_log_dir": directory / "logs",
        "api_usage_environment": "batch-verification", "llm_routing_mode": "free_first_batch",
        "llm_paid_backup_enabled": False, "llm_batch_size": 1, "llm_batch_poll_seconds": 10,
        "llm_result_retention_days": 30,
    }), directory


@contextmanager
def run_lock(directory):
    import fcntl

    with (directory / ".check.lock").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("another_smoke_check_is_running_for_this_run") from None
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


class CachedOnlyHTTP:
    """A completed request replay must work without any inference network call."""
    def get(self, *args, **kwargs):
        raise AssertionError("cache_replay_attempted_network")

    post = get


def replay_completed(settings, key, options):
    from progcons.free_llm_router import FreeFirstRouter

    router = FreeFirstRouter(settings, http=CachedOnlyHTTP())
    try:
        first = router.request(schema=BatchProbeOutput, options=options, deadline=time.monotonic()+30)
        second = router.request(schema=BatchProbeOutput, options=options, deadline=time.monotonic()+30)
        if first != second or first.ram_gb != 8 or first.os != "Ubuntu":
            raise RuntimeError("cached_result_content_mismatch")
        if router.state.request(key)["status"] != "completed":
            raise RuntimeError("cached_request_not_completed")
        return first.model_dump()
    finally:
        router.close()


def smoke(settings, client, report, root, *, run="smoke-v1", watch=False, interval=30):
    isolated, directory = isolated_settings(settings, root, run)
    with run_lock(directory):
        return _smoke_locked(isolated, client, report, directory, watch, interval)


def _smoke_locked(settings, client, report, directory, watch, interval):
    from progcons.llm_batch import LunaBatchWorker
    from progcons.llm_state import digest

    options = probe_options()
    key = digest({"routing_version": 1, "options": options})
    manifest = directory / "run.json"
    existing = manifest.is_file()
    if existing:
        previous = json.loads(manifest.read_text(encoding="utf-8"))
        if previous.get("request_key") != key:
            raise RuntimeError("existing_smoke_request_changed_use_a_new_run_name")
        if not settings.llm_state_file.is_file():
            raise RuntimeError("existing_smoke_state_missing_no_automatic_resubmit")
    elif settings.llm_state_file.exists():
        raise RuntimeError("untracked_smoke_state_no_automatic_resubmit")

    if not existing:
        report.save('BLOCKED', reason='new_remote_batch_disabled_by_routing_policy',
                    state_directory=str(directory), new_model_calls=0)
        return 'BLOCKED'

    worker = LunaBatchWorker(settings, client=client)
    try:
        if existing and worker.state.request(key) is None:
            raise RuntimeError("existing_smoke_request_missing_no_automatic_resubmit")
        with worker.state.db() as db:
            other = db.execute("SELECT count(*) FROM llm_requests WHERE key<>?", (key,)).fetchone()[0]
        if other:
            raise RuntimeError("smoke_state_contains_unexpected_requests")
        if not existing:
            worker.state.enqueue(key, options)
            worker.state.remember(key, options)
            write_json(manifest, {"created_at": stamp(), "request_key": key, "model": MODEL,
                                  "max_output_tokens": 256, "requests": 1})
        report.event("isolated_smoke_state", directory=str(directory), request_key=key,
                     existing_run=existing, paid_backup_enabled=False)
        while True:
            row = worker.state.request(key)
            if row["status"] == "completed":
                before = worker.state.summary()["batches"]
                output = replay_completed(settings, key, options)
                after = worker.state.summary()["batches"]
                if before != after:
                    raise RuntimeError("cache_replay_changed_batches")
                report.event("smoke_pass", output=output,
                             checks=["batch_submit", "batch_harvest", "persisted_result",
                                     "strict_json_schema", "two_cached_replays_no_network"])
                report.save("PASS", state_directory=str(directory), output=output,
                            batches=after, scope="isolated_transport_and_cache_not_publication_pipeline")
                return "PASS"
            if row["status"] in {"failed", "backup_queued", "backup_unknown", "backup_running"}:
                report.save("FAIL", request_status=row["status"], reason=row["error"],
                            state_directory=str(directory))
                report.event("smoke_failed", request_status=row["status"], reason=row["error"])
                return "FAIL"
            if row['status'] in {'queued', 'free_retry', 'free_running'}:
                report.save('BLOCKED', reason='new_remote_batch_disabled_by_routing_policy',
                            request_status=row['status'], new_model_calls=0)
                return 'BLOCKED'
            result = worker.pump(include_paid_backup=False)
            summary = worker.state.summary()
            progress = [{**b, "remote_progress": worker.state.get("batch_progress:" + b["id"])}
                        for b in summary["batches"]]
            report.event("smoke_tick", worker=result, requests=summary["requests"], batches=progress)
            if result["errors"]:
                events = [e for e in summary["recent_events"] if e["kind"] in {
                    "batch_submit_error", "batch_poll_error"}]
                report.save("FAIL", worker=result, errors=events, state_directory=str(directory))
                return "FAIL"
            if worker.state.request(key)["status"] in {"completed", "failed"}:
                continue
            report.save("WAIT", requests=summary["requests"], batches=progress,
                        state_directory=str(directory), note="same_command_reuses_this_run")
            if not watch:
                return "WAIT"
            time.sleep(interval)
    except Exception as exc:
        report.event("smoke_exception", **error_details(exc))
        raise
    finally:
        worker.close()
