import json

import pytest
from sqlalchemy import select
from test_opinion_service import FakeOpinionGPT
from test_publishing import _seed_topics

from progcons.analysis_schemas import CommentBatchAnalysisOutput, TopicFramingOutput
from progcons.briefing import comment_balance
from progcons.comment_schemas import CommentImportItem
from progcons.comments import import_comments
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.gpt_client import StructuredResponseError
from progcons.models import (
    AnalysisJob,
    Article,
    Comment,
    CommentAnalysisRecord,
    Topic,
    TopicAnalysisArtifact,
    TopicOpinionRecord,
    TopicPublication,
)
from progcons.opinion_service import OpinionAnalysisWorkflow
from progcons.presentation_service import load_home
from progcons.publishing import enqueue_latest_release, retry_failed_release_jobs, run_release_jobs
from progcons.ui_support import demo_payload


@pytest.fixture
def comment_case(tmp_path):
    settings = Settings(_env_file=None, openai_api_key="test", min_comments_per_article=0,
        database_url=f"sqlite:///{tmp_path / 'safety.db'}", comment_batch_size=1,
        openai_comment_request_batch_size=1, manager_agent_log_dir=tmp_path / 'logs')
    factory = build_session_factory(settings.database_url)
    _seed_topics(factory)
    with session_scope(factory) as session:
        article_id = session.scalar(select(Article.id).order_by(Article.id))
        topic = session.scalar(select(Topic).order_by(Topic.id))
    import_comments(factory, article_id, [CommentImportItem(platform="demo", external_id=str(i),
        body=f"협상과 평화에 관한 의견 {i}") for i in range(3)])
    with session_scope(factory) as session:
        comments = list(session.scalars(select(Comment).order_by(Comment.id)))
    framing = TopicFramingOutput.model_validate(demo_payload()[2][9001]["framing"])
    return settings, factory, topic, comments, framing


class RefusingGPT(FakeOpinionGPT):
    def __init__(self, reason="refusal", fail_at=2):
        super().__init__()
        self.comment_calls = 0
        self.reason, self.fail_at = reason, fail_at

    def parse(self, **kwargs):
        if kwargs["schema"] is CommentBatchAnalysisOutput:
            self.comment_calls += 1
            if self.comment_calls == self.fail_at:
                raise StructuredResponseError(self.reason, {"schema": "CommentBatchAnalysisOutput"})
        return super().parse(**kwargs)


@pytest.mark.parametrize("reason", ["refusal", "content_filter", "policy_blocked"])
def test_safety_stop_preserves_checkpoints_and_never_resends_denied_or_remaining_inputs(comment_case, reason):
    settings, factory, topic, comments, framing = comment_case
    gpt = RefusingGPT(reason)
    workflow = OpinionAnalysisWorkflow(settings, factory, gpt, publishing_mode=True)
    exclusions = {}
    works = workflow._analyze_comments(topic, framing, comments, False, exclusions=exclusions)
    assert len(works) == 1 and gpt.comment_calls == 2
    assert exclusions == {comments[1].id: reason, comments[2].id: "not_attempted_after_safety_stop"}
    with session_scope(factory) as session:
        records = list(session.scalars(select(CommentAnalysisRecord).order_by(CommentAnalysisRecord.comment_id)))
        assert [r.status for r in records] == ["success", "safety_excluded", "safety_excluded"]
        original = [(r.id, r.status, r.result_json) for r in records]
        assert all("orientation" not in json.loads(r.result_json) for r in records[1:])
    repeat = {}
    assert len(workflow._analyze_comments(topic, framing, comments, False, exclusions=repeat)) == 1
    assert repeat == exclusions and gpt.comment_calls == 2
    # Force must not resend persisted safety exclusions either.
    workflow._analyze_comments(topic, framing, comments[1:], True)
    assert gpt.comment_calls == 2
    with session_scope(factory) as session:
        assert [(r.id, r.status, r.result_json) for r in session.scalars(
            select(CommentAnalysisRecord).order_by(CommentAnalysisRecord.comment_id))] == original


@pytest.mark.parametrize("publishing,research", [(False, False), (True, True)])
def test_nonpublication_and_research_still_fail_on_refusal(comment_case, publishing, research):
    settings, factory, topic, comments, framing = comment_case
    gpt = RefusingGPT(fail_at=1)
    workflow = OpinionAnalysisWorkflow(settings, factory, gpt, publishing_mode=publishing, research_mode=research)
    with pytest.raises(StructuredResponseError, match="거절"):
        workflow._analyze_comments(topic, framing, comments, False)
    with session_scope(factory) as session:
        assert list(session.scalars(select(CommentAnalysisRecord))) == []
    assert gpt.comment_calls == 1


def test_transient_failure_is_not_converted_to_safety_exclusion(comment_case):
    settings, factory, topic, comments, framing = comment_case
    gpt = RefusingGPT("queue_budget_exceeded")
    workflow = OpinionAnalysisWorkflow(settings, factory, gpt, publishing_mode=True)
    with pytest.raises(StructuredResponseError):
        workflow._analyze_comments(topic, framing, comments, False)
    with session_scope(factory) as session:
        assert [r.status for r in session.scalars(select(CommentAnalysisRecord))] == ["success"]


def test_release_retry_preserves_ready_artifact_and_publishes_explicit_partial_comments(comment_case, monkeypatch):
    settings, factory, topic, _comments, _framing = comment_case
    release_id, _, _ = enqueue_latest_release(factory, settings)
    gpt = RefusingGPT("queue_budget_exceeded", fail_at=1)
    monkeypatch.setattr("progcons.publishing.OpenAIResponsesGPT", lambda *a, **k: gpt)
    monkeypatch.setattr("progcons.reader_briefing_service.generate_day_overviews", lambda *a, **k: {"failed": 0})
    first = run_release_jobs(factory, settings, release_id, generate_overviews=False)
    assert first["job_status_counts"] == {"ready": 1, "failed": 1}
    with session_scope(factory) as session:
        ready = session.scalar(select(AnalysisJob).where(AnalysisJob.status == "ready"))
        preserved = (ready.id, ready.artifact_id, ready.finished_at, ready.attempts)
        publication = session.scalar(select(TopicPublication))
        preserved_publication = (publication.id, publication.artifact_id, publication.published_at)
    # Retry is a revised publishing workflow; another refusal produces a
    # truthful review bundle, not fabricated neutral/unclear classifications.
    gpt.reason, gpt.fail_at = "refusal", 3
    result = retry_failed_release_jobs(factory, settings, release_id)
    assert result["job_status_counts"] == {"ready": 2} and result["retried_failed_jobs"] == 1
    assert gpt.comment_calls == 3  # failed call, one success, refusal; no fourth
    with session_scope(factory) as session:
        ready = session.get(AnalysisJob, preserved[0])
        assert (ready.id, ready.artifact_id, ready.finished_at, ready.attempts) == preserved
        publication = session.get(TopicPublication, preserved_publication[0])
        assert (publication.id, publication.artifact_id, publication.published_at) == preserved_publication
        job = session.scalar(select(AnalysisJob).where(AnalysisJob.topic_id == topic.id))
        artifact = session.get(TopicAnalysisArtifact, job.artifact_id)
        bundle = json.loads(artifact.bundle_json)
        assert bundle["comment_analysis_count"] == 1
        assert bundle["comment_orientation_counts"] == {"progressive": 1}
        assert bundle["comment_exclusion_counts"] == {"refusal": 1, "not_attempted_after_safety_stop": 1}
        assert bundle["warnings"] and "일부 입력" in bundle["list_brief"]
        assert session.get(TopicOpinionRecord, artifact.opinion_record_id).status == "review"
    home = load_home(factory, settings)
    rows = [row for rows in home["categories"].values() for row in rows]
    row = next(row for row in rows if row["topic_id"] == topic.id)
    assert row["comment_balance"]["label"] == "부분 분석"
    assert row["excluded_comment_count"] == 2 and row["analyzed_comment_count"] == 1
    # A publishing review result cannot enter the research workflow as a
    # complete cached sample, nor trigger a retry of the denied input.
    with pytest.raises(StructuredResponseError):
        OpinionAnalysisWorkflow(settings, factory, gpt, research_mode=True).analyze_topic(topic.id)
    assert gpt.comment_calls == 3


def test_no_completed_comments_has_no_political_or_unclear_balance():
    result = comment_balance({}, excluded_count=10)
    assert result["key"] == "incomplete" and result["label"] == "분석 불가"
    assert "완료된 0개" in result["description"]
