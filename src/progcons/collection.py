from __future__ import annotations

import logging
import time
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from .article_dedup import ArticleTitle, RecentArticleIndex
from .collectors import (
    BrowserCollector,
    DaumCollector,
    GoogleNewsCollector,
    HtmlCollector,
    NaverCollector,
    RssCollector,
)
from .config import ONGOING_ISSUE_CATEGORIES, Settings, SourceConfig, load_sources
from .db import session_scope
from .decision_ledger import (
    decision_entity_key,
    decision_input_hash,
    find_blocking_decision,
    record_decision,
)
from .models import Article, ArticlePlatformRef, CollectionRun
from .normalizer import normalize
from .progress import ProgressCallback, emit
from .rights import authorize_article_url, authorize_source, require_live_data

COLLECTORS = {
    "naver": NaverCollector,
    "daum": DaumCollector,
    "google_news": GoogleNewsCollector,
    "rss": RssCollector,
    "html": HtmlCollector,
    "browser": BrowserCollector,
}


ARTICLE_FIELDS = {
    "source_id",
    "source_kind",
    "publisher",
    "category",
    "title",
    "summary",
    "body",
    "url",
    "canonical_url",
    "published_at",
    "content_hash",
    "engagement",
}


def _upsert_platform_ref(
    session: Session,
    article_id: int,
    *,
    platform: str | None,
    external_id: str | None,
    url: str | None,
) -> None:
    if not platform or not external_id or not url:
        return
    external_ref = session.scalar(
        select(ArticlePlatformRef).where(
            ArticlePlatformRef.platform == platform,
            ArticlePlatformRef.external_id == external_id,
        )
    )
    if external_ref is not None:
        # The external identity is authoritative. Do not move it onto an article
        # that already owns another ref for the same platform.
        external_ref.url = url
        return
    article_ref = session.scalar(
        select(ArticlePlatformRef).where(
            ArticlePlatformRef.article_id == article_id,
            ArticlePlatformRef.platform == platform,
        )
    )
    if article_ref is not None:
        # Title/hash dedup may merge syndicated articles that have different
        # NAVER oid/aid values. The schema intentionally keeps one ref per
        # article/platform, so retain the first valid identity instead of
        # raising a unique-constraint error.
        return
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    session.execute(insert(ArticlePlatformRef).values(article_id=article_id, platform=platform,
                    external_id=external_id, url=url).on_conflict_do_nothing())


def _store_candidate(session, source, settings, row, recent_articles, *, public_mode=False):
    entity_key = decision_entity_key(
        source.kind,
        row.canonical_url or row.url,
        row.title,
    )
    if not row.title or not row.canonical_url:
        if settings.decision_ledger_enabled:
            record_decision(
                session,
                settings,
                entity_type="article_candidate",
                entity_key=entity_key,
                stage="collection",
                reason_code="invalid_article",
                title=row.title or "(제목 없음)",
                input_hash=decision_input_hash(
                    row.canonical_url, row.content_hash, "invalid_article"
                ),
                reason_detail="제목 또는 canonical URL이 없어 저장하지 않았습니다.",
            )
        return None
    exact = session.scalar(
        select(Article).where(
            or_(
                Article.canonical_url == row.canonical_url,
                Article.content_hash == row.content_hash,
            )
        )
    )
    if exact:
        # A linked article keeps its identity after the temporary
        # source text expires. Fresh collection can refill it.
        if (
            exact.canonical_url == row.canonical_url
            and not exact.body
            and not exact.summary
            and (row.body or row.summary)
        ):
            exact.body = row.body
            exact.summary = row.summary
            exact.content_hash = row.content_hash
            exact.collected_at = datetime.now(UTC)
        _upsert_platform_ref(
            session,
            exact.id,
            platform=row.platform,
            external_id=row.platform_external_id,
            url=row.platform_url,
        )
        if settings.decision_ledger_enabled:
            record_decision(
                session,
                settings,
                entity_type="article_candidate",
                entity_key=entity_key,
                article_id=exact.id,
                stage="collection",
                reason_code="exact_article_duplicate",
                title=row.title,
                input_hash=decision_input_hash(
                    row.canonical_url, row.content_hash, exact.id
                ),
                reason_detail=f"기존 article_id={exact.id}와 URL/hash가 같습니다.",
            )
        return None
    blocking = find_blocking_decision(
        session,
        settings,
        title=row.title,
        gate="collection",
        exclude_entity_key=entity_key,
        stages={"collection", "eligibility", "pre_analysis", "post_analysis", "selection"}
        if public_mode else None,
        ignore_reason_codes=(({"duplicate_published_family"}
            if source.category in ONGOING_ISSUE_CATEGORIES else set()) |
            {"insufficient_comments", "insufficient_raw_comments",
            "insufficient_relevant_comments"} | (set() if settings.require_both_perspectives
            else {"missing_perspectives", "one_sided"})) if public_mode else None,
    )
    if blocking is not None:
        record_decision(
            session,
            settings,
            entity_type="article_candidate",
            entity_key=entity_key,
            stage="collection",
            reason_code="similar_rejected_issue",
            title=row.title,
            input_hash=decision_input_hash(
                row.canonical_url,
                row.content_hash,
                blocking.decision.id,
            ),
            reason_detail=(
                f"기존 decision_id={blocking.decision.id}와 유사해 "
                "고비용 수집을 생략했습니다."
            ),
            matched=blocking,
            retry_after=blocking.decision.retry_after,
            terminal=blocking.decision.terminal,
            blocks_collection=True,
            blocks_analysis=blocking.decision.blocks_analysis,
        )
        return None
    near_duplicate = recent_articles.best_match(row.title)
    if near_duplicate is not None:
        _upsert_platform_ref(
            session,
            near_duplicate.id,
            platform=row.platform,
            external_id=row.platform_external_id,
            url=row.platform_url,
        )
        if settings.decision_ledger_enabled:
            record_decision(
                session,
                settings,
                entity_type="article_candidate",
                entity_key=entity_key,
                article_id=near_duplicate.id,
                stage="collection",
                reason_code="near_article_duplicate",
                title=row.title,
                input_hash=decision_input_hash(
                    row.canonical_url,
                    row.content_hash,
                    near_duplicate.id,
                ),
                reason_detail=(
                    f"기존 article_id={near_duplicate.id}와 제목 유사도 0.92 이상입니다."
                ),
            )
        return None
    try:
        with session.begin_nested():
            payload = asdict(row)
            article = Article(
                **{
                    key: value
                    for key, value in payload.items()
                    if key in ARTICLE_FIELDS
                }
            )
            session.add(article)
            session.flush()
            _upsert_platform_ref(
                session,
                article.id,
                platform=row.platform,
                external_id=row.platform_external_id,
                url=row.platform_url,
            )
            session.flush()
    except IntegrityError:
        return None
    return article


def collect_source(
    source: SourceConfig, settings: Settings, factory: sessionmaker[Session],
    *, published_after: datetime | None = None, published_before: datetime | None = None,
    public_mode: bool = False,
) -> CollectionRun:
    authorize_source(settings, source)
    with session_scope(factory) as session:
        run = CollectionRun(source_id=source.id)
        session.add(run)
        session.flush()
        run_id = run.id
    raw_rows, inserted = [], 0
    started = time.monotonic()
    performance = {
        "fetch_seconds": 0.0, "index_seconds": 0.0, "store_seconds": 0.0,
        "processed": 0, "db_retries": 0,
    }
    recent_articles = RecentArticleIndex()
    try:
        phase_started = time.monotonic()
        try:
            raw_rows = COLLECTORS[source.kind](source, settings).collect()
        finally:
            performance["fetch_seconds"] = time.monotonic() - phase_started
        phase_started = time.monotonic()
        try:
            with session_scope(factory) as session:
                cutoff = datetime.now(UTC) - timedelta(hours=48)
                # Body/summary text and ORM article objects are unnecessary
                # for duplicate matching; exact URL/hash checks remain live.
                recent_articles = RecentArticleIndex(
                    ArticleTitle(article_id, title)
                    for article_id, title in session.execute(
                        select(Article.id, Article.title).where(Article.collected_at >= cutoff)
                    )
                )
        finally:
            performance["index_seconds"] = time.monotonic() - phase_started
        for raw in raw_rows:
            authorize_article_url(source, raw.url)
            row = normalize(raw)
            published = row.published_at.replace(tzinfo=UTC) if row.published_at.tzinfo is None else row.published_at.astimezone(UTC)
            if published_after is not None and published < published_after:
                continue
            if published_before is not None and published >= published_before:
                continue
            performance["processed"] += 1
            # Commit one candidate at a time: overlapping fields cannot retain
            # hundreds of ledger locks in different source orders.
            for attempt in range(3):
                try:
                    with session_scope(factory) as session:
                        article = _store_candidate(session, source, settings, row,
                                                   recent_articles, public_mode=public_mode)
                    break
                except OperationalError as exc:
                    code = getattr(exc.orig, "sqlstate", None)
                    if code not in {"40P01", "40001"} or attempt == 2:
                        raise
                    performance["db_retries"] += 1
                    logging.getLogger(__name__).warning(
                        "수집 DB 트랜잭션 재시도 source=%s code=%s attempt=%s",
                        source.id, code, attempt + 1)
                    time.sleep(.1 * (2 ** attempt))
            if article is not None:
                recent_articles.append(ArticleTitle(article.id, article.title))
                inserted += 1
        status, error = "success", None
    except Exception as exc:  # noqa: BLE001 - retain committed candidates and continue other sources
        status, error = "failed", f"{type(exc).__name__}: {exc}"[:4000]
    finally:
        performance["store_seconds"] = max(
            0.0, time.monotonic() - started
            - performance["fetch_seconds"] - performance["index_seconds"],
        )
        performance.update(
            duration_seconds=time.monotonic() - started,
            recent_titles=len(recent_articles),
            title_lookups=recent_articles.lookups,
            title_comparisons=recent_articles.comparisons,
        )
        logging.getLogger(__name__).info("collection_performance source=%s metrics=%s",
                                       source.id, performance)
    with session_scope(factory) as session:
        run = session.get(CollectionRun, run_id)
        run.status, run.error = status, error
        run.fetched_count, run.inserted_count = len(raw_rows), inserted
        run.finished_at = datetime.now(UTC)
        # Transient telemetry: no schema migration or stored source text.
        run.performance = performance
        return run


def collect_all(
    settings: Settings,
    factory: sessionmaker[Session],
    progress: ProgressCallback | None = None,
    *, category: str | None = None, extra_queries: list[str] | None = None,
    published_after: datetime | None = None, published_before: datetime | None = None,
    public_mode: bool = False,
) -> list[CollectionRun]:
    require_live_data(settings)
    sources = [source for source in load_sources(settings.sources_file) if source.enabled
               and (category is None or source.category == category)]
    if extra_queries:
        sources = [source.model_copy(update={"queries": list(dict.fromkeys(
            [*source.queries, *extra_queries[:settings.agent_max_extra_queries]]))})
            if source.kind in {"naver", "daum", "google_news"} else source for source in sources]
    # Reject the entire run before network access or partial writes.
    for source in sources:
        authorize_source(settings, source)
    runs: list[CollectionRun] = []
    for index, source in enumerate(sources, start=1):
        emit(
            progress,
            "collection_source_start",
            source_id=source.id,
            index=index,
            total=len(sources),
        )
        if published_after is not None or published_before is not None or public_mode:
            run = collect_source(source, settings, factory,
                                 published_after=published_after, published_before=published_before,
                                 public_mode=public_mode)
        else:
            run = collect_source(source, settings, factory)
        runs.append(run)
        emit(
            progress,
            "collection_source_done",
            source_id=source.id,
            index=index,
            total=len(sources),
            status=run.status,
            fetched=run.fetched_count,
            inserted=run.inserted_count,
            error=run.error,
            performance=getattr(run, "performance", None),
        )
    return runs
