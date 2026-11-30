"""Expire temporary collected text while keeping published analysis usable."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .db import session_scope
from .models import (
    AnalysisReuseRecord,
    Article,
    Comment,
    IssueDecision,
    TopicAnalysisArtifact,
    TopicArticle,
    TopicOpinionRecord,
)


def _remove_legacy_citation_text(raw: str) -> str | None:
    """Remove old copied article excerpts from a saved opinion bundle."""
    if '"text"' not in raw:
        return None
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("citations"), list):
        return None
    changed = False
    for citation in payload["citations"]:
        if isinstance(citation, dict) and "text" in citation:
            citation.pop("text")
            changed = True
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")) if changed else None


def prune_source_cache(
    factory: sessionmaker[Session],
    settings: Settings,
    *,
    now: datetime | None = None,
) -> dict[str, int | str]:
    """Erase expired source text; keep only metadata needed by linked topics.

    A row used by a Topic is retained for source links and analysis lineage, but
    its copied article text is cleared. Unlinked old articles and their comments
    can be removed entirely. This operation is idempotent and never erases fresh
    inputs awaiting the next analysis job.
    """
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        raise ValueError("now must have a timezone")
    cutoff = current - timedelta(hours=settings.source_cache_retention_hours)
    decisions_cutoff = current - timedelta(days=settings.decision_cache_retention_days)
    with session_scope(factory) as session:
        expired_unlinked = select(Article.id).where(
            Article.collected_at < cutoff,
            ~Article.id.in_(select(TopicArticle.article_id)),
        )
        # SQLAlchemy's ORM delete synchronisation must not evaluate a subquery
        # in Python. The database enforces cascades for platform refs/comments.
        deleted_articles = session.execute(
            delete(Article)
            .where(Article.id.in_(expired_unlinked))
            .execution_options(synchronize_session=False)
        ).rowcount or 0
        scrubbed_articles = session.execute(
            update(Article)
            .where(
                Article.collected_at < cutoff,
                (Article.body != "") | (Article.summary != ""),
            )
            .values(body="", summary="")
            .execution_options(synchronize_session=False)
        ).rowcount or 0
        scrubbed_comments = session.execute(
            update(Comment)
            .where(Comment.collected_at < cutoff, Comment.body != "")
            .values(body="")
            .execution_options(synchronize_session=False)
        ).rowcount or 0
        deleted_decisions = session.execute(
            delete(IssueDecision)
            .where(IssueDecision.updated_at < decisions_cutoff)
            .execution_options(synchronize_session=False)
        ).rowcount or 0
        deleted_reuse_records = session.execute(
            delete(AnalysisReuseRecord)
            .where(AnalysisReuseRecord.created_at < decisions_cutoff)
            .execution_options(synchronize_session=False)
        ).rowcount or 0
        cleaned_legacy_bundles = 0
        for model, column in (
            (TopicOpinionRecord, TopicOpinionRecord.result_json),
            (TopicAnalysisArtifact, TopicAnalysisArtifact.bundle_json),
        ):
            for row in session.scalars(select(model).where(column.like('%"text"%'))):
                cleaned = _remove_legacy_citation_text(getattr(row, column.key))
                if cleaned is not None:
                    setattr(row, column.key, cleaned)
                    cleaned_legacy_bundles += 1
    from .frozen_inputs import prune
    expired_snapshots = prune(settings, now=current.timestamp())
    return {
        "expired_analysis_input_snapshots": expired_snapshots,
        "cutoff": cutoff.isoformat(),
        "decision_cutoff": decisions_cutoff.isoformat(),
        "deleted_unlinked_articles": deleted_articles,
        "scrubbed_articles": scrubbed_articles,
        "scrubbed_comments": scrubbed_comments,
        "deleted_decisions": deleted_decisions,
        "deleted_analysis_reuse_records": deleted_reuse_records,
        "cleaned_legacy_bundles": cleaned_legacy_bundles,
    }
