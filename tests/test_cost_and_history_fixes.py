import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from test_gpt_client import _rate_error
from test_opinion_service import FakeOpinionGPT
from test_publication_dedup import _artifact, _topic

from progcons.analysis_schemas import CommentBatchAnalysisOutput, CommentStanceResult
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.gpt_client import OpenAIResponsesGPT, StructuredResponseError
from progcons.models import (
    AnalysisJob,
    Article,
    Comment,
    CommentAnalysisRecord,
    FeedRelease,
    ManagerCycle,
    PublishedTopicHistory,
    Topic,
    TopicArticle,
    TopicPublication,
)
from progcons.opinion_service import OpinionAnalysisWorkflow
from progcons.presentation_service import load_topic_detail
from progcons.publication_dedup import dedupe_published_topics
from progcons.publication_history import repair_publication_history
from progcons.usage_audit import summarize_usage, write_usage


def test_new_topic_reuses_unchanged_analysis_and_only_classifies_new_comment(tmp_path):
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'reuse.db'}",
                        min_comments_per_article=0, min_comments_per_topic=0)
    factory = build_session_factory(settings.database_url)
    now = datetime.now(UTC)
    with session_scope(factory) as session:
        article = Article(source_id="test", source_kind="rss", publisher="A일보", category="international",
            title="정부, 협상 제안", summary="정부가 협상을 제안했다.", body="정부가 협상을 제안했다.",
            url="https://example.com/a", canonical_url="https://example.com/a", published_at=now,
            content_hash="a"*64)
        session.add(article)
        session.flush()
        article_id = article.id
        ids = []
        for n in range(3):
            topic = _topic(now, "international", str(n), 1)
            session.add(topic)
            session.flush()
            ids.append(topic.id)
            session.add(TopicArticle(topic_id=topic.id, article_id=article_id))
        for n in range(2):
            session.add(Comment(article_id=article_id, platform="test", external_id=str(n),
                body="협상 정책을 지지한다.", posted_at=now, content_hash=str(n)*64))
    gpt = FakeOpinionGPT()
    workflow = OpinionAnalysisWorkflow(settings, factory, gpt)
    workflow.analyze_topic(ids[0])
    calls = len(gpt.calls)
    workflow.analyze_topic(ids[1])
    assert len(gpt.calls) == calls  # All stages reuse despite a different Topic ID.
    with session_scope(factory) as session:
        session.add(Comment(article_id=article_id, platform="test", external_id="new",
            body="새 협상 정책에는 반대한다.", posted_at=now+timedelta(seconds=1), content_hash="f"*64))
    workflow.analyze_topic(ids[2])
    assert gpt.calls[calls:] == [CommentBatchAnalysisOutput]
    with session_scope(factory) as session:
        records = list(session.scalars(select(CommentAnalysisRecord).where(CommentAnalysisRecord.topic_id==ids[2])))
        assert len(records)==3
    # Changed meaning must invalidate classification even with unchanged comments.
    with session_scope(factory) as session:
        session.get(Topic, ids[1]).label = "전혀 다른 안보 정책"
    topic, _, comments = workflow._load(ids[1])
    bundle = workflow.analyze_topic(ids[2])
    before = len(gpt.calls)
    workflow._analyze_comments(topic, bundle.framing, comments, False)
    assert gpt.calls[before:] == [CommentBatchAnalysisOutput]


def history_fixture(tmp_path):
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'history.db'}",
                        min_comments_per_article=0, min_comments_per_topic=0)
    factory = build_session_factory(settings.database_url)
    now = datetime(2026, 10, 5, 10, tzinfo=UTC)
    with session_scope(factory) as session:
        topics = [_topic(now, "politics", str(n), 2) for n in range(3)]
        session.add_all(topics)
        session.flush()
        ids = [t.id for t in topics]
        artifacts = [_artifact(t.id, str(n+1), 2) for n,t in enumerate(topics)]
        for a in artifacts: a.created_at = now-timedelta(minutes=1)
        session.add_all(artifacts)
        session.flush()
        releases = [FeedRelease(snapshot_at=now, release_hash=str(n)*64, status="ready",
                                published_at=now+timedelta(minutes=n)) for n in range(2)]
        session.add_all(releases)
        session.flush()
        for n in range(2):
            session.add(TopicPublication(topic_id=ids[n], artifact_id=artifacts[n].id,
                                        release_id=releases[n].id, published_at=releases[n].published_at))
        session.add(AnalysisJob(topic_id=ids[0], release_id=releases[0].id, artifact_id=artifacts[0].id,
            input_hash="x"*64, article_set_hash="a"*64, comment_set_hash="c"*64, status="ready"))
        session.add(ManagerCycle(window_key="saved", window_end=now, main_visible_at=now,
            status="completed", main_rows_json=json.dumps([{"topic_id":ids[0],"published_at":now.isoformat()}])))
    return settings,factory,now,ids


def test_dedup_keeps_past_detail_readable_but_not_unpublished_artifact(tmp_path):
    settings,factory,_now,ids=history_fixture(tmp_path)
    # Force both topics into the same family without requiring external discovery.
    from progcons.models import ResearchCohortTopic
    with session_scope(factory) as session:
        for topic_id in ids[:2]:
            session.add(ResearchCohortTopic(topic_id=topic_id,topic_family_key="same-family",category="politics"))
    result=dedupe_published_topics(factory,settings,apply=True,research_families_current=True)
    assert result['removed_count']==1
    assert load_topic_detail(factory,ids[0])['topic_id']==ids[0]
    with pytest.raises(ValueError):load_topic_detail(factory,ids[2])


def test_legacy_manager_link_recovery_has_no_model_calls(tmp_path):
    settings,factory,now,ids=history_fixture(tmp_path)
    with session_scope(factory) as session:
        publication=session.scalar(select(TopicPublication).where(TopicPublication.topic_id==ids[0]))
        release=session.get(FeedRelease,publication.release_id)
        session.delete(publication)
        release.status='empty'
        release.published_at=None
    with pytest.raises(ValueError):load_topic_detail(factory,ids[0])
    day=now.date()
    preview=repair_publication_history(factory,settings,day)
    assert len(preview['candidates'])==1 and preview['saved_count']==0
    with session_scope(factory) as session:assert session.get(PublishedTopicHistory,ids[0]) is None
    applied=repair_publication_history(factory,settings,day,apply=True)
    assert applied['llm_calls']==0 and applied['saved_count']==1
    assert load_topic_detail(factory,ids[0])['topic_id']==ids[0]


def test_usage_audit_counts_billed_failures_once_and_preserves_unknown_fields(tmp_path):
    settings=Settings(_env_file=None, manager_agent_log_dir=tmp_path, openai_api_key='NEVER_WRITE_THIS')
    diag={'call_id':'one','model':'gpt-6-luna','schema':'CommentBatchAnalysisOutput','api_called':True,
          'usage':{'input':100,'output':50,'total':150,'reasoning':20,'cached_input':30,'cache_write':40}}
    write_usage(settings,diag,success=False)
    write_usage(settings,diag,success=False)
    write_usage(settings,{'call_id':'two','api_called':True},success=False)
    result=summarize_usage(tmp_path)
    assert result['requests']==2 and result['duplicate_records_ignored']==1
    group=next(g for g in result['groups'] if g['model']=='gpt-6-luna')
    assert group['metrics']['total']==150 and group['failed']==1
    assert 'NEVER_WRITE_THIS' not in (tmp_path/'api_usage'/'operations.jsonl').read_text()
    assert sum(g['usage_missing'] for g in result['groups'])==1


def test_stable_comment_schema_preserves_exact_id_validation(monkeypatch):
    calls=[]
    def create(**kw):
        calls.append(kw)
        return SimpleNamespace(output_parsed=CommentBatchAnalysisOutput(results=[CommentStanceResult(
            comment_id=999, issue_relevance=.9, orientation='neutral', confidence=.5,
            target='정책', stance='unclear', theme='정책', keywords=[])]))
    monkeypatch.setattr('openai.OpenAI',lambda **kwargs:SimpleNamespace(responses=SimpleNamespace(create=create)))
    client=OpenAIResponsesGPT('fake',max_attempts=1)
    with pytest.raises(StructuredResponseError,match='comment_id_mismatch'):
        client.parse(model='gpt-6-luna',system_prompt='same',
                     user_input=json.dumps({'comments':[{'comment_id':1,'body':'정책'}]}),
                     schema=CommentBatchAnalysisOutput)
    assert calls[0]['extra_body']['prompt_cache_options']['mode']=='explicit'
    assert calls[0]['input'][0]['role']=='developer'


def test_credit_pause_stops_peer_calls_and_can_resume(monkeypatch,tmp_path):
    from progcons.credit_pause import clear_pause
    calls=[]
    def create(**kw):
        calls.append(kw)
        raise _rate_error(code='insufficient_quota')
    monkeypatch.setattr('openai.OpenAI',lambda **kwargs:SimpleNamespace(responses=SimpleNamespace(create=create)))
    settings=Settings(_env_file=None,manager_agent_log_dir=tmp_path,openai_api_key='fake')
    a,b=OpenAIResponsesGPT('fake'),OpenAIResponsesGPT('fake')
    a.settings=b.settings=settings
    from openai import RateLimitError
    from test_gpt_client import ExampleResult
    with pytest.raises(RateLimitError):
        a.parse(model="gpt-6-luna",system_prompt="s",user_input="i",schema=ExampleResult)
    with pytest.raises(StructuredResponseError, match="insufficient_quota"):
        b.parse(model="gpt-6-luna",system_prompt="s",user_input="i",schema=ExampleResult)
    assert len(calls)==1
    clear_pause(settings)
    with pytest.raises(RateLimitError):
        b.parse(model="gpt-6-luna",system_prompt="s",user_input="i",schema=ExampleResult)
    assert len(calls)==2


def test_incomplete_response_keeps_actual_billed_usage(monkeypatch, tmp_path):
    from test_gpt_client import ExampleResult
    response = SimpleNamespace(id="response-test", status="incomplete",
        incomplete_details={"reason": "max_output_tokens"},
        usage={"input_tokens": 100, "output_tokens": 50, "total_tokens": 150,
               "input_tokens_details": {"cached_tokens": 30, "cache_write_tokens": 40},
               "output_tokens_details": {"reasoning_tokens": 20}})
    monkeypatch.setattr("openai.OpenAI", lambda **kwargs: SimpleNamespace(
        responses=SimpleNamespace(create=lambda **kw: response)))
    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path, openai_api_key="fake")
    client = OpenAIResponsesGPT("fake", max_attempts=1, settings=settings)
    # Disable the shared limiter only for this fake network request.
    client.limiter = None
    with pytest.raises(StructuredResponseError, match="max_output_tokens"):
        client.parse(model="gpt-6-luna", system_prompt="s", user_input="i", schema=ExampleResult)
    group = summarize_usage(tmp_path)["groups"][0]
    assert group["failed"] == 1 and group["usage_missing"] == 0
    assert group["metrics"] == {"input": 100, "output": 50, "total": 150,
                                "reasoning": 20, "cached_input": 30, "cache_write": 40}


def test_history_repair_skips_ambiguous_artifacts(tmp_path):
    settings, factory, now, ids = history_fixture(tmp_path)
    with session_scope(factory) as session:
        release = session.scalar(select(FeedRelease))
        artifact = _artifact(ids[0], "d", 2)
        artifact.created_at = now - timedelta(minutes=2)
        session.add(artifact)
        session.flush()
        session.add(AnalysisJob(topic_id=ids[0], release_id=release.id, artifact_id=artifact.id,
            input_hash="d"*64, article_set_hash="a"*64, comment_set_hash="c"*64, status="ready"))
    result = repair_publication_history(factory, settings, now.date(), apply=True)
    assert result["saved_count"] == 0
    assert result["skipped"][ids[0]] == "ambiguous_artifacts"
    with factory() as session:
        assert session.get(PublishedTopicHistory, ids[0]) is None


def test_upgrade_adds_tables_without_changing_existing_rows(tmp_path, monkeypatch):
    from sqlalchemy import inspect
    from typer.testing import CliRunner

    from progcons.cli import app
    from progcons.models import AnalysisReuseRecord
    settings, factory, _now, ids = history_fixture(tmp_path)
    engine = factory.kw["bind"]
    for table in (AnalysisReuseRecord.__table__, PublishedTopicHistory.__table__):
        table.drop(engine)
    monkeypatch.setattr("progcons.cli.read_context", lambda: (settings, factory))
    result = CliRunner().invoke(app, ["upgrade-schema"])
    assert result.exit_code == 0, result.output
    assert {"analysis_reuse_records", "published_topic_history"} <= set(inspect(engine).get_table_names())
    with factory() as session:
        assert session.get(Topic, ids[0]).id == ids[0]
        assert len(list(session.scalars(select(TopicPublication)))) == 2


def test_reuse_expiration_preserves_published_analysis(tmp_path):
    from progcons.models import AnalysisReuseRecord, TopicAnalysisArtifact
    from progcons.source_cache import prune_source_cache
    settings, factory, now, ids = history_fixture(tmp_path)
    with session_scope(factory) as session:
        session.add_all([
            AnalysisReuseRecord(cache_key="old", stage="comment_stance", result_json="{}",
                created_at=now-timedelta(days=settings.decision_cache_retention_days+1)),
            AnalysisReuseRecord(cache_key="fresh", stage="comment_stance", result_json="{}", created_at=now)])
    result = prune_source_cache(factory, settings, now=now)
    assert result["deleted_analysis_reuse_records"] == 1
    with factory() as session:
        assert session.get(AnalysisReuseRecord, "old") is None
        assert session.get(AnalysisReuseRecord, "fresh") is not None
        assert len(list(session.scalars(select(TopicAnalysisArtifact)))) == 3
    assert load_topic_detail(factory, ids[0])["topic_id"] == ids[0]


def test_missing_settings_key_does_not_crash_billing_helpers_or_create_a_shared_pause(tmp_path):
    from progcons.credit_pause import clear_pause, pause, paused
    settings = Settings(_env_file=None, openai_api_key=None, manager_agent_log_dir=tmp_path)
    assert paused(settings) is False
    pause(settings, "insufficient_quota")
    clear_pause(settings)
    assert not (tmp_path / "api_usage").exists()
