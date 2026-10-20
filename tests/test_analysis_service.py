import json
from datetime import UTC, datetime

from sqlalchemy import func, select

from progcons.analysis_schemas import (
    ArticleAnalysisOutput,
    Claim,
    Entity,
    NumberFact,
    SourceDifference,
    SupportedStatement,
    TimelineEvent,
    TopicAnalysisOutput,
    Uncertainty,
    VerificationCheck,
    VerificationOutput,
)
from progcons.analysis_service import ArticleAnalysisWorkflow
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.models import (
    Article,
    ArticleAnalysisRecord,
    Topic,
    TopicAnalysisRecord,
    TopicArticle,
)


class FakeGPT:
    def __init__(self):
        self.calls: list[type] = []

    def parse(self, *, model, system_prompt, user_input, schema):
        self.calls.append(schema)
        if schema is ArticleAnalysisOutput:
            return ArticleAnalysisOutput(
                one_line=SupportedStatement(statement="정책 발표 기사다.", evidence_ids=["P001"]),
                key_facts=[SupportedStatement(statement="정책이 발표됐다.", evidence_ids=["P001"])],
                why_it_matters=[
                    SupportedStatement(statement="일정 확인이 필요하다.", evidence_ids=["P001"])
                ],
                claims=[
                    Claim(
                        speaker="정부",
                        statement="정책을 추진한다.",
                        claim_type="proposal",
                        evidence_ids=["P001"],
                    )
                ],
                numbers=[
                    NumberFact(value="100", unit="호", context="공급 목표", evidence_ids=["P001"])
                ],
                entities=[Entity(name="정부", entity_type="organization")],
                uncertainties=[
                    Uncertainty(question="착공 시점은?", reason="본문에 없음", evidence_ids=[])
                ],
            )
        if schema is TopicAnalysisOutput:
            payload = json.loads(user_input)
            article_id = payload["articles"][0]["article_id"]
            evidence_id = f"A{article_id}:P001"
            return TopicAnalysisOutput(
                brief=SupportedStatement(
                    statement="공급 정책이 발표됐다.", evidence_ids=[evidence_id]
                ),
                key_takeaways=[
                    SupportedStatement(
                        statement="목표 물량이 제시됐다.", evidence_ids=[evidence_id]
                    )
                ],
                agreed_facts=[
                    SupportedStatement(statement="정부 발표가 있었다.", evidence_ids=[evidence_id])
                ],
                disputed_points=[],
                open_questions=[
                    Uncertainty(question="착공 시점은?", reason="미공개", evidence_ids=[])
                ],
                timeline=[
                    TimelineEvent(
                        occurred_at="2026-09-19", event="정책 발표", evidence_ids=[evidence_id]
                    )
                ],
                source_differences=[
                    SourceDifference(
                        article_id=article_id,
                        publisher="A일보",
                        emphasis="목표 물량",
                        evidence_ids=[evidence_id],
                    )
                ],
            )
        if schema is VerificationOutput:
            return VerificationOutput(
                checks=[
                    VerificationCheck(
                        result_path="brief",
                        supported=True,
                        reason="원문이 직접 지지함",
                        evidence_ids=["A1:P001"],
                    )
                ],
                unsupported_paths=[],
                overall_status="pass",
            )
        raise AssertionError(f"unexpected schema: {schema}")


class MistypedTopicEvidenceGPT(FakeGPT):
    def parse(self, *, model, system_prompt, user_input, schema):
        if schema is not TopicAnalysisOutput:
            return super().parse(
                model=model,
                system_prompt=system_prompt,
                user_input=user_input,
                schema=schema,
            )
        self.calls.append(schema)
        payload = json.loads(user_input)
        article_id = payload["articles"][0]["article_id"]
        invalid_article_id = int(str(article_id).replace("8", "6", 1))
        evidence_id = f"A{invalid_article_id}:P001"
        return TopicAnalysisOutput(
            brief=SupportedStatement(statement="공급 정책이 발표됐다.", evidence_ids=[evidence_id]),
            key_takeaways=[],
            agreed_facts=[],
            disputed_points=[],
            open_questions=[],
            timeline=[],
            source_differences=[
                SourceDifference(
                    article_id=invalid_article_id,
                    publisher="A일보",
                    emphasis="목표 물량",
                    evidence_ids=[evidence_id],
                )
            ],
        )


def seed(factory, *, article_id: int | None = None):
    with session_scope(factory) as session:
        article = Article(
            id=article_id,
            source_id="demo",
            source_kind="rss",
            publisher="A일보",
            category="economy",
            title="정부 주택 공급 정책 발표",
            summary="공급 목표가 발표됐다.",
            body="정부는 주택 100호 공급 정책을 발표했다. 구체적인 착공 시점은 공개하지 않았다.",
            url="https://example.com/1",
            canonical_url="https://example.com/1",
            published_at=datetime.now(UTC),
            content_hash="a" * 64,
            engagement=0,
        )
        session.add(article)
        session.flush()
        topic = Topic(
            category="economy",
            cluster_key="demo",
            label="주택 공급 정책",
            keywords="주택, 공급",
            article_count=1,
            publisher_count=1,
            volume_score=1,
            growth_score=1,
            diversity_score=1,
            engagement_score=0,
            issue_score=0.8,
        )
        session.add(topic)
        session.flush()
        session.add(TopicArticle(topic_id=topic.id, article_id=article.id))
        return topic.id


def test_topic_analysis_reads_collected_articles_and_uses_cache(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'analysis.db'}"
    settings = Settings(
        database_url=database_url,
        openai_api_key="test",
        openai_extract_model="fake-extract",
        openai_synthesis_model="fake-synthesis",
        openai_verify_model="fake-verify",
    )
    factory = build_session_factory(database_url)
    topic_id = seed(factory)
    fake = FakeGPT()
    workflow = ArticleAnalysisWorkflow(settings, factory, fake)

    first = workflow.analyze_topic(topic_id)
    second = workflow.analyze_topic(topic_id)

    assert first.analysis.brief.statement == "공급 정책이 발표됐다."
    assert second.verification.overall_status == "pass"
    assert len(fake.calls) == 3
    with session_scope(factory) as session:
        assert session.scalar(select(func.count()).select_from(ArticleAnalysisRecord)) == 1
        assert session.scalar(select(func.count()).select_from(TopicAnalysisRecord)) == 1


def test_topic_analysis_repairs_unique_article_id_typo_without_second_synthesis(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'analysis-repair.db'}"
    settings = Settings(
        database_url=database_url,
        openai_api_key="test",
        openai_extract_model="fake-extract",
        openai_synthesis_model="fake-synthesis",
        openai_verify_model="fake-verify",
    )
    factory = build_session_factory(database_url)
    topic_id = seed(factory, article_id=38565)
    fake = MistypedTopicEvidenceGPT()
    progress_events: list[dict] = []
    workflow = ArticleAnalysisWorkflow(
        settings,
        factory,
        fake,
        progress=progress_events.append,
    )

    result = workflow.analyze_topic(topic_id)

    assert result.analysis.brief.evidence_ids == ["A38565:P001"]
    assert result.analysis.source_differences[0].article_id == 38565
    assert fake.calls.count(TopicAnalysisOutput) == 1
    assert any("A36565:P001 → A38565:P001" in item["message"] for item in progress_events)


def test_two_agents_sharing_an_article_commit_one_consistent_cache(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'shared.db'}")
    factory = build_session_factory(settings.database_url)
    seed(factory)
    with session_scope(factory) as session:
        article = session.scalar(select(Article))
    barrier = Barrier(2)
    class RacingGPT(FakeGPT):
        def parse(self, **kwargs):
            result = super().parse(**kwargs)
            barrier.wait(timeout=10)  # Both callers miss the cache before either can store it.
            return result
    def analyze(_):
        return ArticleAnalysisWorkflow(settings, factory, RacingGPT()).analyze_article(article)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(analyze, range(2)))
    assert results[0].record_id == results[1].record_id
    assert results[0].analysis == results[1].analysis
    with session_scope(factory) as session:
        assert session.scalar(select(func.count()).select_from(ArticleAnalysisRecord)) == 1
