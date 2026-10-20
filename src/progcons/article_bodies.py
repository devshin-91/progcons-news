"""Fill selected article inputs before queuing jobs; never fetch the whole search feed."""
from __future__ import annotations

import hashlib
from collections import Counter
from datetime import UTC, datetime
from urllib.parse import urlsplit

import trafilatura
from sqlalchemy import desc, select

from .config import load_sources
from .db import session_scope
from .eligibility import meets_comment_threshold, prioritized_topic_articles
from .models import AnalysisJob, Article, Topic, TopicArticle
from .normalizer import clean_text
from .provider_pacing import observe_provider_response, wait_for_provider
from .public_http import is_public_url, public_get
from .rights import authorize_article_url, authorize_source, require_live_data


def _public_url(url):
    return is_public_url(url)


def _fetch_body(settings, article, source):
    def authorize(current):
        if source is not None:
            authorize_article_url(source, current)

    response = public_get(
        article.url, headers={"User-Agent": settings.user_agent},
        timeout=settings.article_body_timeout_seconds,
        total_timeout=settings.article_body_timeout_seconds,
        authorize=authorize,
        before_request=lambda current: wait_for_provider(settings, current),
        after_response=lambda current, result: observe_provider_response(settings, current, result),
    )
    response.raise_for_status()
    if (response.url.host or "").endswith("news.google.com"):
        return ""
    return clean_text(trafilatura.extract(response.text, include_comments=False) or "")


def hydrate_topic_articles(factory, settings, topic_ids, *, limit=None):
    require_live_data(settings)
    result = {"selected": 0, "fetched": 0, "updated": 0, "failed": 0, "skipped": 0}
    if not settings.article_body_refresh_enabled:
        return result
    sources = {source.id: source for source in load_sources(settings.sources_file)} if settings.sources_file.is_file() else {}
    with session_scope(factory) as session:
        topics = list(session.scalars(select(Topic).where(Topic.id.in_(topic_ids)).order_by(desc(Topic.issue_score), desc(Topic.id))))
        counts = Counter()
        rows = {}
        chosen = 0
        for topic in topics:
            if counts[topic.category] >= settings.published_topics_per_category or (limit is not None and chosen >= limit):
                continue
            if not meets_comment_threshold(session, topic.id, settings.publication_comment_minimum(topic.category)):
                continue
            counts[topic.category] += 1
            chosen += 1
            rows.update({article.id: article for article in prioritized_topic_articles(session, topic.id, settings.analysis_max_articles)})
    result["selected"] = len(rows)
    for article in rows.values():
        if article.body.strip() or not _public_url(article.url) or (urlsplit(article.url).hostname or "").endswith("news.google.com"):
            result["skipped"] += 1
            continue
        source = sources.get(article.source_id)
        if settings.rights_profile == "licensed":
            if source is None or not source.rights_for_full_text:
                result["skipped"] += 1
                continue
            authorize_source(settings, source.model_copy(update={"fetch_body": True}))
        try:
            result["fetched"] += 1
            body = _fetch_body(settings, article, source)
            if len(body) < 100:
                result["failed"] += 1
                continue
            with session_scope(factory) as session:
                # Other running jobs may share this article. Leave their inputs intact.
                active = session.scalar(select(AnalysisJob.id).join(TopicArticle, TopicArticle.topic_id == AnalysisJob.topic_id)
                    .where(TopicArticle.article_id == article.id, AnalysisJob.status.in_(["queued", "running"])).limit(1))
                current = session.get(Article, article.id)
                if active or current is None or current.content_hash != article.content_hash or current.body.strip():
                    result["skipped"] += 1
                    continue
                current.body = body
                current.content_hash = hashlib.sha256(f"{current.title.lower()}\n{body[:4000].lower()}".encode()).hexdigest()
                current.collected_at = datetime.now(UTC)
            result["updated"] += 1
        except Exception:  # noqa: BLE001 - retain metadata and let coverage report the missing body
            result["failed"] += 1
    return result


def hydrate_latest_articles(factory, settings, *, limit=None):
    with session_scope(factory) as session:
        snapshot = session.scalar(select(Topic.snapshot_at).order_by(desc(Topic.snapshot_at)).limit(1))
        topic_ids = list(session.scalars(select(Topic.id).where(Topic.snapshot_at == snapshot))) if snapshot else []
    return hydrate_topic_articles(factory, settings, topic_ids, limit=limit)
