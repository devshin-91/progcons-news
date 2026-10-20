from __future__ import annotations

import json
from collections import Counter
from datetime import date, datetime

from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session, sessionmaker

from .analysis_schemas import CommentStanceResult, TopicOpinionBundle
from .briefing import display_keywords, display_title
from .config import Settings
from .db import session_scope
from .evidence import inline_evidence_ids
from .feed_service import home_payload
from .models import (
    Article,
    Comment,
    CommentAnalysisRecord,
    FeedRelease,
    Topic,
    TopicAnalysisArtifact,
    TopicArticle,
    TopicOpinionRecord,
    TopicPublication,
)
from .opinion_aggregation import aggregate_comment_keywords
from .reader_briefing_service import apply_saved_reader_briefing


def _restore_keyword_visuals(
    session: Session,
    topic_id: int,
    record: TopicOpinionRecord | None,
    bundle: TopicOpinionBundle,
    settings: Settings | None,
) -> tuple[list[dict], list[dict]] | None:
    """Repair truncated legacy visuals from saved comment analyses without GPT calls."""
    if bundle.keyword_validation == "source_verified":
        # Empty verified groups are valid results, not truncated legacy data.
        return None
    represented = {item.orientation for item in bundle.keyword_impacts}
    missing = {key for key in ("progressive", "conservative", "neutral")
               if bundle.comment_orientation_counts.get(key, 0) and key not in represented}
    if not missing or record is None or settings is None:
        return None
    saved = session.execute(
        select(Comment, CommentAnalysisRecord)
        .join(CommentAnalysisRecord, CommentAnalysisRecord.comment_id == Comment.id)
        .where(
            CommentAnalysisRecord.topic_id == topic_id,
            CommentAnalysisRecord.content_hash == Comment.content_hash,
            CommentAnalysisRecord.model == settings.openai_comment_model,
            CommentAnalysisRecord.prompt_version == record.prompt_version.removesuffix("-frames2").removesuffix("-comments2"),
            CommentAnalysisRecord.status == "success",
        )
    ).all()
    if len(saved) != bundle.comment_analysis_count:
        return None
    rows = [
        (comment, CommentStanceResult.model_validate_json(analysis.result_json))
        for comment, analysis in saved
    ]
    if dict(Counter(result.orientation for _, result in rows)) != {
        key: count for key, count in bundle.comment_orientation_counts.items() if count
    }:
        return None
    impacts, relations = aggregate_comment_keywords(
        rows,
        relevance_threshold=settings.comment_relevance_threshold,
        require_source_match=False,  # Restore a historic result from its saved analyses.
    )
    return (
        [item.model_dump(mode="json") for item in impacts],
        [item.model_dump(mode="json") for item in relations],
    )


def _published_artifact(session: Session, topic_id: int) -> TopicAnalysisArtifact | None:
    artifact = session.scalar(
        select(TopicAnalysisArtifact)
        .join(TopicPublication, TopicPublication.artifact_id == TopicAnalysisArtifact.id)
        .join(FeedRelease, FeedRelease.id == TopicPublication.release_id)
        .where(
            TopicPublication.topic_id == topic_id,
            FeedRelease.status == "ready",
        )
        .order_by(desc(FeedRelease.published_at), desc(FeedRelease.id))
    )
    if artifact is not None:
        return artifact
    from .models import PublishedTopicHistory
    history = session.get(PublishedTopicHistory, topic_id)
    return session.get(TopicAnalysisArtifact, history.artifact_id) if history else None


def load_home(
    factory: sessionmaker[Session],
    settings: Settings,
    top_limit: int = 3,
    category_limit: int = 5,
    ready_only: bool = True,
    now: datetime | None = None,
    briefing_date: date | None = None,
) -> dict:
    with session_scope(factory) as session:
        return home_payload(
            session,
            settings,
            top_limit=max(1, min(top_limit, 20)),
            category_limit=max(1, min(category_limit, 100)),
            ready_only=ready_only,
            now=now,
            briefing_date=briefing_date,
        )


def load_topic_detail(factory: sessionmaker[Session], topic_id: int) -> dict:
    with session_scope(factory) as session:
        return _topic_detail(session, topic_id, _published_artifact(session, topic_id))


def _topic_detail(session: Session, topic_id: int, artifact) -> dict:
    topic = session.get(Topic, topic_id)
    if topic is None:
        raise ValueError(f"topic_id={topic_id}를 찾을 수 없습니다.")
    published_at = session.scalar(
        select(FeedRelease.published_at)
        .join(TopicPublication, TopicPublication.release_id == FeedRelease.id)
        .where(
            TopicPublication.topic_id == topic_id,
            FeedRelease.status == "ready",
        )
        .order_by(desc(FeedRelease.published_at), desc(FeedRelease.id))
    )
    if published_at is None:
        from .models import PublishedTopicHistory
        history = session.get(PublishedTopicHistory, topic_id)
        published_at = history.published_at if history else None
    if published_at is None or artifact is None:
        raise ValueError(f"topic_id={topic_id}는 아직 게시되지 않았습니다. 게시 이력·분석 스냅샷을 확인하세요.")
    articles = list(
        session.scalars(
            select(Article)
            .join(TopicArticle, TopicArticle.article_id == Article.id)
            .where(TopicArticle.topic_id == topic_id)
            .order_by(desc(Article.published_at))
        )
    )
    comment_counts = {
        article_id: int(count)
        for article_id, count in session.execute(
            select(Comment.article_id, func.count(Comment.id))
            .where(Comment.article_id.in_([article.id for article in articles]))
            .group_by(Comment.article_id)
        )
    } if articles else {}
    article_rows = []
    for article in articles:
        comment_count = comment_counts.get(article.id, 0)
        article_rows.append(
            {
                "article_id": article.id,
                "publisher": article.publisher,
                "title": article.title,
                "url": article.url,
                "published_at": article.published_at,
                "comment_count": comment_count,
            }
        )
    bundle = TopicOpinionBundle.model_validate_json(artifact.bundle_json) if artifact else None
    if bundle:
        apply_saved_reader_briefing(session, artifact, bundle)
    return {
        "topic_id": topic.id,
        "category": topic.category,
        "label": display_title(topic.label, bundle),
        "keywords": display_keywords(bundle.framing.display_keywords if bundle and bundle.framing.display_keywords
                                     else topic.keywords.split(",")),
        "issue_score": topic.issue_score,
        "snapshot_at": topic.snapshot_at,
        "published_at": published_at,
        "articles": article_rows,
    }


def load_topic_opinion(
    factory: sessionmaker[Session], topic_id: int, settings: Settings | None = None
) -> dict | None:
    with session_scope(factory) as session:
        return _topic_opinion(session, topic_id, settings, _published_artifact(session, topic_id))


def _topic_opinion(session: Session, topic_id: int, settings, artifact) -> dict | None:
    if artifact is None:
        return None
    record = (
        session.get(TopicOpinionRecord, artifact.opinion_record_id)
        if artifact.opinion_record_id
        else None
    )
    bundle = TopicOpinionBundle.model_validate_json(artifact.bundle_json)
    apply_saved_reader_briefing(session, artifact, bundle)
    payload = bundle.model_dump(mode="json")
    # Historic bundles may still contain article excerpts. Never expose them.
    for citation in payload["citations"]:
        citation.pop("text", None)
    restored = _restore_keyword_visuals(session, topic_id, record, bundle, settings)
    if restored is not None:
        payload["keyword_impacts"], payload["keyword_relations"] = restored
    # The publication artifact is the durable display source. Source text TTL
    # controls inputs for new analyses, never visibility of saved results.
    payload["keyword_display_basis"] = "saved_comment_analysis" if restored is not None else "publication_snapshot"
    citations = payload["citations"]
    known_ids = {citation["evidence_id"] for citation in citations}
    inline_ids = inline_evidence_ids(bundle.framing.comparison_summary) - known_ids
    for evidence_id in sorted(inline_ids):
        try:
            article_id = int(evidence_id.split(":", 1)[0][1:])
        except (TypeError, ValueError):
            continue
        article = session.get(Article, article_id)
        if article is None:
            continue
        citations.append(
            {
                "evidence_id": evidence_id,
                "article_id": article.id,
                "publisher": article.publisher,
                "title": article.title,
                "url": article.url,
            }
        )
    return {
        "status": artifact.status,
        "model": record.model if record else "snapshot",
        "prompt_version": record.prompt_version if record else "snapshot",
        "created_at": artifact.created_at,
        "analysis_version": artifact.input_hash,
        **payload,
    }



def load_topic_page(factory: sessionmaker[Session], topic_id: int, settings: Settings) -> dict:
    """Read one publication snapshot for both parts of the detail page."""
    with session_scope(factory) as session:
        artifact = _published_artifact(session, topic_id)
        return {
            "topic": _topic_detail(session, topic_id, artifact),
            "opinion": _topic_opinion(session, topic_id, settings, artifact),
        }


def load_article_framings(factory: sessionmaker[Session], topic_id: int) -> list[dict]:
    with session_scope(factory) as session:
        artifact = _published_artifact(session, topic_id)
        if artifact is None:
            return []
        return json.loads(artifact.article_framings_json)
