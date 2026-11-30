"""Cheap article-based admission before structured inference, with no model call."""
from __future__ import annotations

import re

from sqlalchemy import select

from .models import Article, TopicArticle

SECONDARY = {'culture', 'sports', 'tech_science'}


def category_cap(settings, category):
    return (min(settings.published_topics_per_category, settings.secondary_topics_per_cycle)
            if settings.secondary_analysis_gate_enabled and category in SECONDARY
            else settings.published_topics_per_category)


def article_evidence(session, topic_id):
    articles = list(session.scalars(select(Article).join(TopicArticle, TopicArticle.article_id == Article.id)
                                   .where(TopicArticle.topic_id == topic_id).order_by(Article.id)))
    seen_urls, seen_hashes, seen_titles, publishers = set(), set(), set(), set()
    count = 0
    for article in articles:
        title = re.sub(r'\W+', '', article.title).casefold()
        duplicate = (article.canonical_url in seen_urls or
                     article.content_hash and article.content_hash in seen_hashes or
                     title and title in seen_titles)
        seen_urls.add(article.canonical_url)
        if article.content_hash:
            seen_hashes.add(article.content_hash)
        if title:
            seen_titles.add(title)
        if duplicate:
            continue
        count += 1
        publisher = re.sub(r'\s+', '', article.publisher).casefold()
        if publisher:
            publishers.add(publisher)
    return count, len(publishers)


def admission_reason(session, settings, topic):
    if not settings.secondary_analysis_gate_enabled or topic.category not in SECONDARY:
        return None
    articles, publishers = article_evidence(session, topic.id)
    if articles < settings.secondary_min_articles or publishers < settings.secondary_min_publishers:
        return (f'관련 보도 축적 대기: 중복 제거 기사 {articles}/{settings.secondary_min_articles}건, '
                f'언론사 {publishers}/{settings.secondary_min_publishers}곳')
    return None
