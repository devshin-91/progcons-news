from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session, sessionmaker

from .collection import collect_all
from .comment_candidates import collect_naver_comment_candidates
from .comments import import_comment_inbox
from .config import Settings
from .db import advisory_lock
from .decision_ledger import decision_summary
from .models import Article, Topic
from .naver_comments import sync_naver_comments
from .progress import ProgressCallback, emit, stage_progress
from .publication_dedup import dedupe_published_topics
from .publishing import NoPublishableTopics, prepare_latest_release
from .research_cohort import register_latest_topics
from .rights import require_live_data
from .source_cache import prune_source_cache
from .topics import discover_topics


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _discovery_state(factory: sessionmaker[Session]) -> tuple[bool, list[int]]:
    """Return whether article data changed since the latest topic snapshot."""
    with factory() as session:
        latest_snapshot = session.scalar(select(func.max(Topic.snapshot_at)))
        if latest_snapshot is None:
            return True, []
        latest_ids = list(
            session.scalars(
                select(Topic.id)
                .where(Topic.snapshot_at == latest_snapshot)
                .order_by(desc(Topic.issue_score))
            )
        )
        changed = (
            session.scalar(
                select(func.count())
                .select_from(Article)
                .where(Article.collected_at > latest_snapshot)
            )
            or 0
        )
        return changed > 0, latest_ids


def _prepare_stage(
    settings: Settings,
    factory: sessionmaker[Session],
    *,
    force: bool = False,
    limit: int | None = None,
    progress: ProgressCallback | None = None,
    research_cohort_registered: bool = False,
) -> dict[str, Any]:
    if not settings.openai_api_key:
        return {
            "status": "blocked",
            "reason": "OPENAI_API_KEY가 없어 GPT 분석을 실행하지 않았습니다.",
        }
    try:
        prepared = prepare_latest_release(
            factory,
            settings,
            force=force,
            limit=limit,
            progress=progress,
            research_cohort_registered=research_cohort_registered,
        )
    except NoPublishableTopics as exc:
        return {"status": "skipped", "reason": str(exc), "selection": exc.selection}
    except ValueError as exc:
        # 댓글 300개 기준처럼 아직 충족되지 않은 게시 조건은 파이프라인 장애가 아니다.
        return {"status": "blocked", "reason": str(exc)}
    return {
        "status": "completed" if not prepared["errors"] else "completed_with_errors",
        **prepared,
    }


def _comments_stage(
    settings: Settings,
    factory: sessionmaker[Session],
    *,
    progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    if settings.rights_profile == "licensed" and not settings.rights_comments_confirmed:
        return {
            "status": "skipped",
            "reason": "댓글 사용 권한 미확인: RIGHTS_COMMENTS_CONFIRMED=false",
            "inserted": 0,
        }
    candidates = collect_naver_comment_candidates(
        factory,
        settings,
        progress=progress,
    )
    naver = sync_naver_comments(factory, settings, progress=progress)
    if settings.auto_import_comment_files:
        emit(progress, "comment_inbox_start")
        inbox = import_comment_inbox(factory, settings.comment_inbox_dir, settings=settings)
        emit(
            progress,
            "comment_inbox_done",
            status=inbox["status"],
            files=len(inbox.get("files", [])),
            inserted=inbox.get("inserted", 0),
            reason=inbox.get("reason"),
        )
    else:
        inbox = {
            "status": "skipped",
            "reason": "AUTO_IMPORT_COMMENT_FILES=false",
            "inserted": 0,
        }
        emit(progress, "comment_inbox_skipped", reason=inbox["reason"])
    statuses = {
        str(candidates["status"]),
        str(naver["status"]),
        str(inbox["status"]),
    }
    if "completed_with_errors" in statuses:
        status = "completed_with_errors"
    elif statuses == {"skipped"}:
        status = "skipped"
    else:
        status = "completed"
    return {
        "status": status,
        "inserted": int(naver.get("inserted", 0)) + int(inbox.get("inserted", 0)),
        "candidates": candidates,
        "naver": naver,
        "inbox": inbox,
    }


def run_collection_pipeline(
    settings: Settings,
    factory: sessionmaker[Session],
    *,
    progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Collect articles and comments without discovering or analyzing topics."""
    require_live_data(settings)
    prune_source_cache(factory, settings)
    emit(progress, "stage_start", stage="collection", step=1, total_steps=2)
    started = time.monotonic()
    runs = collect_all(settings, factory, progress=progress)
    collection = {
        "status": "completed_with_errors" if any(run.status == "failed" for run in runs)
        else "completed",
        "inserted": sum(run.inserted_count for run in runs),
        "sources": [
            {
                "source_id": run.source_id,
                "status": run.status,
                "fetched": run.fetched_count,
                "inserted": run.inserted_count,
                "error": run.error,
            }
            for run in runs
        ],
    }
    emit(
        progress, "stage_done", stage="collection", step=1, total_steps=2,
        status=collection["status"], duration_seconds=time.monotonic() - started,
        inserted=collection["inserted"],
    )
    emit(progress, "stage_start", stage="comments", step=2, total_steps=2)
    started = time.monotonic()
    comments = _comments_stage(settings, factory, progress=progress)
    emit(
        progress, "stage_done", stage="comments", step=2, total_steps=2,
        status=comments["status"], duration_seconds=time.monotonic() - started,
        inserted=comments["inserted"],
    )
    return {
        "status": "completed_with_errors"
        if "completed_with_errors" in {collection["status"], comments["status"]}
        else "completed",
        "collection": collection,
        "comments": comments,
    }


def run_discovery_pipeline(
    settings: Settings,
    factory: sessionmaker[Session],
    *,
    method: str = "tfidf",
    top_k: int | None = None,
    force: bool = False,
    limit: int | None = None,
    progress: ProgressCallback | None = None,
    collect_comments: bool = True,
    analyze: bool | None = None,
) -> dict[str, Any]:
    """Discover one snapshot and optionally prepare its public release."""
    require_live_data(settings)
    prune_source_cache(factory, settings)
    comments = (
        _comments_stage(settings, factory, progress=progress)
        if collect_comments
        else {"status": "skipped", "reason": "저장된 댓글을 사용합니다.", "inserted": 0}
    )
    top_k = top_k or settings.topics_per_category
    with stage_progress(progress, "이슈 탐지", event_prefix="schedule_phase"):
        needs_discovery, existing_topic_ids = _discovery_state(factory)
        if needs_discovery:
            topics = discover_topics(settings, factory, method=method, top_k=top_k)
            topic_ids = [topic.id for topic in topics]
            discovery = {
                "status": "completed",
                "topic_count": len(topic_ids),
                "topic_ids": topic_ids,
            }
        else:
            discovery = {
                "status": "skipped",
                "reason": "마지막 이슈 snapshot 이후 새 기사가 없습니다.",
                "topic_count": len(existing_topic_ids),
                "topic_ids": existing_topic_ids,
            }
    with stage_progress(progress, "연구 family 등록", event_prefix="schedule_phase"):
        discovery["research_cohort"] = register_latest_topics(
            factory, settings, include_published=True,
        )
    with stage_progress(progress, "기존 게시 중복 확인", event_prefix="schedule_phase"):
        discovery["published_dedup"] = dedupe_published_topics(
            factory,
            settings,
            apply=settings.auto_dedupe_published_topics,
            research_families_current=True,
        )
    with stage_progress(progress, "판정 원장 집계", event_prefix="schedule_phase"):
        discovery["decision_ledger"] = decision_summary(factory, settings)
    should_analyze = settings.auto_analyze_topics if analyze is None else analyze
    analysis = (
        _prepare_stage(
            settings,
            factory,
            force=force,
            limit=limit,
            progress=progress,
            research_cohort_registered=True,
        )
        if should_analyze
        else {"status": "skipped", "reason": "AUTO_ANALYZE_TOPICS=false"}
    )
    return {
        "comments": comments,
        "discovery": discovery,
        "publishing": analysis,
        "research": {
            "status": "registered_only",
            "reason": "연구 LLM 판정은 별도 research worker에서 처리합니다.",
        },
    }


def run_full_pipeline(
    settings: Settings,
    factory: sessionmaker[Session],
    *,
    analyze: bool | None = None,
    method: str = "tfidf",
    top_k: int | None = None,
    force: bool = False,
    limit: int | None = None,
    progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Run collect -> discover -> analyze/publish as one idempotent operation."""
    require_live_data(settings)
    if settings.category_agents_enabled and settings.openai_api_key and (analyze is True or (analyze is None and settings.auto_analyze_topics)):
        from .category_agents import run_manager_cycle
        if force or limit is not None or method != "tfidf" or top_k is not None:
            # Explicit legacy tuning remains available through the sequential pipeline.
            pass
        else:
            return run_manager_cycle(settings, factory, progress=progress)
    if method not in {"tfidf", "embedding"}:
        raise ValueError("method는 tfidf 또는 embedding이어야 합니다.")
    top_k = top_k or settings.topics_per_category
    if top_k < 1:
        raise ValueError("top_k는 1 이상이어야 합니다.")

    result: dict[str, Any] = {
        "status": "running",
        "started_at": _now(),
        "stages": {},
    }
    emit(progress, "pipeline_start", top_k=top_k, method=method)
    with advisory_lock(factory, "progcons-full-pipeline") as acquired:
        if not acquired:
            result.update(
                status="skipped",
                reason="다른 프로세스에서 파이프라인이 이미 실행 중입니다.",
                finished_at=_now(),
            )
            emit(progress, "pipeline_done", status="skipped")
            return result

        prune_source_cache(factory, settings)
        stage_started = time.monotonic()
        emit(progress, "stage_start", stage="collection", step=1, total_steps=4)
        collection_runs = collect_all(settings, factory, progress=progress)
        collection_failed = [run.source_id for run in collection_runs if run.status == "failed"]
        result["stages"]["collection"] = {
            "status": "completed" if not collection_failed else "completed_with_errors",
            "inserted": sum(run.inserted_count for run in collection_runs),
            "sources": [
                {
                    "source_id": run.source_id,
                    "status": run.status,
                    "fetched": run.fetched_count,
                    "inserted": run.inserted_count,
                    "error": run.error,
                }
                for run in collection_runs
            ],
        }
        emit(
            progress,
            "stage_done",
            stage="collection",
            step=1,
            total_steps=4,
            status=result["stages"]["collection"]["status"],
            duration_seconds=time.monotonic() - stage_started,
            inserted=result["stages"]["collection"]["inserted"],
        )

        stage_started = time.monotonic()
        emit(progress, "stage_start", stage="comments", step=2, total_steps=4)
        result["stages"]["comments"] = _comments_stage(
            settings,
            factory,
            progress=progress,
        )
        emit(
            progress,
            "stage_done",
            stage="comments",
            step=2,
            total_steps=4,
            status=result["stages"]["comments"]["status"],
            duration_seconds=time.monotonic() - stage_started,
            inserted=result["stages"]["comments"].get("inserted", 0),
        )

        stage_started = time.monotonic()
        emit(progress, "stage_start", stage="discovery", step=3, total_steps=4)
        needs_discovery, existing_topic_ids = _discovery_state(factory)
        if needs_discovery:
            topics = discover_topics(settings, factory, method=method, top_k=top_k)
            result["stages"]["discovery"] = {
                "status": "completed",
                "method": method,
                "topic_count": len(topics),
                "topic_ids": [topic.id for topic in topics],
            }
        else:
            result["stages"]["discovery"] = {
                "status": "skipped",
                "reason": "마지막 이슈 snapshot 이후 새 기사가 없습니다.",
                "method": method,
                "topic_count": len(existing_topic_ids),
                "topic_ids": existing_topic_ids,
            }
        result["stages"]["discovery"]["research_cohort"] = register_latest_topics(
            factory, settings, include_published=True,
        )
        result["stages"]["discovery"]["published_dedup"] = dedupe_published_topics(
            factory,
            settings,
            apply=settings.auto_dedupe_published_topics,
            research_families_current=True,
        )
        result["stages"]["discovery"]["decision_ledger"] = decision_summary(factory, settings)
        emit(
            progress,
            "stage_done",
            stage="discovery",
            step=3,
            total_steps=4,
            status=result["stages"]["discovery"]["status"],
            duration_seconds=time.monotonic() - stage_started,
            topic_count=result["stages"]["discovery"]["topic_count"],
        )

        stage_started = time.monotonic()
        emit(progress, "stage_start", stage="publishing", step=4, total_steps=4)
        should_analyze = settings.auto_analyze_topics if analyze is None else analyze
        if should_analyze:
            result["stages"]["publishing"] = _prepare_stage(
                settings,
                factory,
                force=force,
                limit=limit,
                progress=progress,
                research_cohort_registered=True,
            )
        else:
            result["stages"]["publishing"] = {
                "status": "skipped",
                "reason": (
                    "--no-analyze 옵션" if analyze is False else "AUTO_ANALYZE_TOPICS=false"
                ),
            }
        emit(
            progress,
            "stage_done",
            stage="publishing",
            step=4,
            total_steps=4,
            status=result["stages"]["publishing"]["status"],
            reason=result["stages"]["publishing"].get("reason"),
            duration_seconds=time.monotonic() - stage_started,
        )

        result["stages"]["discovery"]["research_analysis"] = {
            "status": "separate_worker",
            "reason": "공개 피드 지연 방지를 위해 research worker로 분리됐습니다.",
        }

    stage_statuses = {stage["status"] for stage in result["stages"].values()}
    if "completed_with_errors" in stage_statuses:
        result["status"] = "completed_with_errors"
    elif "blocked" in stage_statuses:
        result["status"] = "completed_with_blocks"
    else:
        result["status"] = "completed"
    result["finished_at"] = _now()
    emit(progress, "pipeline_done", status=result["status"])
    return result
