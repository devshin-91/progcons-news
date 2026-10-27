"""Rehearse the real completion path without touching the production database."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import test_batch_fanout as fanout
from sqlalchemy import event, select
from test_batch_resume_diagnostics import seed_job
from test_opinion_service import FakeOpinionGPT

from progcons.db import session_scope
from progcons.llm_state import RouterState
from progcons.models import AnalysisJob, Article, TopicOpinionRecord, TopicPublication
from progcons.opinion_service import OpinionAnalysisWorkflow

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/diagnostics"))
from batchcheck import preview
from batchcheck.common import Report

environment = fanout.environment


def completed_job(environment, monkeypatch):
    settings, factory, topic_id, _ids = environment
    monkeypatch.setattr(preview, "ensure_batch_paused", lambda: None)
    result = OpinionAnalysisWorkflow(settings, factory, FakeOpinionGPT(), publishing_mode=True).analyze_topic_with_record(topic_id)
    seed_job(settings, factory, topic_id)
    with session_scope(factory) as session:
        session.scalar(select(AnalysisJob)).status = "queued"
    return settings, factory, topic_id, result


def forbid_production_writes(factory):
    def guard(connection, cursor, statement, parameters, context, executemany):
        assert statement.lstrip().split()[0].upper() not in {"INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "DROP"}
    event.listen(factory.kw["bind"], "before_cursor_execute", guard)


def test_real_completion_reuses_final_cache_and_publishes_only_in_memory(environment, tmp_path, monkeypatch):
    settings, factory, topic_id, _result = completed_job(environment, monkeypatch)
    forbid_production_writes(factory)
    monkeypatch.setattr(FakeOpinionGPT, "parse", lambda *a, **kw: pytest.fail("no new inference"))
    report = Report(tmp_path, "preview-job")
    assert preview.preview_job(settings, report, factory, topic_id=topic_id) == "PASS"
    outcome = report.data["rehearsal"]
    assert outcome["after"]["job"]["status"] == "ready"
    assert len(outcome["after"]["publications"]) == 1
    assert outcome["release_would_be_visible"] is True
    assert outcome["terminal_job_claimable"] is False
    assert report.data["production_writes"] == report.data["provider_api_calls"] == 0
    assert not settings.llm_state_file.exists()
    with session_scope(factory) as session:
        assert session.scalar(select(AnalysisJob)).status == "queued"
        assert list(session.scalars(select(TopicPublication))) == []
    assert "정부는 협상을 제안했다" not in (report.path / "report.json").read_text()


def test_exclusion_uses_real_policy_and_persists_reason_without_production_changes(environment, tmp_path, monkeypatch):
    settings, factory, topic_id, result = completed_job(environment, monkeypatch)
    bundle = result.bundle.model_copy(deep=True)
    bundle.framing.issue_assessment.newsworthy = False
    bundle.framing.issue_assessment.reason = "테스트 제외 사유"
    with session_scope(factory) as session:
        session.get(TopicOpinionRecord, result.record_id).result_json = bundle.model_dump_json()
    forbid_production_writes(factory)
    report = Report(tmp_path, "preview-job")
    assert preview.preview_job(settings, report, factory, topic_id=topic_id) == "PASS"
    assert report.data["rehearsal"]["after"]["job"]["status"] == "excluded"
    assert report.data["rehearsal"]["after"]["publications"] == []
    assert "테스트 제외 사유" in report.data["exclusion_reason"]


@pytest.mark.parametrize("cause,reason", [
    ("changed", "target_inputs_changed_no_automatic_refresh"),
    ("cache_missing", "exact_final_analysis_cache_missing_no_inference"),
    ("force", "force_recompute_job_requires_new_analysis"),
    ("pending", "batch_dependency_not_ready"),
    ("framing_missing", "cached_article_framing_rows_missing"),
])
def test_boundaries_explain_why_a_job_cannot_finish(environment, tmp_path, monkeypatch, cause, reason):
    settings, factory, topic_id, result = completed_job(environment, monkeypatch)
    with session_scope(factory) as session:
        job = session.scalar(select(AnalysisJob))
        if cause == "changed":
            session.scalar(select(Article)).content_hash = "z"*64
        elif cause == "cache_missing":
            session.get(TopicOpinionRecord, result.record_id).model = "different-model"
        elif cause == "force":
            job.force_recompute = True
        elif cause == "pending":
            job.status, job.error = "waiting_batch", "batch_pending:representative"
        else:
            bundle = result.bundle.model_copy(deep=True)
            bundle.article_framing_ids.append(999999)
            session.get(TopicOpinionRecord, result.record_id).result_json = bundle.model_dump_json()
    if cause == "pending":
        RouterState(settings)
    forbid_production_writes(factory)
    report = Report(tmp_path, "preview-job")
    assert preview.preview_job(settings, report, factory, topic_id=topic_id) == "WAIT"
    assert report.data["reason"] == reason


def test_completed_dependency_wakes_job_without_modifying_router(environment, tmp_path, monkeypatch):
    settings, factory, topic_id, _result = completed_job(environment, monkeypatch)
    with session_scope(factory) as session:
        job = session.scalar(select(AnalysisJob))
        job.status, job.error = "waiting_batch", "batch_pending:representative"
    state = RouterState(settings)
    with state.db() as db:
        db.execute("INSERT INTO llm_requests(key,status,options,created,updated) VALUES(?,?,?,?,?)",
                   ("representative", "completed", "{}", 1, 1))
    before = settings.llm_state_file.read_bytes()
    forbid_production_writes(factory)
    report = Report(tmp_path, "preview-job")
    assert preview.preview_job(settings, report, factory, topic_id=topic_id) == "PASS"
    assert report.data["dependency_status"] == "completed"
    assert settings.llm_state_file.read_bytes() == before
    with session_scope(factory) as session:
        assert session.scalar(select(AnalysisJob)).status == "waiting_batch"


def test_preview_entrypoint_requires_no_provider_client_or_key(environment, tmp_path, monkeypatch):
    settings, _factory, topic_id, _result = completed_job(environment, monkeypatch)
    (tmp_path / "src/progcons").mkdir(parents=True)
    path = Path(__file__).resolve().parents[1] / "deploy/diagnostics/batch_check.py"
    spec = importlib.util.spec_from_file_location("preview_cli", path)
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    def load(root, *, require_openai):
        assert require_openai is False
        return settings.model_copy(update={"openai_api_key": ""})
    monkeypatch.setattr(cli, "load_environment", load)
    monkeypatch.setattr(cli, "open_client", lambda *a: pytest.fail("no provider client"))
    monkeypatch.setattr(sys, "argv", [str(path), "preview-job", "--root", str(tmp_path), "--topic", str(topic_id)])
    assert cli.main() == 0
    report = json.loads(next(tmp_path.glob("logs/batch-verification/*/report.json")).read_text())
    assert report["status"] == "PASS"
