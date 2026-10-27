from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import desc, func, literal, select
from sqlalchemy.orm import Session

from .analysis_schemas import CommentStanceResult, EditionBriefing, TopicOpinionBundle
from .briefing import (
    build_editions,
    category_menu_order,
    comment_balance,
    display_keywords,
    display_title,
    edition_fingerprint,
    edition_summary,
    make_list_brief,
    slot_for,
)
from .config import Settings
from .eligibility import has_both_perspectives, meets_comment_threshold
from .models import (
    ArticlePlatformRef,
    Comment,
    CommentAnalysisRecord,
    EditionReaderBriefing,
    FeedRelease,
    ResearchCohortTopic,
    Topic,
    TopicAnalysisArtifact,
    TopicArticle,
    TopicOpinionRecord,
    TopicPublication,
    TopicReaderBriefing,
)
from .reader_briefing_service import apply_saved_reader_briefing


def _polarization(counts: Counter[str]) -> float:
    progressive = counts["progressive"]
    conservative = counts["conservative"]
    total = sum(counts.values())
    political = progressive + conservative
    if total == 0 or political == 0:
        return 0.0
    balance = 1.0 - abs(progressive - conservative) / political
    return round(balance * political / total, 4)


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _topic_family_keys(session: Session, topic_ids: list[int]) -> dict[int, str]:
    if not topic_ids:
        return {}
    return {
        topic_id: family_key
        for topic_id, family_key in session.execute(
            select(
                ResearchCohortTopic.topic_id,
                ResearchCohortTopic.topic_family_key,
            ).where(ResearchCohortTopic.topic_id.in_(topic_ids))
        )
    }


def _saved_briefings(session: Session, artifact_ids: list[int]) -> dict[int, str]:
    if not artifact_ids:
        return {}
    return dict(session.execute(select(TopicReaderBriefing.artifact_id,
        TopicReaderBriefing.result_json).where(
            TopicReaderBriefing.artifact_id.in_(set(artifact_ids)))).all())


def _topic_stats(session: Session, topic_ids: list[int]) -> dict[int, tuple[int, int, list[str]]]:
    """Aggregate feed card counts in two queries rather than once per card."""
    if not topic_ids:
        return {}
    ids = list(set(topic_ids))
    stats: dict[int, tuple[int, int, list[str]]] = {}
    counts = session.execute(
        select(
            TopicArticle.topic_id,
            func.count(Comment.id),
            func.coalesce(func.sum(Comment.like_count + Comment.reply_count), 0),
        )
        .select_from(TopicArticle)
        .join(Comment, Comment.article_id == TopicArticle.article_id)
        .where(TopicArticle.topic_id.in_(ids))
        .group_by(TopicArticle.topic_id)
    )
    for topic_id, count, engagement in counts:
        stats[topic_id] = (int(count), int(engagement), [])
    platforms = session.execute(
        select(TopicArticle.topic_id, ArticlePlatformRef.platform)
        .select_from(TopicArticle)
        .join(ArticlePlatformRef, ArticlePlatformRef.article_id == TopicArticle.article_id)
        .where(TopicArticle.topic_id.in_(ids))
        .distinct()
    )
    for topic_id, platform in platforms:
        count, engagement, names = stats.get(topic_id, (0, 0, []))
        names.append(platform)
        stats[topic_id] = (count, engagement, names)
    return stats


def feed_day_bounds(
    timezone_name: str,
    now: datetime | None = None,
) -> tuple[datetime, datetime, str]:
    """Return the current local calendar day's UTC bounds and ISO date."""
    zone = ZoneInfo(timezone_name)
    current = _aware_utc(now or datetime.now(UTC))
    local_now = current.astimezone(zone)
    local_start = datetime.combine(local_now.date(), time.min, tzinfo=zone)
    local_end = local_start + timedelta(days=1)
    return local_start.astimezone(UTC), local_end.astimezone(UTC), local_now.date().isoformat()


def _raw_topic_row(
    session: Session,
    settings: Settings,
    topic: Topic,
    artifact: TopicAnalysisArtifact | None,
    published_at: datetime | None,
    *,
    ready_only: bool,
    enforce_current_eligibility: bool = True,
    topic_stats: dict[int, tuple[int, int, list[str]]] | None = None,
    saved_briefings: dict[int, str] | None = None,
) -> dict | None:
    if enforce_current_eligibility and not meets_comment_threshold(
        session,
        topic.id,
        settings.publication_comment_minimum(topic.category),
    ):
        return None
    orientation_counts: Counter[str] = Counter()
    if topic_stats is None:
        topic_stats = _topic_stats(session, [topic.id])
    comment_count, engagement, platforms = topic_stats.get(topic.id, (0, 0, []))
    platforms = sorted(platforms)
    brief = ""
    bundle = None
    related_sources: list[dict[str, str]] = []
    if artifact is not None:
        bundle = TopicOpinionBundle.model_validate_json(artifact.bundle_json)
        rewritten = apply_saved_reader_briefing(session, artifact, bundle, saved_briefings)
        if (
            enforce_current_eligibility
            and settings.require_both_perspectives
            and not has_both_perspectives(bundle)
        ):
            return None
        orientation_counts.update(bundle.comment_orientation_counts)
        # The published bundle is already computed; home reads never call an LLM.
        brief = re.sub(
            r"[\[(（]?\s*A\d+:P\d+(?:\s*[,;·]\s*A\d+:P\d+)*\s*[\])）]?",
            "",
            bundle.framing.comparison_summary,
        ).strip()
        brief = bundle.list_brief
        if not brief:
            opinion_record = session.get(TopicOpinionRecord, artifact.opinion_record_id) if artifact.opinion_record_id else None
            saved = session.scalars(select(CommentAnalysisRecord).where(
                CommentAnalysisRecord.topic_id == topic.id,
                CommentAnalysisRecord.status == "success",
                CommentAnalysisRecord.prompt_version == (opinion_record.prompt_version if opinion_record else ""),
                CommentAnalysisRecord.model == (opinion_record.model if opinion_record else ""),
            )).all()
            comment_rows = [(None, CommentStanceResult.model_validate_json(row.result_json)) for row in saved]
            brief = make_list_brief(bundle.framing, comment_rows) or brief
        if rewritten:
            brief = bundle.framing.reader_briefing.paragraph
        seen_article_ids: set[int] = set()
        for citation in bundle.citations:
            if citation.article_id in seen_article_ids:
                continue
            seen_article_ids.add(citation.article_id)
            related_sources.append({
                "publisher": citation.publisher,
                "title": citation.title,
                "url": citation.url,
            })
            if len(related_sources) >= 4:
                break
    else:
        analyses = session.scalars(
            select(CommentAnalysisRecord).where(
                CommentAnalysisRecord.topic_id == topic.id,
                CommentAnalysisRecord.model == settings.openai_comment_model,
                CommentAnalysisRecord.prompt_version == settings.comment_prompt_version,
                CommentAnalysisRecord.status == "success",
            )
        )
        for record in analyses:
            orientation_counts[json.loads(record.result_json)["orientation"]] += 1
    return {
        "topic_id": topic.id,
        "artifact_id": artifact.id if artifact else None,
        "analysis_version": artifact.input_hash if artifact else None,
        "category": topic.category,
        "label": display_title(topic.label, bundle),
        "brief": brief,
        "briefing_lead": (bundle.framing.reader_briefing.lead
                          if bundle and bundle.framing.reader_briefing else ""),
        "related_sources": related_sources,
        "keywords": display_keywords(bundle.framing.display_keywords if bundle and bundle.framing.display_keywords
                                     else topic.keywords.split(",")),
        "comment_balance": comment_balance(dict(orientation_counts),
            excluded_count=sum(bundle.comment_exclusion_counts.values()) if bundle else 0),
        "article_count": topic.article_count,
        "publisher_count": topic.publisher_count,
        "comment_count": comment_count,
        "analyzed_comment_count": bundle.comment_analysis_count if bundle else sum(orientation_counts.values()),
        "excluded_comment_count": sum(bundle.comment_exclusion_counts.values()) if bundle else 0,
        "platforms": platforms,
        "platform_count": len(platforms),
        "base_issue_score": round(topic.issue_score, 4),
        "engagement_signal": math.log1p(engagement + comment_count),
        "polarization_score": _polarization(orientation_counts),
        "comment_orientation_counts": dict(orientation_counts),
        "analysis_ready": ready_only or artifact is not None,
        "snapshot_at": topic.snapshot_at,
        "published_at": _aware_utc(published_at) if published_at else None,
    }


def _finalize_rows(rows: list[dict], *, score_order: bool) -> list[dict]:
    max_engagement = max((row["engagement_signal"] for row in rows), default=0.0)
    for row in rows:
        engagement_score = row.pop("engagement_signal") / max_engagement if max_engagement else 0.0
        row["display_score"] = round(
            0.75 * row["base_issue_score"]
            + 0.15 * engagement_score
            + 0.10 * row["polarization_score"],
            4,
        )
    return sorted(rows, key=lambda row: row["display_score"], reverse=True) if score_order else rows


def latest_topic_feed(
    session: Session,
    settings: Settings,
    *,
    ready_only: bool = True,
    now: datetime | None = None,
) -> list[dict]:
    release_published_at: datetime | None = None
    if ready_only:
        day_start, day_end, _ = feed_day_bounds(settings.feed_timezone, now)
        release = session.scalar(
            select(FeedRelease)
            .where(
                FeedRelease.status == "ready",
                FeedRelease.published_at >= day_start,
                FeedRelease.published_at < day_end,
            )
            .order_by(FeedRelease.published_at.desc(), FeedRelease.id.desc())
        )
        if release is None:
            return []
        release_published_at = _aware_utc(release.published_at)
        topic_query = (
            select(Topic)
            .join(TopicPublication, TopicPublication.topic_id == Topic.id)
            .where(TopicPublication.release_id == release.id)
        )
        artifacts = {
            topic_id: artifact
            for topic_id, artifact in session.execute(
                select(TopicPublication.topic_id, TopicAnalysisArtifact)
                .join(
                    TopicAnalysisArtifact,
                    TopicAnalysisArtifact.id == TopicPublication.artifact_id,
                )
                .where(TopicPublication.release_id == release.id)
            )
        }
    else:
        latest_snapshot = session.scalar(select(func.max(Topic.snapshot_at)))
        if latest_snapshot is None:
            return []
        topic_query = select(Topic).where(Topic.snapshot_at == latest_snapshot)
        artifacts = {}
    topics = list(session.scalars(topic_query.order_by(Topic.issue_score.desc())))
    family_by_topic = _topic_family_keys(session, [topic.id for topic in topics])
    stats = _topic_stats(session, [topic.id for topic in topics])
    briefings = _saved_briefings(session, [artifact.id for artifact in artifacts.values()])
    seen_families: set[str] = set()
    raw: list[dict] = []
    for topic in topics:
        family_key = family_by_topic.get(
            topic.id,
            f"legacy:{topic.category}:{topic.cluster_key}",
        )
        if family_key in seen_families:
            continue
        row = _raw_topic_row(
            session,
            settings,
            topic,
            artifacts.get(topic.id),
            release_published_at,
            ready_only=ready_only,
            # READY already passed the publication gates. Rechecking live
            # settings can hide a published post after a threshold change.
            enforce_current_eligibility=not ready_only,
            topic_stats=stats,
            saved_briefings=briefings,
        )
        if row is not None:
            seen_families.add(family_key)
            raw.append(row)
    return _finalize_rows(raw, score_order=True)


def category_archive(
    session: Session,
    settings: Settings,
    *,
    limit_per_category: int,
    now: datetime | None = None,
    visible_at: datetime | None = None,
) -> tuple[dict[str, list[dict]], dict[str, bool]]:
    """Return READY posts from the selected local calendar day."""
    day_start, day_end, _ = feed_day_bounds(settings.feed_timezone, now)
    publications = session.execute(
        select(
            Topic,
            TopicAnalysisArtifact,
            FeedRelease.published_at,
            ResearchCohortTopic.topic_family_key,
        )
        .join(TopicPublication, TopicPublication.topic_id == Topic.id)
        .join(FeedRelease, FeedRelease.id == TopicPublication.release_id)
        .join(
            TopicAnalysisArtifact,
            TopicAnalysisArtifact.id == TopicPublication.artifact_id,
        )
        .outerjoin(
            ResearchCohortTopic,
            ResearchCohortTopic.topic_id == Topic.id,
        )
        .where(
            FeedRelease.status == "ready",
            FeedRelease.published_at >= day_start,
            FeedRelease.published_at < day_end,
            FeedRelease.published_at <= _aware_utc(visible_at or datetime.now(UTC)),
        )
        .order_by(desc(FeedRelease.published_at), desc(TopicPublication.id))
    ).all()
    stats = _topic_stats(session, [topic.id for topic, _, _, _ in publications])
    briefings = _saved_briefings(session, [artifact.id for _, artifact, _, _ in publications])
    raw_by_category: dict[str, list[dict]] = defaultdict(list)
    seen_families: set[str] = set()
    for topic, artifact, published_at, topic_family_key in publications:
        family = topic_family_key or f"legacy:{topic.category}:{topic.cluster_key}"
        slot = slot_for(_aware_utc(published_at), settings.feed_timezone)
        key = f"{family}:{slot}"
        if key in seen_families:
            continue
        row = _raw_topic_row(
            session,
            settings,
            topic,
            artifact,
            published_at,
            ready_only=True,
            # READY already passed the release-time eligibility rules. Applying
            # today's settings would make archived posts disappear after changes.
            enforce_current_eligibility=False,
            topic_stats=stats,
            saved_briefings=briefings,
        )
        if row is None:
            continue
        row["family_key"] = family
        seen_families.add(key)
        raw_by_category[topic.category].append(row)

    all_rows = [row for rows in raw_by_category.values() for row in rows]
    _finalize_rows(all_rows, score_order=False)
    has_more = {
        category: len(rows) > limit_per_category for category, rows in raw_by_category.items()
    }
    categories = dict(raw_by_category) if limit_per_category == 0 else {
        category: rows[:limit_per_category] for category, rows in raw_by_category.items()
    }
    return categories, has_more


def home_payload(
    session: Session,
    settings: Settings,
    top_limit: int = 3,
    category_limit: int = 5,
    ready_only: bool = True,
    now: datetime | None = None,
    briefing_date: date | None = None,
) -> dict:
    current = _aware_utc(now or datetime.now(UTC))
    # A selected date changes the archive, never the actual publication clock.
    selected_time = (datetime.combine(briefing_date, time.min, ZoneInfo(settings.feed_timezone))
                     if briefing_date is not None else current)
    _, _, feed_date = feed_day_bounds(settings.feed_timezone, selected_time)
    selected_day = date.fromisoformat(feed_date)
    if ready_only:
        categories, category_has_more = category_archive(
            session,
            settings,
            limit_per_category=0,
            now=selected_time,
            visible_at=current,
        )
        # A day may contain multiple releases; the last release alone is not
        # the day's briefing. Use all published posts for the selected date.
        daily_rows = [row for rows in categories.values() for row in rows]
        feed = sorted(daily_rows, key=lambda row: row.get("display_score", 0), reverse=True)
        all_categories = dict(categories)
        category_has_more = {key: len(rows) > category_limit for key, rows in categories.items()}
        categories = {key: rows[:category_limit] for key, rows in categories.items()}
    else:
        feed = latest_topic_feed(session, settings, ready_only=False, now=selected_time)
        latest_categories: dict[str, list[dict]] = defaultdict(list)
        for item in feed:
            if len(latest_categories[item["category"]]) < category_limit:
                latest_categories[item["category"]].append(item)
        categories = dict(latest_categories)
        category_has_more = {category: False for category in categories}
    if not ready_only:
        all_categories = dict(categories)
    category_counts = published_category_counts(session)
    published_values = [item["published_at"] for item in feed if item.get("published_at")]
    archive_published_values = [
        item["published_at"]
        for items in categories.values()
        for item in items
        if item.get("published_at")
    ]
    editions = build_editions(feed, selected_day, settings.feed_timezone, current)
    from .category_agents import apply_manager_editions
    apply_manager_editions(session, editions,
        selected_day, settings.feed_timezone, now=current, manager_only=settings.category_agents_enabled and ready_only)
    keys = {key: edition_fingerprint(edition["top_issues"])
            for key, edition in editions.items() if len(edition["top_issues"]) >= 2
            and not edition.get("manager_cycle_id") and not edition.get("main_snapshot_id")}
    category_keys = {(key, category): edition_fingerprint(rows)
                     for key, edition in editions.items()
                     for category, rows in edition["categories"].items() if len(rows) >= 2}
    live_keys = {category: edition_fingerprint(rows[:8]) for category, rows in all_categories.items()
                 if len(rows) >= 2}
    fingerprints = set(keys.values()) | set(category_keys.values()) | set(live_keys.values())
    saved_overviews = {record.fingerprint: record.result_json for record in session.scalars(
        select(EditionReaderBriefing).where(EditionReaderBriefing.fingerprint.in_(fingerprints))
    )} if fingerprints else {}
    for key, fingerprint in keys.items():
        if fingerprint in saved_overviews:
            editions[key]["summary"] = EditionBriefing.model_validate_json(
                saved_overviews[fingerprint]).summary
    for (key, category), fingerprint in category_keys.items():
        if fingerprint in saved_overviews:
            editions[key]["category_summaries"][category] = EditionBriefing.model_validate_json(
                saved_overviews[fingerprint]).summary
    category_briefings = {category: {
        "summary": (EditionBriefing.model_validate_json(saved_overviews[live_keys[category]]).summary
                    if live_keys.get(category) in saved_overviews else edition_summary(rows[:8])),
        "updated_at": max((row["published_at"] for row in rows if row.get("published_at")), default=None),
        "source_topic_ids": [row["topic_id"] for row in rows[:8]],
        "mode": "live", "editor": "manager" if settings.category_agents_enabled else "pipeline",
    } for category, rows in all_categories.items()}
    main_rows = feed[:top_limit]
    if any(edition.get("managed") for edition in editions.values()):
        published_editions = [edition for edition in editions.values()
                              if edition.get("manager_cycle_id") or edition.get("main_snapshot_id")]
        main_rows = max(published_editions, key=lambda e: _aware_utc(e["updated_at"]))["top_issues"][:top_limit] if published_editions else []
    return {
        "briefings": editions,
        "category_briefings": category_briefings,
        "all_categories": all_categories,
        "category_counts": category_counts,
        "menu_order": category_menu_order(category_counts),
        "feed_date": feed_date,
        "timezone": settings.feed_timezone,
        "updated_at": max(published_values) if published_values else None,
        "archive_updated_at": (max(archive_published_values) if archive_published_values else None),
        "category_limit": category_limit,
        "category_has_more": category_has_more,
        "top_issues": main_rows,
        "categories": categories,
    }


def published_category_counts(session: Session) -> dict[str, int]:
    """Count published, distinct issue families across every date."""
    family = func.coalesce(ResearchCohortTopic.topic_family_key,
        literal("legacy:") + Topic.category + literal(":") + Topic.cluster_key)
    rows = session.execute(
        select(Topic.category, func.count(func.distinct(family)))
        .join(TopicPublication, TopicPublication.topic_id == Topic.id)
        .join(FeedRelease, FeedRelease.id == TopicPublication.release_id)
        .outerjoin(ResearchCohortTopic, ResearchCohortTopic.topic_id == Topic.id)
        .where(FeedRelease.status == "ready").group_by(Topic.category)
    )
    return {category: int(count) for category, count in rows}
