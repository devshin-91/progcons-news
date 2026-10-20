from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import numpy as np
from sklearn.cluster import AgglomerativeClustering
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_distances
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .db import session_scope
from .models import Article, ArticlePlatformRef, Topic, TopicArticle


@dataclass(slots=True)
class ClusterResult:
    article_indices: list[int]
    label: str
    keywords: list[str]


def _texts(articles: list[Article]) -> list[str]:
    return [f"{row.title}. {row.summary}".strip() for row in articles]


def _tfidf_labels(texts: list[str], labels: np.ndarray) -> list[ClusterResult]:
    vectorizer = TfidfVectorizer(max_features=6000, ngram_range=(1, 2), min_df=1)
    matrix = vectorizer.fit_transform(texts)
    terms = np.asarray(vectorizer.get_feature_names_out())
    results: list[ClusterResult] = []
    for cluster_id in sorted(set(labels)):
        if cluster_id < 0:
            continue
        indices = np.flatnonzero(labels == cluster_id).tolist()
        weights = np.asarray(matrix[indices].mean(axis=0)).ravel()
        top = terms[weights.argsort()[::-1][:6]].tolist()
        representative = max(indices, key=lambda i: float(matrix[i].sum()))
        results.append(ClusterResult(indices, texts[representative].split(". ", 1)[0], top))
    return results


def cluster_articles(articles: list[Article], method: str = "tfidf") -> list[ClusterResult]:
    if len(articles) < 2:
        return [ClusterResult([0], articles[0].title, [articles[0].title])] if articles else []
    texts = _texts(articles)
    if method == "embedding":
        try:
            import hdbscan
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise RuntimeError("pip install -e '.[embedding]'가 필요합니다.") from exc
        vectors = SentenceTransformer(
            "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
        ).encode(texts, normalize_embeddings=True)
        min_size = max(2, min(5, len(articles) // 8))
        labels = hdbscan.HDBSCAN(min_cluster_size=min_size, metric="euclidean").fit_predict(vectors)
    else:
        tfidf = TfidfVectorizer(max_features=10000, ngram_range=(1, 2), min_df=1).fit_transform(
            texts
        )
        if len(articles) == 2:
            labels = (
                np.array([0, 0])
                if float(cosine_distances(tfidf)[0, 1]) <= 0.72
                else np.array([0, 1])
            )
        else:
            labels = AgglomerativeClustering(
                n_clusters=None,
                metric="precomputed",
                linkage="average",
                distance_threshold=0.72,
            ).fit_predict(cosine_distances(tfidf))
    return _tfidf_labels(texts, labels)


def _norm(value: float, values: list[float]) -> float:
    high = max(values, default=0.0)
    return value / high if high else 0.0


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def discover_topics(
    settings: Settings,
    factory: sessionmaker[Session],
    method: str = "tfidf",
    top_k: int | None = None,
    *, category: str | None = None, snapshot_at: datetime | None = None,
    published_after: datetime | None = None, published_before: datetime | None = None,
    priority_terms: list[str] | None = None,
) -> list[Topic]:
    from .rights import require_live_data

    require_live_data(settings)
    top_k = top_k or settings.topics_per_category
    now = _as_utc(snapshot_at or datetime.now(UTC))
    cutoff = _as_utc(published_after) if published_after is not None else now - timedelta(hours=settings.lookback_hours)
    with session_scope(factory) as session:
        statement = select(Article).where(Article.published_at >= cutoff)
        if category is not None:
            statement = statement.where(Article.category == category)
        if published_before is not None:
            statement = statement.where(Article.published_at < _as_utc(published_before))
        articles = list(session.scalars(statement))
        article_ids = [article.id for article in articles]
        platforms_by_article: dict[int, set[str]] = {
            article.id: {article.source_kind} for article in articles
        }
        if article_ids:
            for article_id, platform in session.execute(
                select(ArticlePlatformRef.article_id, ArticlePlatformRef.platform).where(
                    ArticlePlatformRef.article_id.in_(article_ids)
                )
            ):
                platforms_by_article.setdefault(article_id, set()).add(platform)

    created: list[Topic] = []
    by_category: dict[str, list[Article]] = {}
    for article in articles:
        by_category.setdefault(article.category, []).append(article)

    for category_name, category_articles in by_category.items():
        clusters = cluster_articles(category_articles, method=method)
        if not clusters:
            continue
        volumes = [float(len(c.article_indices)) for c in clusters]
        diversities = [
            float(len({category_articles[i].publisher for i in c.article_indices}))
            for c in clusters
        ]
        platform_diversities = [
            float(
                len(
                    {
                        platform
                        for i in cluster.article_indices
                        for platform in platforms_by_article.get(category_articles[i].id, set())
                    }
                )
            )
            for cluster in clusters
        ]
        engagements = [
            float(sum(category_articles[i].engagement for i in c.article_indices)) for c in clusters
        ]
        growths: list[float] = []
        recent_cutoff = now - timedelta(hours=6)
        previous_cutoff = now - timedelta(hours=12)
        for cluster in clusters:
            recent = sum(
                _as_utc(category_articles[i].published_at) >= recent_cutoff
                for i in cluster.article_indices
            )
            previous = sum(
                previous_cutoff <= _as_utc(category_articles[i].published_at) < recent_cutoff
                for i in cluster.article_indices
            )
            growths.append(max(0.0, (recent - previous) / max(1, previous)))

        ranked: list[tuple[float, ClusterResult, tuple[float, float, float, float]]] = []
        for idx, cluster in enumerate(clusters):
            v = _norm(volumes[idx], volumes)
            g = _norm(growths[idx], growths)
            publisher_diversity = _norm(diversities[idx], diversities)
            platform_diversity = _norm(platform_diversities[idx], platform_diversities)
            d = 0.70 * publisher_diversity + 0.30 * platform_diversity
            e = _norm(engagements[idx], engagements)
            score = 0.35 * v + 0.25 * g + 0.20 * d + 0.20 * e
            if priority_terms:
                cluster_text = " ".join(category_articles[i].title for i in cluster.article_indices).casefold()
                matched = any(term.casefold() in cluster_text for term in priority_terms if len(term) >= 2)
                score = .85 * score + .15 * matched
            ranked.append((score, cluster, (v, g, d, e)))

        with session_scope(factory) as session:
            for score, cluster, parts in sorted(ranked, reverse=True, key=lambda row: row[0])[
                :top_k
            ]:
                member_ids = [category_articles[i].id for i in cluster.article_indices]
                cluster_key = hashlib.sha1(
                    "|".join(map(str, sorted(member_ids))).encode()
                ).hexdigest()[:16]
                topic = Topic(
                    snapshot_at=now,
                    category=category_name,
                    cluster_key=cluster_key,
                    label=cluster.label,
                    keywords=", ".join(cluster.keywords),
                    article_count=len(member_ids),
                    publisher_count=len(
                        {category_articles[i].publisher for i in cluster.article_indices}
                    ),
                    volume_score=parts[0],
                    growth_score=parts[1],
                    diversity_score=parts[2],
                    engagement_score=parts[3],
                    issue_score=score,
                )
                session.add(topic)
                session.flush()
                session.add_all(
                    [
                        TopicArticle(topic_id=topic.id, article_id=article_id)
                        for article_id in member_ids
                    ]
                )
                created.append(topic)
    from .article_bodies import hydrate_topic_articles
    hydrate_topic_articles(factory, settings, [topic.id for topic in created])
    return created
