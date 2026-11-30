"""Cheap exact-evidence admission; titles alone never prove unchanged news."""
from __future__ import annotations

from sqlalchemy import select

from .models import AnalysisJob, TopicPublication


def filter_topics(session, settings, topics):
    from .fresh_policy import new_input
    if not new_input(settings):
        return topics, []
    from .eligibility import prioritized_topic_articles, topic_input_hashes
    prior = set(session.scalars(select(AnalysisJob.article_set_hash).join(TopicPublication,
        (TopicPublication.release_id == AnalysisJob.release_id) & (TopicPublication.topic_id == AnalysisJob.topic_id))))
    # Also avoid identical article evidence in two fields of this new cycle.
    from .fresh_policy import read
    value = read(settings)
    prior.update(session.scalars(select(AnalysisJob.article_set_hash).where(
        AnalysisJob.id > value['job_watermark'], AnalysisJob.status != 'excluded')))
    selected, skipped = [], []
    for topic in topics:
        articles = prioritized_topic_articles(session, topic.id, settings.analysis_max_articles)
        fingerprint = topic_input_hashes(articles, [])[0]
        # Empty evidence is handled by the existing eligibility checks, not
        # treated as a duplicate of every other empty topic.
        if articles and fingerprint in prior:
            skipped.append(topic.id)
        else:
            selected.append(topic)
            if articles:
                prior.add(fingerprint)
    return selected, skipped
