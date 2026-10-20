"""Bounded, read-only diagnosis of the date-to-detail path (no LLM calls)."""
from __future__ import annotations

import time

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from .feed_cache import load_home_cached, load_page_cached


def diagnose_reader(factory, settings, day, *, slot="evening", topic_id=None, limit=5):
    stages = []

    def read(stage, loader, selected_id=None):
        began = time.perf_counter()
        row = {"stage": stage, "topic_id": selected_id}
        try:
            value = loader()
            row["status"] = "ok"
        except (SQLAlchemyError, ValueError, TypeError, LookupError, OSError, RuntimeError) as exc:  # report safe metadata, never SQL, credentials or source text
            value = None
            row.update(status="error", error_type=type(exc).__name__)
            if isinstance(exc, ValidationError):
                row["validation_errors"] = [
                    {"field": ".".join(map(str, error["loc"])), "type": error["type"]}
                    for error in exc.errors(include_input=False, include_url=False)
                ]
            elif isinstance(exc, SQLAlchemyError):
                row["sqlstate"] = getattr(exc.orig, "sqlstate", None) if hasattr(exc, "orig") else None
            elif isinstance(exc, ValueError):
                row["reason"] = "게시된 Topic과 분석 스냅샷 존재 여부를 확인하세요."
        row["duration_ms"] = round((time.perf_counter() - began) * 1000, 2)
        stages.append(row)
        return value

    home = read("home", lambda: load_home_cached(
        factory, settings, 5, 100, briefing_date=day))
    ids = [topic_id] if topic_id is not None else []
    if home and topic_id is None:
        edition = home.get("briefings", {}).get(slot, {})
        rows = edition.get("top_issues", [])
        if not rows:
            rows = [row for group in edition.get("categories", {}).values() for row in group]
        ids = list(dict.fromkeys(row["topic_id"] for row in rows))[:limit]
    for selected_id in ids:
        from sqlalchemy import func, select

        from .models import (
            AnalysisJob,
            PublishedTopicHistory,
            Topic,
            TopicAnalysisArtifact,
            TopicPublication,
        )
        try:
            with factory() as session:
                state = {
                    "topic_exists": session.get(Topic, selected_id) is not None,
                    "publication_links": session.scalar(select(func.count(TopicPublication.id)).where(
                        TopicPublication.topic_id == selected_id)),
                    "publication_history_exists": session.get(PublishedTopicHistory, selected_id) is not None,
                    "analysis_artifacts": session.scalar(select(func.count(TopicAnalysisArtifact.id)).where(
                        TopicAnalysisArtifact.topic_id == selected_id)),
                    "ready_jobs": session.scalar(select(func.count(AnalysisJob.id)).where(
                        AnalysisJob.topic_id == selected_id, AnalysisJob.status == "ready")),
                }
        except (SQLAlchemyError, ValueError, TypeError, LookupError, OSError, RuntimeError) as exc:
            state = {"error_type": type(exc).__name__}
        page = read("topic_page", lambda selected_id=selected_id: load_page_cached(factory, settings, selected_id), selected_id)
        stages[-1]["database_state"] = state
        if page is not None:
            stages[-1]["opinion_available"] = page.get("opinion") is not None
    return {"date": day.isoformat(), "slot": slot, "topic_ids": ids,
            "stages": stages, "llm_calls": 0}
