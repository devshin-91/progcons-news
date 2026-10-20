from __future__ import annotations

import hashlib
import json
import os
import random
import re
import socket
import statistics
import time
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from sqlalchemy import delete, desc, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .db import session_scope
from .decision_ledger import (
    decision_entity_key,
    decision_input_hash,
    find_blocking_decision,
    record_decision,
)
from .eligibility import prioritized_topic_articles
from .models import (
    Article,
    Comment,
    FeedRelease,
    ResearchAnalysisJob,
    ResearchCohortTopic,
    ResearchTopicFamily,
    Topic,
    TopicArticle,
    TopicPolarizationMetric,
    TopicPublication,
)
from .research_judgement import ResearchJudgementInput, ResearchJudgementWorkflow
from .research_metrics import (
    compute_topic_metric,
    division_severity_band,
    division_severity_interpretation,
    division_severity_ratio,
)


@dataclass(slots=True)
class FamilyCandidate:
    cohort: ResearchCohortTopic
    topic: Topic
    article_ids: set[int]
    descriptor: str
    raw_comment_count: int
    metric: TopicPolarizationMetric | None


class _DisjointSet:
    def __init__(self, size: int):
        self.parent = list(range(size))

    def find(self, value: int) -> int:
        while self.parent[value] != value:
            self.parent[value] = self.parent[self.parent[value]]
            value = self.parent[value]
        return value

    def union(self, left: int, right: int) -> None:
        left_root = self.find(left)
        right_root = self.find(right)
        if left_root != right_root:
            self.parent[max(left_root, right_root)] = min(left_root, right_root)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _raw_comment_count(session: Session, settings: Settings, topic_id: int) -> int:
    articles = prioritized_topic_articles(session, topic_id, settings.analysis_max_articles)
    article_ids = [article.id for article in articles if article.body.strip() or article.summary.strip()]
    if not article_ids or settings.max_comments_sent_to_gpt_per_topic <= 0:
        return 0
    count = int(
        session.scalar(select(func.count(Comment.id)).where(Comment.article_id.in_(article_ids)))
        or 0
    )
    return min(count, settings.max_comments_sent_to_gpt_per_topic)


def _latest_metrics(session: Session, settings: Settings) -> dict[int, TopicPolarizationMetric]:
    rows = list(
        session.scalars(
            select(TopicPolarizationMetric)
            .where(TopicPolarizationMetric.metric_version == settings.research_metric_version)
            .order_by(TopicPolarizationMetric.topic_id, TopicPolarizationMetric.created_at)
        )
    )
    current: dict[int, TopicPolarizationMetric] = {}
    for row in rows:
        try:
            provenance = json.loads(row.components_json or "{}")
        except json.JSONDecodeError:
            continue
        if (
            provenance.get("model") == settings.research_judge_model
            and provenance.get("prompt_version") == settings.research_judge_prompt_version
            and provenance.get("sampling_version") == settings.research_sampling_version
        ):
            current[row.topic_id] = row
    return current


def _descriptor(topic: Topic, articles: list[Article]) -> str:
    text = " ".join(
        [topic.label, topic.keywords, *(article.title for article in articles[:12])]
    ).lower()
    text = re.sub(r"\[(?:속보|종합|전문|포토)\]", " ", text)
    return re.sub(r"[^0-9a-z가-힣]+", " ", text).strip()


def _load_candidates(session: Session, settings: Settings) -> list[FamilyCandidate]:
    cohorts = list(
        session.scalars(select(ResearchCohortTopic).order_by(ResearchCohortTopic.topic_id))
    )
    if not cohorts:
        return []
    topic_ids = [row.topic_id for row in cohorts]
    topics = {
        topic.id: topic for topic in session.scalars(select(Topic).where(Topic.id.in_(topic_ids)))
    }
    links = list(
        session.execute(
            select(TopicArticle.topic_id, Article)
            .join(Article, Article.id == TopicArticle.article_id)
            .where(TopicArticle.topic_id.in_(topic_ids))
            .order_by(TopicArticle.topic_id, desc(Article.published_at))
        )
    )
    articles_by_topic: dict[int, list[Article]] = defaultdict(list)
    for topic_id, article in links:
        articles_by_topic[topic_id].append(article)
    metrics = _latest_metrics(session, settings)
    candidates: list[FamilyCandidate] = []
    for cohort in cohorts:
        topic = topics.get(cohort.topic_id)
        if topic is None:
            continue
        articles = articles_by_topic.get(topic.id, [])
        raw_count = _raw_comment_count(session, settings, topic.id)
        candidates.append(
            FamilyCandidate(
                cohort=cohort,
                topic=topic,
                article_ids={article.id for article in articles},
                descriptor=_descriptor(topic, articles),
                raw_comment_count=raw_count,
                metric=metrics.get(topic.id),
            )
        )
    return candidates


def _similarities(candidates: list[FamilyCandidate]):
    if len(candidates) < 2 or not any(item.descriptor for item in candidates):
        return None
    try:
        vectors = TfidfVectorizer(
            analyzer="char_wb",
            ngram_range=(2, 4),
            min_df=1,
            max_features=20_000,
            sublinear_tf=True,
        ).fit_transform(item.descriptor for item in candidates)
    except ValueError:
        return None
    return cosine_similarity(vectors)


def _family_components(
    candidates: list[FamilyCandidate], settings: Settings
) -> tuple[list[list[FamilyCandidate]], list[dict]]:
    disjoint = _DisjointSet(len(candidates))
    similarities = _similarities(candidates)
    borderline: list[dict] = []
    for left_index, left in enumerate(candidates):
        for right_index in range(left_index + 1, len(candidates)):
            right = candidates[right_index]
            shared_article = bool(left.article_ids & right.article_ids)
            hours_apart = (
                abs(
                    (
                        _aware(left.topic.snapshot_at) - _aware(right.topic.snapshot_at)
                    ).total_seconds()
                )
                / 3600
            )
            similarity = (
                float(similarities[left_index, right_index]) if similarities is not None else 0.0
            )
            same_category = left.topic.category == right.topic.category
            similarity_threshold = (
                settings.research_family_similarity_threshold
                if same_category
                else settings.research_family_cross_category_similarity_threshold
            )
            semantic_match = (
                hours_apart <= settings.research_family_window_hours
                and similarity >= similarity_threshold
            )
            if shared_article or semantic_match:
                disjoint.union(left_index, right_index)
            elif (
                hours_apart <= settings.research_family_window_hours
                and similarity >= settings.research_family_review_threshold
            ):
                borderline.append(
                    {
                        "left_topic_id": left.topic.id,
                        "right_topic_id": right.topic.id,
                        "similarity": round(similarity, 4),
                        "same_category": same_category,
                    }
                )
    grouped: dict[int, list[FamilyCandidate]] = defaultdict(list)
    for index, candidate in enumerate(candidates):
        grouped[disjoint.find(index)].append(candidate)
    components = sorted(
        grouped.values(),
        key=lambda members: min(item.topic.id for item in members),
    )
    borderline.sort(key=lambda item: item["similarity"], reverse=True)
    return components, borderline[:100]


def _family_key(members: list[FamilyCandidate], settings: Settings) -> str:
    first = min(members, key=lambda item: item.topic.id)
    material = f"{settings.research_family_dedup_version}|{first.topic.category}|{first.topic.id}"
    return f"rf-{hashlib.sha256(material.encode()).hexdigest()[:24]}"


def _has_both_scores(metric: TopicPolarizationMetric | None) -> bool:
    return (
        metric is not None
        and metric.status in {"scored", "one_sided"}
        and metric.division_score is not None
        and metric.severity_score is not None
        and (
            not metric.metric_version.endswith("-v4")
            or json.loads(metric.components_json or "{}").get("combined_severity_score") is not None
        )
    )


def _representative(
    members: list[FamilyCandidate], settings: Settings
) -> tuple[FamilyCandidate, str, str | None, int]:
    scored = [item for item in members if _has_both_scores(item.metric)]
    if scored:
        representative = max(
            scored,
            key=lambda item: (item.metric.n_relevant if item.metric else 0, item.topic.id),
        )
        metric = representative.metric
        reason = (
            f"방향별 유효 댓글: 진보 {metric.n_progressive}개, 보수 "
            f"{metric.n_conservative}개; 각 방향 최소 "
            f"{settings.research_min_orientation_comments}개 미달"
            if metric.status == "one_sided"
            else None
        )
        return representative, metric.status, reason, metric.n_total

    representative = max(
        members,
        key=lambda item: (
            item.raw_comment_count >= settings.research_min_raw_comments,
            item.topic.publisher_count,
            item.topic.article_count,
            item.raw_comment_count,
            item.topic.issue_score,
            -item.topic.id,
        ),
    )
    metric = representative.metric
    if metric is not None and metric.status in {"one_sided", "insufficient_sample"}:
        reason = (
            f"방향별 유효 댓글: 진보 {metric.n_progressive}개, "
            f"보수 {metric.n_conservative}개; 각 방향 최소 "
            f"{settings.research_min_orientation_comments}개 미달"
            if metric.status == "one_sided"
            else (
                f"LLM 판정 후 유효 댓글 {metric.n_relevant}개로 연구 최소 "
                f"{settings.research_min_relevant_comments}개 미달"
            )
        )
        return representative, metric.status, reason, metric.n_total
    if representative.raw_comment_count < settings.research_min_raw_comments:
        return (
            representative,
            "insufficient_raw_comments",
            (
                f"대표 Topic 원시 댓글 {representative.raw_comment_count}개로 연구 최소 "
                f"{settings.research_min_raw_comments}개 미달"
            ),
            0,
        )
    if representative.cohort.status == "analysis_failed":
        return representative, "analysis_failed", representative.cohort.reason, 0
    return representative, "pending_analysis", None, 0


def reconcile_research_families(factory: sessionmaker[Session], settings: Settings) -> dict:
    """Rebuild semantic issue families without making any LLM calls."""
    with session_scope(factory) as session:
        candidates = _load_candidates(session, settings)
        if not candidates:
            session.execute(delete(ResearchTopicFamily))
            return {
                "total_records": 0,
                "unique_families": 0,
                "scored_families": 0,
                "ratio_families": 0,
                "merged_records": 0,
                "minimum_raw_comments": settings.research_min_raw_comments,
                "minimum_relevant_comments": settings.research_min_relevant_comments,
                "cross_category_similarity_threshold": (
                    settings.research_family_cross_category_similarity_threshold
                ),
                "borderline_pairs": [],
            }
        components, borderline = _family_components(candidates, settings)
        active_keys: set[str] = set()
        scored_families = 0
        ratio_families = 0
        for members in components:
            family_key = _family_key(members, settings)
            active_keys.add(family_key)
            representative, status, reason, analyzed_count = _representative(members, settings)
            if _has_both_scores(representative.metric):
                scored_families += 1
                if division_severity_ratio(representative.metric) is not None:
                    ratio_families += 1
            first_seen = min(_aware(item.topic.snapshot_at) for item in members)
            last_seen = max(_aware(item.topic.snapshot_at) for item in members)
            family = session.scalar(
                select(ResearchTopicFamily).where(ResearchTopicFamily.family_key == family_key)
            ) or ResearchTopicFamily(
                family_key=family_key,
                category=representative.topic.category,
                label=representative.topic.label,
                dedup_version=settings.research_family_dedup_version,
                first_seen_at=first_seen,
                last_seen_at=last_seen,
            )
            family.category = representative.topic.category
            family.label = representative.topic.label
            family.representative_topic_id = representative.topic.id
            family.member_count = len(members)
            family.status = status
            family.dedup_version = settings.research_family_dedup_version
            family.reason = reason
            family.raw_comment_count = representative.raw_comment_count
            family.analyzed_comment_count = analyzed_count
            family.first_seen_at = first_seen
            family.last_seen_at = last_seen
            session.add(family)
            if settings.decision_ledger_enabled and status in {
                "insufficient_raw_comments",
                "insufficient_sample",
                "analysis_failed",
            }:
                reason_code = {
                    "insufficient_sample": "insufficient_relevant_comments",
                    "analysis_failed": "analysis_failed",
                }.get(status, status)
                record_decision(
                    session,
                    settings,
                    entity_type="research_family",
                    entity_key=decision_entity_key("family", family_key),
                    topic_id=representative.topic.id,
                    family_key=family_key,
                    stage="research",
                    reason_code=reason_code,
                    title=representative.topic.label,
                    input_hash=decision_input_hash(
                        family_key,
                        representative.topic.id,
                        representative.raw_comment_count,
                        analyzed_count,
                        status,
                    ),
                    reason_detail=reason,
                )

            for member in members:
                member.cohort.topic_family_key = family_key
                member.cohort.raw_comment_count = member.raw_comment_count
                if member.metric is not None:
                    member.cohort.status = member.metric.status
                    member.cohort.analyzed_comment_count = member.metric.n_total
                elif member.raw_comment_count < settings.research_min_raw_comments:
                    member.cohort.status = "insufficient_raw_comments"
                    member.cohort.reason = (
                        f"원시 댓글 {member.raw_comment_count}개로 연구 최소 "
                        f"{settings.research_min_raw_comments}개 미달"
                    )
                elif member.cohort.status != "analysis_failed":
                    member.cohort.status = "pending_analysis"
                    member.cohort.reason = None

        session.execute(
            delete(ResearchTopicFamily).where(ResearchTopicFamily.family_key.not_in(active_keys))
        )
        session.flush()
        family_statuses = Counter(session.scalars(select(ResearchTopicFamily.status)))
        return {
            "total_records": len(candidates),
            "unique_families": len(components),
            "scored_families": scored_families,
            "ratio_families": ratio_families,
            "merged_records": len(candidates) - len(components),
            "family_status_counts": dict(family_statuses),
            "dedup_version": settings.research_family_dedup_version,
            "similarity_threshold": settings.research_family_similarity_threshold,
            "cross_category_similarity_threshold": (
                settings.research_family_cross_category_similarity_threshold
            ),
            "minimum_raw_comments": settings.research_min_raw_comments,
            "minimum_relevant_comments": settings.research_min_relevant_comments,
            "borderline_pairs": borderline,
        }


def _register_topics(
    session: Session,
    settings: Settings,
    topics: list[Topic],
) -> int:
    registered = 0
    for topic in topics:
        existing = session.scalar(
            select(ResearchCohortTopic).where(ResearchCohortTopic.topic_id == topic.id)
        )
        if existing is not None:
            continue
        raw_count = _raw_comment_count(session, settings, topic.id)
        status = (
            "pending_analysis"
            if raw_count >= settings.research_min_raw_comments
            else "insufficient_raw_comments"
        )
        session.add(
            ResearchCohortTopic(
                topic_id=topic.id,
                topic_family_key=f"unclustered-{topic.id}",
                category=topic.category,
                status=status,
                reason=(
                    None
                    if status == "pending_analysis"
                    else (
                        f"원시 댓글 {raw_count}개로 연구 최소 "
                        f"{settings.research_min_raw_comments}개 미달"
                    )
                ),
                raw_comment_count=raw_count,
            )
        )
        registered += 1
    return registered


def register_topic_ids(
    factory: sessionmaker[Session],
    settings: Settings,
    topic_ids: list[int] | set[int],
) -> dict:
    """Register arbitrary Topics before public/research family deduplication."""
    normalized_ids = sorted(set(topic_ids))
    with session_scope(factory) as session:
        topics = (
            list(
                session.scalars(
                    select(Topic).where(Topic.id.in_(normalized_ids)).order_by(Topic.id)
                )
            )
            if normalized_ids
            else []
        )
        registered = _register_topics(session, settings, topics)
    reconciliation = reconcile_research_families(factory, settings)
    return {"registered": registered, "target": settings.research_cohort_target, **reconciliation}


def register_latest_topics(
    factory: sessionmaker[Session], settings: Settings, *, limit: int | None = None,
    include_published: bool = False,
) -> dict:
    """Optionally register READY publications in the same family rebuild.

    A collection/discovery cycle needs both the newest snapshot and older
    published topics for public dedup. Register their union before rebuilding
    families once; standalone callers retain the latest-snapshot behavior.
    """
    with session_scope(factory) as session:
        latest_snapshot = session.scalar(select(func.max(Topic.snapshot_at)))
        topics = (
            list(session.scalars(
                select(Topic).where(Topic.snapshot_at == latest_snapshot)
                .order_by(desc(Topic.issue_score))
            ))
            if latest_snapshot is not None else []
        )
        if limit is not None:
            topics = topics[: max(0, limit)]
        if include_published:
            published_ids = (
                select(TopicPublication.topic_id)
                .join(FeedRelease, FeedRelease.id == TopicPublication.release_id)
                .where(FeedRelease.status == "ready")
            )
            known_ids = [topic.id for topic in topics]
            statement = select(Topic).where(Topic.id.in_(published_ids)).order_by(Topic.id)
            if known_ids:
                statement = statement.where(Topic.id.not_in(known_ids))
            topics.extend(session.scalars(statement))
        registered = _register_topics(session, settings, topics)
    reconciliation = reconcile_research_families(factory, settings)
    return {"registered": registered, "target": settings.research_cohort_target, **reconciliation}


def _balanced_families(
    families: list[ResearchTopicFamily], limit: int
) -> list[ResearchTopicFamily]:
    buckets: dict[str, list[ResearchTopicFamily]] = defaultdict(list)
    for family in families:
        buckets[family.category].append(family)
    selected: list[ResearchTopicFamily] = []
    categories = sorted(buckets)
    while len(selected) < limit:
        progressed = False
        for category in categories:
            if buckets[category]:
                selected.append(buckets[category].pop(0))
                progressed = True
                if len(selected) >= limit:
                    break
        if not progressed:
            break
    return selected


def _worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:12]}"


def _claim_research_job(
    factory: sessionmaker[Session],
    settings: Settings,
    *,
    family_key: str,
    topic_id: int,
    input_hash: str,
    worker_id: str,
    force: bool,
) -> tuple[int, str]:
    now = datetime.now(UTC)
    stale_before = now - timedelta(minutes=settings.research_job_timeout_minutes)
    with session_scope(factory) as session:
        filters = (
            ResearchAnalysisJob.family_key == family_key,
            ResearchAnalysisJob.input_hash == input_hash,
            ResearchAnalysisJob.model == settings.research_judge_model,
            ResearchAnalysisJob.prompt_version == settings.research_judge_prompt_version,
        )
        job = session.scalar(select(ResearchAnalysisJob).where(*filters))
        if job is None:
            try:
                with session.begin_nested():
                    job = ResearchAnalysisJob(
                        family_key=family_key,
                        topic_id=topic_id,
                        input_hash=input_hash,
                        model=settings.research_judge_model,
                        prompt_version=settings.research_judge_prompt_version,
                        status="queued",
                    )
                    session.add(job)
                    session.flush()
            except IntegrityError:
                job = session.scalar(select(ResearchAnalysisJob).where(*filters))
        if job is None:
            raise RuntimeError(f"family_key={family_key} 연구 작업을 생성하지 못했습니다.")
        job_id = job.id
        if job.status == "completed" and not force:
            return job_id, "completed"
        if settings.llm_routing_mode == "free_first_batch" and (job.error or "").startswith("batch_pending:"):
            from .llm_state import RouterState
            pending = RouterState(settings).request(job.error.removeprefix("batch_pending:"))
            if pending and pending["status"] not in {"completed", "failed"}:
                return job_id, "running"

        claimable = or_(
            ResearchAnalysisJob.status.in_({"queued", "failed"}),
            ResearchAnalysisJob.started_at.is_(None),
            ResearchAnalysisJob.started_at < stale_before,
        )
        if force:
            claimable = or_(claimable, ResearchAnalysisJob.status == "completed")
        result = session.execute(
            update(ResearchAnalysisJob)
            .where(ResearchAnalysisJob.id == job_id, claimable)
            .values(
                status="running",
                attempts=ResearchAnalysisJob.attempts + 1,
                worker_id=worker_id,
                error=None,
                started_at=now,
                finished_at=None,
            )
        )
        return job_id, "claimed" if result.rowcount == 1 else "running"


def _finish_research_job(
    factory: sessionmaker[Session], job_id: int, worker_id: str, *, error: str | None = None
) -> None:
    with session_scope(factory) as session:
        session.execute(
            update(ResearchAnalysisJob)
            .where(
                ResearchAnalysisJob.id == job_id,
                ResearchAnalysisJob.status == "running",
                ResearchAnalysisJob.worker_id == worker_id,
            )
            .values(
                status="failed" if error else "completed",
                error=error,
                finished_at=datetime.now(UTC),
            )
        )


def _mark_research_failure(
    factory: sessionmaker[Session], family_key: str, topic_id: int, error: str
) -> None:
    with session_scope(factory) as session:
        row = session.scalar(
            select(ResearchCohortTopic).where(ResearchCohortTopic.topic_id == topic_id)
        )
        family = session.scalar(
            select(ResearchTopicFamily).where(ResearchTopicFamily.family_key == family_key)
        )
        if row is not None:
            row.status = "analysis_failed"
            row.reason = error
        if family is not None:
            family.status = "analysis_failed"
            family.reason = error


def _metric_result(family_key: str, metric: TopicPolarizationMetric, settings: Settings) -> dict:
    components = json.loads(metric.components_json or "{}")
    ratio = division_severity_ratio(metric)
    return {
        "family_key": family_key,
        "topic_id": metric.topic_id,
        "status": metric.status,
        "n_total": metric.n_total,
        "n_relevant": metric.n_relevant,
        "n_progressive": metric.n_progressive,
        "n_conservative": metric.n_conservative,
        "n_neutral": metric.n_neutral,
        "division_score": metric.division_score,
        "division_ci": [metric.division_ci_low, metric.division_ci_high],
        "severity_score": metric.severity_score,
        "severity_ci": [metric.severity_ci_low, metric.severity_ci_high],
        "combined_severity_score": components.get("combined_severity_score"),
        "combined_severity_ci": components.get("combined_severity_ci"),
        "off_topic_share": components.get("off_topic_share"),
        "off_topic_political_share": components.get("off_topic_political"),
        "off_topic_hostile_share": components.get("off_topic_hostile_share"),
        "n_article_relevant": components.get("n_article_relevant"),
        "n_unjudged": components.get("n_unjudged"),
        "division_severity_ratio": ratio,
        "division_severity_band": division_severity_band(ratio),
        "division_severity_interpretation": division_severity_interpretation(ratio),
        "ratio_exclusion_reason": (
            "missing_score"
            if metric.division_score is None or metric.severity_score is None
            else "zero_severity"
            if metric.severity_score == 0
            else None
        ),
        "division_components": {key: components.get(key) for key in ("Q", "B", "S")},
        "reason": (
            f"유효 댓글 {metric.n_relevant}개 < 최소 {settings.research_min_relevant_comments}개"
            if metric.status == "insufficient_sample"
            else (
                f"방향별 유효 댓글: 진보 {metric.n_progressive}개, 보수 "
                f"{metric.n_conservative}개; 각 방향 최소 "
                f"{settings.research_min_orientation_comments}개 미달"
                if metric.status == "one_sided"
                else None
            )
        ),
    }


def repair_missing_research_metrics(factory: sessionmaker[Session], settings: Settings) -> dict:
    """Backfill legacy one-sided Division values from complete cached judgements, without GPT."""
    with session_scope(factory) as session:
        representative_ids = {
            topic_id
            for topic_id in session.scalars(
                select(ResearchTopicFamily.representative_topic_id).where(
                    ResearchTopicFamily.representative_topic_id.is_not(None)
                )
            )
        }
        metrics = _latest_metrics(session, settings)
        topic_ids = sorted(
            topic_id
            for topic_id in representative_ids
            if topic_id in metrics
            and metrics[topic_id].status == "one_sided"
            and metrics[topic_id].division_score is None
            and metrics[topic_id].n_relevant >= settings.research_min_relevant_comments
        )

    workflow = ResearchJudgementWorkflow(settings, factory, gpt=None)
    repaired: list[int] = []
    skipped: dict[int, str] = {}
    for topic_id in topic_ids:
        try:
            prepared = workflow.prepare(topic_id)
            metric = compute_topic_metric(
                factory,
                settings,
                topic_id,
                comment_ids={comment.id for comment in prepared.comments},
                context_hash=prepared.context_hash,
            )
            if _has_both_scores(metric):
                repaired.append(topic_id)
            else:
                skipped[topic_id] = f"재계산 결과 {metric.status}: 두 점수가 모두 산출되지 않음"
        except (ValueError, LookupError) as exc:
            skipped[topic_id] = str(exc)
    return {"repaired_topic_ids": repaired, "skipped_topic_ids": skipped}


def _compute_research_metric_with_repair(
    factory: sessionmaker[Session], settings: Settings, topic_id: int, prepared: ResearchJudgementInput
) -> tuple[TopicPolarizationMetric, bool]:
    """Recompute a usable sample once if either expected score is missing."""
    kwargs = {
        "comment_ids": {comment.id for comment in prepared.comments},
        "context_hash": prepared.context_hash,
    }
    metric = compute_topic_metric(factory, settings, topic_id, **kwargs)
    if metric.status == "insufficient_sample" or _has_both_scores(metric):
        return metric, False
    metric = compute_topic_metric(factory, settings, topic_id, **kwargs)
    if not _has_both_scores(metric):
        raise ValueError(
            f"Topic {topic_id}: 지표 재계산 후에도 {metric.status}의 두 점수가 산출되지 않음"
        )
    return metric, True


def analyze_research_topics(
    factory: sessionmaker[Session],
    settings: Settings,
    gpt,
    *,
    limit: int | None = None,
    force: bool = False,
    progress=None,
) -> dict:
    from .rights import require_comment_rights

    require_comment_rights(settings)
    before = reconcile_research_families(factory, settings)
    repair = repair_missing_research_metrics(factory, settings)
    if repair["repaired_topic_ids"]:
        before = reconcile_research_families(factory, settings)
    remaining_before = max(0, settings.research_cohort_target - before["scored_families"])
    if remaining_before == 0 and not force:
        return {
            "attempted": 0,
            "attempted_families": 0,
            "completed": [],
            "completed_families": [],
            "results": [],
            "metric_repair": repair,
            "metric_recomputed_topic_ids": [],
            "failed": {},
            "scored_families_before": before["scored_families"],
            "scored_families_after": before["scored_families"],
            "measured_families_after": before["scored_families"],
            "ratio_families_before": before["ratio_families"],
            "ratio_families_after": before["ratio_families"],
            "target": settings.research_cohort_target,
            "decision_ledger_deferred_families": 0,
            "running_job_deferred_families": 0,
            "insufficient_input_families": {},
            "cached_jobs": 0,
            "api_batches": 0,
            "stopped_by_time_budget": False,
            "max_runtime_minutes": settings.research_max_runtime_minutes,
            "remaining_scored_families": max(
                0, settings.research_cohort_target - before["scored_families"]
            ),
            "target_reached": True,
        }
    effective_limit = limit if limit is not None else settings.research_topics_per_run
    if not force:
        effective_limit = min(effective_limit, remaining_before)
    with session_scope(factory) as session:
        eligible = list(
            session.scalars(
                select(ResearchTopicFamily)
                .where(ResearchTopicFamily.status.in_({"pending_analysis", "analysis_failed"}))
                .order_by(ResearchTopicFamily.first_seen_at, ResearchTopicFamily.id)
            )
        )
        available: list[ResearchTopicFamily] = []
        ledger_deferred = 0
        for family in eligible:
            blocking = (
                None
                if force
                else find_blocking_decision(
                    session,
                    settings,
                    title=family.label,
                    gate="analysis",
                    family_key=family.family_key,
                    stages={"research"},
                    ignore_reason_codes={
                        "insufficient_comments",
                        "insufficient_raw_comments",
                    },
                )
            )
            if blocking is not None:
                ledger_deferred += 1
                continue
            available.append(family)
        families = _balanced_families(available, max(0, effective_limit))
        work = [
            (family.family_key, family.representative_topic_id, family.label, family.category)
            for family in families
            if family.representative_topic_id is not None
        ]

    from .usage_audit import ContextualGPT
    research_run_id = uuid.uuid4().hex
    workflow = ResearchJudgementWorkflow(settings, factory, gpt, progress=progress)
    worker_id = _worker_id()
    started = time.monotonic()
    time_budget_seconds = settings.research_max_runtime_minutes * 60
    completed: list[int] = []
    completed_families: list[str] = []
    results: list[dict] = []
    metric_recomputed_topic_ids: list[int] = []
    failed: dict[int, str] = {}
    attempted = 0
    cached_jobs = 0
    running_deferred = 0
    insufficient_input: dict[int, int] = {}
    api_batches = 0
    stopped_by_time_budget = False
    for index, (family_key, topic_id, label, category) in enumerate(work):
        if index > 0 and time.monotonic() - started >= time_budget_seconds:
            stopped_by_time_budget = True
            break
        job_id: int | None = None
        try:
            prepared = workflow.prepare(topic_id)
            if len(prepared.comments) < settings.research_min_raw_comments:
                insufficient_input[topic_id] = len(prepared.comments)
                continue
            job_id, claim_status = _claim_research_job(
                factory,
                settings,
                family_key=family_key,
                topic_id=topic_id,
                input_hash=prepared.input_hash,
                worker_id=worker_id,
                force=force,
            )
            if claim_status == "running":
                running_deferred += 1
                continue
            if claim_status == "completed":
                cached_jobs += 1
                metric, recomputed = _compute_research_metric_with_repair(
                    factory, settings, topic_id, prepared
                )
                if recomputed:
                    metric_recomputed_topic_ids.append(topic_id)
                completed.append(topic_id)
                completed_families.append(family_key)
                results.append(
                    {
                        "label": label,
                        "category": category,
                        **_metric_result(family_key, metric, settings),
                    }
                )
                continue
            attempted += 1
            workflow.gpt = ContextualGPT(
                gpt, research_run_id=research_run_id, family_key=family_key,
                topic_id=topic_id, category=prepared.topic.category,
                workflow="research_judgement", workload="research",
            )
            judgement = workflow.analyze(prepared, force=force)
            api_batches += judgement.api_batches
            metric, recomputed = _compute_research_metric_with_repair(
                factory, settings, topic_id, prepared
            )
            if recomputed:
                metric_recomputed_topic_ids.append(topic_id)
            _finish_research_job(factory, job_id, worker_id)
            completed.append(topic_id)
            completed_families.append(family_key)
            results.append(
                {
                    "label": label,
                    "category": category,
                    **_metric_result(family_key, metric, settings),
                }
            )
        except Exception as exc:  # noqa: BLE001 - persist a retryable research status
            from .llm_state import BatchPending
            if isinstance(exc, BatchPending):
                if job_id is not None:
                    with session_scope(factory) as session:
                        session.execute(update(ResearchAnalysisJob).where(
                            ResearchAnalysisJob.id == job_id,
                            ResearchAnalysisJob.worker_id == worker_id).values(status="queued",
                                error="batch_pending:" + exc.key, worker_id=None, started_at=None))
                running_deferred += 1
                continue
            error = f"{type(exc).__name__}: {exc}"
            failed[topic_id] = error
            if job_id is not None:
                _finish_research_job(factory, job_id, worker_id, error=error)
            _mark_research_failure(factory, family_key, topic_id, error)
    after = reconcile_research_families(factory, settings)
    return {
        "workflow": settings.research_judge_prompt_version,
        "judge_model": settings.research_judge_model,
        "selected_families": len(work),
        "attempted": attempted,
        "attempted_families": attempted,
        "completed": completed,
        "completed_families": completed_families,
        "results": results,
        "metric_repair": repair,
        "metric_recomputed_topic_ids": metric_recomputed_topic_ids,
        "failed": failed,
        "scored_families_before": before["scored_families"],
        "scored_families_after": after["scored_families"],
        "measured_families_after": after["scored_families"],
        "ratio_families_before": before["ratio_families"],
        "ratio_families_after": after["ratio_families"],
        "target": settings.research_cohort_target,
        "decision_ledger_deferred_families": ledger_deferred,
        "running_job_deferred_families": running_deferred,
        "insufficient_input_families": insufficient_input,
        "cached_jobs": cached_jobs,
        "api_batches": api_batches,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "stopped_by_time_budget": stopped_by_time_budget,
        "max_runtime_minutes": settings.research_max_runtime_minutes,
        "remaining_scored_families": max(
            0, settings.research_cohort_target - after["scored_families"]
        ),
        "target_reached": after["scored_families"] >= settings.research_cohort_target,
    }


def research_summary(factory: sessionmaker[Session], settings: Settings) -> dict:
    with session_scope(factory) as session:
        row_count = int(session.scalar(select(func.count(ResearchCohortTopic.id))) or 0)
        family_count = int(session.scalar(select(func.count(ResearchTopicFamily.id))) or 0)
    if row_count and not family_count:
        reconcile_research_families(factory, settings)

    with session_scope(factory) as session:
        rows = list(session.scalars(select(ResearchCohortTopic)))
        families = list(session.scalars(select(ResearchTopicFamily)))
        jobs = list(
            session.scalars(
                select(ResearchAnalysisJob).where(
                    ResearchAnalysisJob.model == settings.research_judge_model,
                    ResearchAnalysisJob.prompt_version == settings.research_judge_prompt_version,
                )
            )
        )
        metrics = _latest_metrics(session, settings)
    selected = [
        metrics[family.representative_topic_id]
        for family in families
        if family.representative_topic_id in metrics
        and _has_both_scores(metrics[family.representative_topic_id])
    ]
    scored = len(selected)
    combined_scores = [
        json.loads(metric.components_json or "{}").get("combined_severity_score")
        for metric in selected
    ]
    combined_scores = [score for score in combined_scores if score is not None]
    combined_mean_ci = None
    if len(combined_scores) >= 2:
        rng = random.Random(20260928)
        means = sorted(
            statistics.mean(rng.choices(combined_scores, k=len(combined_scores)))
            for _ in range(1000)
        )
        combined_mean_ci = [round(means[24], 4), round(means[975], 4)]
    ratios = [
        ratio for metric in selected if (ratio := division_severity_ratio(metric)) is not None
    ]
    ratio_count = len(ratios)
    eligible = sum(
        family.raw_comment_count >= settings.research_min_raw_comments for family in families
    )
    remaining = max(0, settings.research_cohort_target - scored)
    topic_statuses = Counter(row.status for row in rows)
    return {
        "target_scored_families": settings.research_cohort_target,
        "scored_families": scored,
        "measured_families": scored,
        "ratio_families": ratio_count,
        "remaining_scored_families": remaining,
        "remaining_measured_families": remaining,
        "completion_rate": round(scored / settings.research_cohort_target, 4),
        "ratio_coverage_rate": round(ratio_count / settings.research_cohort_target, 4),
        "ratio_band_counts": dict(Counter(division_severity_band(ratio) for ratio in ratios)),
        "mean_division_severity_ratio": round(statistics.mean(ratios), 4) if ratios else None,
        "median_division_severity_ratio": round(statistics.median(ratios), 4) if ratios else None,
        "max_division_severity_ratio": max(ratios) if ratios else None,
        "min_positive_severity_score": (
            min(metric.severity_score for metric in selected if metric.severity_score > 0)
            if ratios
            else None
        ),
        "zero_severity_families": scored - ratio_count,
        "scored_status_counts": dict(Counter(metric.status for metric in selected)),
        "mean_division_score": (
            round(sum(metric.division_score for metric in selected) / scored, 4) if scored else None
        ),
        "median_division_score": (
            round(statistics.median(metric.division_score for metric in selected), 4)
            if scored
            else None
        ),
        "mean_severity_score": (
            round(sum(metric.severity_score for metric in selected) / scored, 4) if scored else None
        ),
        "mean_combined_severity_score": (
            round(statistics.mean(combined_scores), 4) if combined_scores else None
        ),
        "mean_combined_severity_ci": combined_mean_ci,
        "median_combined_severity_score": (
            round(statistics.median(combined_scores), 4) if combined_scores else None
        ),
        "combined_score_families": len(combined_scores),
        "median_severity_score": (
            round(statistics.median(metric.severity_score for metric in selected), 4)
            if scored
            else None
        ),
        "total_records": len(rows),
        "unique_families": len(families),
        "eligible_families": eligible,
        "minimum_raw_comments": settings.research_min_raw_comments,
        "minimum_relevant_comments": settings.research_min_relevant_comments,
        "merged_duplicate_records": len(rows) - len(families),
        "family_status_counts": dict(Counter(family.status for family in families)),
        "topic_status_counts": dict(topic_statuses),
        "category_counts": dict(Counter(family.category for family in families)),
        "metric_status_counts": dict(Counter(row.status for row in metrics.values())),
        "research_job_status_counts": dict(Counter(job.status for job in jobs)),
        "research_judge_model": settings.research_judge_model,
        "research_judge_prompt_version": settings.research_judge_prompt_version,
        "research_metric_version": settings.research_metric_version,
        "research_sampling_version": settings.research_sampling_version,
        "dedup_version": settings.research_family_dedup_version,
        "cross_category_similarity_threshold": (
            settings.research_family_cross_category_similarity_threshold
        ),
        # The 200-family target requires both primary scores; DER is diagnostic only.
        "target": settings.research_cohort_target,
        "remaining_families": remaining,
        "status_counts": dict(topic_statuses),
    }


def research_report(
    factory: sessionmaker[Session], settings: Settings, *, limit: int | None = None
) -> dict:
    """One observation per independent family, with scores and an audit trail."""
    summary = research_summary(factory, settings)
    with session_scope(factory) as session:
        query = select(ResearchTopicFamily).order_by(
            ResearchTopicFamily.first_seen_at, ResearchTopicFamily.id
        )
        if limit is not None:
            query = query.limit(max(0, limit))
        families = list(session.scalars(query))
        metrics = _latest_metrics(session, settings)
        topics = {
            topic.id: topic
            for topic in session.scalars(
                select(Topic).where(
                    Topic.id.in_(
                        [
                            family.representative_topic_id
                            for family in families
                            if family.representative_topic_id is not None
                        ]
                    )
                )
            )
        }
        titles: dict[int, list[str]] = defaultdict(list)
        if topics:
            for topic_id, title in session.execute(
                select(TopicArticle.topic_id, Article.title)
                .join(Article, Article.id == TopicArticle.article_id)
                .where(TopicArticle.topic_id.in_(topics))
                .order_by(TopicArticle.topic_id, desc(Article.published_at))
            ):
                if len(titles[topic_id]) < 6:
                    titles[topic_id].append(title)
    observations = []
    for family in families:
        metric = metrics.get(family.representative_topic_id)
        topic = topics.get(family.representative_topic_id)
        result = _metric_result(family.family_key, metric, settings) if metric else None
        observations.append(
            {
                "family_key": family.family_key,
                "category": family.category,
                "label": family.label,
                "representative_topic_id": family.representative_topic_id,
                "snapshot_at": _aware(topic.snapshot_at).isoformat() if topic else None,
                "keywords": topic.keywords if topic else None,
                "article_titles": titles.get(family.representative_topic_id, []),
                "member_count": family.member_count,
                "raw_comment_count": family.raw_comment_count,
                "status": family.status,
                "reason": family.reason or (result["reason"] if result else None),
                "metric": result,
                "included_in_mean": _has_both_scores(metric),
                "included_in_ratio_mean": (
                    _has_both_scores(metric) and division_severity_ratio(metric) is not None
                ),
            }
        )
    return {"summary": summary, "families": observations}


def research_family_audit(
    factory: sessionmaker[Session], settings: Settings, *, limit: int | None = None
) -> dict:
    reconciliation = reconcile_research_families(factory, settings)
    with session_scope(factory) as session:
        query = select(ResearchTopicFamily).order_by(
            ResearchTopicFamily.first_seen_at, ResearchTopicFamily.id
        )
        if limit is not None:
            query = query.limit(max(0, limit))
        families = list(session.scalars(query))
        keys = [family.family_key for family in families]
        rows = (
            list(
                session.execute(
                    select(ResearchCohortTopic, Topic)
                    .join(Topic, Topic.id == ResearchCohortTopic.topic_id)
                    .where(ResearchCohortTopic.topic_family_key.in_(keys))
                    .order_by(
                        ResearchCohortTopic.topic_family_key,
                        Topic.snapshot_at,
                        Topic.id,
                    )
                )
            )
            if keys
            else []
        )
    members: dict[str, list[dict]] = defaultdict(list)
    for cohort, topic in rows:
        members[cohort.topic_family_key].append(
            {
                "topic_id": topic.id,
                "label": topic.label,
                "snapshot_at": _aware(topic.snapshot_at).isoformat(),
                "raw_comment_count": cohort.raw_comment_count,
                "status": cohort.status,
            }
        )
    return {
        "summary": {
            key: value for key, value in reconciliation.items() if key != "borderline_pairs"
        },
        "borderline_pairs": reconciliation["borderline_pairs"],
        "families": [
            {
                "family_key": family.family_key,
                "category": family.category,
                "label": family.label,
                "representative_topic_id": family.representative_topic_id,
                "member_count": family.member_count,
                "status": family.status,
                "raw_comment_count": family.raw_comment_count,
                "members": members[family.family_key],
            }
            for family in families
        ],
    }
