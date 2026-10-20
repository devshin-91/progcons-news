import json
import sys
from datetime import UTC, datetime

import pytest
from sqlalchemy.exc import ProgrammingError

from progcons.db import build_session_factory, session_scope
from progcons.models import (
    Article,
    FeedRelease,
    Topic,
    TopicAnalysisArtifact,
    TopicArticle,
    TopicOpinionRecord,
    TopicPublication,
)
from progcons.ui_support import (
    LocalBackend,
    demo_payload,
    format_local_datetime,
    missing_database_table,
    replace_evidence_ids_with_source_links,
    source_links_markdown,
    statement_with_source_links_markdown,
)


def test_missing_database_table_detects_only_postgres_undefined_table():
    class DatabaseError(Exception):
        sqlstate = "42P01"

    assert missing_database_table(ProgrammingError("SELECT", {}, DatabaseError()))
    DatabaseError.sqlstate = "42601"  # SQL syntax error: do not mask a code bug.
    assert not missing_database_table(ProgrammingError("SELECT", {}, DatabaseError()))


def test_internal_evidence_ids_render_as_publisher_links():
    citations = {
        "A4000:P001": {
            "publisher": "진보일보",
            "title": "개헌 논의",
            "url": "https://example.com/progressive",
        },
        "A4066:P001": {
            "publisher": "중도신문",
            "title": "원내 협상",
            "url": "https://example.com/neutral",
        },
    }
    text = "개헌 의견을 정리했다[A4000:P001, A4066:P001]."

    rendered = replace_evidence_ids_with_source_links(text, citations)

    assert "A4000:P001" not in rendered
    assert "A4066:P001" not in rendered
    assert "[진보일보](https://example.com/progressive)" in rendered
    assert "[중도신문](https://example.com/neutral)" in rendered
    assert source_links_markdown(["A4000:P001", "A4000:P001"], citations).count("진보일보") == 1

    parenthesized = replace_evidence_ids_with_source_links(
        "개헌 의견을 정리했다(A4000:P001, A4066:P001).",
        citations,
    )
    assert "A4000:P001" not in parenthesized
    assert "A4066:P001" not in parenthesized
    assert "[진보일보](https://example.com/progressive)" in parenthesized


def test_statement_uses_inline_source_links_without_evidence_ids_or_duplicate_source_row():
    citations = {
        "A4000:P001": {
            "publisher": "진보일보",
            "title": "개헌 논의",
            "url": "https://example.com/progressive",
        },
        "A4066:P001": {
            "publisher": "중도신문",
            "title": "원내 협상",
            "url": "https://example.com/neutral",
        },
    }

    rendered = statement_with_source_links_markdown(
        "개헌 의견을 정리했다.",
        ["A4000:P001", "A4066:P001"],
        citations,
    )

    assert "A4000:P001" not in rendered
    assert "A4066:P001" not in rendered
    assert rendered.endswith(
        "([진보일보](https://example.com/progressive) · [중도신문](https://example.com/neutral))"
    )


def test_demo_payload_has_full_frontend_contract():
    home, details, opinions, framings = demo_payload()

    topic_id = home["top_issues"][0]["topic_id"]
    assert topic_id in details
    assert opinions[topic_id]["framing"]["progressive_claims"]
    assert opinions[topic_id]["framing"]["conservative_claims"]
    assert opinions[topic_id]["keyword_impacts"]
    assert opinions[topic_id]["keyword_relations"]
    assert framings[topic_id]
    assert home["updated_at"]
    assert home["top_issues"][0]["published_at"]
    assert details[topic_id]["published_at"]


def test_datetime_is_displayed_in_seoul_time():
    assert format_local_datetime("2026-09-20T15:10:00+00:00") == "2026.09.21 00:10"


def test_keyword_graph_renders_from_demo_payload():
    pytest.importorskip("plotly")
    pytest.importorskip("networkx")
    from progcons.ui_support import keyword_graph_figure

    home, _, opinions, _ = demo_payload()
    topic_id = home["top_issues"][0]["topic_id"]
    opinion = opinions[topic_id]

    graph = keyword_graph_figure(opinion["keyword_impacts"], opinion["keyword_relations"])

    assert len(graph.data) >= 3


def test_keyword_cloud_selects_top_per_orientation_and_escapes_text():
    from progcons.ui_support import keyword_cloud_html, select_keyword_cloud_rows

    rows = [
        {
            "keyword": f"키워드 {index}",
            "orientation": "progressive" if index % 2 else "conservative",
            "frequency": index + 1,
            "impact_score": index / 40,
        }
        for index in range(40)
    ]
    progressive = select_keyword_cloud_rows(rows, "progressive", 12)
    conservative = select_keyword_cloud_rows(rows, "conservative", 12)
    assert len(progressive) == len(conservative) == 12
    assert progressive[0]["keyword"] == "키워드 39"
    assert conservative[0]["keyword"] == "키워드 38"
    assert len(rows) == 40  # The source for Knowledge Graph is unchanged.

    html = keyword_cloud_html([{
        "keyword": '<img src=x onerror="oops">',
        "frequency": 2,
        "impact_score": 0.8,
        "relevance_score": 0.9,
        "distinctiveness_score": 0.7,
    }], "progressive")
    assert "<img" not in html
    assert "&lt;img" in html
    assert "댓글 2개" in html
    assert "관련도 0.90" in html


def test_keyword_cloud_size_shows_impact_gap_without_exaggerating_small_gaps():
    from progcons.ui_support import keyword_cloud_html

    rows = [
        {"keyword": "낮음", "impact_score": 0.6},
        {"keyword": "높음", "impact_score": 0.8},
    ]
    html = keyword_cloud_html(rows, "progressive", (0.6, 0.8))
    assert 'font-size:1.05rem">낮음' in html
    assert 'font-size:2.25rem">높음' in html

    close = keyword_cloud_html([
        {"keyword": "조금 낮음", "impact_score": 0.6},
        {"keyword": "조금 높음", "impact_score": 0.61},
    ], "progressive", (0.6, 0.61))
    assert 'font-size:1.05rem">조금 낮음' in close
    assert 'font-size:1.35rem">조금 높음' in close

    # A shared explicit range is available for deterministic rendering of a panel.
    assert 'font-size:2.25rem">높음' in keyword_cloud_html(
        [rows[1]], "conservative", (0.6, 0.8)
    )


def test_local_backend_reads_db_without_loading_fastapi(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'ui.db'}"
    factory = build_session_factory(database_url)
    with session_scope(factory) as session:
        article = Article(
            source_id="demo",
            source_kind="rss",
            publisher="A일보",
            category="politics",
            title="정책 발표",
            summary="정책이 발표됐다.",
            body="정책 본문",
            url="https://example.com/ui",
            canonical_url="https://example.com/ui",
            published_at=datetime.now(UTC),
            content_hash="u" * 64,
            engagement=0,
        )
        session.add(article)
        session.flush()
        topic = Topic(
            category="politics",
            cluster_key="ui",
            label="정책 발표",
            keywords="정책",
            article_count=1,
            publisher_count=1,
            volume_score=1,
            growth_score=1,
            diversity_score=1,
            engagement_score=0,
            issue_score=0.8,
        )
        session.add(topic)
        session.flush()
        session.add(TopicArticle(topic_id=topic.id, article_id=article.id))

    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("MIN_COMMENTS_PER_ARTICLE", "0")
    modules_before = set(sys.modules)
    backend = LocalBackend()
    assert backend.home()["top_issues"] == []

    home = backend.home(ready_only=False)

    assert home["top_issues"][0]["label"] == "정책 발표"
    assert "progcons.api" not in set(sys.modules) - modules_before
    assert "fastapi" not in set(sys.modules) - modules_before

    with session_scope(factory) as session:
        _, _, opinions, _ = demo_payload()
        bundle = {
            key: value for key, value in opinions[9001].items() if key not in {"status", "model"}
        }
        bundle["topic_id"] = topic.id
        bundle["framing"]["comparison_summary"] = f"정책이 발표됐다[A{article.id}:P001]."
        record = TopicOpinionRecord(
            topic_id=topic.id,
            article_set_hash="a" * 64,
            comment_set_hash="c" * 64,
            model="test-model",
            prompt_version="test-prompt",
            result_json="{}",
        )
        session.add(record)
        session.flush()
        artifact = TopicAnalysisArtifact(
            topic_id=topic.id,
            opinion_record_id=record.id,
            input_hash="i" * 64,
            bundle_json=json.dumps(bundle, ensure_ascii=False),
            article_framings_json="[]",
        )
        release = FeedRelease(
            snapshot_at=topic.snapshot_at,
            release_hash="r" * 64,
            status="ready",
            expected_count=1,
            ready_count=1,
            published_at=datetime.now(UTC),
        )
        session.add_all([artifact, release])
        session.flush()
        session.add(
            TopicPublication(
                release_id=release.id,
                topic_id=topic.id,
                artifact_id=artifact.id,
            )
        )

    assert backend.home()["all_categories"]["politics"][0]["label"] == "정책 발표"
    assert backend.home()["top_issues"] == []
    assert backend.home()["feed_date"]
    assert backend.topic(topic.id)["published_at"] is not None
    opinion = backend.opinion(topic.id)
    assert any(
        citation["evidence_id"] == f"A{article.id}:P001" and citation["publisher"] == "A일보"
        for citation in opinion["citations"]
    )
