"""Short cross-process billing circuit for workers sharing a local API key."""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid

from .config import PROJECT_ROOT

CREDIT_CODES = {"insufficient_quota", "credit_balance_exhausted", "billing_hard_limit_reached"}


def _path(settings):
    root = settings.manager_agent_log_dir
    if not root.is_absolute():
        root = PROJECT_ROOT / root
    fingerprint = hashlib.sha256(settings.openai_api_key.encode()).hexdigest()[:16]
    return root / "api_usage" / f"credit-pause-{fingerprint}.json"


def paused(settings):
    if settings is None or not settings.openai_api_key:
        return False
    try:
        value = json.loads(_path(settings).read_text())
        return float(value["until"]) > time.time()
    except (OSError, ValueError, KeyError, TypeError):
        return False


def pause(settings, code):
    if settings is None or not settings.openai_api_key or code not in CREDIT_CODES:
        return
    path = _path(settings)
    temporary = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(json.dumps({"code": code, "until": time.time() + 300}), encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        pass
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def clear_pause(settings):
    if settings is not None and settings.openai_api_key:
        _path(settings).unlink(missing_ok=True)
