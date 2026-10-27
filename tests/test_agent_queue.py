import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import test_batch_fanout as fanout
from sqlalchemy import select

from progcons.agent_queue import (
    analysis_deadline,
    checkpoint_owned_jobs,
    prepare_agent_release,
    record_deferral,
)
from progcons.db import session_scope
from progcons.free_llm_router import _chat_response, _gemini_response
from progcons.gpt_client import StructuredResponseError
from progcons.llm_state import RouterState, error_identity
from progcons.models import AnalysisJob, CategoryAgentRun, ManagerCycle, Topic

environment = fanout.environment


def seed(environment, *, category="tech_science", status="waiting"):
    settings, factory, topic_id, _ = environment
    with session_scope(factory) as session:
        session.get(Topic, topic_id).category = category
        cycle = ManagerCycle(window_key="2026-10-22T15:00:00+09:00", window_end=datetime.now(UTC),
                             status="completed_with_errors", finished_at=datetime.now(UTC))
        session.add(cycle)
        session.flush()
        session.add(CategoryAgentRun(cycle_id=cycle.id, category=category, status=status,
            phase="waiting_for_analysis_turn", report_json=json.dumps({"topic_ids": [topic_id],
                "errors": [], "stop_detail": {"cause": "cycle_budget_exceeded", "phase": "waiting_for_analysis_turn"}})))
        return settings, factory, cycle.id, topic_id


def test_eligible_work_is_durable_before_any_agent_inference_and_preparation_is_idempotent(environment):
    settings, factory, cycle_id, topic_id = seed(environment)
    fields = prepare_agent_release(factory, settings, cycle_id, "tech_science", [topic_id])
    with session_scope(factory) as session:
        jobs = session.scalars(select(AnalysisJob)).all()
        assert len(jobs) == 1 and jobs[0].status == "queued" and jobs[0].attempts == 0
        agent = session.scalar(select(CategoryAgentRun))
        assert json.loads(agent.report_json)["release_id"] == fields["release_id"]
    assert RouterState(settings).get("batch_resume_releases") == [fields["release_id"]]
    assert prepare_agent_release(factory, settings, cycle_id, "tech_science", [topic_id]) == fields
    with session_scope(factory) as session:
        assert len(session.scalars(select(AnalysisJob)).all()) == 1


def test_preparation_preserves_existing_comment_eligibility_gate(environment):
    settings, factory, cycle_id, topic_id = seed(environment, category="politics")
    fields = prepare_agent_release(factory, settings, cycle_id, "politics", [topic_id])
    assert fields["publishing"]["status"] == "skipped"
    with session_scope(factory) as session:
        assert not session.scalars(select(AnalysisJob)).all()
    assert "release_id" not in fields


def test_free_first_agent_slice_leaves_time_for_other_categories(environment):
    settings, *_ = environment
    assert analysis_deadline(settings, 9900, now=100) == 220
    assert analysis_deadline(settings, 150, now=100) == 150
    assert analysis_deadline(settings.model_copy(update={"llm_routing_mode": "direct"}), 9900, now=100) == 9900


@pytest.mark.parametrize(("now", "reason"), [(100, "analysis_slice_or_free_budget"), (9900, "cycle_budget_exceeded")])
def test_queued_continuation_has_precise_reason_not_a_fake_failed_request(environment, now, reason):
    settings, *_ = environment
    report = {"errors": [], "publishing": {"job_status_counts": {"queued": 5}, "errors": {}}}
    record_deferral(report, settings, 9900, now=now)
    assert report["errors"] == []
    assert report["deferred"][0]["reason"] == reason
    assert report["publishing"]["deferred_count"] == 5


def test_timeout_before_slot_can_be_registered_without_retrying_policy_failed_jobs(environment, tmp_path):
    settings, factory, _cycle_id, _topic_id = seed(environment, status="timeout")
    path = Path(__file__).resolve().parents[1] / "deploy/scripts/recover_unqueued_agents.py"
    spec = importlib.util.spec_from_file_location("recover_unqueued", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    from batchcheck.common import Report
    report = Report(tmp_path, "unqueued-test")
    assert module.recover(settings, factory, report)["eligible_agents"] == 1
    with session_scope(factory) as session:
        assert not session.scalars(select(AnalysisJob)).all()
    result = module.recover(settings, factory, report, apply=True)
    assert result["provider_calls"] == 0
    assert result["results"][0]["release_id"]
    with session_scope(factory) as session:
        agent = session.scalar(select(CategoryAgentRun))
        assert agent.status == "timeout"  # Historical execution record stays accurate.
        job = session.scalar(select(AnalysisJob))
        job.status, job.error = "failed", "refusal"
    assert module.recover(settings, factory, report, apply=True)["eligible_agents"] == 0
    with session_scope(factory) as session:
        assert session.scalar(select(AnalysisJob)).error == "refusal"


def test_dead_agent_timeout_requeues_only_owned_running_work(environment):
    settings, factory, *_ = environment
    fanout.seed_waiting_jobs(environment)
    with session_scope(factory) as session:
        first, second = session.scalars(select(AnalysisJob).order_by(AnalysisJob.id)).all()
        first.status, first.worker_id = "running", "agent:3:tech_science"
        second.status, second.worker_id = "running", "another-live-worker"
    with session_scope(factory) as session:
        assert checkpoint_owned_jobs(session, settings, 3, "tech_science", "timeout", "budget") == 1
    with session_scope(factory) as session:
        first, second = session.scalars(select(AnalysisJob).order_by(AnalysisJob.id)).all()
        assert first.status == "queued" and first.error is None and first.worker_id is None
        assert second.status == "running" and second.worker_id == "another-live-worker"
    assert RouterState(settings).get("batch_resume_releases") == [1]


@pytest.mark.parametrize(("parse", "payload", "field", "expected"), [
    (_chat_response, {"choices": [{"message": {"refusal": "private refusal body"}, "finish_reason": "stop"}]}, "refusal_signal", "message_refusal"),
    (_chat_response, {"choices": [{"message": {}, "finish_reason": "content_filter"}]}, "provider_finish_reason", "content_filter"),
    (_gemini_response, {"promptFeedback": {"blockReason": "SAFETY"}}, "provider_block_reason", "SAFETY"),
    (_gemini_response, {"candidates": [{"finishReason": "RECITATION"}]}, "provider_finish_reason", "RECITATION"),
])
def test_refusal_signal_is_recorded_without_body_and_remains_terminal(environment, parse, payload, field, expected):
    with pytest.raises(StructuredResponseError) as caught:
        parse(payload)
    assert caught.value.reason == "refusal"
    details = error_identity(caught.value)
    assert details[field] == expected and "private refusal body" not in json.dumps(details)
    settings, *_ = environment
    state = RouterState(settings)
    state.event("free_error", key="blocked", **details)
    assert state.summary()["recent_events"][0]["details"][field] == expected
