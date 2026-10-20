from __future__ import annotations

import hashlib
import math
from collections import defaultdict

from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from .analysis_schemas import TopicOpinionBundle
from .models import Article, Comment, TopicArticle


def prioritized_topic_articles(session: Session, topic_id: int, limit: int) -> list[Article]:
    """Load topic articles while keeping the article with the richest comments in scope."""
    comment_counts = (
        select(
            Comment.article_id.label("article_id"),
            func.count(Comment.id).label("comment_count"),
        )
        .select_from(Comment)
        # This function runs for every research topic; aggregate only its linked articles.
        .join(TopicArticle, TopicArticle.article_id == Comment.article_id)
        .where(TopicArticle.topic_id == topic_id)
        .group_by(Comment.article_id)
        .subquery()
    )
    return list(
        session.scalars(
            select(Article)
            .join(TopicArticle, TopicArticle.article_id == Article.id)
            .outerjoin(comment_counts, comment_counts.c.article_id == Article.id)
            .where(TopicArticle.topic_id == topic_id)
            .order_by(
                desc(func.coalesce(comment_counts.c.comment_count, 0)),
                desc(Article.published_at),
                desc(Article.id),
            )
            .limit(max(1, limit))
        )
    )


def prioritized_topic_comments(
    session: Session,
    article_ids: list[int],
    limit: int,
    *, include_recent: bool = False,
) -> list[Comment]:
    """Load the exact deterministic comment set used by analysis and publishing."""
    if not article_ids:
        return []
    if include_recent:
        limit = max(1, limit)
        popular = list(session.scalars(select(Comment)
            .where(Comment.article_id.in_(article_ids))
            .order_by(desc(Comment.like_count), desc(Comment.reply_count),
                      desc(Comment.posted_at), desc(Comment.id))
            .limit((limit + 1) // 2)))
        recent = list(session.scalars(select(Comment)
            .where(Comment.article_id.in_(article_ids), Comment.id.not_in([c.id for c in popular]))
            .order_by(desc(Comment.posted_at), desc(Comment.id))
            .limit(limit - len(popular))))
        return popular + recent
    return list(
        session.scalars(
            select(Comment)
            .where(Comment.article_id.in_(article_ids))
            .order_by(
                desc(Comment.like_count),
                desc(Comment.reply_count),
                desc(Comment.posted_at),
                desc(Comment.id),
            )
            .limit(max(1, limit))
        )
    )


def _research_comment_order(
    comments: list[Comment],
    *,
    topic_id: int,
    engagement_fraction: float,
) -> list[Comment]:
    """Mix high-engagement and stable pseudo-random comments without nondeterminism."""
    if not comments:
        return []
    ranked = sorted(
        comments,
        key=lambda item: (
            item.like_count,
            item.reply_count,
            item.posted_at,
            item.id,
        ),
        reverse=True,
    )
    high_count = math.ceil(len(ranked) * engagement_fraction)
    high = ranked[:high_count]
    high_ids = {item.id for item in high}
    ordinary = sorted(
        (item for item in comments if item.id not in high_ids),
        key=lambda item: hashlib.sha256(
            f"{topic_id}:{item.id}:{item.content_hash}".encode()
        ).digest(),
    )
    if not high:
        return ordinary
    if not ordinary:
        return high

    high_slots = round(engagement_fraction * 10)
    pattern = [
        ("high" if ((slot + 1) * high_slots) // 10 > (slot * high_slots) // 10 else "ordinary")
        for slot in range(10)
    ]
    if not pattern:
        pattern = ["ordinary"]
    output: list[Comment] = []
    high_index = 0
    ordinary_index = 0
    while high_index < len(high) or ordinary_index < len(ordinary):
        progressed = False
        for source in pattern:
            if source == "high" and high_index < len(high):
                output.append(high[high_index])
                high_index += 1
                progressed = True
            elif source == "ordinary" and ordinary_index < len(ordinary):
                output.append(ordinary[ordinary_index])
                ordinary_index += 1
                progressed = True
        if not progressed:
            output.extend(high[high_index:])
            output.extend(ordinary[ordinary_index:])
            break
    return output


def stratified_topic_comments(
    session: Session,
    topic_id: int,
    article_ids: list[int],
    limit: int,
    *,
    engagement_fraction: float = 0.5,
) -> list[Comment]:
    """Deterministically balance articles and mix popular with ordinary comments."""
    if not article_ids or limit <= 0:
        return []
    comments = list(
        session.scalars(
            select(Comment)
            .where(Comment.article_id.in_(article_ids))
            .order_by(Comment.article_id, Comment.id)
        )
    )
    groups: dict[int, list[Comment]] = defaultdict(list)
    for comment in comments:
        groups[comment.article_id].append(comment)
    pools = {
        article_id: _research_comment_order(
            groups.get(article_id, []),
            topic_id=topic_id,
            engagement_fraction=engagement_fraction,
        )
        for article_id in article_ids
    }
    positions = {article_id: 0 for article_id in article_ids}
    selected: list[Comment] = []
    while len(selected) < limit:
        progressed = False
        for article_id in article_ids:
            position = positions[article_id]
            pool = pools[article_id]
            if position >= len(pool):
                continue
            selected.append(pool[position])
            positions[article_id] = position + 1
            progressed = True
            if len(selected) >= limit:
                break
        if not progressed:
            break
    return selected


def topic_input_hashes(
    articles: list[Article],
    comments: list[Comment],
) -> tuple[str, str]:
    """Hash an analysis input set in one shared place."""
    article_hash = hashlib.sha256(
        "|".join(f"{item.id}:{item.content_hash}" for item in articles).encode()
    ).hexdigest()
    comment_hash = hashlib.sha256(
        "|".join(
            f"{item.id}:{item.content_hash}:{item.like_count}:{item.reply_count}"
            for item in comments
        ).encode()
    ).hexdigest()
    return article_hash, comment_hash


def max_article_comment_count(session: Session, topic_id: int) -> int:
    per_article = (
        select(func.count(Comment.id).label("comment_count"))
        .select_from(TopicArticle)
        .join(Comment, Comment.article_id == TopicArticle.article_id)
        .where(TopicArticle.topic_id == topic_id)
        .group_by(TopicArticle.article_id)
        .subquery()
    )
    return int(session.scalar(select(func.max(per_article.c.comment_count))) or 0)


def meets_comment_threshold(session: Session, topic_id: int, minimum: int) -> bool:
    if minimum <= 0:
        return True
    return max_article_comment_count(session, topic_id) >= minimum


def has_both_perspectives(bundle: TopicOpinionBundle) -> bool:
    return bool(bundle.framing.progressive_claims and bundle.framing.conservative_claims)


def publication_exclusion_reason(bundle: TopicOpinionBundle, settings) -> str | None:
    if not bundle.framing.issue_assessment.newsworthy:
        return "게시 제외: 이슈 가치 부족 · " + bundle.framing.issue_assessment.reason
    claims = [*bundle.framing.neutral_claims, *bundle.framing.progressive_claims,
              *bundle.framing.conservative_claims, *bundle.framing.unmapped_claims]
    if not any(claim.evidence_ids for claim in claims):
        return "게시 제외: 확인 가능한 사실·주장의 근거 없음"
    if settings.require_both_perspectives and not has_both_perspectives(bundle):
        return missing_perspectives_reason(bundle)
    return None


def missing_perspectives_reason(bundle: TopicOpinionBundle) -> str:
    missing = []
    if not bundle.framing.progressive_claims:
        missing.append("진보 주장")
    if not bundle.framing.conservative_claims:
        missing.append("보수 주장")
    return f"게시 제외: 근거 있는 {'·'.join(missing)} 없음"
