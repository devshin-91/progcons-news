from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SupportedStatement(StrictModel):
    statement: str
    evidence_ids: list[str] = Field(min_length=1)


class Claim(StrictModel):
    speaker: str
    statement: str
    claim_type: Literal["fact", "opinion", "prediction", "proposal"]
    evidence_ids: list[str] = Field(min_length=1)


class NumberFact(StrictModel):
    value: str
    unit: str
    context: str
    evidence_ids: list[str] = Field(min_length=1)


class Entity(StrictModel):
    name: str
    entity_type: Literal["person", "organization", "policy", "place", "event", "other"]


class Uncertainty(StrictModel):
    question: str
    reason: str
    evidence_ids: list[str]


class ArticleAnalysisOutput(StrictModel):
    one_line: SupportedStatement
    key_facts: list[SupportedStatement]
    why_it_matters: list[SupportedStatement]
    claims: list[Claim]
    numbers: list[NumberFact]
    entities: list[Entity]
    uncertainties: list[Uncertainty]


class TimelineEvent(StrictModel):
    occurred_at: str
    event: str
    evidence_ids: list[str] = Field(min_length=1)


class SourceDifference(StrictModel):
    article_id: int
    publisher: str
    emphasis: str
    evidence_ids: list[str] = Field(min_length=1)


class TopicAnalysisOutput(StrictModel):
    brief: SupportedStatement
    key_takeaways: list[SupportedStatement]
    agreed_facts: list[SupportedStatement]
    disputed_points: list[SupportedStatement]
    open_questions: list[Uncertainty]
    timeline: list[TimelineEvent]
    source_differences: list[SourceDifference]


class VerificationCheck(StrictModel):
    result_path: str
    supported: bool
    reason: str
    evidence_ids: list[str]


class VerificationOutput(StrictModel):
    checks: list[VerificationCheck]
    unsupported_paths: list[str]
    overall_status: Literal["pass", "review"]


class TopicAnalysisBundle(StrictModel):
    topic_id: int
    analysis: TopicAnalysisOutput
    verification: VerificationOutput
    article_analysis_ids: list[int]


Orientation = Literal["progressive", "conservative", "neutral", "mixed", "unclear"]


class FramingDimension(StrictModel):
    dimension: str
    position: str
    evidence_ids: list[str] = Field(min_length=1)


class ArticlePerspectiveClaim(StrictModel):
    claim: str
    explanation: str
    evidence_ids: list[str] = Field(min_length=1)
    orientation: Orientation = "unclear"
    speaker: str = ""


class ArticleFramingOutput(StrictModel):
    orientation: Orientation
    confidence: float = Field(ge=0.0, le=1.0)
    stance_target: str
    summary: SupportedStatement
    claims: list[ArticlePerspectiveClaim]
    framing_dimensions: list[FramingDimension]
    limitations: list[str]


class IssueStanceAxis(StrictModel):
    name: str
    progressive_position: str
    conservative_position: str
    neutral_position: str
    evidence_ids: list[str] = Field(min_length=1)


class TopicPerspectiveClaim(StrictModel):
    claim: str
    explanation: str
    article_ids: list[int] = Field(min_length=1)
    evidence_ids: list[str] = Field(min_length=1)


class EditionBriefing(StrictModel):
    summary: str = Field(min_length=10, max_length=500)
    source_topic_ids: list[int] = Field(min_length=1, max_length=5)

    @model_validator(mode="after")
    def prose_only(self):
        import re

        if re.search(r"(^|\n)\s*(?:\d+[.)]|[-*•])\s*", self.summary):
            raise ValueError("상단 브리핑은 번호 없는 연결된 문장이어야 합니다.")
        return self


class ReaderBriefing(StrictModel):
    short_title: str = Field(min_length=2, max_length=28)
    lead: str = Field(min_length=10, max_length=160)
    paragraph: str = Field(min_length=20, max_length=650)
    evidence_ids: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def prose_only(self):
        import re

        for value in (self.short_title, self.lead, self.paragraph):
            if re.search(r"(^|\n)\s*(?:\d+[.)]|[-*•])\s*", value):
                raise ValueError("브리핑은 번호나 목록 없이 문장으로 작성해야 합니다.")
        if "…" in self.short_title or "..." in self.short_title:
            raise ValueError("브리핑 제목은 말줄임표 없이 다시 작성해야 합니다.")
        return self


class IssueAssessment(StrictModel):
    newsworthy: bool = True
    reason: str = ""
    discussion_mode: Literal["political", "one_sided", "non_political", "factual"] = "factual"


class TopicFramingOutput(StrictModel):
    issue_axes: list[IssueStanceAxis]
    progressive_claims: list[TopicPerspectiveClaim]
    conservative_claims: list[TopicPerspectiveClaim]
    unmapped_claims: list[TopicPerspectiveClaim] = Field(default_factory=list)
    neutral_claims: list[TopicPerspectiveClaim]
    comparison_summary: str
    display_title: str = ""
    display_keywords: list[str] = Field(default_factory=list, max_length=5)
    reader_briefing: ReaderBriefing | None = None
    issue_assessment: IssueAssessment = Field(default_factory=IssueAssessment)
    limitations: list[str]


class CommentStanceResult(StrictModel):
    @model_validator(mode="before")
    @classmethod
    def drop_transient_research_field_from_public_cache(cls, value):
        # A short-lived shared schema serialized this research-only field in
        # publication caches. Keep their contents readable without changing
        # the public GPT output schema. The research subclass retains the field.
        if cls is CommentStanceResult and isinstance(value, dict) and "article_relevance" in value:
            return {key: item for key, item in value.items() if key != "article_relevance"}
        return value

    comment_id: int
    issue_relevance: float = Field(ge=0.0, le=1.0)
    orientation: Orientation
    confidence: float = Field(ge=0.0, le=1.0)
    target: str
    stance: Literal["support", "oppose", "concern", "criticize", "alternative", "unclear"]
    theme: str
    keywords: list[str] = Field(max_length=8)
    hostility_level: int = Field(default=0, ge=0, le=3)
    personal_insult_level: int = Field(default=0, ge=0, le=3)
    group_attack_level: int = Field(default=0, ge=0, le=3)
    threat_level: int = Field(default=0, ge=0, le=3)


class CommentBatchAnalysisOutput(StrictModel):
    results: list[CommentStanceResult]


class ResearchCommentStanceResult(CommentStanceResult):
    """Research-only judgement against the comment's parent article."""

    article_relevance: float = Field(ge=0.0, le=1.0)


class ResearchCommentBatchAnalysisOutput(StrictModel):
    results: list[ResearchCommentStanceResult]


class KeywordImpact(StrictModel):
    keyword: str
    orientation: Literal["progressive", "conservative", "neutral"]
    impact_score: float = Field(ge=0.0, le=1.0)
    frequency: int = Field(ge=1)
    engagement_score: float = Field(ge=0.0, le=1.0)
    relevance_score: float = Field(ge=0.0, le=1.0)
    distinctiveness_score: float = Field(ge=0.0, le=1.0)
    confidence_score: float = Field(ge=0.0, le=1.0)
    comment_ids: list[int]


class KeywordRelation(StrictModel):
    source: str
    target: str
    orientation: Literal["progressive", "conservative", "neutral"]
    relation: Literal["co_occurs"] = "co_occurs"
    weight: float = Field(ge=0.0, le=1.0)
    comment_ids: list[int]


class Citation(StrictModel):
    evidence_id: str
    article_id: int
    publisher: str
    title: str
    url: str
    # Read historic bundles that had copied article paragraphs, but never
    # serialize that field into new artifacts or public responses.
    text: str = Field(default="", exclude=True)


class ArticleInputCoverage(StrictModel):
    article_id: int
    evidence_origin: Literal["body", "summary", "title"]
    characters: int


class TopicOpinionBundle(StrictModel):
    topic_id: int
    list_brief: str = ""
    framing: TopicFramingOutput
    article_framing_ids: list[int]
    article_input_coverage: list[ArticleInputCoverage] = Field(default_factory=list)
    orientation_counts: dict[str, int]
    comment_orientation_counts: dict[str, int]
    comment_analysis_count: int
    comment_exclusion_counts: dict[str, int] = Field(default_factory=dict)
    keyword_validation: Literal["source_verified", "legacy_analysis"] = "legacy_analysis"
    keyword_impacts: list[KeywordImpact]
    keyword_relations: list[KeywordRelation]
    citations: list[Citation]
    warnings: list[str]
