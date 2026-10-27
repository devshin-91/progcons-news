"""One cached job can commit atomically and recover checks without inference."""
import importlib.util
import json
import sys
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
import test_batch_fanout as fanout
from sqlalchemy import select
from test_batch_job_preview import completed_job

from progcons import publishing
from progcons.db import session_scope
from progcons.models import (
    AnalysisJob,
    Article,
    FeedRelease,
    Topic,
    TopicAnalysisArtifact,
    TopicOpinionRecord,
    TopicPublication,
)
from progcons.presentation_service import load_topic_page

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/diagnostics"))
from batchcheck import publish
from batchcheck.common import Report

environment = fanout.environment


def setup(environment, monkeypatch):
    settings, factory, topic_id, result = completed_job(environment, monkeypatch)
    monkeypatch.setattr(publish, "ensure_batch_paused", lambda: None)
    monkeypatch.setattr("progcons.feed_cache.refresh_feed_cache", lambda *a: {"status": "warmed"})
    with session_scope(factory) as session:
        job_id = session.scalar(select(AnalysisJob.id))
    monkeypatch.setattr(publish, "verify_http", lambda base_url, **kw: {"status": "PASS", **kw})
    return settings, factory, topic_id, job_id, result.record_id


def run(case, tmp_path, **options):
    settings, factory, topic_id, job_id, record_id = case
    report = Report(tmp_path, "publish-one")
    status = publish.publish_one(settings, report, factory, topic_id=topic_id,
        job_id=job_id, record_id=record_id, base_url="https://example.com", apply=True, **options)
    return status, report


def inventory(factory):
    with session_scope(factory) as session:
        return {
            "jobs": [(j.id, j.status, j.attempts, j.worker_id, j.artifact_id, j.error)
                     for j in session.scalars(select(AnalysisJob).order_by(AnalysisJob.id))],
            "artifacts": list(session.scalars(select(TopicAnalysisArtifact.id))),
            "publications": list(session.scalars(select(TopicPublication.id))),
            "releases": [(r.id, r.status, r.ready_count, r.published_at)
                         for r in session.scalars(select(FeedRelease).order_by(FeedRelease.id))],
        }


def test_commit_once_reuses_cache_and_repeat_preserves_publication_and_attempts(environment, tmp_path, monkeypatch):
    case = setup(environment, monkeypatch)
    settings, factory, topic_id, _job_id, _record_id = case
    status, report = run(case, tmp_path)
    assert status == "PASS" and report.data["production_committed"] is True
    assert report.data["publication"]["already_applied"] is False
    assert (report.path / "job-before.json").is_file()
    page = load_topic_page(factory, topic_id, settings)
    assert page["topic"]["published_at"] is not None
    assert page["opinion"]["analysis_version"] == report.data["publication"]["input_hash"]
    before = inventory(factory)
    again, second = run(case, tmp_path)
    assert again == "PASS" and second.data["publication"]["already_applied"] is True
    assert inventory(factory) == before
    assert not settings.llm_state_file.exists(), "publishing must not initialize router state"


def test_finish_then_exception_rolls_back_claim_artifact_publication_and_release(environment, tmp_path, monkeypatch):
    case = setup(environment, monkeypatch)
    before = inventory(case[1])
    def fail(*args):
        raise RuntimeError("injected_failure_after_finish_before_commit")
    monkeypatch.setattr(publishing, "finalize_release", fail)
    with pytest.raises(RuntimeError, match="injected_failure"):
        run(case, tmp_path)
    assert inventory(case[1]) == before


def test_explicit_claim_leaves_an_earlier_queued_sibling_untouched(environment, tmp_path, monkeypatch):
    case = setup(environment, monkeypatch)
    _settings, factory, topic_id, job_id, _record = case
    with session_scope(factory) as session:
        original = session.get(Topic, topic_id)
        values = {c.name: getattr(original, c.name) for c in Topic.__table__.columns if c.name != "id"}
        values["cluster_key"] = "other-topic"
        sibling = Topic(**values)
        session.add(sibling)
        session.flush()
        target = session.get(AnalysisJob, job_id)
        session.add(AnalysisJob(id=0, topic_id=sibling.id, release_id=target.release_id,
            status="queued", input_hash="q"*64, article_set_hash="a"*64, comment_set_hash="c"*64))
    assert run(case, tmp_path)[0] == "PASS"
    with session_scope(factory) as session:
        sibling = session.get(AnalysisJob, 0)
        assert sibling.status == "queued" and sibling.attempts == 0 and sibling.worker_id is None
        assert [p.topic_id for p in session.scalars(select(TopicPublication))] == [topic_id]


@pytest.mark.parametrize("case_name,reason", [
    ("job", "explicit_job_does_not_match_latest_topic_job"),
    ("record", "explicit_opinion_record_is_not_exact_current_cache"),
    ("input", "target_inputs_changed_no_automatic_refresh"),
    ("force", "target_job_not_available_for_cached_publication"),
    ("owner", "target_job_has_existing_owner"),
    ("excluded", "cached_bundle_no_longer_publishable"),
    ("dependency", "batch_dependency_not_ready"),
])
def test_preconditions_leave_database_unchanged(environment, tmp_path, monkeypatch, case_name, reason):
    case = list(setup(environment, monkeypatch))
    settings, factory, _topic, job_id, record_id = case
    with session_scope(factory) as session:
        job = session.get(AnalysisJob, job_id)
        if case_name == "job":
            case[3] = 999999
        elif case_name == "record":
            case[4] = 999999
        elif case_name == "input":
            session.scalar(select(Article)).content_hash = "x"*64
        elif case_name == "force":
            job.force_recompute = True
        elif case_name == "owner":
            job.worker_id = "another-worker"
        elif case_name == "excluded":
            record = session.get(TopicOpinionRecord, record_id)
            data = json.loads(record.result_json)
            data["framing"]["issue_assessment"]["newsworthy"] = False
            record.result_json = json.dumps(data)
        else:
            job.status, job.error = "waiting_batch", "batch_pending:key"
    if case_name == "dependency":
        from progcons.llm_state import RouterState
        RouterState(settings)
    before = inventory(factory)
    status, report = run(case, tmp_path)
    assert status == "WAIT" and report.data["reason"] == reason
    assert report.data["production_committed"] is False
    assert inventory(factory) == before


def test_verification_failure_keeps_commit_and_retry_does_not_reclaim(environment, tmp_path, monkeypatch):
    case = setup(environment, monkeypatch)
    def timeout(*a, **kw):
        raise httpx.ConnectTimeout("PRIVATE_NETWORK_ERROR")
    monkeypatch.setattr(publish, "verify_http", timeout)
    status, report = run(case, tmp_path)
    assert status == "WAIT" and report.data["production_committed"] is True
    assert report.data["reason"] == "published_verification_pending"
    assert "PRIVATE_NETWORK_ERROR" not in (report.path / "report.json").read_text()
    committed = inventory(case[1])
    monkeypatch.setattr(publish, "verify_http", lambda *a, **kw: {"status": "PASS"})
    assert run(case, tmp_path)[0] == "PASS"
    assert inventory(case[1]) == committed


def test_completed_waiting_dependency_is_read_without_router_writes(environment, tmp_path, monkeypatch):
    from progcons.llm_state import RouterState

    case = setup(environment, monkeypatch)
    settings, factory, _topic, job_id, _record_id = case
    with session_scope(factory) as session:
        job = session.get(AnalysisJob, job_id)
        job.status, job.error = "waiting_batch", "batch_pending:done-key"
    state = RouterState(settings)
    with state.db() as db:
        db.execute("INSERT INTO llm_requests(key,status,options,created,updated) VALUES(?,?,?,?,?)",
                   ("done-key", "completed", "{}", 1, 1))
    before = settings.llm_state_file.read_bytes()
    assert run(case, tmp_path)[0] == "PASS"
    assert settings.llm_state_file.read_bytes() == before


def test_cache_unavailable_reports_committed_but_not_fully_verified(environment, tmp_path, monkeypatch):
    case = setup(environment, monkeypatch)
    monkeypatch.setattr("progcons.feed_cache.refresh_feed_cache", lambda *a: {"status": "unavailable"})
    status, report = run(case, tmp_path)
    assert status == "WAIT" and report.data["production_committed"] is True
    assert report.data["reason"] == "published_feed_visibility_needs_review"


def test_ambiguous_commit_is_reconciled_by_same_explicit_ids_without_duplicate_work(environment, tmp_path, monkeypatch):
    case = setup(environment, monkeypatch)
    original = publish.atomic_factory
    @contextmanager
    def lost_ack(factory, **kwargs):
        with original(factory, **kwargs) as scoped:
            yield scoped
        raise RuntimeError("connection_lost_after_commit_ack_unknown")
    monkeypatch.setattr(publish, "atomic_factory", lost_ack)
    status, report = run(case, tmp_path)
    assert status == "WAIT" and report.data["production_committed"] is None
    assert report.data["commit_state"] == "unknown"
    before = inventory(case[1])
    assert len(before["publications"]) == 1
    monkeypatch.setattr(publish, "atomic_factory", original)
    status, report = run(case, tmp_path)
    assert status == "PASS" and report.data["publication"]["already_applied"] is True
    assert inventory(case[1]) == before


def test_plan_is_read_only_and_checks_explicit_ids(environment, tmp_path, monkeypatch):
    settings, factory, topic_id, job_id, record_id = setup(environment, monkeypatch)
    before = inventory(factory)
    report = Report(tmp_path, "publish-one")
    assert publish.publish_one(settings, report, factory, topic_id=topic_id,
        job_id=job_id, record_id=record_id+100, base_url="https://example.com") == "WAIT"
    assert report.data["reason"] == "explicit_ids_do_not_match_preview"
    assert inventory(factory) == before


@pytest.mark.parametrize("bad", ["wrong_topic", "wrong_version", "wrong_comments", "not_published", "not_in_home", None])
def test_http_verification_matches_identity_and_does_not_accept_merely_http200(bad):
    page = {"topic": {"topic_id": 61, "published_at": "2026-10-21T04:00:00Z"},
            "opinion": {"analysis_version": "f"*64, "comment_analysis_count": 182}}
    if bad == "wrong_topic":
        page["topic"]["topic_id"] = 62
    elif bad == "wrong_version":
        page["opinion"]["analysis_version"] = "different"
    elif bad == "wrong_comments":
        page["opinion"]["comment_analysis_count"] = 0
    elif bad == "not_published":
        page["topic"]["published_at"] = None
    seen = []
    def respond(request):
        assert request.method == "GET" and not request.headers.get("authorization")
        seen.append(request.url.path)
        if request.url.path == "/api/ready":
            return httpx.Response(200, json={"status": "ready", "database": "ok"})
        if request.url.path.endswith("/page"):
            return httpx.Response(200, json=page)
        if request.url.path == "/api/home":
            rows = [] if bad == "not_in_home" else [{"topic_id": 61}]
            return httpx.Response(200, json={"all_categories": {"society": rows}})
        if request.url.path == "/_app/mode":
            return httpx.Response(200, json={"mode": "react"})
        return httpx.Response(200, text='<html><div id="root"></div></html>', headers={"content-type": "text/html"})
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        if bad and bad != "not_in_home":
            with pytest.raises(RuntimeError, match="does_not_match"):
                publish.verify_http("https://example.com", topic_id=61, input_hash="f"*64, comment_count=182, client=client)
        else:
            result = publish.verify_http("https://example.com", topic_id=61, input_hash="f"*64, comment_count=182, client=client)
            assert result["status"] == ("WAIT" if bad else "PASS")
            assert result["browser_render_verified"] is False
            assert len(seen) == 5 and result["home_feed_contains_topic"] is (bad is None)


def test_publish_cli_never_opens_provider_client(environment, tmp_path, monkeypatch):
    settings, _factory, topic_id, job_id, record_id = setup(environment, monkeypatch)
    (tmp_path / "src/progcons").mkdir(parents=True)
    path = Path(__file__).resolve().parents[1] / "deploy/diagnostics/batch_check.py"
    spec = importlib.util.spec_from_file_location("publish_cli", path)
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    def load(root, *, require_openai):
        assert require_openai is False
        return settings.model_copy(update={"openai_api_key": ""})
    monkeypatch.setattr(cli, "load_environment", load)
    monkeypatch.setattr(cli, "open_client", lambda *a: pytest.fail("no OpenAI metadata or inference"))
    monkeypatch.setattr(sys, "argv", [str(path), "publish-one", "--root", str(tmp_path), "--topic", str(topic_id),
        "--job", str(job_id), "--record", str(record_id), "--url", "https://example.com", "--apply"])
    assert cli.main() == 0
