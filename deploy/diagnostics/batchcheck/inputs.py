"""Find useful existing test inputs without inference, collection or DB writes."""
from __future__ import annotations

from contextlib import contextmanager

from sqlalchemy import func, select, text
from sqlalchemy.orm import sessionmaker

from .common import readonly_state


@contextmanager
def readonly_application(factory):
    """Bind all actual workflow loaders to one database-enforced read-only view."""
    engine = factory.kw["bind"]
    with engine.connect() as connection:
        postgres = connection.dialect.name == "postgresql"
        sqlite = connection.dialect.name == "sqlite"
        if not (postgres or sqlite):
            raise RuntimeError("input_inventory_requires_postgresql_or_sqlite")
        if postgres:
            connection = connection.execution_options(isolation_level="REPEATABLE READ")
        transaction = connection.begin()
        try:
            connection.execute(text("SET TRANSACTION READ ONLY" if postgres else "PRAGMA query_only=ON"))
            yield sessionmaker(bind=connection, expire_on_commit=False, join_transaction_mode="rollback_only")
        finally:
            if transaction.is_active:
                transaction.rollback()
            if sqlite:
                connection.execute(text("PRAGMA query_only=OFF"))
                connection.commit()


def local_stages(path):
    """Context counts help inspection; they do not prove exact prompt cache hits."""
    if not path.is_file():
        return {}, "missing"
    stages = {}
    with readonly_state(path) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"llm_requests", "llm_request_meta"}.issubset(tables):
            return {}, "metadata_unavailable"
        rows = db.execute(
            "SELECT json_extract(m.context,'$.topic_id') AS topic_id,m.schema_name,r.status,COUNT(*) AS n "
            "FROM llm_requests r JOIN llm_request_meta m ON m.key=r.key "
            "GROUP BY topic_id,m.schema_name,r.status")
        for row in rows:
            stages.setdefault(row["topic_id"], {}).setdefault(row["schema_name"], {})[row["status"]] = row["n"]
    return stages, "read_only_context_counts_not_exact_prompt_validation"


def inspect_inputs(settings, report, factory, *, limit=100):
    from progcons.db import session_scope
    from progcons.eligibility import meets_comment_threshold
    from progcons.models import AnalysisJob, Article, Comment, Topic
    from progcons.opinion_service import OpinionAnalysisWorkflow
    from progcons.publishing import input_change_fields, topic_input_state

    stages, state_source = local_stages(settings.llm_state_file.resolve())
    candidates = []
    with readonly_application(factory) as readers:
        workflow = OpinionAnalysisWorkflow(settings, readers, None, publishing_mode=True)
        with session_scope(readers) as session:
            totals = {
                "articles": session.scalar(select(func.count()).select_from(Article)),
                "articles_with_body": session.scalar(select(func.count()).select_from(Article)
                    .where(func.length(func.trim(Article.body)) > 0)),
                "comments": session.scalar(select(func.count()).select_from(Comment)),
                "comments_with_text": session.scalar(select(func.count()).select_from(Comment)
                    .where(func.length(func.trim(Comment.body)) > 0)),
            }
            jobs = list(session.scalars(select(AnalysisJob).order_by(AnalysisJob.id.desc()).limit(limit)))
            seen = set()
            for job in jobs:
                if job.topic_id in seen:
                    continue
                seen.add(job.topic_id)
                if session.get(Topic, job.topic_id) is None:
                    continue
                topic, articles, comments = workflow._load(job.topic_id)
                changed = input_change_fields(job, topic_input_state(session, settings, job.topic_id))
                body_count = sum(bool(article.body.strip()) for article in articles)
                text_count = sum(bool(comment.body.strip()) for comment in comments)
                minimum = settings.publication_comment_minimum(topic.category)
                threshold = meets_comment_threshold(session, topic.id, minimum)
                hashes = workflow._hashes(articles, comments)
                cached = workflow._cached_bundle(topic.id, *hashes)
                reasons = []
                if job.status not in {"waiting_batch", "queued", "ready", "excluded"}:
                    reasons.append("job_not_available_for_resume")
                if changed:
                    reasons.append("input_fingerprint_changed")
                if not articles:
                    reasons.append("no_selected_articles")
                elif body_count != len(articles):
                    reasons.append("selected_article_body_missing")
                if not comments:
                    reasons.append("no_selected_comments")
                elif text_count != len(comments):
                    reasons.append("selected_comment_text_missing")
                if not threshold:
                    reasons.append("publication_comment_threshold_not_met")
                if cached:
                    reasons.append("final_analysis_already_cached")
                row = {"topic_id": topic.id, "category": topic.category, "release_id": job.release_id,
                       "job_status": job.status, "articles": len(articles), "articles_with_body": body_count,
                       "selected_comments": len(comments), "selected_comments_with_text": text_count,
                       "comment_minimum": minimum, "comment_threshold_met": threshold,
                       "changed_fields": changed, "final_analysis_cached": cached is not None,
                       "input_candidate": not reasons, "blockers": reasons,
                       "llm_stages": stages.get(topic.id, {}),
                       "article_response_exact_match": "not_checked_resume_one_checks_before_inference"}
                candidates.append(row)
    candidates.sort(key=lambda row: (row["input_candidate"], row["selected_comments_with_text"],
                                    row["articles_with_body"]), reverse=True)
    recommended = next((row["topic_id"] for row in candidates if row["input_candidate"]), None)
    status = "PASS" if recommended is not None else "WAIT"
    report.event("input_inventory", totals=totals, scanned_jobs=len(jobs), topics=len(candidates),
                 router_source=state_source, provider_api_calls=0)
    for row in candidates:
        report.event("topic_inputs", **row)
    report.save(status, totals=totals, scanned_jobs=len(jobs), job_limit=limit,
                scope="existing_inputs_read_only_no_collection_no_inference_no_resume",
                router_source=state_source, candidates=candidates, recommended_topic_id=recommended,
                reason="input_candidate_found" if recommended else "no_complete_uncached_input_candidate_in_scanned_jobs")
    report.event("input_inventory_finished", status=status, recommended_topic_id=recommended,
                 next_step="resume_one_candidate_or_investigate_collection_inputs")
    return status
