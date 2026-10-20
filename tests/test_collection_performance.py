from dataclasses import replace
from datetime import UTC, datetime
from random import Random

import pytest
from sqlalchemy import event, func, select
from test_collection_platform_ref import FakeNaverCollector, licensed_source

from progcons import collection
from progcons.article_dedup import ArticleTitle, RecentArticleIndex
from progcons.cli import _progress_printer
from progcons.config import Settings
from progcons.db import build_session_factory
from progcons.dedup import title_tokens
from progcons.models import Article, ArticlePlatformRef


def exhaustive_match(articles, title, threshold):
    probe = title_tokens(title)
    best = None
    best_score = -1.0
    for article in articles:
        other = title_tokens(article.title)
        score = len(probe & other) / len(probe | other) if probe and other else 0.0
        if score > best_score:
            best, best_score = article, score
    return best if best_score >= threshold else None


@pytest.mark.parametrize("threshold", [0.5, 0.82, 0.92, 1.0])
def test_index_preserves_exhaustive_results_across_tokens_sizes_and_append(threshold):
    rng = Random(61007)
    vocabulary = [f"단어{n:03d}" for n in range(160)]
    articles = [ArticleTitle(1, ""), ArticleTitle(2, "x !")]
    articles.extend(
        ArticleTitle(n + 3, " ".join(rng.sample(vocabulary, rng.randint(1, 35))))
        for n in range(160)
    )
    index = RecentArticleIndex(articles)
    queries = ["", "x", "없는토큰", *[a.title for a in articles[::3]]]
    queries.extend(
        " ".join(rng.sample(vocabulary, rng.randint(1, 35))) for _ in range(120)
    )
    for title in queries:
        assert index.best_match(title, threshold) == exhaustive_match(articles, title, threshold)
    inserted = ArticleTitle(900, "[속보] 국회 예산 특별위원회 발표")
    index.append(inserted)
    articles.append(inserted)
    assert index.best_match("국회 예산 특별위원회 발표", threshold) == inserted


def test_index_keeps_threshold_border_and_first_match_ties():
    shared = [f"공통{n:02d}" for n in range(23)]
    probe = " ".join([*shared, "희귀하나", "희귀둘"])
    articles = [ArticleTitle(71, " ".join(shared)), ArticleTitle(19, " ".join(shared))]
    index = RecentArticleIndex(articles)
    assert index.best_match(probe) == articles[0]  # 23/25 == 0.92; lowest ID is not the tie rule.
    assert index.best_match(probe, 0.92001) is None


def test_unrelated_probe_avoids_full_title_comparison():
    articles = [ArticleTitle(n, f"공통 뉴스 기사 고유{n:06d}") for n in range(5000)]
    index = RecentArticleIndex(articles)
    assert index.best_match("공통 뉴스 기사 다른주제") is None
    assert index.comparisons == 0
    assert index.best_match(articles[-1].title) == articles[-1]
    assert index.comparisons < len(articles) // 10


def test_collection_indexes_committed_insertions_and_preserves_platform_lineage(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'index.db'}")
    factory = build_session_factory(settings.database_url)

    class TwoRows(FakeNaverCollector):
        def collect(self):
            first = replace(super().collect()[0], summary="최초 후보 설명")
            second = replace(
                first, title="[속보] 플랫폼 참조 테스트 기사", summary="다른 후보 설명",
                url="https://example.com/article/2", platform="another_feed",
                platform_external_id="002:0000000002",
                platform_url="https://example.com/ref/2", published_at=datetime.now(UTC),
            )
            return [first, second]

    monkeypatch.setitem(collection.COLLECTORS, "rss", TwoRows)
    run = collection.collect_source(licensed_source(), settings, factory)
    assert run.status == "success" and run.inserted_count == 1
    assert run.performance["title_lookups"] == 2
    assert run.performance["title_comparisons"] == 1
    with factory() as session:
        assert session.scalar(select(func.count(Article.id))) == 1
        assert session.scalar(select(func.count(ArticlePlatformRef.id))) == 2
        assert len(set(session.scalars(select(ArticlePlatformRef.article_id)))) == 1


def test_snapshot_loads_no_body_and_repeated_external_ref_needs_one_lookup(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'queries.db'}")
    factory = build_session_factory(settings.database_url)
    monkeypatch.setitem(collection.COLLECTORS, "rss", FakeNaverCollector)
    collection.collect_source(licensed_source(), settings, factory)
    queries = []

    def record_query(_conn, _cursor, statement, _parameters, _context, _many):
        queries.append(statement)

    engine = factory.kw["bind"]
    event.listen(engine, "before_cursor_execute", record_query)
    try:
        run = collection.collect_source(licensed_source(), settings, factory)
    finally:
        event.remove(engine, "before_cursor_execute", record_query)
    snapshots = [q for q in queries if "WHERE articles.collected_at" in q]
    refs = [q for q in queries if q.startswith("SELECT") and "FROM article_platform_refs" in q]
    assert len(snapshots) == 1 and "articles.body" not in snapshots[0]
    assert len(refs) == 1
    assert run.inserted_count == 0 and run.performance["title_lookups"] == 0


def test_collection_progress_exposes_separate_timings_including_failure(tmp_path, monkeypatch, capsys):
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'timings.db'}")
    factory = build_session_factory(settings.database_url)
    monkeypatch.setattr(collection, "load_sources", lambda _: [licensed_source()])
    monkeypatch.setitem(collection.COLLECTORS, "rss", FakeNaverCollector)
    results = collection.collect_all(settings, factory, progress=_progress_printer)
    output = capsys.readouterr().err
    assert "[수집 측정] licensed-test 네트워크=" in output
    assert "제목색인=" in output and "저장·판정=" in output and "DB재시도=0" in output
    metrics = results[0].performance
    assert all(metrics[key] >= 0 for key in ("fetch_seconds", "index_seconds", "store_seconds"))
    assert metrics["processed"] == 1

    class BrokenCollector(FakeNaverCollector):
        def collect(self):
            raise RuntimeError("synthetic fetch failure")

    monkeypatch.setitem(collection.COLLECTORS, "rss", BrokenCollector)
    failed = collection.collect_all(settings, factory, progress=_progress_printer)[0]
    assert failed.status == "failed" and failed.performance["processed"] == 0
    assert "[수집 측정]" in capsys.readouterr().err
