from __future__ import annotations

import hashlib
import json
import socket
import time
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import desc, func, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, sessionmaker

from .analysis_schemas import TopicOpinionBundle
from .config import ONGOING_ISSUE_CATEGORIES, Settings
from .db import session_scope
from .decision_ledger import (
    decision_entity_key,
    decision_input_hash,
    find_blocking_decision,
    record_decision,
)
from .eligibility import (
    has_both_perspectives,
    max_article_comment_count,
    meets_comment_threshold,
    prioritized_topic_articles,
    prioritized_topic_comments,
    publication_exclusion_reason,
    topic_input_hashes,
)
from .gpt_client import OpenAIResponsesGPT
from .models import (
    AnalysisJob,
    Article,
    ArticleFramingRecord,
    Comment,
    FeedRelease,
    ResearchCohortTopic,
    Topic,
    TopicAnalysisArtifact,
    TopicArticle,
    TopicOpinionRecord,
    TopicPublication,
    utcnow,
)
from .opinion_service import OpinionAnalysisWorkflow
from .progress import ProgressCallback, emit, stage_progress


@dataclass(frozen=True)
class TopicInputState:
    topic_id: int
    article_set_hash: str
    comment_set_hash: str
    input_hash: str


@dataclass(frozen=True)
class JobClaim:
    id: int
    release_id: int
    topic_id: int
    input_hash: str
    article_set_hash: str
    comment_set_hash: str
    force_recompute: bool


class NoPublishableTopics(ValueError):
    """No topics remain after ordinary publication eligibility checks."""

    def __init__(self, reason: str, selection: dict | None = None):
        super().__init__(reason)
        self.selection = selection or {}


def input_change_fields(claim: JobClaim | AnalysisJob, current: TopicInputState) -> list[str]:
    """Compare registered/current fingerprints without changing a job."""
    if claim.input_hash == current.input_hash:
        return []
    changed = []
    if claim.article_set_hash != current.article_set_hash:
        changed.append("article_set")
    if claim.comment_set_hash != current.comment_set_hash:
        changed.append("comment_set")
    return changed or ["analysis_settings_or_prompt_version"]


class InputChangedError(ValueError):
    def __init__(self, claim: JobClaim, current: TopicInputState):
        changed = input_change_fields(claim, current)
        self.diagnostics = {"reason": "input_changed", "changed_fields": changed,
                            "topic_id": claim.topic_id, "release_id": claim.release_id}
        super().__init__("작업 대기 중 기사·댓글 입력 또는 분석 설정이 변경됐습니다. "
                         f"변경 범위: {', '.join(changed)}. 입력을 재검증하려면 "
                         f"retry-feed {claim.release_id} --refresh-inputs를 실행하세요.")


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def pipeline_input_hash(
    settings: Settings,
    topic_id: int,
    article_set_hash: str,
    comment_set_hash: str,
) -> str:
    payload = {
        "topic_id": topic_id,
        "article_set_hash": article_set_hash,
        "comment_set_hash": comment_set_hash,
        "models": {
            "extract": settings.openai_extract_model,
            "synthesis": settings.openai_synthesis_model,
            "verify": settings.openai_verify_model,
            "stance": settings.openai_stance_model,
            "comment": settings.openai_comment_model,
        },
        "prompts": {
            "analysis": settings.analysis_prompt_version,
            "opinion": settings.opinion_prompt_version,
        },
        "limits": {
            "max_article_chars": settings.max_article_chars,
            "analysis_max_articles": settings.analysis_max_articles,
            "comment_batch_size": settings.comment_batch_size,
            "comment_relevance_threshold": settings.comment_relevance_threshold,
            "max_comments_sent_to_gpt_per_topic": (settings.max_comments_sent_to_gpt_per_topic),
        },
        "publishing_gate": {
            "min_comments_per_article": settings.min_comments_per_article,
            "min_comments_by_category": settings.min_comments_by_category,
            "require_both_perspectives": settings.require_both_perspectives,
        },
    }
    return _sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")))


def topic_input_state(session: Session, settings: Settings, topic_id: int) -> TopicInputState:
    topic = session.get(Topic, topic_id)
    articles = prioritized_topic_articles(
        session,
        topic_id,
        settings.analysis_max_articles,
    )
    article_ids = [article.id for article in articles]
    comments = prioritized_topic_comments(
        session,
        article_ids,
        settings.max_comments_sent_to_gpt_per_topic,
        include_recent=bool(topic and topic.category in ONGOING_ISSUE_CATEGORIES),
    )
    from .operations_policy import sample
    sampled = sample(session, settings, topic_id, article_ids)
    if sampled is not None:
        comments = sampled
    article_hash, comment_hash = topic_input_hashes(articles, comments)
    return TopicInputState(
        topic_id=topic_id,
        article_set_hash=article_hash,
        comment_set_hash=comment_hash,
        input_hash=pipeline_input_hash(settings, topic_id, article_hash, comment_hash),
    )


def _topic_comment_counts(session: Session, topic_ids: list[int]) -> dict[int, int]:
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


def _family_selection_state(
    session: Session,
    topics: list[Topic],
) -> tuple[dict[int, str], set[str]]:
    topic_ids = [topic.id for topic in topics]
    family_by_topic = (
        {
            topic_id: family_key
            for topic_id, family_key in session.execute(
                select(
                    ResearchCohortTopic.topic_id,
                    ResearchCohortTopic.topic_family_key,
                ).where(ResearchCohortTopic.topic_id.in_(topic_ids))
            )
        }
        if topic_ids
        else {}
    )
    published_families = set(
        session.scalars(
            select(ResearchCohortTopic.topic_family_key)
            .join(
                TopicPublication,
                TopicPublication.topic_id == ResearchCohortTopic.topic_id,
            )
            .join(FeedRelease, FeedRelease.id == TopicPublication.release_id)
            .where(FeedRelease.status == "ready")
            .distinct()
        )
    )
    return family_by_topic, published_families


def _collapse_topic_families(
    session: Session,
    topics: list[Topic],
    family_by_topic: dict[int, str],
) -> list[Topic]:
    counts = _topic_comment_counts(session, [topic.id for topic in topics])
    strongest: dict[str, Topic] = {}
    for topic in topics:
        family_key = family_by_topic.get(topic.id, f"unmapped-topic-{topic.id}")
        current = strongest.get(family_key)
        quality = (
            topic.publisher_count,
            topic.article_count,
            counts.get(topic.id, 0),
            topic.issue_score,
            topic.id,
        )
        current_quality = (
            (
                current.publisher_count,
                current.article_count,
                counts.get(current.id, 0),
                current.issue_score,
                current.id,
            )
            if current is not None
            else None
        )
        if current_quality is None or quality > current_quality:
            strongest[family_key] = topic
    return sorted(strongest.values(), key=lambda topic: topic.issue_score, reverse=True)


def _article_framing_rows(session: Session, bundle: TopicOpinionBundle) -> list[dict]:
    if not bundle.article_framing_ids:
        return []
    records = {
        record.id: record
        for record in session.scalars(
            select(ArticleFramingRecord).where(
                ArticleFramingRecord.id.in_(bundle.article_framing_ids)
            )
        )
    }
    article_ids = {record.article_id for record in records.values()}
    articles = (
        {
            article.id: article
            for article in session.scalars(select(Article).where(Article.id.in_(article_ids)))
        }
        if article_ids
        else {}
    )
    rows = []
    for framing_id in bundle.article_framing_ids:
        record = records.get(framing_id)
        if record is None:
            continue
        article = articles.get(record.article_id)
        rows.append(
            {
                "framing_id": record.id,
                "article_id": record.article_id,
                "publisher": article.publisher if article else "",
                "title": article.title if article else "",
                "url": article.url if article else "",
                "analysis": json.loads(record.result_json),
                "created_at": record.created_at.isoformat(),
            }
        )
    return rows


def _create_artifact(
    session: Session,
    *,
    topic_id: int,
    input_hash: str,
    record: TopicOpinionRecord,
    bundle: TopicOpinionBundle,
) -> TopicAnalysisArtifact:
    existing = session.scalar(
        select(TopicAnalysisArtifact).where(TopicAnalysisArtifact.input_hash == input_hash)
    )
    if existing is not None:
        return existing
    artifact = TopicAnalysisArtifact(
        topic_id=topic_id,
        opinion_record_id=record.id,
        input_hash=input_hash,
        status=record.status,
        bundle_json=bundle.model_dump_json(),
        article_framings_json=json.dumps(
            _article_framing_rows(session, bundle), ensure_ascii=False
        ),
    )
    session.add(artifact)
    session.flush()
    return artifact


def _publish_artifact(
    session: Session,
    *,
    release_id: int,
    topic_id: int,
    artifact_id: int,
) -> None:
    publication = session.scalar(
        select(TopicPublication).where(
            TopicPublication.release_id == release_id,
            TopicPublication.topic_id == topic_id,
        )
    )
    if publication is None:
        publication = TopicPublication(
            release_id=release_id,
            topic_id=topic_id,
            artifact_id=artifact_id,
        )
    else:
        if publication.artifact_id == artifact_id:
            return
        previous = session.get(TopicAnalysisArtifact, publication.artifact_id)
        publication.artifact_id = artifact_id
        if previous is None or previous.status != 'article_ready':
            publication.published_at = utcnow()
    session.add(publication)


def backfill_publications(factory: sessionmaker[Session], settings: Settings) -> dict[str, int]:
    """Turn legacy completed opinion rows into immutable published artifacts."""
    created_artifacts = 0
    created_releases: set[int] = set()
    touched_releases: set[int] = set()
    with session_scope(factory) as session:
        records = list(
            session.scalars(
                select(TopicOpinionRecord)
                .where(
                    TopicOpinionRecord.model == settings.openai_synthesis_model,
                    TopicOpinionRecord.prompt_version == settings.opinion_prompt_version,
                )
                .order_by(
                    TopicOpinionRecord.topic_id,
                    desc(TopicOpinionRecord.created_at),
                )
            )
        )
        latest: dict[int, TopicOpinionRecord] = {}
        for record in records:
            latest.setdefault(record.topic_id, record)
        for topic_id, record in latest.items():
            if (
                session.scalar(
                    select(TopicPublication.id)
                    .where(TopicPublication.topic_id == topic_id)
                    .limit(1)
                )
                is not None
            ):
                continue
            topic = session.get(Topic, topic_id)
            if topic is None:
                continue
            if not meets_comment_threshold(
                session,
                topic_id,
                settings.publication_comment_minimum(topic.category),
            ):
                continue
            bundle = TopicOpinionBundle.model_validate_json(record.result_json)
            if settings.require_both_perspectives and not has_both_perspectives(bundle):
                continue
            input_hash = pipeline_input_hash(
                settings,
                topic_id,
                record.article_set_hash,
                record.comment_set_hash,
            )
            artifact = session.scalar(
                select(TopicAnalysisArtifact).where(TopicAnalysisArtifact.input_hash == input_hash)
            )
            if artifact is not None:
                # A detached artifact means this Topic was already processed and
                # may have been intentionally unpublished by family deduplication.
                # Recreating its legacy publication would resurrect duplicates.
                continue
            artifact = _create_artifact(
                session,
                topic_id=topic_id,
                input_hash=input_hash,
                record=record,
                bundle=bundle,
            )
            created_artifacts += 1
            legacy_release_hash = _sha256(f"legacy:{topic.snapshot_at.isoformat()}")
            release = session.scalar(
                select(FeedRelease).where(FeedRelease.release_hash == legacy_release_hash)
            )
            if release is None:
                release = FeedRelease(
                    snapshot_at=topic.snapshot_at,
                    release_hash=legacy_release_hash,
                    status="building",
                )
                session.add(release)
                session.flush()
                created_releases.add(release.id)
            touched_releases.add(release.id)
            _publish_artifact(
                session,
                release_id=release.id,
                topic_id=topic_id,
                artifact_id=artifact.id,
            )

        for release_id in touched_releases:
            release = session.get(FeedRelease, release_id)
            ready_count = (
                session.scalar(
                    select(func.count())
                    .select_from(TopicPublication)
                    .where(TopicPublication.release_id == release_id)
                )
                or 0
            )
            expected_count = ready_count
            release.expected_count = expected_count
            release.ready_count = ready_count
            if ready_count > 0:
                release.status = "ready"
                release.published_at = release.published_at or utcnow()
            else:
                release.status = "empty"
                release.published_at = None
    return {
        "artifacts": created_artifacts,
        "releases": len(created_releases),
    }


def _insert_job_if_absent(session: Session, values: dict) -> None:
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        statement = (
            postgresql_insert(AnalysisJob)
            .values(**values)
            .on_conflict_do_nothing(index_elements=["topic_id", "input_hash"])
        )
        session.execute(statement)
    elif dialect == "sqlite":
        statement = (
            sqlite_insert(AnalysisJob)
            .values(**values)
            .on_conflict_do_nothing(index_elements=["topic_id", "input_hash"])
        )
        session.execute(statement)
    else:
        if (
            session.scalar(
                select(AnalysisJob.id).where(
                    AnalysisJob.topic_id == values["topic_id"],
                    AnalysisJob.input_hash == values["input_hash"],
                )
            )
            is None
        ):
            session.add(AnalysisJob(**values))


def enqueue_latest_release(
    factory: sessionmaker[Session],
    settings: Settings,
    *,
    force: bool = False,
    limit: int | None = None,
    topic_ids: list[int] | None = None,
    allow_family_updates: bool = False,
) -> tuple[int, int, dict]:
    if topic_ids is None:
        backfill_publications(factory, settings)
    with session_scope(factory) as session:
        latest_query = select(func.max(Topic.snapshot_at))
        if topic_ids is not None:
            latest_query = latest_query.where(Topic.id.in_(topic_ids))
        latest_snapshot = session.scalar(latest_query)
        if latest_snapshot is None:
            raise NoPublishableTopics("분석할 Topic이 없습니다. discover를 먼저 실행하세요.")
        statement = (
            select(Topic)
            .where(Topic.snapshot_at == latest_snapshot)
            .order_by(desc(Topic.issue_score))
        )
        if topic_ids is not None:
            statement = statement.where(Topic.id.in_(topic_ids))
        all_topics = list(session.scalars(statement))
        if not all_topics:
            raise NoPublishableTopics("최신 snapshot에 분석할 Topic이 없습니다.")
        family_by_topic, published_families = _family_selection_state(session, all_topics)
        eligible_topics: list[Topic] = []
        from .analysis_admission import admission_reason, category_cap
        for topic in all_topics:
            reason = admission_reason(session, settings, topic)
            if reason:
                if settings.decision_ledger_enabled:
                    record_decision(session, settings, entity_type='topic',
                        entity_key=decision_entity_key('topic', topic.id), topic_id=topic.id,
                        family_key=family_by_topic.get(topic.id), stage='eligibility',
                        reason_code='insufficient_related_articles', title=topic.label,
                        input_hash=decision_input_hash(topic.id, reason), reason_detail=reason,
                        terminal=False, blocks_collection=False, blocks_analysis=True,
                        retry_after=utcnow() + timedelta(minutes=60))
                continue
            comment_count = max_article_comment_count(session, topic.id)
            minimum = settings.publication_comment_minimum(topic.category)
            if minimum <= 0 or (
                comment_count >= minimum
            ):
                eligible_topics.append(topic)
                continue
            if settings.decision_ledger_enabled:
                record_decision(
                    session,
                    settings,
                    entity_type="topic",
                    entity_key=decision_entity_key("topic", topic.id),
                    topic_id=topic.id,
                    family_key=family_by_topic.get(topic.id),
                    stage="eligibility",
                    reason_code="insufficient_comments",
                    title=topic.label,
                    input_hash=decision_input_hash(
                        topic.id, comment_count, minimum
                    ),
                    reason_detail=(
                        f"기사별 최대 댓글 {comment_count}개로 게시 최소 "
                        f"{minimum}개 미달"
                    ),
                )
        from .fresh_selection import filter_topics
        eligible_topics, fresh_duplicates = filter_topics(session, settings, eligible_topics)
        unique_family_topics = _collapse_topic_families(
            session,
            eligible_topics,
            family_by_topic,
        )
        unpublished_topics: list[Topic] = []
        published_family_topics = 0
        ledger_rejected_topics: list[int] = []
        for topic in unique_family_topics:
            family_key = family_by_topic.get(topic.id)
            entity_key = decision_entity_key("topic", topic.id)
            family_is_duplicate = family_key in published_families
            if family_is_duplicate and allow_family_updates:
                previous = session.scalar(select(TopicAnalysisArtifact)
                    .join(TopicPublication, TopicPublication.artifact_id == TopicAnalysisArtifact.id)
                    .join(ResearchCohortTopic, ResearchCohortTopic.topic_id == TopicPublication.topic_id)
                    .join(FeedRelease, FeedRelease.id == TopicPublication.release_id)
                    .where(ResearchCohortTopic.topic_family_key == family_key, FeedRelease.status == "ready")
                    .order_by(TopicPublication.published_at.desc(), TopicPublication.id.desc()).limit(1))
                prior_record = session.get(TopicOpinionRecord, previous.opinion_record_id) if previous else None
                state = topic_input_state(session, settings, topic.id)
                family_is_duplicate = bool(prior_record
                    and prior_record.article_set_hash == state.article_set_hash
                    and (topic.category not in ONGOING_ISSUE_CATEGORIES
                         or prior_record.comment_set_hash == state.comment_set_hash))
            if not force and family_is_duplicate:
                published_family_topics += 1
                if settings.decision_ledger_enabled:
                    record_decision(
                        session,
                        settings,
                        entity_type="topic",
                        entity_key=entity_key,
                        topic_id=topic.id,
                        family_key=family_key,
                        stage="pre_analysis",
                        reason_code="duplicate_published_family",
                        title=topic.label,
                        input_hash=decision_input_hash(topic.id, family_key, "published"),
                        reason_detail=("기존 게시와 기사·분석 댓글 입력이 같습니다."
                            if allow_family_updates and topic.category in ONGOING_ISSUE_CATEGORIES
                            else "이미 READY로 게시된 issue family입니다."),
                    )
                continue
            blocking = (
                None
                if force
                else find_blocking_decision(
                    session,
                    settings,
                    title=topic.label,
                    gate="analysis",
                    family_key=family_key,
                    exclude_entity_key=entity_key,
                    stages={"eligibility", "pre_analysis", "post_analysis", "selection"},
                    ignore_reason_codes=({"duplicate_published_family"} if allow_family_updates else set()) | (
                        {"insufficient_comments", "insufficient_raw_comments", "insufficient_relevant_comments",
                                         "missing_perspectives", "one_sided"} if not settings.require_both_perspectives
                                        else {"insufficient_comments", "insufficient_raw_comments", "insufficient_relevant_comments"}),
                )
            )
            if blocking is not None:
                ledger_rejected_topics.append(topic.id)
                record_decision(
                    session,
                    settings,
                    entity_type="topic",
                    entity_key=entity_key,
                    topic_id=topic.id,
                    family_key=family_key,
                    stage="pre_analysis",
                    reason_code="similar_rejected_issue",
                    title=topic.label,
                    input_hash=decision_input_hash(topic.id, blocking.decision.id, family_key),
                    reason_detail=(
                        f"활성 decision_id={blocking.decision.id}와 유사해 GPT 분석을 생략했습니다."
                    ),
                    matched=blocking,
                    retry_after=blocking.decision.retry_after,
                    terminal=blocking.decision.terminal,
                    blocks_collection=False,
                    blocks_analysis=True,
                )
                continue
            unpublished_topics.append(topic)
        category_counts: dict[str, int] = {}
        publishable_topics: list[Topic] = []
        for topic in unpublished_topics:
            count = category_counts.get(topic.category, 0)
            if count >= category_cap(settings, topic.category):
                if settings.decision_ledger_enabled:
                    record_decision(
                        session,
                        settings,
                        entity_type="topic",
                        entity_key=decision_entity_key("topic", topic.id),
                        topic_id=topic.id,
                        family_key=family_by_topic.get(topic.id),
                        stage="selection",
                        reason_code="category_cap",
                        title=topic.label,
                        input_hash=decision_input_hash(
                            topic.id, settings.published_topics_per_category, latest_snapshot
                        ),
                        reason_detail="카테고리별 게시 상한으로 이번 실행에서 보류했습니다.",
                    )
                continue
            publishable_topics.append(topic)
            category_counts[topic.category] = count + 1
        topics = publishable_topics
        from .operations_policy import admit
        topics = admit(session, settings, topics)
        before_limit_count = len(topics)
        if limit is not None:
            selected_limit = max(1, limit)
            deferred_by_limit = topics[selected_limit:]
            topics = topics[:selected_limit]
            if settings.decision_ledger_enabled:
                for topic in deferred_by_limit:
                    record_decision(
                        session,
                        settings,
                        entity_type="topic",
                        entity_key=decision_entity_key("topic", topic.id),
                        topic_id=topic.id,
                        family_key=family_by_topic.get(topic.id),
                        stage="selection",
                        reason_code="run_limit",
                        title=topic.label,
                        input_hash=decision_input_hash(topic.id, limit, latest_snapshot),
                        reason_detail="이번 실행의 --limit 상한으로 보류했습니다.",
                    )
        total_by_category = Counter(topic.category for topic in all_topics)
        eligible_by_category = Counter(topic.category for topic in eligible_topics)
        selected_by_category = Counter(topic.category for topic in topics)
        selection = {
            "latest_snapshot_topics": len(all_topics),
            "comment_eligible_topics": len(eligible_topics),
            "comment_rejected_topics": len(all_topics) - len(eligible_topics),
            "unique_candidate_families": len(unique_family_topics),
            "same_snapshot_family_duplicates": len(eligible_topics) - len(unique_family_topics),
            "already_published_family_topics": published_family_topics,
            "decision_ledger_rejected_topics": len(ledger_rejected_topics),
            "min_comments_per_article": settings.min_comments_per_article,
            "per_category_cap": settings.published_topics_per_category,
            "after_category_cap_topics": before_limit_count,
            "category_cap_rejected_topics": len(unpublished_topics) - before_limit_count,
            "limit": limit,
            "limit_rejected_topics": before_limit_count - len(topics),
            "selected_topics": len(topics),
            "unchanged_article_evidence_skipped": fresh_duplicates,
            "by_category": {
                category: {
                    "discovered": total_by_category[category],
                    "comment_eligible": eligible_by_category[category],
                    "selected": selected_by_category[category],
                }
                for category in sorted(total_by_category)
            },
        }
        if not topics:
            if unique_family_topics and (published_family_topics or ledger_rejected_topics):
                raise NoPublishableTopics(
                    "최신 snapshot의 댓글 기준 충족 이슈가 모두 기존 게시 family 또는 "
                    "활성 Decision Ledger 판정과 일치해 GPT 분석을 생략했습니다.",
                    selection,
                )
            raise NoPublishableTopics(
                f"최신 snapshot {len(all_topics)}개 중 기사 하나에 수집 댓글 "
                f"{settings.min_comments_per_article}개 이상인 이슈가 0개입니다.",
                selection,
            )
        from . import frozen_inputs
        frozen = {}
        if frozen_inputs.enabled(settings):
            frozen_inputs.prune(settings)
            frozen = {topic.id: frozen_inputs.current(session, settings, topic.id) for topic in topics}
        states = [(frozen_inputs.state(settings, frozen[topic.id]) if frozen else
                   topic_input_state(session, settings, topic.id)) for topic in topics]
        release_hash = _sha256("|".join(state.input_hash for state in states))
        release = session.scalar(
            select(FeedRelease).where(FeedRelease.release_hash == release_hash)
        )
        from .fresh_policy import read as fresh_state
        transition = fresh_state(settings)
        if release is not None and transition and release.id <= transition.get('release_watermark', -1):
            selection['historical_release_preserved'] = release.id
            raise NoPublishableTopics('과거 릴리스와 동일한 입력입니다. 기존 게시와 실행 이력을 보존합니다.', selection)
        if release is None:
            release = FeedRelease(
                snapshot_at=latest_snapshot,
                release_hash=release_hash,
            )
            session.add(release)
            session.flush()
        release.expected_count = len(topics)

        ready_count = 0
        for topic, state in zip(topics, states, strict=True):
            artifact = session.scalar(
                select(TopicAnalysisArtifact).where(
                    TopicAnalysisArtifact.input_hash == state.input_hash
                )
            )
            if artifact is not None and not force:
                bundle = TopicOpinionBundle.model_validate_json(artifact.bundle_json)
                if not settings.require_both_perspectives or has_both_perspectives(bundle):
                    _publish_artifact(
                        session,
                        release_id=release.id,
                        topic_id=topic.id,
                        artifact_id=artifact.id,
                    )
                    ready_count += 1
                    continue

            values = {
                "release_id": release.id,
                "topic_id": topic.id,
                "input_hash": state.input_hash,
                "article_set_hash": state.article_set_hash,
                "comment_set_hash": state.comment_set_hash,
                "status": "queued",
                "force_recompute": force,
            }
            _insert_job_if_absent(session, values)
            job = session.scalar(
                select(AnalysisJob).where(
                    AnalysisJob.topic_id == topic.id,
                    AnalysisJob.input_hash == state.input_hash,
                )
            )
            if job is not None:
                from .fresh_policy import read as fresh_state
                transition = fresh_state(settings)
                if transition and job.release_id in transition.get('retired_releases', []) and job.release_id != release.id:
                    selection.setdefault('historical_claim_preserved', []).append(job.id)
                    continue
                if frozen and job.status not in {'ready', 'excluded'}:
                    frozen_inputs.save(settings, job.input_hash, frozen[topic.id])
                job.release_id = release.id
                stale_before = utcnow() - timedelta(minutes=settings.analysis_job_timeout_minutes)
                started_at = job.started_at
                if started_at is not None and started_at.tzinfo is None:
                    started_at = started_at.replace(tzinfo=UTC)
                stale_running = (
                    job.status == "running" and started_at is not None and started_at < stale_before
                )
                if force or job.status == "failed" or stale_running:
                    job.status = "queued"
                    job.force_recompute = force or job.force_recompute
                    job.error = None
                    job.worker_id = None
        release.ready_count = ready_count
        release.status = "building"
        release.published_at = None
        session.flush()
        job_status_counts = Counter(
            session.scalars(select(AnalysisJob.status).where(AnalysisJob.release_id == release.id))
        )
        selection["reused_artifacts"] = ready_count
        selection["job_status_counts"] = dict(job_status_counts)
        selection["queued_jobs"] = job_status_counts["queued"]
        release_id = release.id
    finalize_release(factory, release_id)
    return release_id, len(topics), selection


def claim_next_job(
    factory: sessionmaker[Session], release_id: int, worker_id: str, *, job_id: int | None = None, blocked_topic_ids=()
) -> JobClaim | None:
    with session_scope(factory) as session:
        statement = (
            select(AnalysisJob.id)
            .where(
                AnalysisJob.release_id == release_id,
                AnalysisJob.status == "queued",
            )
            .order_by(AnalysisJob.attempts, AnalysisJob.id)
            .limit(1)
        )
        if blocked_topic_ids:
            statement = statement.where(AnalysisJob.topic_id.not_in(blocked_topic_ids))
        if job_id is not None:
            statement = statement.where(AnalysisJob.id == job_id)
        if session.get_bind().dialect.name == "postgresql":
            statement = statement.with_for_update(skip_locked=True)
        job_id = session.scalar(statement)
        if job_id is None:
            return None
        now = datetime.now(UTC)
        result = session.execute(
            update(AnalysisJob)
            .where(AnalysisJob.id == job_id, AnalysisJob.status == "queued")
            .values(
                status="running",
                worker_id=worker_id,
                started_at=now,
                finished_at=None,
                attempts=AnalysisJob.attempts + 1,
            )
        )
        if result.rowcount != 1:
            return None
        job = session.get(AnalysisJob, job_id)
        return JobClaim(
            id=job.id,
            release_id=job.release_id,
            topic_id=job.topic_id,
            input_hash=job.input_hash,
            article_set_hash=job.article_set_hash,
            comment_set_hash=job.comment_set_hash,
            force_recompute=job.force_recompute,
        )


def _finish_job(
    factory: sessionmaker[Session],
    settings: Settings,
    claim: JobClaim,
    worker_id: str,
    bundle: TopicOpinionBundle,
    *,
    opinion_record_id: int | None = None,
) -> int | None:
    with session_scope(factory) as session:
        if worker_id.startswith("agent:"):
            from .models import ManagerCycle
            cycle_id = int(worker_id.split(":")[1])
            manager = session.scalar(select(ManagerCycle).where(ManagerCycle.id == cycle_id).with_for_update())
            if manager is None or manager.status != "running":
                raise RuntimeError("Manager가 종료한 구간의 늦은 분석 결과는 게시할 수 없습니다.")
        reason = publication_exclusion_reason(bundle, settings)
        if reason:
            result = session.execute(
                update(AnalysisJob)
                .where(
                    AnalysisJob.id == claim.id,
                    AnalysisJob.status == "running",
                    AnalysisJob.worker_id == worker_id,
                )
                .values(
                    status="excluded",
                    artifact_id=None,
                    error=reason,
                    finished_at=utcnow(),
                )
            )
            if result.rowcount != 1:
                raise RuntimeError(f"job_id={claim.id}의 소유권이 변경됐습니다.")
            if settings.decision_ledger_enabled:
                topic = session.get(Topic, claim.topic_id)
                cohort = session.scalar(
                    select(ResearchCohortTopic).where(
                        ResearchCohortTopic.topic_id == claim.topic_id
                    )
                )
                if topic is not None:
                    record_decision(
                        session,
                        settings,
                        entity_type="topic",
                        entity_key=decision_entity_key("topic", topic.id),
                        topic_id=topic.id,
                        family_key=cohort.topic_family_key if cohort else None,
                        stage="post_analysis",
                        reason_code="missing_perspectives" if reason.startswith("게시 제외: 근거 있는")
                                    else "not_newsworthy" if not bundle.framing.issue_assessment.newsworthy
                                    else "insufficient_evidence",
                        title=topic.label,
                        input_hash=claim.input_hash,
                        reason_detail=reason,
                    )
            return None
        record = (
            session.get(TopicOpinionRecord, opinion_record_id)
            if opinion_record_id is not None
            else None
        )
        if record is None:
            raise RuntimeError("분석 완료 레코드 ID가 게시 단계에 전달되지 않았습니다.")
        if record.topic_id != claim.topic_id:
            raise RuntimeError(
                f"분석 레코드 topic_id={record.topic_id}가 job topic_id={claim.topic_id}와 다릅니다."
            )
        if (
            record.article_set_hash != claim.article_set_hash
            or record.comment_set_hash != claim.comment_set_hash
        ):
            raise RuntimeError(
                "분석 중 기사 또는 댓글 입력이 변경됐습니다. "
                "현재 입력으로 pipeline을 다시 실행하세요."
            )
        if (
            record.model != settings.openai_synthesis_model
            or record.prompt_version != settings.opinion_prompt_version
        ):
            raise RuntimeError("분석 레코드의 모델 또는 프롬프트 버전이 현재 설정과 다릅니다.")
        artifact = _create_artifact(
            session,
            topic_id=claim.topic_id,
            input_hash=claim.input_hash,
            record=record,
            bundle=bundle,
        )
        _publish_artifact(
            session,
            release_id=claim.release_id,
            topic_id=claim.topic_id,
            artifact_id=artifact.id,
        )
        result = session.execute(
            update(AnalysisJob)
            .where(
                AnalysisJob.id == claim.id,
                AnalysisJob.status == "running",
                AnalysisJob.worker_id == worker_id,
            )
            .values(
                status="ready",
                artifact_id=artifact.id,
                error=None,
                finished_at=utcnow(),
            )
        )
        if result.rowcount != 1:
            raise RuntimeError(f"job_id={claim.id}의 소유권이 변경됐습니다.")
        # Commit visibility with the immutable artifact. A killed worker between
        # this transaction and release finalization must not hide completed work.
        release = session.get(FeedRelease, claim.release_id)
        session.flush()
        release.ready_count = session.scalar(select(func.count()).select_from(TopicPublication)
            .where(TopicPublication.release_id == claim.release_id)) or 0
        release.status = "ready"
        release.published_at = release.published_at or utcnow()
        return artifact.id


def _fail_job(
    factory: sessionmaker[Session],
    settings: Settings,
    claim: JobClaim,
    worker_id: str,
    error: str,
) -> None:
    with session_scope(factory) as session:
        session.execute(
            update(AnalysisJob)
            .where(
                AnalysisJob.id == claim.id,
                AnalysisJob.status == "running",
                AnalysisJob.worker_id == worker_id,
            )
            .values(status="failed", error=error, finished_at=utcnow())
        )
        if settings.decision_ledger_enabled:
            topic = session.get(Topic, claim.topic_id)
            cohort = session.scalar(
                select(ResearchCohortTopic).where(ResearchCohortTopic.topic_id == claim.topic_id)
            )
            if topic is not None:
                record_decision(
                    session,
                    settings,
                    entity_type="topic",
                    entity_key=decision_entity_key("topic", topic.id),
                    topic_id=topic.id,
                    family_key=cohort.topic_family_key if cohort else None,
                    stage="post_analysis",
                    reason_code="analysis_failed",
                    title=topic.label,
                    input_hash=claim.input_hash,
                    reason_detail=error,
                )


def finalize_release(factory: sessionmaker[Session], release_id: int) -> bool:
    with session_scope(factory) as session:
        release = session.get(FeedRelease, release_id)
        if release is None:
            return False
        ready_count = (
            session.scalar(
                select(func.count())
                .select_from(TopicPublication)
                .where(TopicPublication.release_id == release_id)
            )
            or 0
        )
        release.ready_count = ready_count
        blocking_count = (
            session.scalar(
                select(func.count())
                .select_from(AnalysisJob)
                .where(
                    AnalysisJob.release_id == release_id,
                    AnalysisJob.status.in_({"queued", "running", "waiting_batch", "failed"}),
                )
            )
            or 0
        )
        if ready_count > 0:
            # Valid immutable artifacts can be public independently of other
            # queued/failed jobs. Their first publish time survives retries.
            release.status = "ready"
            release.published_at = release.published_at or utcnow()
            return True
        if blocking_count:
            release.status = "building"
            release.published_at = None
            return False
        release.status = "empty"
        release.published_at = None
        return False


def run_release_jobs(
    factory: sessionmaker[Session],
    settings: Settings,
    release_id: int,
    *,
    worker_id: str | None = None,
    progress: ProgressCallback | None = None,
    generate_overviews: bool = True,
    deadline: float | None = None,
    job_id: int | None = None,
    cached_only: bool = False,
) -> dict:
    from .rights import require_live_data

    require_live_data(settings)
    if not settings.openai_api_key:
        raise ValueError("OPENAI_API_KEY가 필요합니다.")
    worker_id = worker_id or f"{socket.gethostname()}:{id(factory)}"
    with session_scope(factory) as session:
        queued_count = (
            session.scalar(
                select(func.count())
                .select_from(AnalysisJob)
                .where(
                    AnalysisJob.release_id == release_id,
                    AnalysisJob.status == "queued",
                    *([AnalysisJob.id == job_id] if job_id is not None else []),
                )
            )
            or 0
        )
    emit(
        progress,
        "analysis_queue",
        release_id=release_id,
        queued_count=queued_count,
    )
    context = {"index": 0, "total": queued_count}

    def workflow_progress(event: dict) -> None:
        if progress is not None:
            progress({**event, **context})

    workflow = OpinionAnalysisWorkflow(
        settings,
        factory,
        OpenAIResponsesGPT(settings.openai_api_key, settings=settings, deadline=deadline),
        progress=workflow_progress,
        publishing_mode=True,
    )
    ready: list[int] = []
    excluded: list[int] = []
    excluded_reasons: dict[int, str] = {}
    errors: dict[int, str] = {}
    error_details: dict[int, dict] = {}
    durations: list[float] = []
    completed_count = 0
    stopped_by_credit = False
    from .dispatch_policy import DispatchPolicy
    dispatch_policy = DispatchPolicy(settings, factory=factory)
    from .completion_policy import enabled as completion_enabled
    completion_state = dispatch_policy.state
    if completion_enabled(settings) and completion_state is None:
        from .llm_state import RouterState
        completion_state = RouterState(settings)
    while True:
        dispatch = dispatch_policy.decision({'release_id': release_id})
        cache_only = (cached_only or (completion_enabled(settings) and not dispatch['allowed']
                      and dispatch['reason'] == 'cycle_grace_expired'))
        if cached_only and not dispatch['allowed'] and dispatch['reason'] not in {
                'cycle_grace_expired', 'operations_issue_call_budget', 'fresh_canary_expired'}:
            break
        if not dispatch['allowed'] and not cache_only:
            emit(progress, 'analysis_deferred', release_id=release_id,
                 message='회차 grace 종료: 새 분석 호출을 보류하고 완료 결과와 대기 작업을 보존합니다.')
            break
        if not cache_only and dispatch.get('until') is not None:
            cycle_deadline = time.monotonic() + max(0, dispatch['until'] - time.time())
            deadline = min(deadline, cycle_deadline) if deadline is not None else cycle_deadline
            workflow.gpt.deadline = deadline
        if deadline is not None and time.monotonic() >= deadline:
            if settings.llm_routing_mode == 'free_first_batch':
                from .free_budget import wake_release
                wake_release(settings, release_id)
            emit(progress, "analysis_deferred", release_id=release_id,
                 message="전체 회차 시간 예산 종료: 완료 분석은 게시하고 미착수 작업은 queued로 보존합니다.")
            break
        blocked = dispatch_policy.blocked_topics(release_id)
        if cache_only:
            held = dispatch_policy._index().get('held_topics', {})
            blocked = [int(tid) for tid in held]
        if completion_enabled(settings):
            from .completion_policy import focus_job
            with session_scope(factory) as session:
                focus = focus_job(list(session.scalars(select(AnalysisJob).where(
                    AnalysisJob.release_id == release_id,
                    *([AnalysisJob.id == job_id] if job_id is not None else [])))), state=completion_state)
                focus_id = focus.id if focus and focus.status == 'queued' else None
            if focus_id is None:
                break
            claim = claim_next_job(factory, release_id, worker_id, job_id=focus_id, blocked_topic_ids=blocked)
        else:
            claim = None
        claim = claim if completion_enabled(settings) else claim_next_job(
            factory, release_id, worker_id, job_id=job_id, blocked_topic_ids=blocked)
        if claim is None:
            break
        context["index"] = completed_count + 1
        started = time.monotonic()
        emit(
            progress,
            "topic_start",
            topic_id=claim.topic_id,
            index=context["index"],
            total=queued_count,
        )
        status = "failed"
        reason: str | None = None
        try:
            from .analysis_admission import admission_reason
            with session_scope(factory) as session:
                topic = session.get(Topic, claim.topic_id)
                held_reason = admission_reason(session, settings, topic) if topic else None
            if held_reason:
                with session_scope(factory) as session:
                    session.execute(update(AnalysisJob).where(AnalysisJob.id == claim.id,
                        AnalysisJob.status == 'running', AnalysisJob.worker_id == worker_id).values(
                            status='queued', worker_id=None, started_at=None, finished_at=None,
                            error='admission_hold:' + held_reason))
                emit(progress, 'analysis_deferred', release_id=release_id, message=held_reason)
                break
            from . import frozen_inputs
            with session_scope(factory) as session:
                frozen = frozen_inputs.registered(session, settings, claim)
                current_input = (frozen_inputs.state(settings, frozen) if frozen is not None else
                                 topic_input_state(session, settings, claim.topic_id))
            if current_input.input_hash != claim.input_hash:
                raise InputChangedError(claim, current_input)
            from .completion_policy import cached_replay
            from .llm_state import request_context
            with frozen_inputs.use(frozen), cached_replay(cache_only), request_context(**dispatch_policy.context({'release_id': claim.release_id}),
                                 job_id=claim.id, input_hash=claim.input_hash):
                from .article_checkpoint import publish as publish_checkpoint
                workflow.article_checkpoint = lambda bundle, claim=claim: publish_checkpoint(
                    factory, settings, claim, worker_id, bundle)
                analysis = workflow.analyze_topic_with_record(
                    claim.topic_id,
                    force=claim.force_recompute,
                )
            artifact_id = _finish_job(
                factory,
                settings,
                claim,
                worker_id,
                analysis.bundle,
                opinion_record_id=analysis.record_id,
            )
            if artifact_id is None:
                excluded.append(claim.topic_id)
                status = "excluded"
                reason = publication_exclusion_reason(analysis.bundle, settings)
                excluded_reasons[claim.topic_id] = reason
            else:
                ready.append(claim.topic_id)
                status = "ready"
                from .feed_cache import refresh_feed_cache
                try:
                    refresh_feed_cache(factory, settings)
                except Exception as exc:  # noqa: BLE001 - immutable publication already committed
                    emit(progress, "cache_refresh_failed", topic_id=claim.topic_id,
                         message=f"게시 완료·즉시 캐시 갱신 실패: {type(exc).__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001 - persist failure for later retry
            from .llm_state import BatchPending, FreeBudgetDeferred
            if isinstance(exc, FreeBudgetDeferred):
                from .free_budget import wake_release
                wake_release(settings, release_id)
                with session_scope(factory) as session:
                    session.execute(update(AnalysisJob).where(
                        AnalysisJob.id == claim.id, AnalysisJob.status == "running",
                        AnalysisJob.worker_id == worker_id).values(
                            status="queued",
                            error="cached_response_missing:" + exc.key if cached_only else None,
                            worker_id=None, started_at=None, finished_at=None))
                status = "queued"
                reason = ("저장 응답 없음: 새 모델 호출 없이 보류했습니다." if cached_only else
                          "무료 모델 시도 시간 부족: 다음 처리에서 이어갑니다. Batch 제출 없음.")
            elif isinstance(exc, BatchPending):
                with session_scope(factory) as session:
                    session.execute(update(AnalysisJob).where(
                        AnalysisJob.id == claim.id, AnalysisJob.status == "running",
                        AnalysisJob.worker_id == worker_id).values(status="waiting_batch",
                            error="batch_pending:" + exc.key, worker_id=None, finished_at=None))
                status = "waiting_batch"
                from .completion_policy import pending_reason
                reason = pending_reason(settings, dispatch_policy.state, exc.key)
            else:
                error = f"{type(exc).__name__}: {exc}"
                _fail_job(factory, settings, claim, worker_id, error)
                errors[claim.topic_id] = error
                if getattr(exc, "diagnostics", None):
                    error_details[claim.topic_id] = exc.diagnostics
                reason = error
        duration = time.monotonic() - started
        if status not in {"waiting_batch", "queued"}:
            durations.append(duration)
        completed_count += 1
        # Remote Batch latency cannot be estimated from local analysis durations.
        eta_seconds = (sum(durations) / len(durations) * max(queued_count - completed_count, 0)
                       if durations and status not in {"waiting_batch", "queued"} else None)
        emit(
            progress,
            "topic_done",
            topic_id=claim.topic_id,
            index=completed_count,
            total=queued_count,
            status=status,
            reason=reason,
            duration_seconds=duration,
            eta_seconds=eta_seconds,
        )
        if status == "queued" or (completion_enabled(settings) and status == 'waiting_batch'):
            break
        from .credit_recovery import is_credit_failure
        if status == "failed" and is_credit_failure(reason):
            stopped_by_credit = True
            emit(progress, "analysis_deferred", release_id=release_id,
                 message="크레딧 부족: 남은 queued 작업을 보존하고 이번 릴리스 분석을 중단합니다.")
            break
    with stage_progress(progress, "릴리스 최종 상태 확인"):
        published = finalize_release(factory, release_id)
    with session_scope(factory) as session:
        job_status_counts = dict(Counter(session.scalars(
            select(AnalysisJob.status).where(AnalysisJob.release_id == release_id))))
    if published and generate_overviews and not stopped_by_credit:
        from .reader_briefing_service import generate_day_overviews

        with stage_progress(progress, "상단 통합 브리핑 작성"):
            overview = generate_day_overviews(
                factory, settings, workflow.gpt,
                datetime.now(ZoneInfo(settings.feed_timezone)).date(),
            )
            if overview["failed"]:
                emit(progress, "analysis_detail", topic_id=0,
                     message="통합 브리핑 작성 실패: 설명 문장으로 임시 표시합니다. "
                             "rewrite-briefings로 다시 작성할 수 있습니다.")
    if published:
        # Category Agents defer shared overviews to the Manager, but their
        # completed releases must become visible as soon as they are ready.
        from .feed_cache import refresh_feed_cache
        with stage_progress(progress, "게시 피드 캐시 갱신"):
            refresh_feed_cache(factory, settings)
    emit(
        progress,
        "release_done",
        release_id=release_id,
        published=published,
        ready_count=len(ready),
        excluded_count=len(excluded),
        error_count=len(errors),
    )
    return {
        "release_id": release_id,
        "queued_count": queued_count,
        "ready": ready,
        "excluded": excluded,
        "excluded_reasons": excluded_reasons,
        "errors": errors,
        "error_details": error_details,
        "job_status_counts": job_status_counts,
        "partial": published and any(job_status_counts.get(s, 0) for s in ("queued", "running", "waiting_batch", "failed")),
        "published": published,
        "stopped_by_credit": stopped_by_credit,
    }


def retry_failed_release_jobs(
    factory: sessionmaker[Session],
    settings: Settings,
    release_id: int,
    *,
    progress: ProgressCallback | None = None,
    refresh_inputs: bool = False,
) -> dict:
    """Retry failed jobs while preserving any already published work."""
    from .rights import require_live_data

    require_live_data(settings)
    if not settings.openai_api_key:
        raise ValueError("OPENAI_API_KEY가 필요합니다.")
    with session_scope(factory) as session:
        release = session.scalar(select(FeedRelease).where(FeedRelease.id == release_id).with_for_update())
        if release is None:
            raise ValueError(f"release_id={release_id}를 찾을 수 없습니다.")
        if release.status not in {"building", "ready"}:
            raise ValueError(
                f"release_id={release_id}는 {release.status} 상태여서 재시도할 수 없습니다."
            )
        if release.status == "ready" and not session.scalar(select(AnalysisJob.id).where(
                AnalysisJob.release_id == release_id, AnalysisJob.status == "failed").limit(1)):
            raise ValueError(f"release_id={release_id}에 재시도할 failed 작업이 없습니다.")
        refreshed = []
        if not refresh_inputs:
            stale = [job.topic_id for job in session.scalars(select(AnalysisJob).where(
                AnalysisJob.release_id == release_id, AnalysisJob.status == "failed"))
                if input_change_fields(job, topic_input_state(session, settings, job.topic_id))]
            if stale:
                shown = ",".join(map(str, stale[:10]))
                raise ValueError(f"failed {len(stale)}건의 기사·댓글 입력 또는 분석 설정이 변경됐습니다 "
                    f"(topic_id={shown}). inspect-feed {release_id} --brief --check-inputs로 확인한 뒤 "
                    f"retry-feed {release_id} --refresh-inputs를 실행하세요. 기존 READY는 보존합니다.")
        if refresh_inputs:
            jobs = list(session.scalars(select(AnalysisJob).where(
                AnalysisJob.release_id == release_id).with_for_update()))
            if any(job.status == "running" for job in jobs):
                raise ValueError("running 작업이 있어 입력을 갱신할 수 없습니다. 작업 종료 후 재시도하세요.")
            plans = []
            for job in jobs:
                if job.status != "failed":
                    continue
                topic = session.get(Topic, job.topic_id)
                if topic is None or not prioritized_topic_articles(session, job.topic_id, settings.analysis_max_articles):
                    raise ValueError(f"topic_id={job.topic_id}: 입력 기사가 없어 다시 수집해야 합니다.")
                if not meets_comment_threshold(session, job.topic_id,
                        settings.publication_comment_minimum(topic.category)):
                    raise ValueError(f"topic_id={job.topic_id}: 현재 댓글 하한을 충족하지 못해 입력 갱신을 중단합니다.")
                current = topic_input_state(session, settings, job.topic_id)
                conflict = session.scalar(select(AnalysisJob.id).where(
                    AnalysisJob.topic_id == job.topic_id, AnalysisJob.input_hash == current.input_hash,
                    AnalysisJob.id != job.id))
                if conflict is not None:
                    raise ValueError(f"topic_id={job.topic_id}: 동일 입력 작업 {conflict}가 이미 존재합니다. 중복 실행하지 않습니다.")
                plans.append((job, current))
            # Validate every candidate before changing any claim; READY is untouched.
            for job, current in plans:
                if job.input_hash != current.input_hash:
                    refreshed.append({"topic_id": job.topic_id, "previous_input_hash": job.input_hash,
                                      "input_hash": current.input_hash, "previous_error": job.error})
                    job.input_hash = current.input_hash
                    job.article_set_hash = current.article_set_hash
                    job.comment_set_hash = current.comment_set_hash
            session.flush()
        retried = session.execute(
            update(AnalysisJob)
            .where(AnalysisJob.release_id == release_id, AnalysisJob.status == "failed")
            .values(status="queued", worker_id=None, started_at=None, finished_at=None)
        ).rowcount
    if refreshed:
        from .runtime_logs import RuntimeLog
        RuntimeLog(settings, "manager").write("retry_input_refresh", release_id=release_id,
            topic_ids=[item["topic_id"] for item in refreshed], changes=refreshed,
            message="실패 작업의 현재 입력을 명시적으로 재검증·등록")
    result = run_release_jobs(factory, settings, release_id, progress=progress)
    result["retried_failed_jobs"] = retried
    result["refreshed_input_topic_ids"] = [item["topic_id"] for item in refreshed]
    return result


def resume_stalled_release_jobs(
    factory: sessionmaker[Session],
    settings: Settings,
    release_id: int,
    *,
    progress: ProgressCallback | None = None,
) -> dict:
    """Reclaim timed-out work in an existing release without repeating READY jobs."""
    from .rights import require_live_data

    require_live_data(settings)
    if not settings.openai_api_key:
        raise ValueError("OPENAI_API_KEY가 필요합니다.")
    cutoff = utcnow() - timedelta(minutes=settings.analysis_job_timeout_minutes)
    with session_scope(factory) as session:
        release = session.get(FeedRelease, release_id)
        if release is None:
            raise ValueError(f"release_id={release_id}를 찾을 수 없습니다.")
        if release.status not in {"building", "ready"}:
            raise ValueError(f"release_id={release_id}는 {release.status} 상태입니다.")
        fresh = session.scalar(
            select(func.count()).select_from(AnalysisJob).where(
                AnalysisJob.release_id == release_id,
                AnalysisJob.status == "running",
                AnalysisJob.started_at > cutoff,
            )
        ) or 0
        if fresh:
            raise ValueError(f"아직 제한 시간 내 running 작업 {fresh}건이 있습니다.")
        stale = session.execute(
            update(AnalysisJob)
            .where(
                AnalysisJob.release_id == release_id,
                AnalysisJob.status == "running",
                AnalysisJob.started_at.is_not(None),
                AnalysisJob.started_at <= cutoff,
            )
            .values(status="queued", worker_id=None, started_at=None, finished_at=None)
        ).rowcount
        blocked = session.scalar(
            select(func.count()).select_from(AnalysisJob).where(
                AnalysisJob.release_id == release_id,
                AnalysisJob.status.in_({"running", "failed"}),
            )
        ) or 0
        if blocked:
            raise ValueError(
                f"재개할 수 없는 running/failed 작업 {blocked}건이 있습니다. "
                "inspect-feed로 상태를 확인하세요. failed는 retry-feed 대상입니다."
            )
    result = run_release_jobs(factory, settings, release_id, progress=progress)
    result["reclaimed_stale_jobs"] = stale
    return result


def prepare_latest_release(
    factory: sessionmaker[Session],
    settings: Settings,
    *,
    force: bool = False,
    limit: int | None = None,
    worker_id: str | None = None,
    progress: ProgressCallback | None = None,
    research_cohort_registered: bool = False,
) -> dict:
    from .rights import require_live_data

    require_live_data(settings)
    from .article_bodies import hydrate_latest_articles
    with stage_progress(progress, "선택 기사 본문 보완"):
        body_inputs = hydrate_latest_articles(factory, settings, limit=limit)
    from .publication_dedup import dedupe_published_topics
    from .research_cohort import register_latest_topics

    if not research_cohort_registered:
        with stage_progress(progress, "연구 코호트 등록·family 정리"):
            register_latest_topics(factory, settings)
    with stage_progress(progress, "기존 게시물 중복 확인"):
        dedup_before = dedupe_published_topics(
            factory,
            settings,
            apply=settings.auto_dedupe_published_topics,
            research_families_current=research_cohort_registered,
        )
    with stage_progress(
        progress, "최신 이슈 후보 선별·작업 큐 생성", skip_exceptions=(NoPublishableTopics,)
    ):
        release_id, topic_count, selection = enqueue_latest_release(
            factory, settings, force=force, limit=limit
        )
    emit(progress, "release_selection", **selection)
    result = run_release_jobs(
        factory,
        settings,
        release_id,
        worker_id=worker_id,
        progress=progress,
    )
    result["topic_count"] = topic_count
    result["selection"] = selection
    result["article_body_inputs"] = body_inputs
    result["published_dedup_before"] = dedup_before
    with stage_progress(progress, "게시 후 중복 확인·정리"):
        result["published_dedup_after"] = dedupe_published_topics(
            factory,
            settings,
            apply=settings.auto_dedupe_published_topics,
            research_families_current=True,
        )
    with session_scope(factory) as session:
        release = session.get(FeedRelease, release_id)
        retained_topic_ids = list(
            session.scalars(
                select(TopicPublication.topic_id)
                .where(TopicPublication.release_id == release_id)
                .order_by(TopicPublication.id)
            )
        )
        result["published_before_dedup"] = result["published"]
        result["final_release_status"] = release.status if release else "missing"
        result["retained_topic_ids"] = retained_topic_ids
        result["published"] = result["final_release_status"] == "ready" and bool(
            retained_topic_ids
        )
    if settings.auto_dedupe_published_topics and (
        dedup_before["removed_count"] or result["published_dedup_after"]["removed_count"]
    ):
        from .feed_cache import refresh_feed_cache

        with stage_progress(progress, "중복 정리 후 피드 캐시 갱신"):
            refresh_feed_cache(factory, settings)
    return result
