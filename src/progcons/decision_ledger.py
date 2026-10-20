from __future__ import annotations

import hashlib
import importlib.util
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import numpy as np
from sqlalchemy import desc, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .db import session_scope
from .dedup import comparison_title, title_similarity
from .models import IssueDecision


@dataclass(frozen=True)
class DecisionPolicy:
    decision: str
    retry_minutes: int | None
    terminal: bool
    blocks_collection: bool
    blocks_analysis: bool


@dataclass(frozen=True)
class DecisionMatch:
    decision: IssueDecision
    method: str
    score: float
    threshold: float


_ENCODERS: dict[str, object] = {}


def embedding_dependency_available() -> bool:
    return importlib.util.find_spec("sentence_transformers") is not None


def normalize_issue_title(title: str) -> str:
    value = comparison_title(title)
    value = re.sub(r"\b(?:속보|종합|단독|영상|포토|전문|브리핑)\b", " ", value)
    return re.sub(r"[^0-9a-z가-힣]+", " ", value.lower()).strip()


def title_fingerprint(title: str) -> str:
    return hashlib.sha256(normalize_issue_title(title).encode()).hexdigest()


def decision_entity_key(*parts: object) -> str:
    material = "|".join(str(part or "") for part in parts)
    return hashlib.sha256(material.encode()).hexdigest()[:48]


def decision_input_hash(*parts: object) -> str:
    material = "|".join(str(part or "") for part in parts)
    return hashlib.sha256(material.encode()).hexdigest()


def policy_for(reason_code: str, settings: Settings) -> DecisionPolicy:
    policies = {
        "invalid_article": DecisionPolicy("terminal_reject", None, True, True, False),
        # 같은 URL/hash는 collection 자체가 다시 잡아내므로 제목만 영구 차단하지 않는다.
        # 속보 제목 재사용으로 미래의 다른 기사가 막히지 않도록 7일 뒤 만료한다.
        "exact_article_duplicate": DecisionPolicy("duplicate", 10_080, False, True, False),
        "near_article_duplicate": DecisionPolicy("duplicate", 10_080, False, True, False),
        "similar_rejected_issue": DecisionPolicy(
            "duplicate",
            settings.decision_insufficient_comments_retry_minutes,
            False,
            True,
            True,
        ),
        "insufficient_comments": DecisionPolicy(
            "deferred",
            settings.decision_insufficient_comments_retry_minutes,
            False,
            True,
            True,
        ),
        "insufficient_raw_comments": DecisionPolicy(
            "deferred",
            settings.decision_insufficient_comments_retry_minutes,
            False,
            True,
            True,
        ),
        "insufficient_relevant_comments": DecisionPolicy(
            "retryable_reject",
            settings.decision_one_sided_retry_minutes,
            False,
            False,
            True,
        ),
        "one_sided": DecisionPolicy(
            "retryable_reject",
            settings.decision_one_sided_retry_minutes,
            False,
            False,
            True,
        ),
        "missing_perspectives": DecisionPolicy(
            "retryable_reject",
            settings.decision_one_sided_retry_minutes,
            False,
            False,
            True,
        ),
        "analysis_failed": DecisionPolicy(
            "analysis_failed",
            settings.decision_analysis_failure_retry_minutes,
            False,
            False,
            True,
        ),
        "duplicate_published_family": DecisionPolicy("duplicate", 10_080, False, False, True),
        "category_cap": DecisionPolicy("deferred", 60, False, False, False),
        "run_limit": DecisionPolicy("deferred", 60, False, False, False),
    }
    return policies.get(reason_code, DecisionPolicy("deferred", 60, False, False, True))


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def record_decision(
    session: Session,
    settings: Settings,
    *,
    entity_type: str,
    entity_key: str,
    stage: str,
    reason_code: str,
    title: str,
    input_hash: str,
    article_id: int | None = None,
    topic_id: int | None = None,
    family_key: str | None = None,
    reason_detail: str | None = None,
    matched: DecisionMatch | None = None,
    decision: str | None = None,
    retry_after: datetime | None = None,
    terminal: bool | None = None,
    blocks_collection: bool | None = None,
    blocks_analysis: bool | None = None,
) -> IssueDecision:
    policy = policy_for(reason_code, settings)
    now = datetime.now(UTC)
    if retry_after is None and policy.retry_minutes is not None:
        retry_after = now + timedelta(minutes=policy.retry_minutes)
    values = {"entity_type": entity_type, "entity_key": entity_key, "stage": stage, "title": title,
        "normalized_title": normalize_issue_title(title), "title_fingerprint": title_fingerprint(title),
        "input_hash": input_hash, "decision_version": settings.decision_ledger_version,
        "first_seen_at": now, "created_at": now, "updated_at": now, "last_seen_at": now, "hit_count": 1,
        "article_id": article_id, "topic_id": topic_id, "family_key": family_key,
        "decision": decision or policy.decision, "reason_code": reason_code, "reason_detail": reason_detail,
        "retry_after": retry_after, "terminal": policy.terminal if terminal is None else terminal,
        "blocks_collection": policy.blocks_collection if blocks_collection is None else blocks_collection,
        "blocks_analysis": policy.blocks_analysis if blocks_analysis is None else blocks_analysis}
    if matched is not None:
        values.update(matched_decision_id=matched.decision.id,
            matched_family_key=matched.decision.family_key, similarity_method=matched.method,
            similarity_score=matched.score, similarity_threshold=matched.threshold)
    return session.scalar(_decision_upsert(values, session.get_bind().dialect.name)
                          .returning(IssueDecision), execution_options={"populate_existing": True})


def _decision_upsert(values: dict, dialect_name: str):
    """The unique-key check and hit counter update happen in one DB statement."""
    insert = pg_insert if dialect_name == "postgresql" else sqlite_insert
    if dialect_name not in {"postgresql", "sqlite"}:
        raise ValueError("판정 저장은 PostgreSQL과 SQLite를 지원합니다.")
    statement = insert(IssueDecision).values(**values)
    immutable = {"entity_type", "entity_key", "stage", "title", "normalized_title",
                 "title_fingerprint", "input_hash", "decision_version", "first_seen_at",
                 "created_at", "hit_count"}
    changes = {key: getattr(statement.excluded, key) for key in values if key not in immutable}
    changes["hit_count"] = IssueDecision.hit_count + 1
    latest = func.greatest if dialect_name == "postgresql" else func.max
    for key in ("last_seen_at", "updated_at"):
        if key in values:
            changes[key] = latest(getattr(IssueDecision, key), getattr(statement.excluded, key))
    return statement.on_conflict_do_update(
        index_elements=[IssueDecision.stage, IssueDecision.entity_key,
                        IssueDecision.input_hash, IssueDecision.decision_version], set_=changes)


def _encoder(model_name: str):
    encoder = _ENCODERS.get(model_name)
    if encoder is not None:
        return encoder
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError as exc:
        raise RuntimeError("로컬 임베딩에는 pip install -e '.[embedding]'가 필요합니다.") from exc
    encoder = SentenceTransformer(model_name)
    _ENCODERS[model_name] = encoder
    return encoder


def _embedding(row: IssueDecision, settings: Settings) -> np.ndarray:
    if row.embedding_json and row.embedding_model == settings.decision_embedding_model:
        return np.asarray(json.loads(row.embedding_json), dtype=np.float32)
    vector = np.asarray(
        _encoder(settings.decision_embedding_model).encode(
            row.normalized_title,
            normalize_embeddings=True,
        ),
        dtype=np.float32,
    )
    row.embedding_model = settings.decision_embedding_model
    row.embedding_json = json.dumps(vector.tolist(), separators=(",", ":"))
    return vector


def find_blocking_decision(
    session: Session,
    settings: Settings,
    *,
    title: str,
    gate: str,
    family_key: str | None = None,
    exclude_entity_key: str | None = None,
    ignore_reason_codes: set[str] | None = None,
    stages: set[str] | None = None,
) -> DecisionMatch | None:
    if not settings.decision_ledger_enabled or not normalize_issue_title(title):
        return None
    now = datetime.now(UTC)
    block_column = (
        IssueDecision.blocks_collection if gate == "collection" else IssueDecision.blocks_analysis
    )
    statement = (
        select(IssueDecision)
        .where(
            IssueDecision.decision_version == settings.decision_ledger_version,
            block_column.is_(True),
            or_(
                IssueDecision.terminal.is_(True),
                IssueDecision.retry_after.is_(None),
                IssueDecision.retry_after > now,
            ),
        )
        .order_by(desc(IssueDecision.last_seen_at))
        .limit(settings.decision_candidate_limit)
    )
    if exclude_entity_key:
        statement = statement.where(IssueDecision.entity_key != exclude_entity_key)
    if ignore_reason_codes:
        statement = statement.where(IssueDecision.reason_code.not_in(ignore_reason_codes))
    if stages:
        statement = statement.where(IssueDecision.stage.in_(stages))
    candidates = list(session.scalars(statement))
    if ignore_reason_codes or stages:
        def relevant_origin(row):
            # A cached "similar rejection" inherits the original gate. Keep
            # history, but do not revive an obsolete research/publication rule.
            visited = set()
            while row.matched_decision_id and row.id not in visited:
                visited.add(row.id)
                parent = session.get(IssueDecision, row.matched_decision_id)
                if parent is None:
                    break
                if ((ignore_reason_codes and parent.reason_code in ignore_reason_codes)
                        or (stages and parent.stage not in stages)):
                    return False
                row = parent
            return True

        candidates = [row for row in candidates if relevant_origin(row)]
    if family_key:
        exact_family = next((row for row in candidates if row.family_key == family_key), None)
        if exact_family is not None:
            return DecisionMatch(exact_family, "family_key", 1.0, 1.0)

    fingerprint = title_fingerprint(title)
    exact = next((row for row in candidates if row.title_fingerprint == fingerprint), None)
    if exact is not None:
        return DecisionMatch(exact, "title_fingerprint", 1.0, 1.0)

    scored = sorted(
        ((title_similarity(title, row.title), row) for row in candidates),
        key=lambda item: item[0],
        reverse=True,
    )
    if scored and scored[0][0] >= settings.decision_title_similarity_threshold:
        return DecisionMatch(
            scored[0][1],
            "token_jaccard",
            float(scored[0][0]),
            settings.decision_title_similarity_threshold,
        )
    borderline = [
        row for score, row in scored if score >= settings.decision_title_review_threshold
    ][:20]
    if not settings.decision_embedding_enabled or not borderline:
        return None
    try:
        probe = np.asarray(
            _encoder(settings.decision_embedding_model).encode(
                normalize_issue_title(title),
                normalize_embeddings=True,
            ),
            dtype=np.float32,
        )
        embedded = [(float(np.dot(probe, _embedding(row, settings))), row) for row in borderline]
    except Exception:  # noqa: BLE001 - optional local model must not stop the pipeline
        # 의존성·모델 다운로드·로딩 문제가 있어도 결정론적 유사도 게이트는 계속 동작한다.
        return None
    score, row = max(embedded, key=lambda item: item[0])
    if score >= settings.decision_embedding_similarity_threshold:
        return DecisionMatch(
            row,
            "local_embedding",
            score,
            settings.decision_embedding_similarity_threshold,
        )
    return None


def decision_summary(factory: sessionmaker[Session], settings: Settings) -> dict:
    with session_scope(factory) as session:
        rows = list(
            session.scalars(
                select(IssueDecision).where(
                    IssueDecision.decision_version == settings.decision_ledger_version
                )
            )
        )
    now = datetime.now(UTC)
    dependency_available = embedding_dependency_available()
    runtime_status = (
        "disabled"
        if not settings.decision_embedding_enabled
        else "ready"
        if dependency_available
        else "missing_dependency"
    )
    return {
        "decision_version": settings.decision_ledger_version,
        "total_decisions": len(rows),
        "active_blocking_decisions": sum(
            (row.blocks_collection or row.blocks_analysis)
            and (row.terminal or _aware(row.retry_after) is None or _aware(row.retry_after) > now)
            for row in rows
        ),
        "decision_counts": dict(Counter(row.decision for row in rows)),
        "reason_counts": dict(Counter(row.reason_code for row in rows)),
        "stage_counts": dict(Counter(row.stage for row in rows)),
        "reused_hits": sum(max(0, row.hit_count - 1) for row in rows),
        "title_similarity_threshold": settings.decision_title_similarity_threshold,
        "title_review_threshold": settings.decision_title_review_threshold,
        "embedding_enabled": settings.decision_embedding_enabled,
        "embedding_dependency_available": dependency_available,
        "embedding_runtime_status": runtime_status,
        "embedding_model": settings.decision_embedding_model,
        "embedding_similarity_threshold": settings.decision_embedding_similarity_threshold,
    }


def decision_audit(factory: sessionmaker[Session], settings: Settings, *, limit: int = 100) -> dict:
    with session_scope(factory) as session:
        rows = list(
            session.scalars(
                select(IssueDecision)
                .where(IssueDecision.decision_version == settings.decision_ledger_version)
                .order_by(desc(IssueDecision.last_seen_at), desc(IssueDecision.id))
                .limit(max(1, limit))
            )
        )
    return {
        "summary": decision_summary(factory, settings),
        "decisions": [
            {
                "id": row.id,
                "stage": row.stage,
                "decision": row.decision,
                "reason_code": row.reason_code,
                "title": row.title,
                "family_key": row.family_key,
                "similarity_method": row.similarity_method,
                "similarity_score": row.similarity_score,
                "retry_after": _aware(row.retry_after).isoformat() if row.retry_after else None,
                "terminal": row.terminal,
                "hit_count": row.hit_count,
            }
            for row in rows
        ],
    }
