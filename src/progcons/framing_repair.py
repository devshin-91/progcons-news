"""Review and replace published framing snapshots without replaying feed releases."""
from __future__ import annotations

import hashlib
from collections import Counter
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from .analysis_schemas import TopicOpinionBundle
from .article_bodies import hydrate_topic_articles
from .db import advisory_lock, session_scope
from .eligibility import (
    meets_comment_threshold,
    prioritized_topic_articles,
    publication_exclusion_reason,
)
from .models import (
    AnalysisJob,
    FeedRelease,
    ManagerCycle,
    Topic,
    TopicAnalysisArtifact,
    TopicOpinionRecord,
    TopicPublication,
)
from .opinion_service import OpinionAnalysisWorkflow
from .publishing import _create_artifact, topic_input_state
from .rights import require_live_data


def published_framing_rows(factory, settings, day, *, topic_ids=None, missing_only=True, limit=20):
    start = datetime.combine(day, time.min, ZoneInfo(settings.feed_timezone)).astimezone(UTC)
    end = start + timedelta(days=1)
    result = []
    with session_scope(factory) as session:
        query = (select(TopicPublication, TopicAnalysisArtifact, Topic)
            .join(TopicAnalysisArtifact, TopicAnalysisArtifact.id == TopicPublication.artifact_id)
            .join(Topic, Topic.id == TopicPublication.topic_id)
            .join(FeedRelease, FeedRelease.id == TopicPublication.release_id)
            .where(FeedRelease.status == "ready", FeedRelease.published_at >= start, FeedRelease.published_at < end)
            .order_by(FeedRelease.published_at.desc(), FeedRelease.id.desc()))
        if topic_ids:
            query = query.where(Topic.id.in_(topic_ids))
        seen = set()
        for publication, artifact, topic in session.execute(query):
            if topic.id in seen:
                continue
            seen.add(topic.id)
            bundle = TopicOpinionBundle.model_validate_json(artifact.bundle_json)
            p, c = len(bundle.framing.progressive_claims), len(bundle.framing.conservative_claims)
            if missing_only and p and c:
                continue
            record = session.get(TopicOpinionRecord, artifact.opinion_record_id)
            counts = Counter(row.evidence_origin for row in bundle.article_input_coverage)
            current_counts = Counter("body" if article.body.strip() else ("summary" if article.summary.strip() else "title")
                for article in prioritized_topic_articles(session, topic.id, settings.analysis_max_articles))
            result.append({"topic_id": topic.id, "title": topic.label, "artifact_id": artifact.id,
                "publication_id": publication.id,
                "progressive": p, "conservative": c, "coverage": dict(counts),
                "current_input_coverage": dict(current_counts),
                "prompt_version": record.prompt_version if record else "unknown",
                "limitations": bundle.framing.limitations, "warnings": bundle.warnings})
            if limit is not None and len(result) >= limit:
                break
    return result


def repair_published_framing(factory, settings, gpt, day, *, topic_ids=None, limit=5, force=False, progress=None):
    require_live_data(settings)
    result = {"date": day.isoformat(), "repaired": 0, "failed": 0, "skipped": 0, "topics": [], "errors": []}
    with advisory_lock(factory, "progcons-category-manager") as acquired, advisory_lock(factory, "progcons-full-pipeline") as pipeline_acquired:
        if not acquired or not pipeline_acquired:
            raise ValueError("기사 관점 복구가 이미 진행 중입니다.")
        with session_scope(factory) as session:
            if session.scalar(select(ManagerCycle.id).where(ManagerCycle.status == "running").limit(1)):
                raise ValueError("Manager 회차가 진행 중입니다. 해당 회차 종료 후 기사 관점 복구를 실행하세요.")
        rows = published_framing_rows(factory, settings, day, topic_ids=topic_ids, missing_only=not force, limit=None)
        candidates = [row for row in rows if force or row["prompt_version"] != settings.opinion_prompt_version]
        candidates = candidates[:limit] if limit is not None else candidates
        result["skipped"] = len(rows) - len(candidates)
        workflow = OpinionAnalysisWorkflow(settings, factory, gpt)
        for row in candidates:
            topic_id = row["topic_id"]
            if progress:
                progress(f"기사 관점 보완: topic_id={topic_id}")
            try:
                with session_scope(factory) as session:
                    if session.scalar(select(AnalysisJob.id).where(AnalysisJob.topic_id == topic_id,
                            AnalysisJob.status.in_(["queued", "running"])).limit(1)):
                        raise ValueError("같은 이슈의 분석 작업이 대기·실행 중입니다.")
                body_inputs = hydrate_topic_articles(factory, settings, [topic_id])
                analyzed = workflow.analyze_topic_with_record(topic_id, refresh_framing=True)
                bundle = analyzed.bundle
                reason = publication_exclusion_reason(bundle, settings)
                if reason:
                    raise ValueError(reason)
                with session_scope(factory) as session:
                    if session.scalar(select(AnalysisJob.id).where(AnalysisJob.topic_id == topic_id,
                            AnalysisJob.status.in_(["queued", "running"])).limit(1)):
                        raise ValueError("분석 도중 다른 작업이 대기·실행 상태가 됐습니다.")
                    topic = session.get(Topic, topic_id)
                    if not meets_comment_threshold(session, topic_id, settings.publication_comment_minimum(topic.category)):
                        raise ValueError("댓글 게시 최소 요건이 변경됐습니다.")
                    state = topic_input_state(session, settings, topic_id)
                    record = session.get(TopicOpinionRecord, analyzed.record_id)
                    if (record.article_set_hash != state.article_set_hash or record.comment_set_hash != state.comment_set_hash
                            or record.model != settings.openai_synthesis_model or record.prompt_version != settings.opinion_prompt_version):
                        raise ValueError("분석 도중 입력·모델·프롬프트가 변경됐습니다.")
                    publications = list(session.scalars(select(TopicPublication).where(
                        TopicPublication.id == row["publication_id"], TopicPublication.topic_id == topic_id,
                        TopicPublication.artifact_id == row["artifact_id"]).with_for_update()))
                    if not publications:
                        raise ValueError("분석 도중 게시 결과가 변경됐습니다.")
                    # A fresh revision keeps every prior artifact readable, including forced repairs.
                    revision_hash = hashlib.sha256(f"framing-repair:{state.input_hash}:{bundle.model_dump_json()}".encode()).hexdigest()
                    artifact = _create_artifact(session, topic_id=topic_id, input_hash=revision_hash, record=record, bundle=bundle)
                    for publication in publications:
                        publication.artifact_id = artifact.id
                    new_artifact_id = artifact.id
                result["repaired"] += 1
                result["topics"].append({"topic_id": topic_id, "previous_artifact_id": row["artifact_id"],
                    "artifact_id": new_artifact_id, "progressive": len(bundle.framing.progressive_claims),
                    "conservative": len(bundle.framing.conservative_claims), "body_inputs": body_inputs})
            except Exception as exc:  # noqa: BLE001 - one failed topic leaves its published artifact unchanged
                result["failed"] += 1
                result["errors"].append({"topic_id": topic_id, "reason": str(exc)[:250]})
    if result["repaired"]:
        from .feed_cache import refresh_feed_cache
        refresh_feed_cache(factory, settings)
    return result
