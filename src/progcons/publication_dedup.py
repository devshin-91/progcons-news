from __future__ import annotations

import json
from collections import defaultdict
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from .briefing import slot_for
from .config import Settings
from .db import session_scope
from .models import (
    Comment,
    FeedRelease,
    ResearchCohortTopic,
    Topic,
    TopicAnalysisArtifact,
    TopicArticle,
    TopicPublication,
)
from .research_cohort import register_topic_ids


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _comment_counts(session: Session, topic_ids: list[int]) -> dict[int, int]:
    if not topic_ids:
        return {}
    return {
        topic_id: int(count)
        for topic_id, count in session.execute(
            select(TopicArticle.topic_id, func.count(Comment.id))
            .join(Comment, Comment.article_id == TopicArticle.article_id)
            .where(TopicArticle.topic_id.in_(topic_ids))
            .group_by(TopicArticle.topic_id)
        )
    }


def _analyzed_comment_count(artifact: TopicAnalysisArtifact) -> int:
    try:
        return int(json.loads(artifact.bundle_json).get("comment_analysis_count") or 0)
    except (TypeError, ValueError, json.JSONDecodeError):
        return 0


def _quality_key(
    topic: Topic,
    artifact: TopicAnalysisArtifact,
    publication: TopicPublication,
    raw_comment_count: int,
) -> tuple:
    return (
        artifact.status == "success",
        _analyzed_comment_count(artifact),
        topic.publisher_count,
        topic.article_count,
        raw_comment_count,
        topic.issue_score,
        _aware(publication.published_at),
        topic.id,
    )


def dedupe_published_topics(
    factory: sessionmaker[Session],
    settings: Settings,
    *,
    apply: bool = False,
    research_families_current: bool = False,
) -> dict:
    """Keep the latest READY publication per issue family, local date, and six-hour slot.

    Only TopicPublication rows are removed. Topics, articles, comments, jobs,
    analysis records, and immutable artifacts remain available for audit.
    research_families_current means this run already registered latest and
    published topics, so another full family reconciliation is unnecessary.
    """
    with session_scope(factory) as session:
        topic_ids = list(
            session.scalars(
                select(TopicPublication.topic_id)
                .join(FeedRelease, FeedRelease.id == TopicPublication.release_id)
                .where(FeedRelease.status == "ready")
                .distinct()
            )
        )
    if not topic_ids:
        return {
            "mode": "apply" if apply else "dry_run",
            "published_topics": 0,
            "duplicate_families": 0,
            "retained_publications": [],
            "removed_publications": [],
            "removed_count": 0,
            "preserved_data": ["topics", "articles", "comments", "analysis_artifacts"],
        }

    registration = (
        {"registered": 0}
        if research_families_current
        else register_topic_ids(factory, settings, topic_ids)
    )
    with session_scope(factory) as session:
        rows = list(
            session.execute(
                select(
                    TopicPublication,
                    Topic,
                    TopicAnalysisArtifact,
                    FeedRelease,
                    ResearchCohortTopic.topic_family_key,
                )
                .join(Topic, Topic.id == TopicPublication.topic_id)
                .join(
                    TopicAnalysisArtifact,
                    TopicAnalysisArtifact.id == TopicPublication.artifact_id,
                )
                .join(FeedRelease, FeedRelease.id == TopicPublication.release_id)
                .outerjoin(
                    ResearchCohortTopic,
                    ResearchCohortTopic.topic_id == Topic.id,
                )
                .where(FeedRelease.status == "ready")
            )
        )
        counts = _comment_counts(session, [row.Topic.id for row in rows])
        grouped: dict[str, list] = defaultdict(list)
        for row in rows:
            family_key = row.topic_family_key or (
                f"legacy:{row.Topic.category}:{row.Topic.cluster_key}"
            )
            local = _aware(row.FeedRelease.published_at).astimezone(ZoneInfo(settings.feed_timezone))
            grouped[f"{family_key}:{local.date()}:{slot_for(local, settings.feed_timezone)}"].append(row)

        retained: list[dict] = []
        removed: list[dict] = []
        remove_rows: list[TopicPublication] = []
        affected_release_ids: set[int] = set()
        for family_key, members in grouped.items():
            if len(members) < 2:
                continue
            winner = max(
                members,
                key=lambda row: (_aware(row.TopicPublication.published_at), _quality_key(
                    row.Topic,
                    row.TopicAnalysisArtifact,
                    row.TopicPublication,
                    counts.get(row.Topic.id, 0),
                )),
            )
            retained.append(
                {
                    "family_key": family_key,
                    "publication_id": winner.TopicPublication.id,
                    "topic_id": winner.Topic.id,
                    "label": winner.Topic.label,
                    "article_count": winner.Topic.article_count,
                    "publisher_count": winner.Topic.publisher_count,
                    "raw_comment_count": counts.get(winner.Topic.id, 0),
                }
            )
            for row in members:
                if row.TopicPublication.id == winner.TopicPublication.id:
                    continue
                removed.append(
                    {
                        "family_key": family_key,
                        "publication_id": row.TopicPublication.id,
                        "topic_id": row.Topic.id,
                        "label": row.Topic.label,
                        "release_id": row.FeedRelease.id,
                    }
                )
                remove_rows.append(row.TopicPublication)
                affected_release_ids.add(row.FeedRelease.id)

        if apply:
            from .publication_history import retain_publication
            for publication in remove_rows:
                retain_publication(session, publication.topic_id, publication.artifact_id,
                                   publication.published_at)
                session.delete(publication)
            session.flush()
            for release_id in affected_release_ids:
                release = session.get(FeedRelease, release_id)
                if release is None:
                    continue
                remaining = int(
                    session.scalar(
                        select(func.count(TopicPublication.id)).where(
                            TopicPublication.release_id == release_id
                        )
                    )
                    or 0
                )
                release.ready_count = remaining
                release.expected_count = remaining
                if remaining:
                    release.status = "ready"
                else:
                    release.status = "empty"
                    release.published_at = None

    return {
        "mode": "apply" if apply else "dry_run",
        "published_topics": len(rows),
        "registered_for_family_dedup": registration["registered"],
        "duplicate_families": len(retained),
        "retained_publications": retained,
        "removed_publications": removed,
        "removed_count": len(removed) if apply else 0,
        "would_remove_count": len(removed),
        "preserved_data": ["topics", "articles", "comments", "analysis_artifacts"],
    }
