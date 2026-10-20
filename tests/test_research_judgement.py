import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from progcons.analysis_schemas import (
    CommentBatchAnalysisOutput,
    CommentStanceResult,
    ResearchCommentBatchAnalysisOutput,
    ResearchCommentStanceResult,
)


def test_research_article_relevance_is_absent_from_publication_schema():
    assert "article_relevance" not in CommentStanceResult.model_fields
    assert "article_relevance" in ResearchCommentStanceResult.model_fields
    assert "article_relevance" not in CommentStanceResult.model_json_schema()["properties"]
    assert "article_relevance" in ResearchCommentStanceResult.model_json_schema()["required"]
    assert CommentBatchAnalysisOutput.model_fields["results"].annotation != (
        ResearchCommentBatchAnalysisOutput.model_fields["results"].annotation
    )
    old_public_record = {
        "comment_id": 1,
        "issue_relevance": 0.9,
        "article_relevance": None,
        "orientation": "neutral",
        "confidence": 0.9,
        "target": "기사",
        "stance": "unclear",
        "theme": "기사",
        "keywords": [],
    }
    assert CommentStanceResult.model_validate(old_public_record).comment_id == 1
    with pytest.raises(ValidationError):
        ResearchCommentStanceResult.model_validate(old_public_record)


from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.models import (
    Article,
    ArticleAnalysisRecord,
    ArticleFramingRecord,
    Comment,
    CommentAnalysisRecord,
    ResearchAnalysisJob,
    Topic,
    TopicArticle,
    TopicOpinionRecord,
    TopicPolarizationMetric,
)
from progcons.research_cohort import (
    analyze_research_topics,
    register_topic_ids,
    repair_missing_research_metrics,
    research_report,
    research_summary,
)
from progcons.research_judgement import ResearchJudgementWorkflow
from progcons.research_worker import run_research_worker


class FakeResearchGPT:
    def __init__(self, *, all_progressive=False):
        self.calls: list[type] = []
        self.all_progressive = all_progressive

    def parse(self, *, model, system_prompt, user_input, schema):
        self.calls.append(schema)
        assert schema is ResearchCommentBatchAnalysisOutput
        payload = json.loads(user_input)
        assert {comment["article_id"] for comment in payload["comments"]} == {
            article["article_id"] for article in payload["articles"]
        }
        assert all(
            article["context_type"] in {"body", "body_excerpt", "summary"}
            for article in payload["articles"]
        )
        results = []
        for index, comment in enumerate(payload["comments"]):
            orientation = (
                "progressive" if self.all_progressive or index % 2 == 0 else "conservative"
            )
            results.append(
                ResearchCommentStanceResult(
                    comment_id=comment["comment_id"],
                    issue_relevance=0.95,
                    article_relevance=0.9,
                    orientation=orientation,
                    confidence=0.95,
                    target="정책",
                    stance="support" if orientation == "progressive" else "oppose",
                    theme="정책 방향",
                    keywords=["정책"],
                    hostility_level=0,
                    personal_insult_level=0,
                    group_attack_level=0,
                    threat_level=0,
                )
            )
        return ResearchCommentBatchAnalysisOutput(results=results)


@pytest.mark.parametrize("one_sided", [False, True])
def test_lightweight_research_worker_only_calls_comment_judge(tmp_path, one_sided):
    database_url = f"sqlite:///{tmp_path / 'research-judge.db'}"
    settings = Settings(
        _env_file=None,
        database_url=database_url,
        research_min_raw_comments=2,
        research_min_relevant_comments=2,
        research_min_orientation_comments=1,
        research_bootstrap_samples=10,
        research_cohort_target=2,
        research_topics_per_run=1,
        research_comment_batch_size=2,
    )
    factory = build_session_factory(database_url)
    now = datetime.now(UTC)
    with session_scope(factory) as session:
        article = Article(
            source_id="test",
            source_kind="rss",
            publisher="테스트일보",
            category="politics",
            title="복지 정책 개편 발표",
            summary="요약",
            body="기사 본문",
            url="https://example.com/research",
            canonical_url="https://example.com/research",
            published_at=now,
            content_hash="a" * 64,
            engagement=2,
        )
        session.add(article)
        session.flush()
        topic = Topic(
            snapshot_at=now,
            category="politics",
            cluster_key="research-light",
            label="복지 정책 개편 논쟁",
            keywords="복지 정책 재정",
            article_count=1,
            publisher_count=1,
            volume_score=1,
            growth_score=1,
            diversity_score=1,
            engagement_score=1,
            issue_score=1,
        )
        session.add(topic)
        session.flush()
        session.add(TopicArticle(topic_id=topic.id, article_id=article.id))
        for index in range(2):
            session.add(
                Comment(
                    article_id=article.id,
                    platform="test",
                    external_id=f"research-{index}",
                    body=f"연구 댓글 {index}",
                    posted_at=now,
                    like_count=index,
                    reply_count=0,
                    content_hash=f"research-{index}".ljust(64, "0")[:64],
                )
            )
        topic_id = topic.id

    register_topic_ids(factory, settings, [topic_id])
    gpt = FakeResearchGPT(all_progressive=one_sided)
    result = analyze_research_topics(factory, settings, gpt, limit=1)

    assert result["attempted"] == 1
    assert result["api_batches"] == 1
    assert result["completed"] == [topic_id]
    assert result["results"][0]["status"] == ("one_sided" if one_sided else "scored")
    assert result["results"][0]["division_score"] is not None
    assert result["results"][0]["severity_score"] is not None
    assert result["results"][0]["combined_severity_score"] == 0.0
    if one_sided:
        assert result["results"][0]["n_conservative"] == 0
        assert "보수 0개" in result["results"][0]["reason"]
        summary = research_summary(factory, settings)
        assert summary["scored_families"] == 1
        assert summary["ratio_families"] == 0
        assert summary["zero_severity_families"] == 1
        assert summary["remaining_scored_families"] == 1
        assert summary["scored_status_counts"] == {"one_sided": 1}
        report = research_report(factory, settings)
        assert report["families"][0]["included_in_mean"] is True
        assert report["families"][0]["included_in_ratio_mean"] is False
        assert report["summary"]["mean_division_score"] > 0.0
        assert report["summary"]["mean_combined_severity_score"] == 0.0
        assert report["families"][0]["metric"]["division_severity_ratio"] is None
        with session_scope(factory) as session:
            old_metric = session.scalar(select(TopicPolarizationMetric))
            old_metric.division_score = None  # Stored under the previous one-sided policy.
        assert research_summary(factory, settings)["scored_families"] == 0
        repair_gpt = FakeResearchGPT()
        repaired_run = analyze_research_topics(factory, settings, repair_gpt, limit=1)
        assert repaired_run["metric_repair"]["repaired_topic_ids"] == [topic_id]
        assert repaired_run["attempted"] == 0
        assert repair_gpt.calls == []
        assert research_summary(factory, settings)["scored_families"] == 1
    assert gpt.calls == [ResearchCommentBatchAnalysisOutput]
    with session_scope(factory) as session:
        assert session.scalar(select(func.count(ArticleAnalysisRecord.id))) == 0
        assert session.scalar(select(func.count(ArticleFramingRecord.id))) == 0
        assert session.scalar(select(func.count(TopicOpinionRecord.id))) == 0
        records = list(session.scalars(select(CommentAnalysisRecord)))
        jobs = list(session.scalars(select(ResearchAnalysisJob)))
    assert len(records) == 2
    assert all(record.model == settings.research_judge_model for record in records)
    assert all(
        record.prompt_version == settings.research_judge_prompt_version for record in records
    )
    assert len(jobs) == 1
    assert jobs[0].status == "completed"

    cached_gpt = FakeResearchGPT()
    workflow = ResearchJudgementWorkflow(settings, factory, cached_gpt)
    cached_result = workflow.analyze(workflow.prepare(topic_id))
    assert cached_result.cached_comments == 2
    assert cached_result.api_batches == 0
    assert cached_gpt.calls == []
    if one_sided:
        with session_scope(factory) as session:
            session.scalar(select(TopicPolarizationMetric)).division_score = None
            session.delete(
                session.scalar(select(CommentAnalysisRecord).order_by(CommentAnalysisRecord.id))
            )
        repair = repair_missing_research_metrics(factory, settings)
        assert repair["repaired_topic_ids"] == []
        assert "현재 연구 표본 판정" in repair["skipped_topic_ids"][topic_id]
        with session_scope(factory) as session:
            assert session.scalar(select(TopicPolarizationMetric)).division_score is None


def test_research_worker_skips_when_global_lock_is_held(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'research-lock.db'}"
    settings = Settings(_env_file=None, database_url=database_url)
    factory = build_session_factory(database_url)

    @contextmanager
    def unavailable_lock(_factory, _name):
        yield False

    monkeypatch.setattr("progcons.research_worker.advisory_lock", unavailable_lock)

    result = run_research_worker(settings, factory, gpt=FakeResearchGPT())

    assert result["status"] == "skipped"
    assert "이미 실행 중" in result["reason"]


def test_research_prepare_prioritizes_comment_rich_article_over_newest(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'research-priority.db'}"
    settings = Settings(
        _env_file=None,
        database_url=database_url,
        analysis_max_articles=1,
        research_min_raw_comments=2,
        research_min_relevant_comments=2,
    )
    factory = build_session_factory(database_url)
    now = datetime.now(UTC)
    with session_scope(factory) as session:
        newest = Article(
            source_id="test",
            source_kind="rss",
            publisher="최신일보",
            category="politics",
            title="최신이지만 댓글 없는 기사",
            summary="요약",
            body="기사 본문",
            url="https://example.com/newest-empty",
            canonical_url="https://example.com/newest-empty",
            published_at=now,
            content_hash="n" * 64,
            engagement=0,
        )
        rich = Article(
            source_id="test",
            source_kind="rss",
            publisher="댓글일보",
            category="politics",
            title="조금 오래됐지만 댓글 많은 기사",
            summary="요약",
            body="기사 본문",
            url="https://example.com/older-rich",
            canonical_url="https://example.com/older-rich",
            published_at=now - timedelta(hours=1),
            content_hash="r" * 64,
            engagement=2,
        )
        session.add_all([newest, rich])
        session.flush()
        topic = Topic(
            snapshot_at=now,
            category="politics",
            cluster_key="research-priority",
            label="연구 기사 우선순위",
            keywords="연구 댓글",
            article_count=2,
            publisher_count=2,
            volume_score=1,
            growth_score=1,
            diversity_score=1,
            engagement_score=1,
            issue_score=1,
        )
        session.add(topic)
        session.flush()
        session.add_all(
            [
                TopicArticle(topic_id=topic.id, article_id=newest.id),
                TopicArticle(topic_id=topic.id, article_id=rich.id),
            ]
        )
        for index in range(2):
            session.add(
                Comment(
                    article_id=rich.id,
                    platform="test",
                    external_id=f"priority-{index}",
                    body=f"연구 댓글 {index}",
                    posted_at=now,
                    like_count=index,
                    reply_count=0,
                    content_hash=f"priority-{index}".ljust(64, "0")[:64],
                )
            )
        topic_id = topic.id

    prepared = ResearchJudgementWorkflow(settings, factory, FakeResearchGPT()).prepare(topic_id)
    registration = register_topic_ids(factory, settings, [topic_id])

    assert prepared.article_titles == ["조금 오래됐지만 댓글 많은 기사"]
    assert len(prepared.comments) == 2
    assert registration["family_status_counts"] == {"pending_analysis": 1}


def test_research_worker_does_not_complete_job_for_empty_input(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'research-empty.db'}"
    settings = Settings(
        _env_file=None,
        database_url=database_url,
        research_min_raw_comments=1,
        research_min_relevant_comments=1,
        research_min_orientation_comments=1,
    )
    factory = build_session_factory(database_url)
    now = datetime.now(UTC)
    with session_scope(factory) as session:
        article = Article(
            source_id="test",
            source_kind="rss",
            publisher="빈일보",
            category="politics",
            title="댓글 없는 기사",
            summary="요약",
            body="기사 본문",
            url="https://example.com/empty",
            canonical_url="https://example.com/empty",
            published_at=now,
            content_hash="e" * 64,
            engagement=0,
        )
        session.add(article)
        session.flush()
        topic = Topic(
            snapshot_at=now,
            category="politics",
            cluster_key="research-empty",
            label="댓글 없는 연구 후보",
            keywords="빈 표본",
            article_count=1,
            publisher_count=1,
            volume_score=1,
            growth_score=1,
            diversity_score=1,
            engagement_score=0,
            issue_score=1,
        )
        session.add(topic)
        session.flush()
        session.add(TopicArticle(topic_id=topic.id, article_id=article.id))
        topic_id = topic.id

    registration = register_topic_ids(factory, settings, [topic_id])
    result = analyze_research_topics(factory, settings, FakeResearchGPT(), limit=1)

    assert registration["family_status_counts"] == {"insufficient_raw_comments": 1}
    assert result["selected_families"] == 0
    assert result["completed"] == []
    with session_scope(factory) as session:
        assert session.scalar(select(func.count(ResearchAnalysisJob.id))) == 0


def test_research_time_budget_stops_before_starting_next_family(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'research-budget.db'}"
    settings = Settings(
        _env_file=None,
        database_url=database_url,
        research_min_raw_comments=2,
        research_min_relevant_comments=2,
        research_min_orientation_comments=1,
        research_bootstrap_samples=10,
        research_cohort_target=5,
        research_topics_per_run=2,
        research_comment_batch_size=2,
        research_max_runtime_minutes=40,
    )
    factory = build_session_factory(database_url)
    now = datetime.now(UTC)
    topic_ids = []
    with session_scope(factory) as session:
        for topic_index, category in enumerate(("politics", "economy")):
            article = Article(
                source_id="test",
                source_kind="rss",
                publisher="테스트일보",
                category=category,
                title=f"서로 다른 정책 발표 {topic_index}",
                summary="요약",
                body="기사 본문",
                url=f"https://example.com/budget-{topic_index}",
                canonical_url=f"https://example.com/budget-{topic_index}",
                published_at=now,
                content_hash=str(topic_index) * 64,
                engagement=2,
            )
            session.add(article)
            session.flush()
            topic = Topic(
                snapshot_at=now,
                category=category,
                cluster_key=f"research-budget-{topic_index}",
                label=f"서로 다른 정책 논쟁 {topic_index}",
                keywords=f"정책 {topic_index}",
                article_count=1,
                publisher_count=1,
                volume_score=1,
                growth_score=1,
                diversity_score=1,
                engagement_score=1,
                issue_score=1,
            )
            session.add(topic)
            session.flush()
            session.add(TopicArticle(topic_id=topic.id, article_id=article.id))
            for comment_index in range(2):
                session.add(
                    Comment(
                        article_id=article.id,
                        platform="test",
                        external_id=f"budget-{topic_index}-{comment_index}",
                        body=f"정책 댓글 {topic_index}-{comment_index}",
                        posted_at=now,
                        like_count=comment_index,
                        reply_count=0,
                        content_hash=(f"budget-{topic_index}-{comment_index}" + "0" * 64)[:64],
                    )
                )
            topic_ids.append(topic.id)

    register_topic_ids(factory, settings, topic_ids)
    clock = iter((0.0, 2_500.0, 2_500.0))
    monkeypatch.setattr("progcons.research_cohort.time.monotonic", lambda: next(clock))

    result = analyze_research_topics(factory, settings, FakeResearchGPT(), limit=2)

    assert result["selected_families"] == 2
    assert result["attempted_families"] == 1
    assert result["stopped_by_time_budget"] is True
    with session_scope(factory) as session:
        assert session.scalar(select(func.count(ResearchAnalysisJob.id))) == 1


def test_analyze_research_repairs_third_of_five_during_run(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'research-five.db'}"
    settings = Settings(
        _env_file=None,
        database_url=database_url,
        research_min_raw_comments=2,
        research_min_relevant_comments=2,
        research_min_orientation_comments=1,
        research_bootstrap_samples=10,
        research_cohort_target=5,
        research_topics_per_run=5,
        research_comment_batch_size=2,
    )
    factory = build_session_factory(database_url)
    now = datetime.now(UTC)
    topic_ids = []
    with session_scope(factory) as session:
        for index in range(5):
            article = Article(
                source_id="test",
                source_kind="rss",
                publisher="테스트일보",
                category="politics",
                title=f"서로 다른 법안 {index}",
                summary="요약",
                body="본문",
                url=f"https://example.com/five-{index}",
                canonical_url=f"https://example.com/five-{index}",
                published_at=now,
                content_hash=f"five-{index}".ljust(64, "0"),
                engagement=2,
            )
            session.add(article)
            session.flush()
            topic = Topic(
                snapshot_at=now,
                category="politics",
                cluster_key=f"five-{index}",
                label=f"서로 다른 법안 논의 {index}",
                keywords=f"법안 {index}",
                article_count=1,
                publisher_count=1,
                volume_score=1,
                growth_score=1,
                diversity_score=1,
                engagement_score=1,
                issue_score=1,
            )
            session.add(topic)
            session.flush()
            session.add(TopicArticle(topic_id=topic.id, article_id=article.id))
            for comment_index in range(2):
                session.add(
                    Comment(
                        article_id=article.id,
                        platform="test",
                        external_id=f"five-{index}-{comment_index}",
                        body=f"법안 {index} 댓글 {comment_index}",
                        posted_at=now,
                        like_count=comment_index,
                        reply_count=0,
                        content_hash=f"five-{index}-{comment_index}".ljust(64, "0"),
                    )
                )
            topic_ids.append(topic.id)
    register_topic_ids(factory, settings, topic_ids)
    from progcons import research_cohort

    actual_compute = research_cohort.compute_topic_metric
    calls = []

    def transient_null(*args, **kwargs):
        metric = actual_compute(*args, **kwargs)
        calls.append(metric.topic_id)
        if metric.topic_id == topic_ids[2] and calls.count(metric.topic_id) == 1:
            metric.division_score = None  # Detached return object; retry uses stored judgments.
        return metric

    monkeypatch.setattr(research_cohort, "compute_topic_metric", transient_null)
    result = analyze_research_topics(factory, settings, FakeResearchGPT(), limit=5)

    assert result["completed"] == topic_ids
    assert result["metric_recomputed_topic_ids"] == [topic_ids[2]]
    assert result["failed"] == {}
    assert result["scored_families_after"] == 5
    assert calls.count(topic_ids[2]) == 2
    with session_scope(factory) as session:
        assert session.scalar(select(func.count(ResearchAnalysisJob.id))) == 5
        assert all(
            job.status == "completed" for job in session.scalars(select(ResearchAnalysisJob))
        )
