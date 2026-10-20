"""Verify actual API attempts, research context and metadata-only persistence."""
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
from openai import RateLimitError
from pydantic import BaseModel

from progcons import gpt_client, usage_audit
from progcons.analysis_schemas import (
    ResearchCommentBatchAnalysisOutput,
    ResearchCommentStanceResult,
)
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.gpt_client import OpenAIResponsesGPT, StructuredResponseError
from progcons.models import Article, Comment, Topic, TopicArticle
from progcons.research_cohort import analyze_research_topics, register_topic_ids
from progcons.usage_audit import ContextualGPT, summarize_usage


class ExampleResult(BaseModel):
    value: str


def result(ids):
    return ResearchCommentBatchAnalysisOutput(results=[
        ResearchCommentStanceResult(
            comment_id=i, issue_relevance=.95, article_relevance=.9,
            orientation="progressive" if i % 2 else "conservative", confidence=.95,
            target="정책", stance="support", theme="정책", keywords=[],
            hostility_level=0, personal_insult_level=0, group_attack_level=0, threat_level=0,
        ) for i in ids
    ])


def response(parsed, *, status="completed", reason=None):
    return SimpleNamespace(
        id="resp-test", _request_id="req-test", output_parsed=parsed,
        status=status, incomplete_details={"reason": reason} if reason else None,
        usage={"input_tokens": 100, "output_tokens": 40, "total_tokens": 140,
               "output_tokens_details": {"reasoning_tokens": 7},
               "input_tokens_details": {"cached_tokens": 60, "cache_write_tokens": 20}},
    )


def client(monkeypatch, tmp_path, send, *, max_attempts=3, **settings_options):
    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path,
                        openai_api_key="KEY_MUST_NOT_APPEAR", **settings_options)
    monkeypatch.setattr(gpt_client, "SharedAPILimiter", lambda *args: None)
    monkeypatch.setattr("openai.OpenAI", lambda **kw:
                        SimpleNamespace(responses=SimpleNamespace(create=send)))
    return settings, OpenAIResponsesGPT(settings.openai_api_key, settings=settings,
                                       max_attempts=max_attempts)


def records(settings):
    path = settings.manager_agent_log_dir / "api_usage" / f"{settings.api_usage_environment}.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_standalone_context_usage_and_time_survive_without_manager(monkeypatch, tmp_path):
    settings, base = client(monkeypatch, tmp_path, lambda **kw: response(ExampleResult(value="ok")))
    wrapped = ContextualGPT(base, workload="research", workflow="research_judgement",
                            topic_id=27, category="society", family_key="rf-test",
                            research_run_id="research-run", prompt="RAW_NEVER_SAVE")
    assert wrapped.parse(model="gpt-6-luna", system_prompt="PROMPT_NEVER_SAVE",
                         user_input="COMMENT_NEVER_SAVE", schema=ExampleResult).value == "ok"
    row, = records(settings)
    assert row["topic_id"] == 27 and row["category"] == "society"
    assert row["research_run_id"] == "research-run" and row["family_key"] == "rf-test"
    assert row["role"] is None and row["workload"] == "research"
    assert row["usage"] == {"input": 100, "output": 40, "total": 140, "reasoning": 7,
                            "cached_input": 60, "cache_write": 20}
    assert datetime.fromisoformat(row["started_at"]).tzinfo is not None
    assert datetime.fromisoformat(row["finished_at"]) >= datetime.fromisoformat(row["started_at"])
    assert row["duration_seconds"] >= 0
    assert row["request_index"] == 1 and row["attempt"] == 1 and not row["is_retry"]
    assert row["retry_of_call_id"] is None
    text = json.dumps(row)
    assert all(s not in text for s in ("KEY_MUST_NOT_APPEAR", "PROMPT_NEVER_SAVE",
                                       "COMMENT_NEVER_SAVE", "RAW_NEVER_SAVE"))
    assert usage_audit._task.get() is None


def test_rate_limit_and_retry_each_have_their_own_record(monkeypatch, tmp_path):
    calls = []
    request = httpx.Request("POST", "https://example.com/responses")
    error = RateLimitError("ERROR_BODY_MUST_NOT_APPEAR",
        response=httpx.Response(429, headers={"x-request-id": "req-rate"}, request=request),
        body={"code": "rate_limit_exceeded"})
    def send(**kw):
        calls.append(kw)
        if len(calls) == 1:
            raise error
        return response(ExampleResult(value="ok"))
    settings, base = client(monkeypatch, tmp_path, send)
    monkeypatch.setattr(gpt_client.time, "sleep", lambda seconds: None)
    ContextualGPT(base, topic_id=8, category="politics", workload="research").parse(
        model="gpt-6-luna", system_prompt="s", user_input="i", schema=ExampleResult)
    first, second = records(settings)
    assert not first["success"] and second["success"]
    assert first["http_status"] == 429 and first["provider_error_code"] == "rate_limit_exceeded"
    assert first["request_id"] == "req-rate"
    assert all(value is None for value in first["usage"].values())
    assert not first["usage_reported"]
    assert second["attempt"] == 2 and second["is_retry"]
    assert second["retry_of_call_id"] == first["call_id"]
    assert first["request_group_id"] == second["request_group_id"]
    assert first["call_id"] != second["call_id"]
    assert second["request_index"] == 2
    assert all(r["duration_seconds"] >= 0 and r["finished_at"] for r in (first, second))
    report = summarize_usage(tmp_path)
    group, = report["groups"]
    assert report["requests"] == 2 and group["failed"] == 1 and group["retries"] == 1
    assert group["metrics"]["total"] == 140 and group["usage_missing"] == 1
    assert "ERROR_BODY_MUST_NOT_APPEAR" not in json.dumps(records(settings))


def test_incomplete_response_usage_is_kept_without_reanalysis(monkeypatch, tmp_path):
    settings, base = client(monkeypatch, tmp_path,
        lambda **kw: response(None, status="incomplete", reason="max_output_tokens"),
        max_attempts=1)
    with pytest.raises(StructuredResponseError):
        base.parse(model="gpt-6-luna", system_prompt="s", user_input="i", schema=ExampleResult)
    row, = records(settings)
    assert not row["success"] and row["reason"] == "max_output_tokens"
    assert row["usage"]["total"] == 140 and row["usage_reported"]
    assert row["response_id"] == "resp-test"


def test_proactive_split_logs_physical_requests_not_logical_batch(monkeypatch, tmp_path):
    calls = []
    def send(**kw):
        payload = json.loads(kw["input"][1]["content"])
        ids = [c["comment_id"] for c in payload["comments"]]
        calls.append(ids)
        return response(result(ids))
    settings, base = client(monkeypatch, tmp_path, send, openai_comment_request_batch_size=2)
    wrapped = ContextualGPT(base, topic_id=19, category="international", workload="research")
    output = wrapped.parse(model="gpt-6-luna", system_prompt="s",
        user_input=json.dumps({"comments": [{"comment_id": i, "body": "text"} for i in range(1, 6)]}),
        schema=ResearchCommentBatchAnalysisOutput)
    rows = records(settings)
    assert calls == [[1, 2], [3, 4], [5]] and len(output.results) == 5
    assert len(rows) == 3 and [r["comment_count"] for r in rows] == [2, 2, 1]
    assert [r["request_index"] for r in rows] == [1, 2, 3]
    assert len({r["request_group_id"] for r in rows}) == 1
    assert len({r["call_id"] for r in rows}) == 3
    assert all(r["attempt"] == 1 and not r["is_retry"] for r in rows)
    assert summarize_usage(tmp_path)["groups"][0]["metrics"]["total"] == 420


def test_usage_disk_failure_does_not_turn_success_into_a_retry(monkeypatch, tmp_path, caplog):
    calls = []
    def send(**kw):
        calls.append(kw)
        return response(ExampleResult(value="ok"))
    _settings, base = client(monkeypatch, tmp_path, send)
    def broken(*args, **kwargs):
        raise OSError("DO_NOT_LOG_ERROR_DETAILS")
    monkeypatch.setattr(usage_audit.os, "open", broken)
    assert base.parse(model="gpt-6-luna", system_prompt="s", user_input="i",
                      schema=ExampleResult).value == "ok"
    assert len(calls) == 1 and "사용량 로그 저장 실패" in caplog.text
    assert "DO_NOT_LOG_ERROR_DETAILS" not in caplog.text


def test_no_api_call_or_no_usage_is_not_counted_as_zero_tokens(tmp_path):
    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path)
    usage_audit.write_usage(settings, {"api_called": False, "call_id": "queue-only"}, success=False)
    assert not (tmp_path / "api_usage").exists()
    usage_audit.write_usage(settings, {"api_called": True, "call_id": "unknown"}, success=False)
    row, = records(settings)
    assert not row["usage_reported"] and all(v is None for v in row["usage"].values())
    group, = summarize_usage(tmp_path)["groups"]
    assert group["metrics"] == {} and group["usage_missing"] == 1


def test_research_queue_assigns_topic_family_category_and_preserves_completed_cache(monkeypatch, tmp_path):
    database_url = f"sqlite:///{tmp_path / 'research.db'}"
    calls = []
    def send(**kw):
        payload = json.loads(kw["input"][1]["content"])
        ids = [c["comment_id"] for c in payload["comments"]]
        calls.append(ids)
        return response(result(ids))
    settings, gpt = client(monkeypatch, tmp_path, send, database_url=database_url,
        research_min_raw_comments=2, research_min_relevant_comments=2,
        research_min_orientation_comments=1, research_bootstrap_samples=10,
        research_cohort_target=2, research_topics_per_run=1, research_comment_batch_size=2)
    factory = build_session_factory(database_url)
    now = datetime.now(UTC)
    with session_scope(factory) as session:
        article = Article(source_id="test", source_kind="rss", publisher="test",
            category="society", title="복지 정책 개편 발표", summary="요약", body="본문",
            url="https://example.com/research", canonical_url="https://example.com/research",
            published_at=now, content_hash="a" * 64, engagement=2)
        topic = Topic(snapshot_at=now, category="society", cluster_key="research-usage",
            label="복지 정책 개편 논쟁", keywords="복지 정책", article_count=1,
            publisher_count=1, volume_score=1, growth_score=1, diversity_score=1,
            engagement_score=1, issue_score=1)
        session.add_all([article, topic])
        session.flush()
        session.add(TopicArticle(topic_id=topic.id, article_id=article.id))
        for i in range(2):
            session.add(Comment(article_id=article.id, platform="test", external_id=f"c{i}",
                body=f"복지 정책 의견 {i}", posted_at=now, like_count=i, reply_count=0,
                content_hash=f"comment-{i}".ljust(64, "0")))
        topic_id = topic.id
    register_topic_ids(factory, settings, [topic_id])
    completed = analyze_research_topics(factory, settings, gpt, limit=1)
    row, = records(settings)
    assert completed["completed"] == [topic_id] and completed["api_batches"] == 1
    assert row["topic_id"] == topic_id and row["category"] == "society"
    assert row["family_key"] == completed["completed_families"][0]
    assert row["research_run_id"] and row["workflow"] == "research_judgement"
    assert row["workload"] == "research" and row["prompt_version"] == settings.research_judge_prompt_version
    assert row["metric_version"] == settings.research_metric_version
    assert row["sampling_version"] == settings.research_sampling_version
    resumed = analyze_research_topics(factory, settings, gpt, limit=1)
    assert resumed["attempted"] == 0 and len(calls) == 1 and len(records(settings)) == 1


def test_context_category_takes_precedence_over_manager_category(monkeypatch, tmp_path):
    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path)
    token = usage_audit._current_log.set(SimpleNamespace(role="manager", category=None, cycle_id=3, write=lambda *args, **kw: None))
    class Fake:
        def parse(self, **kw):
            usage_audit.write_usage(settings, {"api_called": True, "call_id": "category"}, success=True)
    try:
        ContextualGPT(Fake(), category="economy", topic_id=3).parse()
    finally:
        usage_audit._current_log.reset(token)
    row, = records(settings)
    assert row["category"] == "economy" and row["cycle_id"] == 3



def test_parallel_appends_leave_complete_individual_records(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path)
    def append(i):
        usage_audit.write_usage(settings, {"api_called": True, "call_id": str(i),
            "usage": {"input": i, "total": i}}, success=True)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(append, range(100)))
    rows = records(settings)
    assert len(rows) == 100 and {r["call_id"] for r in rows} == {str(i) for i in range(100)}
    report = summarize_usage(tmp_path)
    assert report["requests"] == 100 and report["malformed_lines"] == 0
    assert report["groups"][0]["metrics"]["total"] == sum(range(100))


def test_windows_append_lock_seeks_to_end_under_lock_and_unlocks_on_failure(monkeypatch):
    import sys
    events = []
    fake = SimpleNamespace(LK_LOCK=1, LK_UNLCK=2,
        locking=lambda *args: events.append(("lock", *args)))
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    monkeypatch.setattr(usage_audit.os, "lseek", lambda *args: events.append(("seek", *args)))
    with pytest.raises(RuntimeError), usage_audit._append_lock(123, platform="nt"):
        events.append(("write",))
        raise RuntimeError("test")
    assert events == [("seek", 123, 0, 0), ("lock", 123, 1, 1),
                      ("seek", 123, 0, 2), ("write",),
                      ("seek", 123, 0, 0), ("lock", 123, 2, 1)]
