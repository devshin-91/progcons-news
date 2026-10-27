from routing_test_support import historical_batch, fallbacks
"""Existing remote work may be watched/harvested, never resubmitted or published."""
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_batch_fanout as fanout
from test_batch_resume_diagnostics import seed_job
from test_opinion_service import FakeOpinionGPT

from progcons import analysis_schemas
from progcons.analysis_service import ArticleAnalysisWorkflow
from progcons.comment_schemas import CommentImportItem
from progcons.comments import import_comments
from progcons.free_llm_router import FreeFirstRouter
from progcons.gpt_client import OpenAIResponsesGPT
from progcons.llm_batch import LunaBatchWorker
from progcons.llm_state import BatchPending, RouterState

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/diagnostics"))
from batchcheck import resume, watch
from batchcheck.common import Report

@pytest.fixture
def environment(tmp_path, monkeypatch):
    from routing_test_support import experiment
    value = fanout.environment.__wrapped__(tmp_path, monkeypatch)
    experiment(value[0])
    return value


class Clock:
    value = 0

    def now(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds


class Remote(fanout.BatchServer):
    def __init__(self, *, waiting_polls=1, terminal="completed"):
        super().__init__()
        self.waiting_polls, self.terminal, self.polls = waiting_polls, terminal, 0
        self.files.retrieve = lambda file_id: SimpleNamespace(bytes=0)

    def retrieve(self, batch_id):
        self.polls += 1
        count = len(self.groups[batch_id])
        status = "in_progress" if self.polls <= self.waiting_polls else self.terminal
        return SimpleNamespace(id=batch_id, status=status, endpoint="/v1/responses",
            created_at=int(time.time())-100, expires_at=int(time.time())+86300, completed_at=None,
            output_file_id=batch_id if status == "completed" else None, error_file_id=None,
            request_counts=SimpleNamespace(total=count, completed=count if status == "completed" else count-1, failed=0))


def submit_articles(settings, factory, topic_id, server):
    gpt = OpenAIResponsesGPT(settings.openai_api_key, settings=settings)
    try:
        with pytest.raises(BatchPending):
            ArticleAnalysisWorkflow(settings, factory, gpt).analyze_topic(topic_id)
    finally:
        gpt.client.close()
    worker = LunaBatchWorker(settings, client=server)
    try:
        assert historical_batch(worker) == 3
    finally:
        worker.close()


def test_watch_real_harvest_and_free_comment_resume_leaves_other_batches_and_jobs_paused(environment, tmp_path, monkeypatch):
    settings, factory, topic_id, ids = environment
    import_comments(factory, ids[0], [CommentImportItem(platform="demo", external_id=f"c{i}",
        body=f"협상과 안보에 대한 의견 {i}") for i in range(50)])
    seed_job(settings, factory, topic_id)
    server = Remote()
    submit_articles(settings, factory, topic_id, server)
    state = RouterState(settings)
    with state.db() as db:
        db.execute("INSERT INTO llm_batches(id,status,batch_id,updated) VALUES ('unrelated','in_progress','other-remote',0)")
    monkeypatch.setattr(resume, "ensure_batch_paused", lambda: None)
    monkeypatch.setattr(LunaBatchWorker, "pump", lambda *a: pytest.fail("watch must never pump/submit"))
    monkeypatch.setattr(FreeFirstRouter, "catalog", lambda self, provider: ["mock-free"])
    def free_call(self, provider, model, options, timeout):
        schema = getattr(analysis_schemas, options["text"]["format"]["name"])
        assert schema.__name__ != "ArticleAnalysisOutput"
        output = FakeOpinionGPT().parse(model=model, system_prompt=options["input"][0]["content"],
                                       user_input=options["input"][1]["content"], schema=schema)
        return {"status": "completed", "output_text": output.model_dump_json()}
    monkeypatch.setattr(FreeFirstRouter, "_call", free_call)
    clock, report = Clock(), Report(tmp_path, "watch-one")
    assert watch.watch_one(settings, server, report, factory, topic_id=topic_id, interval=10,
                           clock=clock.now, sleep=clock.sleep) == "PASS"
    assert clock.value == 10 and len(server.sent) == 3
    child = json.loads(Path(report.data["resume_report"]).read_text())
    assert child["comment_analysis_count"] == 50
    assert sum(child["comment_orientation_counts"].values()) == 50
    assert child["keyword_impact_count"] > 0
    assert child["before"]["jobs"] == child["after"]["jobs"]
    assert child["after"]["publication_ids"] == []
    assert len(list(report.path.rglob("router-before.sqlite3"))) == 2
    with state.db() as db:
        assert db.execute("SELECT status FROM llm_batches WHERE id='unrelated'").fetchone()[0] == "in_progress"


@pytest.mark.parametrize("terminal,waiting_polls,expected,reason", [
    ("completed", 999, "WAIT", "watch_time_budget_reached_remote_job_preserved"),
    ("expired", 0, "FAIL", "remote_terminal_failure_requires_review"),
])
def test_wait_budget_or_remote_failure_preserves_pending_requests(environment, tmp_path, monkeypatch,
                                                                  terminal, waiting_polls, expected, reason):
    settings, factory, topic_id, _ids = environment
    seed_job(settings, factory, topic_id)
    server = Remote(terminal=terminal, waiting_polls=waiting_polls)
    submit_articles(settings, factory, topic_id, server)
    monkeypatch.setattr(resume, "ensure_batch_paused", lambda: None)
    monkeypatch.setattr(resume, "resume_one", lambda *a, **k: pytest.fail("no resume before successful harvest"))
    clock, report = Clock(), Report(tmp_path, "watch-one")
    assert watch.watch_one(settings, server, report, factory, topic_id=topic_id, interval=10, max_wait=10,
                           clock=clock.now, sleep=clock.sleep) == expected
    assert report.data["reason"] == reason
    assert RouterState(settings).summary()["requests"] == {"submitted": 3}
    assert len(server.sent) == 3
    assert not list(report.path.rglob("router-before.sqlite3"))


@pytest.mark.parametrize("inconsistency", ["queued", "terminal_group_with_pending_request"])
def test_watcher_stops_on_local_queue_without_submitting(environment, tmp_path, monkeypatch, inconsistency):
    settings, factory, topic_id, _ids = environment
    seed_job(settings, factory, topic_id)
    server = Remote()
    submit_articles(settings, factory, topic_id, server)
    state = RouterState(settings)
    with state.db() as db:
        if inconsistency == "queued":
            db.execute("UPDATE llm_requests SET status='queued',group_id=NULL")
        else:
            db.execute("UPDATE llm_batches SET status='completed'")
    monkeypatch.setattr(resume, "ensure_batch_paused", lambda: None)
    report = Report(tmp_path, "watch-one")
    assert watch.watch_one(settings, server, report, factory, topic_id=topic_id) == "WAIT"
    assert report.data["reason"] == "local_requests_require_review_no_submission"
    assert server.polls == 0 and len(server.sent) == 3


def test_watcher_refuses_activated_timer(environment, tmp_path, monkeypatch):
    settings, factory, topic_id, _ids = environment
    def active():
        raise RuntimeError("pause_batch_timer_and_service_before_resume_check")
    monkeypatch.setattr(resume, "ensure_batch_paused", active)
    server, report = Remote(), Report(tmp_path, "watch-one")
    with pytest.raises(RuntimeError, match="pause_batch_timer"):
        watch.watch_one(settings, server, report, factory, topic_id=topic_id)
    assert server.polls == 0
