"""Preserve publication proof, and recover legacy Manager links without model calls."""
from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy import select

from .db import session_scope
from .models import AnalysisJob, ManagerCycle, PublishedTopicHistory, TopicAnalysisArtifact


def retain_publication(session, topic_id, artifact_id, published_at):
    current = session.get(PublishedTopicHistory, topic_id)
    stamp = published_at if published_at.tzinfo else published_at.replace(tzinfo=UTC)
    if current:
        previous = current.published_at if current.published_at.tzinfo else current.published_at.replace(tzinfo=UTC)
        if previous >= stamp:
            return
        current.artifact_id, current.published_at = artifact_id, stamp
    else:
        session.add(PublishedTopicHistory(topic_id=topic_id, artifact_id=artifact_id, published_at=stamp))


def repair_publication_history(factory, settings, day, *, apply=False):
    from zoneinfo import ZoneInfo

    candidates, skipped = {}, {}
    with session_scope(factory) as session:
        cycles = session.scalars(select(ManagerCycle).where(
            ManagerCycle.status.in_({"completed", "completed_with_errors"}),
            ManagerCycle.main_rows_json != "[]"))
        for cycle in cycles:
            try:
                rows = json.loads(cycle.main_rows_json)
            except (ValueError, TypeError):
                continue
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                try:
                    topic_id = int(row["topic_id"])
                    stamp = datetime.fromisoformat(row["published_at"])
                    if stamp.tzinfo is None:
                        continue
                except (KeyError, TypeError, ValueError):
                    continue
                if stamp.astimezone(ZoneInfo(settings.feed_timezone)).date() != day:
                    continue
                query = select(TopicAnalysisArtifact).join(
                    AnalysisJob, AnalysisJob.artifact_id == TopicAnalysisArtifact.id).where(
                        AnalysisJob.topic_id == topic_id, AnalysisJob.status == "ready",
                        TopicAnalysisArtifact.topic_id == topic_id,
                        TopicAnalysisArtifact.created_at <= stamp)
                if row.get("artifact_id"):
                    query = query.where(TopicAnalysisArtifact.id == row["artifact_id"])
                if row.get("analysis_version"):
                    query = query.where(TopicAnalysisArtifact.input_hash == row["analysis_version"])
                artifacts = list(session.scalars(query.distinct()))
                if len(artifacts) != 1:
                    if topic_id not in candidates:
                        skipped[topic_id] = "artifact_missing" if not artifacts else "ambiguous_artifacts"
                    continue
                artifact = artifacts[0]
                previous = candidates.get(topic_id)
                if previous and datetime.fromisoformat(previous["published_at"]) >= stamp:
                    continue
                candidates[topic_id] = {"topic_id": topic_id, "artifact_id": artifact.id,
                    "published_at": stamp.isoformat(), "manager_cycle_id": cycle.id}
                skipped.pop(topic_id, None)
        if apply:
            for row in candidates.values():
                retain_publication(session, row["topic_id"], row["artifact_id"],
                                   datetime.fromisoformat(row["published_at"]))
    return {"mode": "apply" if apply else "preview", "date": day.isoformat(),
            "candidates": list(candidates.values()), "skipped": skipped,
            "saved_count": len(candidates) if apply else 0, "llm_calls": 0}
