import json
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from progcons.analysis_schemas import ResearchCommentStanceResult
from progcons.cli import research_report_command
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.decision_ledger import decision_entity_key, decision_input_hash, record_decision
from progcons.eligibility import stratified_topic_comments
from progcons.models import (
    Article,
    Comment,
    CommentAnalysisRecord,
    ResearchCohortTopic,
    ResearchTopicFamily,
    Topic,
    TopicArticle,
    TopicPolarizationMetric,
)
from progcons.research_cohort import (
    analyze_research_topics,
    reconcile_research_families,
    register_latest_topics,
    research_summary,
)
from progcons.research_metrics import (
    MetricRow,
    _scores,
    compute_topic_metric,
    division_severity_band,
    division_severity_ratio,
)


def test_combined_score_captures_off_article_political_hostility_without_ratio():
    unrelated_hostile = [
        MetricRow(1, index, 1.0, "conservative", "다른 정치인", 1.0, 0.0) for index in range(100)
    ]
    division, severity, combined, parts = _scores(unrelated_hostile)
    assert division == severity == combined == 100.0
    assert parts["off_topic_political"] == parts["off_topic_hostile_share"] == 1.0

    on_article = [
        MetricRow(1, index, 1.0, "conservative", "기사 정책", 1.0, 1.0) for index in range(100)
    ]
    assert _scores(on_article)[:3] == (0.0, 100.0, 0.0)
    peaceful = [
        MetricRow(1, index, 1.0, "conservative", "다른 정치인", 0.0, 0.0) for index in range(100)
    ]
    assert _scores(peaceful)[:3] == (100.0, 0.0, 0.0)


def test_v4_calculation_rejects_legacy_env_settings(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'legacy.db'}"
    factory = build_session_factory(database_url)
    settings = Settings(_env_file=None, database_url=database_url)
    with pytest.raises(ValueError, match="RESEARCH_METRIC_VERSION"):
        compute_topic_metric(
            factory,
            settings.model_copy(update={"research_metric_version": "division-severity-v3"}),
            1,
        )


def _article(category: str, suffix: str, now: datetime) -> Article:
    return Article(
        source_id="test",
        source_kind="rss",
        publisher="테스트일보",
        category=category,
        title=f"테스트 기사 {suffix}",
        summary="요약",
        body="본문",
        url=f"https://example.com/{suffix}",
        canonical_url=f"https://example.com/{suffix}",
        published_at=now,
        content_hash=suffix.ljust(64, "0")[:64],
        engagement=0,
    )


def _topic(now: datetime, suffix: str) -> Topic:
    return Topic(
        snapshot_at=now,
        category="politics",
        cluster_key=f"cluster-{suffix}",
        label=f"테스트 이슈 {suffix}",
        keywords="테스트",
        article_count=1,
        publisher_count=1,
        volume_score=1,
        growth_score=1,
        diversity_score=1,
        engagement_score=1,
        issue_score=1,
    )


def test_research_report_can_pipe_through_windows_cp949(monkeypatch, capsys):
    monkeypatch.setattr("progcons.cli.context", lambda: (object(), object()))
    monkeypatch.setattr(
        "progcons.cli.research_report",
        lambda _factory, _settings, limit: {"families": [{"label": "이슈⋯"}]},
    )

    research_report_command(limit=None)

    output = capsys.readouterr().out
    output.encode("cp949")
    assert json.loads(output)["families"][0]["label"] == "이슈⋯"


def test_research_analysis_stops_when_scored_family_target_is_reached(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'research-target.db'}"
    settings = Settings(database_url=database_url, research_cohort_target=1)
    factory = build_session_factory(database_url)
    summary = {"scored_families": 1, "ratio_families": 1}
    monkeypatch.setattr(
        "progcons.research_cohort.reconcile_research_families",
        lambda _factory, _settings: summary,
    )

    result = analyze_research_topics(factory, settings, gpt=object())

    assert result["attempted"] == 0
    assert result["target_reached"] is True
    assert result["remaining_scored_families"] == 0


def test_zero_severity_fills_two_score_target_even_without_ratio(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'research-ratio-target.db'}"
    settings = Settings(database_url=database_url, research_cohort_target=1)
    factory = build_session_factory(database_url)
    monkeypatch.setattr(
        "progcons.research_cohort.reconcile_research_families",
        lambda _factory, _settings: {"scored_families": 1, "ratio_families": 0},
    )

    result = analyze_research_topics(factory, settings, gpt=object())

    assert result["target_reached"] is True
    assert result["remaining_scored_families"] == 0
    assert result["ratio_families_after"] == 0
    assert result["scored_families_after"] == 1


@pytest.mark.parametrize(
    ("ratio", "band"),
    [
        (0, "expression_risk_much_higher"),
        (0.5, "expression_risk_higher"),
        (0.8, "similar_magnitude"),
        (1.25, "division_higher"),
        (2, "division_much_higher"),
        (None, None),
    ],
)
def test_division_severity_bands_are_explicit(ratio, band):
    assert division_severity_band(ratio) == band


def test_research_analysis_respects_active_failure_retry_window(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'research-ledger.db'}"
    settings = Settings(database_url=database_url, research_cohort_target=2)
    factory = build_session_factory(database_url)
    now = datetime.now(UTC)
    with session_scope(factory) as session:
        topic = _topic(now, "failed")
        session.add(topic)
        session.flush()
        family_key = "rf-active-failure"
        session.add(
            ResearchTopicFamily(
                family_key=family_key,
                category="politics",
                label=topic.label,
                representative_topic_id=topic.id,
                member_count=1,
                status="analysis_failed",
                dedup_version=settings.research_family_dedup_version,
                reason="temporary API failure",
                raw_comment_count=200,
                analyzed_comment_count=0,
                first_seen_at=now,
                last_seen_at=now,
            )
        )
        record_decision(
            session,
            settings,
            entity_type="research_family",
            entity_key=decision_entity_key("family", family_key),
            topic_id=topic.id,
            family_key=family_key,
            stage="research",
            reason_code="analysis_failed",
            title=topic.label,
            input_hash=decision_input_hash(family_key, "failed"),
        )

    summary = {"scored_families": 0, "ratio_families": 0}
    monkeypatch.setattr(
        "progcons.research_cohort.reconcile_research_families",
        lambda _factory, _settings: summary,
    )

    result = analyze_research_topics(factory, settings, gpt=object())

    assert result["attempted"] == 0
    assert result["decision_ledger_deferred_families"] == 1


def test_research_metric_scores_balanced_comments_and_persists_ci(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'research.db'}"
    settings = Settings(
        database_url=database_url,
        research_metric_version="division-severity-v4",
        research_judge_prompt_version="research-comment-judgement-v2",
        research_min_relevant_comments=4,
        research_min_orientation_comments=2,
        research_bootstrap_samples=40,
    )
    factory = build_session_factory(database_url)
    now = datetime.now(UTC)
    orientations = [
        "progressive",
        "progressive",
        "conservative",
        "conservative",
        "neutral",
        "neutral",
    ]
    with session_scope(factory) as session:
        article = _article("politics", "metric", now)
        session.add(article)
        session.flush()
        topic = _topic(now, "metric")
        session.add(topic)
        session.flush()
        session.add(TopicArticle(topic_id=topic.id, article_id=article.id))
        session.add(
            ResearchCohortTopic(
                topic_id=topic.id,
                topic_family_key="family-metric",
                category="politics",
                status="pending_analysis",
                raw_comment_count=len(orientations),
            )
        )
        for index, orientation in enumerate(orientations):
            comment = Comment(
                article_id=article.id,
                platform="test",
                external_id=f"comment-{index}",
                body=f"댓글 {index}",
                posted_at=now,
                like_count=index,
                reply_count=0,
                content_hash=f"comment-{index}".ljust(64, "0")[:64],
            )
            session.add(comment)
            session.flush()
            result = ResearchCommentStanceResult(
                comment_id=comment.id,
                issue_relevance=0.0 if index == 5 else 0.9,
                article_relevance=0.0 if index == 5 else 0.9,
                orientation=orientation,
                confidence=0.9,
                target="정책",
                stance="support" if orientation == "progressive" else "oppose",
                theme="복지" if orientation == "progressive" else "재정",
                keywords=["정책"],
                hostility_level=1 if index >= 2 else 0,
                personal_insult_level=1 if index == 3 else 0,
                group_attack_level=1 if index == 4 else 0,
                threat_level=1 if index == 5 else 0,
            )
            session.add(
                CommentAnalysisRecord(
                    topic_id=topic.id,
                    comment_id=comment.id,
                    content_hash=comment.content_hash,
                    model=settings.research_judge_model,
                    prompt_version=settings.research_judge_prompt_version,
                    result_json=result.model_dump_json(),
                )
            )
        topic_id = topic.id

    metric = compute_topic_metric(factory, settings, topic_id)

    assert metric.status == "scored"
    assert metric.n_relevant == 6
    assert metric.division_score is not None
    assert metric.division_ci_low is not None
    assert metric.severity_score is not None
    components = json.loads(metric.components_json)
    assert components["combined_severity_score"] == round(
        metric.division_score * metric.severity_score / 100, 4
    )
    assert components["n_article_relevant"] == 5
    assert components["off_topic_hostile_share"] > 0
    assert len(components["combined_severity_ci"]) == 2
    assert metric.severity_ci_high is not None
    assert division_severity_ratio(metric) == round(
        metric.division_score / metric.severity_score, 4
    )
    assert division_severity_band(division_severity_ratio(metric)) is not None
    with pytest.raises(ValueError, match="현재 연구 표본 판정"):
        compute_topic_metric(factory, settings, topic_id, comment_ids={999999})
    with session_scope(factory) as session:
        cohort = session.scalar(
            select(ResearchCohortTopic).where(ResearchCohortTopic.topic_id == topic_id)
        )
        assert cohort.status == "scored"

    summary = research_summary(factory, settings)
    assert summary["scored_families"] == 1
    assert summary["ratio_families"] == 1
    assert summary["mean_division_severity_ratio"] == division_severity_ratio(metric)
    other_judge = settings.model_copy(update={"research_judge_model": "different-judge"})
    assert research_summary(factory, other_judge)["ratio_families"] == 0
    with session_scope(factory) as session:
        quiet_topic = _topic(now + timedelta(hours=1), "quiet")
        session.add(quiet_topic)
        session.flush()
        session.add(
            ResearchTopicFamily(
                family_key="rf-quiet",
                category="politics",
                label=quiet_topic.label,
                representative_topic_id=quiet_topic.id,
                member_count=1,
                status="scored",
                dedup_version=settings.research_family_dedup_version,
                raw_comment_count=6,
                analyzed_comment_count=6,
                first_seen_at=now,
                last_seen_at=now,
            )
        )
        session.add(
            TopicPolarizationMetric(
                topic_id=quiet_topic.id,
                input_hash="f" * 64,
                metric_version=settings.research_metric_version,
                status="scored",
                n_total=6,
                n_relevant=6,
                n_progressive=3,
                n_conservative=3,
                n_neutral=0,
                division_score=10.0,
                severity_score=0.0,
                components_json=json.dumps(
                    {
                        "model": settings.research_judge_model,
                        "prompt_version": settings.research_judge_prompt_version,
                        "sampling_version": settings.research_sampling_version,
                        "combined_severity_score": 0.0,
                    }
                ),
            )
        )
    with_zero = research_summary(factory, settings)
    assert with_zero["scored_families"] == 2
    assert with_zero["ratio_families"] == 1
    assert with_zero["zero_severity_families"] == 1
    assert with_zero["mean_division_severity_ratio"] == division_severity_ratio(metric)
    assert summary["remaining_scored_families"] == settings.research_cohort_target - 1


def test_register_latest_topics_reuses_family_for_shared_article(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'families.db'}"
    settings = Settings(database_url=database_url, research_min_relevant_comments=1)
    factory = build_session_factory(database_url)
    now = datetime.now(UTC)
    with session_scope(factory) as session:
        article = _article("politics", "shared", now)
        session.add(article)
        session.flush()
        for suffix in ("first", "second"):
            topic = _topic(now, suffix)
            session.add(topic)
            session.flush()
            session.add(TopicArticle(topic_id=topic.id, article_id=article.id))
        session.add(
            Comment(
                article_id=article.id,
                platform="test",
                external_id="shared-comment",
                body="댓글",
                posted_at=now,
                content_hash="shared-comment".ljust(64, "0")[:64],
            )
        )

    result = register_latest_topics(factory, settings)

    assert result["registered"] == 2
    assert result["unique_families"] == 1


def test_raw_comment_gate_is_separate_from_relevant_comment_gate(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'raw-gate.db'}"
    settings = Settings(
        database_url=database_url,
        research_min_raw_comments=2,
        research_min_relevant_comments=1,
    )
    factory = build_session_factory(database_url)
    now = datetime.now(UTC)
    with session_scope(factory) as session:
        article = _article("politics", "raw-gate", now)
        session.add(article)
        session.flush()
        topic = _topic(now, "raw-gate")
        session.add(topic)
        session.flush()
        session.add(TopicArticle(topic_id=topic.id, article_id=article.id))
        session.add(
            Comment(
                article_id=article.id,
                platform="test",
                external_id="raw-gate-1",
                body="첫 댓글",
                posted_at=now,
                content_hash="raw-gate-1".ljust(64, "0")[:64],
            )
        )
        topic_id = topic.id

    result = register_latest_topics(factory, settings)

    assert result["minimum_raw_comments"] == 2
    assert result["minimum_relevant_comments"] == 1
    with session_scope(factory) as session:
        cohort = session.scalar(
            select(ResearchCohortTopic).where(ResearchCohortTopic.topic_id == topic_id)
        )
        assert cohort.status == "insufficient_raw_comments"
        article_id = session.scalar(
            select(TopicArticle.article_id).where(TopicArticle.topic_id == topic_id)
        )
        session.add(
            Comment(
                article_id=article_id,
                platform="test",
                external_id="raw-gate-2",
                body="두 번째 댓글",
                posted_at=now,
                content_hash="raw-gate-2".ljust(64, "0")[:64],
            )
        )

    reconcile_research_families(factory, settings)

    with session_scope(factory) as session:
        cohort = session.scalar(
            select(ResearchCohortTopic).where(ResearchCohortTopic.topic_id == topic_id)
        )
        assert cohort.status == "pending_analysis"


def test_reconcile_merges_semantically_same_topics_without_shared_article(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'semantic-families.db'}"
    settings = Settings(
        database_url=database_url,
        research_min_relevant_comments=1,
        research_family_similarity_threshold=0.75,
    )
    factory = build_session_factory(database_url)
    now = datetime.now(UTC)
    topic_ids: list[int] = []
    with session_scope(factory) as session:
        rows = [
            (
                now,
                "정부 주택 공급 확대 정책 발표",
                "정부 주택 공급 확대 정책 발표와 수도권 대책",
                "housing-a",
            ),
            (
                now + timedelta(hours=3),
                "정부 주택 공급 확대 정책 발표",
                "수도권 주택 공급 확대 정부 대책 발표",
                "housing-b",
            ),
            (
                now + timedelta(hours=3),
                "국회 인공지능 규제 법안 논의",
                "인공지능 규제 법안 국회 논의 시작",
                "ai-law",
            ),
        ]
        for snapshot_at, label, title, suffix in rows:
            article = _article("politics", suffix, snapshot_at)
            article.title = title
            session.add(article)
            session.flush()
            topic = _topic(snapshot_at, suffix)
            topic.label = label
            topic.keywords = label
            session.add(topic)
            session.flush()
            session.add(TopicArticle(topic_id=topic.id, article_id=article.id))
            session.add(
                ResearchCohortTopic(
                    topic_id=topic.id,
                    topic_family_key=f"legacy-{topic.id}",
                    category=topic.category,
                    status="pending_analysis",
                    raw_comment_count=1,
                )
            )
            session.add(
                Comment(
                    article_id=article.id,
                    platform="test",
                    external_id=f"semantic-comment-{suffix}",
                    body="댓글",
                    posted_at=snapshot_at,
                    content_hash=f"semantic-{suffix}".ljust(64, "0")[:64],
                )
            )
            topic_ids.append(topic.id)

    result = reconcile_research_families(factory, settings)

    assert result["total_records"] == 3
    assert result["unique_families"] == 2
    assert result["merged_records"] == 1
    with session_scope(factory) as session:
        families = list(session.scalars(select(ResearchTopicFamily)))
        assert sorted(family.member_count for family in families) == [1, 2]
        first = session.scalar(
            select(ResearchCohortTopic).where(ResearchCohortTopic.topic_id == topic_ids[0])
        )
        second = session.scalar(
            select(ResearchCohortTopic).where(ResearchCohortTopic.topic_id == topic_ids[1])
        )
        third = session.scalar(
            select(ResearchCohortTopic).where(ResearchCohortTopic.topic_id == topic_ids[2])
        )
        assert first.topic_family_key == second.topic_family_key
        assert first.topic_family_key != third.topic_family_key


def test_stratified_research_comments_balance_articles_and_are_deterministic(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'stratified.db'}"
    factory = build_session_factory(database_url)
    now = datetime.now(UTC)
    with session_scope(factory) as session:
        articles = [_article("politics", f"sample-{index}", now) for index in range(2)]
        session.add_all(articles)
        session.flush()
        for article in articles:
            for index in range(10):
                session.add(
                    Comment(
                        article_id=article.id,
                        platform="test",
                        external_id=f"sample-{article.id}-{index}",
                        body=f"댓글 {index}",
                        posted_at=now + timedelta(minutes=index),
                        like_count=100 - index,
                        content_hash=f"sample-{article.id}-{index}".ljust(64, "0")[:64],
                    )
                )
        session.flush()
        first = stratified_topic_comments(
            session,
            77,
            [article.id for article in articles],
            8,
            engagement_fraction=0.5,
        )
        second = stratified_topic_comments(
            session,
            77,
            [article.id for article in articles],
            8,
            engagement_fraction=0.5,
        )

    assert [item.id for item in first] == [item.id for item in second]
    assert Counter(item.article_id for item in first) == {
        articles[0].id: 4,
        articles[1].id: 4,
    }
    assert any(item.like_count < 95 for item in first)
