"""Resume the real analysis workflow for one topic without publishing/submitting."""
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_batch_fanout as fanout
from test_opinion_service import FakeOpinionGPT

from progcons import analysis_schemas
from progcons.analysis_service import ArticleAnalysisWorkflow
from progcons.db import session_scope
from progcons.free_llm_router import FreeFirstRouter
from progcons.gpt_client import OpenAIResponsesGPT
from progcons.llm_batch import LunaBatchWorker
from progcons.llm_state import BatchPending, RouterState
from progcons.models import AnalysisJob, FeedRelease
from progcons.publishing import topic_input_state

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/diagnostics"))
from batchcheck import resume
from batchcheck.common import Report


@pytest.fixture
def environment(tmp_path, monkeypatch):
    from routing_test_support import experiment
    value = fanout.environment.__wrapped__(tmp_path, monkeypatch)
    experiment(value[0])
    return value


def seed_job(settings, factory, topic_id):
    with session_scope(factory) as session:
        release = FeedRelease(snapshot_at=datetime.now(UTC), release_hash="r"*64,
                              status="building", expected_count=1)
        session.add(release)
        session.flush()
        state = topic_input_state(session, settings, topic_id)
        session.add(AnalysisJob(release_id=release.id, topic_id=topic_id, status="waiting_batch",
            input_hash=state.input_hash, article_set_hash=state.article_set_hash,
            comment_set_hash=state.comment_set_hash, error="batch_pending:representative"))


def complete_article_batch(settings, factory, topic_id):
    gpt = OpenAIResponsesGPT(settings.openai_api_key, settings=settings)
    try:
        with pytest.raises(BatchPending):
            ArticleAnalysisWorkflow(settings, factory, gpt).analyze_topic(topic_id)
    finally:
        gpt.client.close()
    worker = LunaBatchWorker(settings, client=fanout.BatchServer())
    from routing_test_support import historical_batch
    historical_batch(worker)
    assert worker.pump(include_paid_backup=False)['completed'] == 3


def test_one_topic_consumes_real_cached_batch_then_free_stages_without_publishing(environment, tmp_path, monkeypatch):
    settings, factory, topic_id, ids = environment
    seed_job(settings, factory, topic_id)
    complete_article_batch(settings, factory, topic_id)
    monkeypatch.setattr(resume, "ensure_batch_paused", lambda: None)
    monkeypatch.setattr(LunaBatchWorker, "pump", lambda *a: pytest.fail("no Batch submit/retrieve in resume"))
    monkeypatch.setattr(FreeFirstRouter, "catalog", lambda self, provider: ["mock-free"])
    calls = []
    def free_call(self, provider, model, options, timeout):
        name = options["text"]["format"]["name"]
        assert name != "ArticleAnalysisOutput", "original Batch articles must be reused"
        calls.append(name)
        output = FakeOpinionGPT().parse(model=model, system_prompt=options["input"][0]["content"],
            user_input=options["input"][1]["content"], schema=getattr(analysis_schemas, name))
        return {"status": "completed", "output_text": output.model_dump_json()}
    monkeypatch.setattr(FreeFirstRouter, "_call", free_call)
    report = Report(tmp_path, "resume-one")
    assert resume.resume_one(settings, report, factory, topic_id=topic_id) == "PASS"
    assert len(report.data["after"]["article_analysis"]) == len(ids)
    assert len(report.data["after"]["topic_opinion"]) == 1
    assert report.data["before"]["jobs"] == report.data["after"]["jobs"]
    assert report.data["after"]["publication_ids"] == []
    assert report.data["warning_count"] == len(report.data["warnings"])
    assert len(report.data["article_input_coverage"]) == len(ids)
    assert "TopicAnalysisOutput" in calls and "VerificationOutput" in calls
    state = RouterState(settings)
    assert len(state.summary()["batches"]) == 1
    before_calls = list(calls)
    again = Report(tmp_path, "resume-one")
    assert resume.resume_one(settings, again, factory, topic_id=topic_id) == "PASS"
    assert calls == before_calls


def test_one_topic_can_queue_next_stage_without_submitting_or_resuming_other_jobs(environment, tmp_path, monkeypatch):
    settings, factory, topic_id, ids = environment
    seed_job(settings, factory, topic_id)
    complete_article_batch(settings, factory, topic_id)
    monkeypatch.setattr(resume, "ensure_batch_paused", lambda: None)
    monkeypatch.setattr(LunaBatchWorker, "pump", lambda *a: pytest.fail("no Batch submission"))
    report = Report(tmp_path, "resume-one")
    assert resume.resume_one(settings, report, factory, topic_id=topic_id) == "WAIT"
    assert report.data["reason"] == "next_stage_queued_locally_not_submitted"
    assert len(report.data["after"]["article_analysis"]) == len(ids)
    assert report.data["after"]["publication_ids"] == []
    assert report.data["after"]["jobs"] == report.data["before"]["jobs"]
    state = RouterState(settings)
    assert len(state.summary()["batches"]) == 1
    with state.db() as db:
        queued = list(db.execute("SELECT options FROM llm_requests WHERE status='queued'"))
    assert len(queued) == 1 and json.loads(queued[0][0])["text"]["format"]["name"] == "TopicAnalysisOutput"


def test_uncached_article_stops_without_new_article_inference(environment, tmp_path, monkeypatch):
    settings, factory, topic_id, _ids = environment
    seed_job(settings, factory, topic_id)
    RouterState(settings)
    monkeypatch.setattr(resume, "ensure_batch_paused", lambda: None)
    report = Report(tmp_path, "resume-one")
    assert resume.resume_one(settings, report, factory, topic_id=topic_id) == "WAIT"
    assert report.data["reason"] == "article_request_not_completed_no_new_article_inference"
    assert report.data["request_status"] == "missing"
    assert report.data["after"]["article_analysis"] == []
    assert RouterState(settings).summary()["requests"] == {}


def test_changed_fingerprint_does_not_refresh_or_start_analysis(environment, tmp_path, monkeypatch):
    settings, factory, topic_id, _ids = environment
    seed_job(settings, factory, topic_id)
    RouterState(settings)
    monkeypatch.setattr(resume, "ensure_batch_paused", lambda: None)
    report = Report(tmp_path, "resume-one")
    changed = settings.model_copy(update={"analysis_prompt_version": "changed"})
    with pytest.raises(RuntimeError, match="target_inputs_changed"):
        resume.resume_one(changed, report, factory, topic_id=topic_id)
    assert not (report.path / "router-before.sqlite3").exists()


def test_resume_refuses_active_batch_timer(monkeypatch):
    monkeypatch.setattr(resume.subprocess, "run", lambda *a, **k:
                        SimpleNamespace(stdout="active\ninactive\n", returncode=3))
    with pytest.raises(RuntimeError, match="pause_batch_timer"):
        resume.ensure_batch_paused()
