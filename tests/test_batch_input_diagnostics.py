"""Inventory reads actual selected inputs without API calls or domain writes."""
import importlib.util
import sys
from pathlib import Path

import pytest
import test_batch_fanout as fanout
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from test_batch_resume_diagnostics import seed_job

from progcons.comment_schemas import CommentImportItem
from progcons.comments import import_comments
from progcons.db import session_scope
from progcons.models import AnalysisJob, Article, Comment

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/diagnostics"))
from batchcheck.common import Report
from batchcheck.inputs import inspect_inputs, readonly_application

environment = fanout.environment


def add_comments(factory, article_id):
    import_comments(factory, article_id, [CommentImportItem(platform="demo", external_id=f"c{i}",
        body=f"PRIVATE_COMMENT 협상 의견 {i}") for i in range(50)])


def test_inventory_selects_body_comment_candidate_without_writes_or_router_creation(environment, tmp_path):
    settings, factory, topic_id, ids = environment
    add_comments(factory, ids[0])
    seed_job(settings, factory, topic_id)
    settings = settings.model_copy(update={"openai_api_key": ""})
    with session_scope(factory) as session:
        original = [(j.id, j.status, j.input_hash, j.attempts) for j in session.scalars(select(AnalysisJob))]
    report = Report(tmp_path, "inputs")
    assert inspect_inputs(settings, report, factory) == "PASS"
    assert report.data["recommended_topic_id"] == topic_id
    row = report.data["candidates"][0]
    assert row["articles_with_body"] == row["articles"] == 3
    assert row["selected_comments_with_text"] == row["selected_comments"] == 50
    assert row["comment_threshold_met"] is True
    assert row["article_response_exact_match"].startswith("not_checked")
    assert not settings.llm_state_file.exists()
    assert "PRIVATE_COMMENT" not in (report.path / "report.json").read_text()
    with session_scope(factory) as session:
        assert original == [(j.id, j.status, j.input_hash, j.attempts)
                            for j in session.scalars(select(AnalysisJob))]


def test_inventory_explains_empty_body_and_comment_inputs(environment, tmp_path):
    settings, factory, topic_id, ids = environment
    with session_scope(factory) as session:
        session.get(Article, ids[0]).body = ""
    seed_job(settings, factory, topic_id)
    report = Report(tmp_path, "inputs")
    assert inspect_inputs(settings, report, factory) == "WAIT"
    assert report.data["recommended_topic_id"] is None
    assert set(report.data["candidates"][0]["blockers"]) == {
        "selected_article_body_missing", "no_selected_comments", "publication_comment_threshold_not_met"}


def test_inventory_does_not_recommend_changed_comment_input(environment, tmp_path):
    settings, factory, topic_id, ids = environment
    add_comments(factory, ids[0])
    seed_job(settings, factory, topic_id)
    with session_scope(factory) as session:
        session.scalar(select(Comment)).content_hash = "f"*64
    report = Report(tmp_path, "inputs")
    assert inspect_inputs(settings, report, factory) == "WAIT"
    assert "input_fingerprint_changed" in report.data["candidates"][0]["blockers"]
    assert "comment_set" in report.data["candidates"][0]["changed_fields"]


def test_inventory_database_rejects_write_and_restores_connection(environment):
    _settings, factory, _topic_id, _ids = environment
    with (readonly_application(factory) as readers, readers() as session,
          pytest.raises(DBAPIError, match="readonly")):
        session.execute(text("DELETE FROM articles"))
    # query_only is connection-local; normal application connections still work.
    with session_scope(factory) as session:
        session.execute(text("UPDATE articles SET title=title"))


def test_inputs_entrypoint_never_opens_provider_client(environment, tmp_path, monkeypatch):
    settings, factory, topic_id, ids = environment
    add_comments(factory, ids[0])
    seed_job(settings, factory, topic_id)
    (tmp_path / "src/progcons").mkdir(parents=True)
    script = Path(__file__).resolve().parents[1] / "deploy/diagnostics/batch_check.py"
    spec = importlib.util.spec_from_file_location("input_check_cli", script)
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    def load(root, *, require_openai):
        assert root == tmp_path and require_openai is False
        return settings.model_copy(update={"openai_api_key": ""})
    monkeypatch.setattr(cli, "load_environment", load)
    monkeypatch.setattr(cli, "open_client", lambda *a: pytest.fail("inputs must not call any provider"))
    monkeypatch.setattr(sys, "argv", [str(script), "inputs", "--root", str(tmp_path), "--limit", "100"])
    assert cli.main() == 0
