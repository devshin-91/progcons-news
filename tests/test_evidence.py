from datetime import UTC, datetime

from progcons.analysis_schemas import SourceDifference, SupportedStatement, TopicAnalysisOutput
from progcons.evidence import (
    paragraphize,
    qualify,
    repair_uniquely_mistyped_qualified_evidence,
)
from progcons.models import Article


def test_paragraphize_and_qualify():
    article = Article(
        id=7,
        source_id="x",
        source_kind="rss",
        publisher="매체",
        category="society",
        title="제목",
        summary="요약",
        body="첫 번째 사실이다. 두 번째 사실이다.",
        url="https://example.com/7",
        canonical_url="https://example.com/7",
        published_at=datetime.now(UTC),
        content_hash="x",
        engagement=0,
    )
    evidence = paragraphize(article, target_chars=10)
    assert evidence[0].evidence_id == "P001"
    assert qualify(article.id, evidence[0].evidence_id) == "A7:P001"


def _topic_output(evidence_id: str, article_id: int) -> TopicAnalysisOutput:
    return TopicAnalysisOutput(
        brief=SupportedStatement(statement="정책 기사다.", evidence_ids=[evidence_id]),
        key_takeaways=[],
        agreed_facts=[],
        disputed_points=[],
        open_questions=[],
        timeline=[],
        source_differences=[
            SourceDifference(
                article_id=article_id,
                publisher="테스트일보",
                emphasis="정책",
                evidence_ids=[evidence_id],
            )
        ],
    )


def test_repairs_unique_single_digit_article_id_typo_and_related_article_id():
    output = _topic_output("A36565:P001", 36565)

    repaired, replacements = repair_uniquely_mistyped_qualified_evidence(
        output,
        {"A38565:P001", "A36557:P001"},
    )

    assert replacements == {"A36565:P001": "A38565:P001"}
    assert repaired.brief.evidence_ids == ["A38565:P001"]
    assert repaired.source_differences[0].article_id == 38565
    assert repaired.source_differences[0].evidence_ids == ["A38565:P001"]


def test_does_not_repair_ambiguous_article_id_or_invalid_paragraph():
    ambiguous = _topic_output("A123:P001", 123)
    invalid_paragraph = _topic_output("A38565:P099", 38565)

    ambiguous_result, ambiguous_replacements = repair_uniquely_mistyped_qualified_evidence(
        ambiguous,
        {"A124:P001", "A125:P001"},
    )
    paragraph_result, paragraph_replacements = repair_uniquely_mistyped_qualified_evidence(
        invalid_paragraph,
        {"A38565:P001"},
    )

    assert ambiguous_replacements == {}
    assert ambiguous_result == ambiguous
    assert paragraph_replacements == {}
    assert paragraph_result == invalid_paragraph
