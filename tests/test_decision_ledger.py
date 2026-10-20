from datetime import UTC, datetime, timedelta

from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.decision_ledger import (
    decision_entity_key,
    decision_input_hash,
    decision_summary,
    find_blocking_decision,
    record_decision,
)


def _settings(tmp_path, **kwargs) -> Settings:
    return Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'ledger.db'}",
        **kwargs,
    )


def _record(session, settings, *, title: str, reason: str = "insufficient_comments"):
    key = decision_entity_key("topic", title)
    return record_decision(
        session,
        settings,
        entity_type="topic",
        entity_key=key,
        stage="pre_analysis",
        reason_code=reason,
        title=title,
        input_hash=decision_input_hash(title, "v1"),
    )


def test_exact_rejected_title_blocks_collection_and_analysis(tmp_path):
    settings = _settings(tmp_path)
    factory = build_session_factory(settings.database_url)
    title = "대통령 뉴욕 도착 유엔 한반도 평화 연설"

    with session_scope(factory) as session:
        _record(session, settings, title=title)

    with session_scope(factory) as session:
        collection = find_blocking_decision(
            session, settings, title=f"[속보] {title}", gate="collection"
        )
        analysis = find_blocking_decision(session, settings, title=title, gate="analysis")

    assert collection is not None
    assert collection.method == "title_fingerprint"
    assert analysis is not None


def test_expired_retryable_decision_does_not_block(tmp_path):
    settings = _settings(tmp_path)
    factory = build_session_factory(settings.database_url)
    title = "국회 연금 개혁안 본회의 처리"

    with session_scope(factory) as session:
        row = _record(session, settings, title=title)
        row.retry_after = datetime.now(UTC) - timedelta(minutes=1)

    with session_scope(factory) as session:
        match = find_blocking_decision(session, settings, title=title, gate="analysis")

    assert match is None


def test_public_gate_ignores_derived_rejections_from_obsolete_or_research_rules(tmp_path):
    from progcons.decision_ledger import DecisionMatch

    settings = _settings(tmp_path)
    factory = build_session_factory(settings.database_url)
    title = "문화 작품의 역사 표현을 둘러싼 논쟁"
    with session_scope(factory) as session:
        parent = _record(session, settings, title=title, reason="one_sided")
        record_decision(session, settings, entity_type="topic", entity_key="derived",
            stage="pre_analysis", reason_code="similar_rejected_issue", title=title,
            input_hash="derived", matched=DecisionMatch(parent, "family_key", 1, 1))
    with session_scope(factory) as session:
        assert find_blocking_decision(session, settings, title=title, gate="analysis") is not None
        assert find_blocking_decision(session, settings, title=title, gate="analysis",
            ignore_reason_codes={"one_sided"}) is None
        # The same retained history can remain authoritative for a research run.
        parent = session.get(type(parent), parent.id)
        parent.stage = "research_judgment"
    with session_scope(factory) as session:
        assert find_blocking_decision(session, settings, title=title, gate="analysis",
            stages={"pre_analysis", "post_analysis"}) is None


def test_token_similarity_blocks_only_above_configured_threshold(tmp_path):
    settings = _settings(
        tmp_path,
        decision_title_similarity_threshold=0.70,
        decision_title_review_threshold=0.60,
    )
    factory = build_session_factory(settings.database_url)

    with session_scope(factory) as session:
        _record(
            session,
            settings,
            title="정부 반도체 산업 지원 세제 개편안 발표",
        )

    with session_scope(factory) as session:
        similar = find_blocking_decision(
            session,
            settings,
            title="정부 반도체 산업 지원 세제 개편안 오늘 발표",
            gate="analysis",
        )
        unrelated = find_blocking_decision(
            session,
            settings,
            title="프로야구 한국시리즈 7차전 우승팀 확정",
            gate="analysis",
        )

    assert similar is not None
    assert similar.method == "token_jaccard"
    assert unrelated is None


def test_same_input_is_upserted_and_reuse_is_counted(tmp_path):
    settings = _settings(tmp_path)
    factory = build_session_factory(settings.database_url)
    title = "기준금리 동결 물가 전망 발표"

    with session_scope(factory) as session:
        first = _record(session, settings, title=title)
        session.flush()
        first_id = first.id
    with session_scope(factory) as session:
        second = _record(session, settings, title=title)
        second_id = second.id

    summary = decision_summary(factory, settings)

    assert first_id == second_id
    assert summary["total_decisions"] == 1
    assert summary["reused_hits"] == 1


def test_decision_summary_reports_embedding_runtime_state(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    factory = build_session_factory(settings.database_url)
    monkeypatch.setattr("progcons.decision_ledger.embedding_dependency_available", lambda: False)

    summary = decision_summary(factory, settings)

    assert summary["embedding_enabled"] is True
    assert summary["embedding_dependency_available"] is False
    assert summary["embedding_runtime_status"] == "missing_dependency"
    assert summary["embedding_similarity_threshold"] == 0.90


def test_missing_optional_embedding_falls_back_without_crashing(tmp_path, monkeypatch):
    settings = _settings(
        tmp_path,
        decision_embedding_enabled=True,
        decision_title_similarity_threshold=0.95,
        decision_title_review_threshold=0.40,
    )
    factory = build_session_factory(settings.database_url)
    with session_scope(factory) as session:
        _record(session, settings, title="정부 의료 개혁 대책 발표")

    def unavailable(_model_name):
        raise OSError("model cache or download unavailable")

    monkeypatch.setattr("progcons.decision_ledger._encoder", unavailable)
    with session_scope(factory) as session:
        match = find_blocking_decision(
            session,
            settings,
            title="정부 의료 개혁 대책 오늘 발표",
            gate="analysis",
        )

    assert match is None


def test_concurrent_identical_decisions_use_one_row_with_atomic_hit_count(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import select

    from progcons.models import IssueDecision
    settings = _settings(tmp_path)
    factory = build_session_factory(settings.database_url)
    barrier = Barrier(7)
    def write(_):
        barrier.wait(timeout=5)
        with session_scope(factory) as session:
            return _record(session, settings, title="동일 기사에 대한 여러 분야의 판정").id
    with ThreadPoolExecutor(max_workers=7) as pool:
        ids = list(pool.map(write, range(7)))
    assert len(set(ids)) == 1
    with session_scope(factory) as session:
        record = session.scalar(select(IssueDecision))
        assert record.hit_count == 7
        assert record.first_seen_at <= record.last_seen_at


def test_postgres_decision_statement_is_an_atomic_upsert():
    from sqlalchemy.dialects import postgresql

    from progcons.decision_ledger import _decision_upsert
    sql = str(_decision_upsert({"stage": "collection", "entity_key": "x", "input_hash": "y",
        "decision_version": "v", "hit_count": 1, "reason_code": "exact_article_duplicate"},
        "postgresql").compile(dialect=postgresql.dialect()))
    assert "ON CONFLICT (stage, entity_key, input_hash, decision_version) DO UPDATE" in sql
    assert "issue_decisions.hit_count +" in sql
