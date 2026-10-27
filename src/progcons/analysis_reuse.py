"""Reuse only validated results from identical semantic inputs, across Topic IDs."""
from __future__ import annotations

import hashlib
import json

from .db import session_scope
from .models import AnalysisReuseRecord
from .prompt_review import PROMPT_REVIEW_VERSION
from .runtime_logs import log_runtime_event


def reuse_key(stage, settings, gpt, model, prompt_version, system_prompt, payload, schema):
    effort = getattr(gpt, "reasoning_effort", None) or getattr(gpt, "effort", None)
    value = {"version": 1, "stage": stage, "model": model,
             "effort": effort or ("none" if model == "gpt-6-luna" else "model_default"),
             "prompt_version": prompt_version, "prompt_review": PROMPT_REVIEW_VERSION,
             "system_prompt": system_prompt, "schema": schema.model_json_schema(),
             "payload": payload, "rights_profile": settings.rights_profile}
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest()


def load_reuse(factory, key, *, stage):
    with session_scope(factory) as session:
        record = session.get(AnalysisReuseRecord, key)
        value = json.loads(record.result_json) if record else None
    log_runtime_event("analysis_reuse", stage=stage, cache_hit=value is not None,
                      cache_key=key, llm_calls=0)
    return value


def store_reuse(factory, key, stage, value):
    """Concurrent writers keep the first validated result; no transaction spans an API call."""
    values = {"cache_key": key, "stage": stage, "result_json": json.dumps(
        value, ensure_ascii=False, separators=(",", ":"))}
    with session_scope(factory) as session:
        if session.get_bind().dialect.name == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        else:
            from sqlalchemy.dialects.sqlite import insert
        session.execute(insert(AnalysisReuseRecord).values(**values).on_conflict_do_nothing(
            index_elements=["cache_key"]))


def discard_invalid_reuse(factory, key, expected):
    """Remove only the rejected value; preserve a concurrently replaced entry."""
    from sqlalchemy import delete
    with session_scope(factory) as session:
        record = session.get(AnalysisReuseRecord, key)
        if record is not None and json.loads(record.result_json) == expected:
            session.execute(delete(AnalysisReuseRecord).where(
                AnalysisReuseRecord.cache_key == key,
                AnalysisReuseRecord.result_json == record.result_json,
            ))
