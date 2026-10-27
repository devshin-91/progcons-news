"""Evidence recovery uses local fixtures and never calls a provider."""
import json

import pytest
from sqlalchemy import func, select
from test_analysis_service import FakeGPT, seed
from test_evidence import _topic_output

from progcons.analysis_reuse import discard_invalid_reuse
from progcons.analysis_schemas import ArticleAnalysisOutput, TopicAnalysisOutput, VerificationOutput
from progcons.analysis_service import ArticleAnalysisWorkflow, EvidenceValidationError
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.evidence import repair_uniquely_mistyped_qualified_evidence, topic_reference_errors
from progcons.models import AnalysisReuseRecord, ArticleAnalysisRecord, TopicAnalysisRecord


@pytest.mark.parametrize("valid, expected", [
    ({"A54957:P001", "A54957:P002", "A54958:P001"},
     {"A54956:P001": "A54957:P001", "A54956:P002": "A54957:P002"}),
    ({"A54957:P001", "A54958:P002"}, {}),
    ({"A54957:P001", "A54957:P002", "A54958:P001", "A54958:P002"}, {}),
    ({"A54957:P001"}, {}),
])
def test_article_group_has_one_complete_destination_or_is_left_untouched(valid, expected):
    output = _topic_output("A54956:P001", 54956)
    output.brief.evidence_ids.append("A54956:P002")
    result, changes = repair_uniquely_mistyped_qualified_evidence(output, valid)
    assert changes == expected
    assert output.brief.evidence_ids == ["A54956:P001", "A54956:P002"]
    if not expected:
        assert result == output


def test_existing_article_missing_paragraph_is_never_redirected_to_another_article():
    output = _topic_output("A54956:P002", 54956)
    result, changes = repair_uniquely_mistyped_qualified_evidence(
        output, {"A54956:P001", "A54957:P002"},
    )
    assert changes == {}
    assert result == output


def test_all_four_reported_paragraphs_move_together_only_for_unique_article():
    output = _topic_output("A54956:P001", 54956)
    output.brief.evidence_ids = [f"A54956:P{n:03d}" for n in range(1, 5)]
    valid = {f"A54957:P{n:03d}" for n in range(1, 5)}
    result, changes = repair_uniquely_mistyped_qualified_evidence(output, valid)
    assert len(changes) == 4
    assert set(result.brief.evidence_ids) == valid
    assert result.source_differences[0].article_id == 54957


def test_valid_evidence_with_wrong_source_article_is_rejected():
    output = _topic_output("A11:P001", 22)
    assert topic_reference_errors(output, {"A11:P001", "A22:P001"}) == (set(), {22})


@pytest.fixture
def environment(tmp_path):
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'recovery.db'}",
                        openai_api_key="test", openai_extract_model="fake-extract",
                        openai_synthesis_model="fake-synthesis", openai_verify_model="fake-verify")
    factory = build_session_factory(settings.database_url)
    return settings, factory, seed(factory, article_id=54956)


class MismatchedGPT(FakeGPT):
    def __init__(self, *, persistent=False):
        super().__init__()
        self.prompts = []
        self.persistent = persistent

    def parse(self, **kwargs):
        output = super().parse(**kwargs)
        if kwargs["schema"] is TopicAnalysisOutput:
            self.prompts.append(kwargs)
            if len(self.prompts) == 1 or self.persistent:
                output.brief.evidence_ids = ["A966:P001"]
        return output


def test_mismatch_gets_one_retry_with_explicit_ids_then_verified(environment):
    settings, factory, topic_id = environment
    fake = MismatchedGPT()
    result = ArticleAnalysisWorkflow(settings, factory, fake).analyze_topic(topic_id)
    assert result.analysis.brief.evidence_ids == ["A54956:P001"]
    assert len(fake.prompts) == 2
    payload = json.loads(fake.prompts[0]["user_input"])
    assert payload["allowed_evidence_ids"] == ["A54956:P001"]
    assert "Topic ID" in payload["reference_rule"]
    assert "A966:P001" in fake.prompts[1]["system_prompt"]
    assert "A54956:P001" in fake.prompts[1]["system_prompt"]
    assert fake.calls.count(ArticleAnalysisOutput) == 1
    assert fake.calls.count(VerificationOutput) == 1


def test_persistent_mismatch_is_bounded_and_preserves_article_work(environment):
    settings, factory, topic_id = environment
    fake = MismatchedGPT(persistent=True)
    events = []
    with pytest.raises(EvidenceValidationError, match=f"topic_id={topic_id}"):
        ArticleAnalysisWorkflow(settings, factory, fake, events.append).analyze_topic(topic_id)
    assert len(fake.prompts) == 2
    assert VerificationOutput not in fake.calls
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(ArticleAnalysisRecord)) == 1
        assert session.scalar(select(func.count()).select_from(TopicAnalysisRecord)) == 0
        assert session.scalar(select(func.count()).select_from(AnalysisReuseRecord)) == 0
    assert events[-1]["invalid_evidence_ids"] == ["A966:P001"]
    retry = FakeGPT()
    ArticleAnalysisWorkflow(settings, factory, retry).analyze_topic(topic_id)
    assert retry.calls == [TopicAnalysisOutput, VerificationOutput]


def test_invalid_topic_cache_can_use_valid_reuse_without_duplicate_row(environment):
    settings, factory, topic_id = environment
    ArticleAnalysisWorkflow(settings, factory, FakeGPT()).analyze_topic(topic_id)
    with session_scope(factory) as session:
        record = session.scalar(select(TopicAnalysisRecord))
        output = TopicAnalysisOutput.model_validate_json(record.result_json)
        output.brief.evidence_ids = ["A966:P001"]
        record.result_json = output.model_dump_json()
    fake = FakeGPT()
    result = ArticleAnalysisWorkflow(settings, factory, fake).analyze_topic(topic_id)
    assert result.analysis.brief.evidence_ids == ["A54956:P001"]
    assert fake.calls == []
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(TopicAnalysisRecord)) == 1
        assert "A966:" not in session.scalar(select(TopicAnalysisRecord.result_json))


def test_invalid_primary_and_shared_cache_regenerate_only_synthesis(environment):
    settings, factory, topic_id = environment
    ArticleAnalysisWorkflow(settings, factory, FakeGPT()).analyze_topic(topic_id)
    with session_scope(factory) as session:
        record = session.scalar(select(TopicAnalysisRecord))
        output = TopicAnalysisOutput.model_validate_json(record.result_json)
        output.brief.evidence_ids = ["A966:P001"]
        record.result_json = output.model_dump_json()
        shared = session.scalar(select(AnalysisReuseRecord))
        payload = json.loads(shared.result_json)
        payload["analysis"] = output.model_dump(mode="json")
        shared.result_json = json.dumps(payload)
    fake = FakeGPT()
    ArticleAnalysisWorkflow(settings, factory, fake).analyze_topic(topic_id)
    assert fake.calls == [TopicAnalysisOutput, VerificationOutput]
    with factory() as session:
        assert "A966:" not in session.scalar(select(AnalysisReuseRecord.result_json))
        assert session.scalar(select(func.count()).select_from(TopicAnalysisRecord)) == 1


def test_invalid_article_cache_is_rebuilt_before_synthesis(environment):
    settings, factory, topic_id = environment
    ArticleAnalysisWorkflow(settings, factory, FakeGPT()).analyze_topic(topic_id)
    with session_scope(factory) as session:
        record = session.scalar(select(ArticleAnalysisRecord))
        output = ArticleAnalysisOutput.model_validate_json(record.result_json)
        output.one_line.evidence_ids = ["P999"]
        record.result_json = output.model_dump_json()
    fake = FakeGPT()
    ArticleAnalysisWorkflow(settings, factory, fake).analyze_topic(topic_id)
    assert fake.calls == [ArticleAnalysisOutput]
    with factory() as session:
        assert "P999" not in session.scalar(select(ArticleAnalysisRecord.result_json))


def test_valid_primary_cache_still_returns_without_calls(environment):
    settings, factory, topic_id = environment
    first = ArticleAnalysisWorkflow(settings, factory, FakeGPT()).analyze_topic(topic_id)
    fake = FakeGPT()
    assert ArticleAnalysisWorkflow(settings, factory, fake).analyze_topic(topic_id) == first
    assert fake.calls == []


def test_discard_preserves_an_entry_that_has_changed(environment):
    _, factory, _ = environment
    with session_scope(factory) as session:
        session.add(AnalysisReuseRecord(cache_key="test", stage="neutral_topic", result_json='{"new":1}'))
    discard_invalid_reuse(factory, "test", {"old": 1})
    with factory() as session:
        assert session.get(AnalysisReuseRecord, "test").result_json == '{"new":1}'


def test_shared_cache_is_validated_even_without_a_primary_cache(environment):
    settings, factory, topic_id = environment
    ArticleAnalysisWorkflow(settings, factory, FakeGPT()).analyze_topic(topic_id)
    with session_scope(factory) as session:
        session.delete(session.scalar(select(TopicAnalysisRecord)))
        record = session.scalar(select(AnalysisReuseRecord))
        value = json.loads(record.result_json)
        value["analysis"]["brief"]["evidence_ids"] = ["A966:P001"]
        record.result_json = json.dumps(value)
    fake = FakeGPT()
    result = ArticleAnalysisWorkflow(settings, factory, fake).analyze_topic(topic_id)
    assert result.analysis.brief.evidence_ids == ["A54956:P001"]
    assert fake.calls == [TopicAnalysisOutput, VerificationOutput]
