"""Shared environment loading, private reports, errors and Batch metadata."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import traceback
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

TERMINAL = {"completed", "failed", "expired", "cancelled"}
MODEL = "gpt-6-luna"


def field(value, name, default=None):
    return value.get(name, default) if isinstance(value, dict) else getattr(value, name, default)


def stamp(value=None):
    return datetime.fromtimestamp(value or time.time(), UTC).isoformat(timespec="seconds")


def error_details(exc):
    """Keep useful diagnostics without provider bodies, credentials or source text."""
    details = {
        "type": type(exc).__name__, "reason": getattr(exc, "reason", None),
        "http_status": getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None),
        "trace": [{"file": Path(frame.filename).name, "line": frame.lineno,
                   "function": frame.name} for frame in traceback.extract_tb(exc.__traceback__)[-8:]],
    }
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        error = body.get("error", body)
        if isinstance(error, dict):
            for name in ("code", "type", "param"):
                value = error.get(name)
                if isinstance(value, str) and re.fullmatch(r"[\w.:/\[\]-]{1,120}", value):
                    details["provider_" + name] = value
    request_id = getattr(exc, "request_id", None)
    if request_id:
        details["request_id"] = str(request_id)[:120]
    return details


def write_json(path, data):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.chmod(0o600)
    temporary.replace(path)


class Report:
    def __init__(self, root, command, *, parent=None):
        os.umask(0o077)
        name = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ") + "-" + command
        self.path = (parent if parent is not None else root / "logs" / "batch-verification") / name
        self.path.mkdir(parents=True, mode=0o700)
        self.data = {"command": command, "started_at": stamp(), "status": "RUNNING"}
        self.event("report_started", directory=str(self.path))

    def event(self, name, **details):
        event = {"at": stamp(), "event": name, **details}
        line = json.dumps(event, ensure_ascii=False)
        with (self.path / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
        with (self.path / "run.log").open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
        print(line, flush=True)

    def save(self, status, **details):
        self.data.update(status=status, updated_at=stamp(), **details)
        write_json(self.path / "report.json", self.data)


def load_environment(root, *, require_openai=True):
    """Load the same private worker file, with no application/DB startup."""
    from dotenv import load_dotenv

    credentials = root / ".env.worker"
    if not credentials.is_file() or credentials.stat().st_mode & 0o077:
        raise RuntimeError("worker_file_missing_or_not_private")
    os.chdir(root)
    os.environ["PROGCONS_PROJECT_ROOT"] = str(root)
    load_dotenv(credentials, override=True)
    import progcons
    from progcons.config import Settings

    if not Path(progcons.__file__).resolve().is_relative_to(root / "src" / "progcons"):
        raise RuntimeError("wrong_installed_checkout_use_target_venv")
    settings = Settings()
    if require_openai and not settings.openai_api_key:
        raise RuntimeError("openai_api_key_missing")
    base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    if require_openai and base != "https://api.openai.com/v1":
        raise RuntimeError("custom_openai_endpoint_not_supported_by_this_check")
    return settings


def open_client(settings):
    from openai import OpenAI

    return OpenAI(api_key=settings.openai_api_key, base_url="https://api.openai.com/v1",
                  timeout=30, max_retries=0)


@contextmanager
def readonly_state(path):
    path = path.resolve()
    if not path.is_file():
        raise FileNotFoundError("router_state_file_missing")
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        yield connection
    finally:
        connection.close()


def batch_info(batch):
    counts = field(batch, "request_counts", {}) or {}
    return {
        "batch_id": field(batch, "id"), "remote_status": field(batch, "status"),
        "endpoint": field(batch, "endpoint"),
        "counts": {key: field(counts, key) for key in ("total", "completed", "failed")},
        **{name: field(batch, name) for name in ("created_at", "expires_at", "completed_at")},
        "age_seconds": max(0, int(time.time() - field(batch, "created_at", time.time()))),
    }


def preflight(client, report):
    model = client.models.retrieve(MODEL)
    if field(model, "id") != MODEL:
        raise RuntimeError("unexpected_model_metadata")
    report.event("model_metadata_access_pass", model=MODEL,
                 scope="metadata_only_actual_inference_is_checked_separately")

# progcons-secret-loader-v52
from progcons.secret_settings import protect_environment_loader as _protect_loader_v52
load_environment=_protect_loader_v52(load_environment)
