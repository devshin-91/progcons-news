"""Publish completed article analysis independently of unfinished comment work."""
from __future__ import annotations

import json

from sqlalchemy import func, select

from .db import session_scope
from .eligibility import publication_exclusion_reason
from .llm_state import digest
from .models import (
    AnalysisJob,
    FeedRelease,
    ManagerCycle,
    TopicAnalysisArtifact,
    TopicPublication,
)


def publish(factory,settings,claim,worker_id,bundle):
    from .operations_policy import current
    if not current(settings) or publication_exclusion_reason(bundle,settings) or not bundle.citations:
        return False
    if bundle.comment_analysis_count or bundle.comment_orientation_counts:
        raise ValueError('article_checkpoint_must_not_imply_comment_completion')
    from .publishing import _article_framing_rows
    with session_scope(factory) as db:
        job=db.scalar(select(AnalysisJob).where(AnalysisJob.id==claim.id).with_for_update())
        if (not job or job.status!='running' or job.worker_id!=worker_id or job.input_hash!=claim.input_hash
                or job.release_id!=claim.release_id or job.topic_id!=bundle.topic_id):
            raise ValueError('article_checkpoint_owner_changed')
        if worker_id.startswith('agent:'):
            manager=db.get(ManagerCycle,int(worker_id.split(':')[1]))
            if not manager or manager.status!='running':
                raise ValueError('article_checkpoint_manager_closed')
        existing=db.scalar(select(TopicPublication).where(TopicPublication.release_id==claim.release_id,
            TopicPublication.topic_id==claim.topic_id))
        if existing:
            return False  # Includes completed publications: never downgrade or rewrite.
        key=digest({'article_ready_v38':claim.input_hash})
        artifact=db.scalar(select(TopicAnalysisArtifact).where(TopicAnalysisArtifact.input_hash==key))
        if artifact is None:
            artifact=TopicAnalysisArtifact(topic_id=claim.topic_id,input_hash=key,status='article_ready',
                bundle_json=bundle.model_dump_json(),
                article_framings_json=json.dumps(_article_framing_rows(db,bundle),ensure_ascii=False))
            db.add(artifact);db.flush()
        db.add(TopicPublication(release_id=claim.release_id,topic_id=claim.topic_id,artifact_id=artifact.id))
        db.flush()
        release=db.get(FeedRelease,claim.release_id)
        release.status='ready'
        from .models import utcnow
        release.published_at=release.published_at or utcnow()
        release.ready_count=db.scalar(select(func.count()).select_from(TopicPublication).where(
            TopicPublication.release_id==claim.release_id)) or 0
    from .analysis_live import append, owner
    append(settings,'article_published',**owner(settings,None),stage='article_ready')
    from .feed_cache import refresh_feed_cache
    try:
        refresh_feed_cache(factory,settings)
    except Exception:  # noqa: BLE001 - publication committed; snapshot refresher repairs cache
        append(settings,'cache_refresh_failed',topic_id=claim.topic_id,release_id=claim.release_id)
    return True
