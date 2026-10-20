import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from progcons.analysis_schemas import (
    ArticleAnalysisOutput,
    ArticleFramingOutput,
    ArticlePerspectiveClaim,
    Claim,
    CommentBatchAnalysisOutput,
    CommentStanceResult,
    Entity,
    FramingDimension,
    IssueStanceAxis,
    NumberFact,
    SourceDifference,
    SupportedStatement,
    TimelineEvent,
    TopicAnalysisOutput,
    TopicFramingOutput,
    TopicPerspectiveClaim,
    Uncertainty,
    VerificationCheck,
    VerificationOutput,
)
from progcons.comment_schemas import CommentImportItem
from progcons.comments import import_comments
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.evidence import EvidenceParagraph
from progcons.models import (
    Article,
    ArticleFramingRecord,
    CommentAnalysisRecord,
    Topic,
    TopicArticle,
    TopicOpinionRecord,
)
from progcons.opinion_service import FramingWork, OpinionAnalysisWorkflow


class FakeOpinionGPT:
    def __init__(self):
        self.calls: list[type] = []

    def parse(self, *, model, system_prompt, user_input, schema):
        self.calls.append(schema)
        if schema is ArticleAnalysisOutput:
            return ArticleAnalysisOutput(
                one_line=SupportedStatement(statement="외교 정책 기사다.", evidence_ids=["P001"]),
                key_facts=[
                    SupportedStatement(statement="정부가 협상을 제안했다.", evidence_ids=["P001"])
                ],
                why_it_matters=[
                    SupportedStatement(statement="안보 논쟁과 관련된다.", evidence_ids=["P001"])
                ],
                claims=[
                    Claim(
                        speaker="정부",
                        statement="협상을 추진한다.",
                        claim_type="proposal",
                        evidence_ids=["P001"],
                    )
                ],
                numbers=[NumberFact(value="1", unit="회", context="협상", evidence_ids=["P001"])],
                entities=[Entity(name="정부", entity_type="organization")],
                uncertainties=[
                    Uncertainty(question="결과는?", reason="아직 없음", evidence_ids=[])
                ],
            )
        if schema is TopicAnalysisOutput:
            article_id = json.loads(user_input)["articles"][0]["article_id"]
            evidence_id = f"A{article_id}:P001"
            return TopicAnalysisOutput(
                brief=SupportedStatement(statement="협상 제안 이슈다.", evidence_ids=[evidence_id]),
                key_takeaways=[
                    SupportedStatement(
                        statement="협상과 안보가 쟁점이다.", evidence_ids=[evidence_id]
                    )
                ],
                agreed_facts=[
                    SupportedStatement(statement="협상 제안이 있었다.", evidence_ids=[evidence_id])
                ],
                disputed_points=[
                    SupportedStatement(statement="대응 강도가 갈린다.", evidence_ids=[evidence_id])
                ],
                open_questions=[],
                timeline=[
                    TimelineEvent(
                        occurred_at="2026-09-19", event="제안", evidence_ids=[evidence_id]
                    )
                ],
                source_differences=[
                    SourceDifference(
                        article_id=article_id,
                        publisher="A일보",
                        emphasis="협상",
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
                        reason="직접 지지",
                        evidence_ids=["A1:P001"],
                    )
                ],
                unsupported_paths=[],
                overall_status="pass",
            )
        if schema is ArticleFramingOutput:
            return ArticleFramingOutput(
                orientation="neutral",
                confidence=0.8,
                stance_target="협상 정책",
                summary=SupportedStatement(
                    statement="협상과 안보를 함께 전달한다.", evidence_ids=["P001"]
                ),
                claims=[
                    ArticlePerspectiveClaim(
                        claim="협상을 추진한다.",
                        explanation="정부 제안을 전달",
                        evidence_ids=["P001"],
                    )
                ],
                framing_dimensions=[
                    FramingDimension(
                        dimension="외교 대 억지", position="외교", evidence_ids=["P001"]
                    )
                ],
                limitations=[],
            )
        if schema is TopicFramingOutput:
            payload = json.loads(user_input)
            article_id = payload["article_framings"][0]["article_id"]
            evidence_id = f"A{article_id}:P001"
            claim = TopicPerspectiveClaim(
                claim="협상 추진",
                explanation="외교적 해결을 선호",
                article_ids=[article_id],
                evidence_ids=[evidence_id],
            )
            return TopicFramingOutput(
                issue_axes=[
                    IssueStanceAxis(
                        name="외교 대 억지",
                        progressive_position="협상",
                        conservative_position="억지",
                        neutral_position="사실 전달",
                        evidence_ids=[evidence_id],
                    )
                ],
                progressive_claims=[claim],
                conservative_claims=[],
                neutral_claims=[],
                comparison_summary="외교와 억지 관점이 비교된다.",
                limitations=[],
            )
        if schema is CommentBatchAnalysisOutput:
            comments = json.loads(user_input)["comments"]
            results = []
            for index, row in enumerate(comments):
                orientation = "progressive" if index == 0 else "conservative"
                results.append(
                    CommentStanceResult(
                        comment_id=row["comment_id"],
                        issue_relevance=0.9,
                        orientation=orientation,
                        confidence=0.85,
                        target="협상 정책",
                        stance="support" if index == 0 else "oppose",
                        theme="외교" if index == 0 else "안보",
                        keywords=["협상", "평화"] if index == 0 else ["안보", "검증"],
                    )
                )
            return CommentBatchAnalysisOutput(results=results)
        raise AssertionError(schema)


class InvalidReferenceGPT:
    def __init__(self):
        self.calls = 0

    def parse(self, *, model, system_prompt, user_input, schema):
        assert schema is TopicFramingOutput
        self.calls += 1
        invalid_id = "A217:P001"
        invalid_claim = TopicPerspectiveClaim(
            claim="입력에 없는 주장",
            explanation="입력에 없는 근거",
            article_ids=[217],
            evidence_ids=[invalid_id],
        )
        return TopicFramingOutput(
            issue_axes=[
                IssueStanceAxis(
                    name="잘못된 축",
                    progressive_position="입장 A",
                    conservative_position="입장 B",
                    neutral_position="사실",
                    evidence_ids=[invalid_id],
                )
            ],
            progressive_claims=[invalid_claim],
            conservative_claims=[],
            neutral_claims=[],
            comparison_summary="잘못된 참조가 포함된 결과",
            limitations=[],
        )


class MistypedReferenceGPT(InvalidReferenceGPT):
    def parse(self, *, model, system_prompt, user_input, schema):
        assert schema is TopicFramingOutput
        self.calls += 1
        invalid_id = "A4058:P001"
        claim = TopicPerspectiveClaim(
            claim="정책 주장",
            explanation="정책 근거",
            article_ids=[4058],
            evidence_ids=[invalid_id],
        )
        return TopicFramingOutput(
            issue_axes=[
                IssueStanceAxis(
                    name="정책 축",
                    progressive_position="입장 A",
                    conservative_position="입장 B",
                    neutral_position="사실",
                    evidence_ids=[invalid_id],
                )
            ],
            progressive_claims=[claim],
            conservative_claims=[],
            neutral_claims=[],
            comparison_summary=f"정책 비교 ({invalid_id})",
            limitations=[],
        )


def test_topic_synthesis_drops_repeated_hallucinated_article_and_evidence_ids(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'invalid-reference.db'}"
    settings = Settings(database_url=database_url)
    factory = build_session_factory(database_url)
    gpt = InvalidReferenceGPT()
    workflow = OpinionAnalysisWorkflow(settings, factory, gpt)
    topic = Topic(id=3, category="politics", label="정책 논쟁")
    article = Article(
        id=4056,
        source_id="demo",
        source_kind="naver",
        publisher="테스트일보",
        category="politics",
        title="정책 기사",
        summary="정책을 논의했다.",
        body="정책을 논의했다.",
        url="https://example.com/4056",
        canonical_url="https://example.com/4056",
        published_at=datetime.now(UTC),
        content_hash="e" * 64,
        engagement=0,
    )
    neutral = TopicAnalysisOutput(
        brief=SupportedStatement(statement="정책 논쟁이다.", evidence_ids=["A4056:P001"]),
        key_takeaways=[],
        agreed_facts=[],
        disputed_points=[],
        open_questions=[],
        timeline=[],
        source_differences=[],
    )
    article_framing = ArticleFramingOutput(
        orientation="neutral",
        confidence=0.8,
        stance_target="정책",
        summary=SupportedStatement(statement="정책 기사다.", evidence_ids=["P001"]),
        claims=[],
        framing_dimensions=[],
        limitations=[],
    )
    works = [
        FramingWork(
            article=article,
            evidence=[EvidenceParagraph("P001", "정책을 논의했다.")],
            output=article_framing,
            record_id=1,
        )
    ]

    result = workflow._synthesize_topic(topic, neutral, works)

    assert gpt.calls == 2
    assert result.issue_axes == []
    assert result.progressive_claims == []
    assert result.conservative_claims == []
    assert result.limitations


def test_topic_synthesis_repairs_unique_article_id_typo_without_retry(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'mistyped-reference.db'}"
    settings = Settings(database_url=database_url)
    factory = build_session_factory(database_url)
    gpt = MistypedReferenceGPT()
    workflow = OpinionAnalysisWorkflow(settings, factory, gpt)
    topic = Topic(id=3, category="politics", label="정책 논쟁")
    article = Article(
        id=4056,
        source_id="demo",
        source_kind="naver",
        publisher="테스트일보",
        category="politics",
        title="정책 기사",
        summary="정책을 논의했다.",
        body="정책을 논의했다.",
        url="https://example.com/4056",
        canonical_url="https://example.com/4056",
        published_at=datetime.now(UTC),
        content_hash="f" * 64,
        engagement=0,
    )
    neutral = TopicAnalysisOutput(
        brief=SupportedStatement(statement="정책 논쟁이다.", evidence_ids=["A4056:P001"]),
        key_takeaways=[],
        agreed_facts=[],
        disputed_points=[],
        open_questions=[],
        timeline=[],
        source_differences=[],
    )
    article_framing = ArticleFramingOutput(
        orientation="neutral",
        confidence=0.8,
        stance_target="정책",
        summary=SupportedStatement(statement="정책 기사다.", evidence_ids=["P001"]),
        claims=[],
        framing_dimensions=[],
        limitations=[],
    )
    works = [
        FramingWork(
            article=article,
            evidence=[EvidenceParagraph("P001", "정책을 논의했다.")],
            output=article_framing,
            record_id=1,
        )
    ]

    result = workflow._synthesize_topic(topic, neutral, works)

    assert gpt.calls == 1
    assert result.issue_axes[0].evidence_ids == ["A4056:P001"]
    assert result.progressive_claims[0].article_ids == [4056]
    assert result.progressive_claims[0].evidence_ids == ["A4056:P001"]
    assert "A4056:P001" in result.comparison_summary


@pytest.mark.parametrize(
    "require_both, publishing_mode", [(False, False), (True, False), (True, True)]
)
def test_opinion_pipeline_analyzes_articles_comments_and_uses_cache(
    tmp_path, require_both, publishing_mode
):
    database_url = f"sqlite:///{tmp_path / 'opinion.db'}"
    settings = Settings(
        database_url=database_url,
        openai_api_key="test",
        openai_extract_model="fake-extract",
        openai_synthesis_model="fake-synthesis",
        openai_verify_model="fake-verify",
        openai_stance_model="fake-stance",
        openai_comment_model="fake-comment",
        require_both_perspectives=require_both,
    )
    factory = build_session_factory(database_url)
    with session_scope(factory) as session:
        article = Article(
            source_id="demo",
            source_kind="rss",
            publisher="A일보",
            category="international",
            title="정부, 협상 제안",
            summary="정부가 협상을 제안했다.",
            body="정부는 평화를 위한 협상을 제안했다. 안보 대책도 검토한다고 밝혔다.",
            url="https://example.com/a",
            canonical_url="https://example.com/a",
            published_at=datetime.now(UTC),
            content_hash="a" * 64,
            engagement=0,
        )
        session.add(article)
        session.flush()
        topic = Topic(
            category="international",
            cluster_key="demo",
            label="정부 협상 제안",
            keywords="협상, 안보",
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
        topic_id, article_id = topic.id, article.id

    result = import_comments(
        factory,
        article_id,
        [
            CommentImportItem(
                platform="demo", external_id="c1", body="협상과 평화가 우선이다", like_count=20
            ),
            CommentImportItem(
                platform="demo", external_id="c2", body="안보 검증이 먼저다", like_count=10
            ),
        ],
    )
    assert result.inserted == 2
    assert (
        import_comments(
            factory,
            article_id,
            [CommentImportItem(platform="demo", external_id="c1", body="중복")],
        ).skipped
        == 1
    )

    fake = FakeOpinionGPT()
    workflow = OpinionAnalysisWorkflow(settings, factory, fake, publishing_mode=publishing_mode)
    persisted = workflow.analyze_topic_with_record(topic_id)
    first = persisted.bundle
    second = workflow.analyze_topic(topic_id)
    excluded = require_both and publishing_mode

    assert first.orientation_counts == {"neutral": 1}
    assert first.comment_orientation_counts == (
        {} if excluded else {"progressive": 1, "conservative": 1}
    )
    assert {item.keyword for item in first.keyword_impacts} == (
        set() if excluded else {"협상", "평화", "안보", "검증"}
    )
    assert first.citations[0].url == "https://example.com/a"
    assert second.model_dump() == first.model_dump()
    assert len(fake.calls) == (5 if excluded else 6)
    with session_scope(factory) as session:
        assert session.get(TopicOpinionRecord, persisted.record_id).status == (
            "excluded" if excluded else "success"
        )
        assert session.scalar(select(func.count()).select_from(ArticleFramingRecord)) == 1
        assert session.scalar(select(func.count()).select_from(CommentAnalysisRecord)) == (
            0 if excluded else 2
        )
        assert session.scalar(select(func.count()).select_from(TopicOpinionRecord)) == 1

    if excluded:
        research = OpinionAnalysisWorkflow(settings, factory, fake, research_mode=True)
        research_result = research.analyze_topic_with_record(topic_id)
        assert research_result.bundle.comment_analysis_count == 2
        assert fake.calls[-1] is CommentBatchAnalysisOutput
        with session_scope(factory) as session:
            assert session.get(TopicOpinionRecord, research_result.record_id).status == "success"


def test_actual_comment_batches_checkpoint_and_retry_only_uncached_comments(tmp_path):
    from progcons.models import Comment
    from progcons.ui_support import demo_payload
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'checkpoint.db'}",
                        comment_batch_size=30, openai_comment_request_batch_size=2)
    factory = build_session_factory(settings.database_url)
    with session_scope(factory) as session:
        article = Article(source_id="demo",source_kind="rss",publisher="demo",category="politics",
            title="자체 작성 테스트",url="https://example.com/checkpoint",canonical_url="https://example.com/checkpoint",
            published_at=datetime.now(UTC),content_hash="a" * 64)
        topic = Topic(category="politics",cluster_key="checkpoint",label="자체 작성 테스트",article_count=1,
            publisher_count=1,volume_score=1,growth_score=1,diversity_score=1,engagement_score=0,issue_score=1)
        session.add_all([article, topic])
        session.flush()
        article_id, topic_id = article.id, topic.id
    import_comments(factory, article_id, [CommentImportItem(platform="demo",external_id=str(i),body=f"의견 {i}") for i in range(5)])
    with session_scope(factory) as session:
        topic = session.get(Topic, topic_id)
        comments = list(session.scalars(select(Comment).order_by(Comment.id)))
    framing = TopicFramingOutput.model_validate(demo_payload()[2][9001]["framing"])
    calls = []
    class GPT:
        fail = True
        def parse(self, **kwargs):
            items = json.loads(kwargs["user_input"])["comments"]
            calls.append([c["comment_id"] for c in items])
            assert len(items) <= 2
            if len(calls) == 2 and self.fail:
                raise TimeoutError("synthetic second batch timeout")
            return CommentBatchAnalysisOutput(results=[CommentStanceResult(comment_id=c["comment_id"],
                issue_relevance=.8,orientation="neutral",confidence=.8,target="사건",stance="concern",
                theme="영향",keywords=[]) for c in items])
    gpt = GPT()
    workflow = OpinionAnalysisWorkflow(settings, factory, gpt)
    with pytest.raises(TimeoutError, match="second batch"):
        workflow._analyze_comments(topic, framing, comments, False)
    with session_scope(factory) as session:
        assert session.scalar(select(func.count()).select_from(CommentAnalysisRecord)) == 2
    gpt.fail = False
    result = workflow._analyze_comments(topic, framing, comments, False)
    assert len(result) == 5 and all(not set(call) & set(calls[0]) for call in calls[2:])
    with session_scope(factory) as session:
        assert session.scalar(select(func.count()).select_from(CommentAnalysisRecord)) == 5
