import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select
from test_opinion_service import FakeOpinionGPT
from typer.testing import CliRunner

from progcons.analysis_schemas import (
    ArticleFramingOutput,
    CommentBatchAnalysisOutput,
    TopicFramingOutput,
    TopicPerspectiveClaim,
)
from progcons.article_bodies import hydrate_topic_articles
from progcons.cli import app
from progcons.comment_schemas import CommentImportItem
from progcons.comments import import_comments
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.evidence import topic_framing_evidence_ids
from progcons.framing_repair import published_framing_rows, repair_published_framing
from progcons.models import (
    AnalysisJob,
    Article,
    CommentAnalysisRecord,
    FeedRelease,
    Topic,
    TopicAnalysisArtifact,
    TopicArticle,
    TopicOpinionRecord,
    TopicPublication,
)
from progcons.opinion_service import OpinionAnalysisWorkflow, _sanitize_topic_framing
from progcons.presentation_service import load_topic_opinion
from progcons.publishing import _create_artifact, topic_input_state


def seed(tmp_path):
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'framing.db'}", rights_profile="research", min_comments_per_article=0)
    factory = build_session_factory(settings.database_url)
    now = datetime.now(UTC)
    with session_scope(factory) as session:
        article = Article(source_id="test", source_kind="rss", publisher="매체", category="politics", title="협상과 안보 논쟁",
            body="정부는 평화적 협상을 추진하겠다고 밝혔다. 반대 측은 안보 검증과 억지력을 우선해야 한다고 주장했다.", summary="기사 요약",
            url="https://example.com/a", canonical_url="https://example.com/a", published_at=now, content_hash="old")
        topic = Topic(snapshot_at=now, category="politics", cluster_key="test", label="협상 논쟁", article_count=1, publisher_count=1,
            volume_score=1, growth_score=1, diversity_score=1, engagement_score=1, issue_score=1)
        session.add_all([article, topic])
        session.flush()
        article_id, topic_id = article.id, topic.id
        session.add(TopicArticle(topic_id=topic_id, article_id=article_id))
    import_comments(factory, article_id, [CommentImportItem(platform="test", external_id="1", body="협상 평화 지지"),
        CommentImportItem(platform="test", external_id="2", body="안보 검증 우선")])
    return settings, factory, topic_id, article_id


class CaptureGPT(FakeOpinionGPT):
    def __init__(self):
        super().__init__()
        self.payloads = []

    def parse(self, **kwargs):
        if kwargs["schema"] in {ArticleFramingOutput, TopicFramingOutput}:
            self.payloads.append((kwargs["schema"], json.loads(kwargs["user_input"])))
        return super().parse(**kwargs)


def test_topic_receives_real_evidence_from_neutral_articles_and_refresh_reuses_comments(tmp_path):
    settings, factory, topic_id, article_id = seed(tmp_path)
    gpt = CaptureGPT()
    workflow = OpinionAnalysisWorkflow(settings, factory, gpt)
    first = workflow.analyze_topic_with_record(topic_id)
    framing_input = next(row for schema, row in gpt.payloads if schema is TopicFramingOutput)
    article_row = framing_input["article_framings"][0]
    assert article_row["framing"]["orientation"] == "neutral"
    assert "억지력" in article_row["evidence"][0]["text"]
    assert article_row["evidence"][0]["evidence_id"] == f"A{article_id}:P001"
    assert article_row["evidence_origin"] == "body"
    assert first.bundle.article_input_coverage[0].characters > 0
    calls = len(gpt.calls)
    second = workflow.analyze_topic_with_record(topic_id, refresh_framing=True)
    assert gpt.calls[calls:] == [ArticleFramingOutput, TopicFramingOutput]
    assert second.bundle.comment_orientation_counts == first.bundle.comment_orientation_counts
    assert gpt.calls.count(CommentBatchAnalysisOutput) == 1
    with session_scope(factory) as session:
        assert session.scalar(select(func.count(CommentAnalysisRecord.id))) == 2
        assert set(session.scalars(select(CommentAnalysisRecord.prompt_version))) == {settings.comment_prompt_version}


def legacy_publication(settings, factory, topic_id):
    analyzed = OpinionAnalysisWorkflow(settings, factory, FakeOpinionGPT()).analyze_topic_with_record(topic_id)
    bundle = analyzed.bundle
    bundle.framing.progressive_claims = []
    bundle.framing.conservative_claims = []
    bundle.article_input_coverage = []
    now = datetime.now(UTC)
    with session_scope(factory) as session:
        record = session.get(TopicOpinionRecord, analyzed.record_id)
        record.prompt_version = settings.comment_prompt_version
        record.result_json = bundle.model_dump_json()
        artifact = _create_artifact(session, topic_id=topic_id, input_hash="legacy", record=record, bundle=bundle)
        release = FeedRelease(snapshot_at=now, release_hash="legacy", status="ready", expected_count=1, ready_count=1, published_at=now)
        session.add(release)
        session.flush()
        publication = TopicPublication(release_id=release.id, topic_id=topic_id, artifact_id=artifact.id)
        session.add(publication)
        session.flush()
        return artifact.id, artifact.bundle_json, publication.id, publication.published_at, release.published_at


@pytest.mark.parametrize("fails", [False, True])
def test_repair_only_swaps_successful_publication_and_preserves_original_snapshot(tmp_path, monkeypatch, fails):
    settings, factory, topic_id, _ = seed(tmp_path)
    artifact_id, original, publication_id, publication_time, release_time = legacy_publication(settings, factory, topic_id)
    day = release_time.astimezone(__import__("zoneinfo").ZoneInfo(settings.feed_timezone)).date()
    class GPT(FakeOpinionGPT):
        def parse(self, **kwargs):
            if fails and kwargs["schema"] is TopicFramingOutput:
                raise RuntimeError("test failure")
            return super().parse(**kwargs)
    monkeypatch.setattr("progcons.feed_cache.refresh_feed_cache", lambda *a: {})
    before = published_framing_rows(factory, settings, day)
    assert before[0]["coverage"] == {}
    result = repair_published_framing(factory, settings, GPT(), day, limit=1)
    assert result["failed"] == int(fails)
    assert result["repaired"] == int(not fails)
    with session_scope(factory) as session:
        old = session.get(TopicAnalysisArtifact, artifact_id)
        publication = session.get(TopicPublication, publication_id)
        assert old.bundle_json == original
        assert publication.published_at.replace(tzinfo=UTC) == publication_time.replace(tzinfo=UTC)
        assert session.get(FeedRelease, publication.release_id).published_at.replace(tzinfo=UTC) == release_time.replace(tzinfo=UTC)
        assert (publication.artifact_id == artifact_id) == fails
    payload = load_topic_opinion(factory, topic_id, settings)
    assert bool(payload["framing"]["progressive_claims"]) == (not fails)
    if not fails:
        repeated = repair_published_framing(factory, settings, GPT(), day, limit=1)
        assert repeated["repaired"] == 0 and repeated["skipped"] == 1


@pytest.mark.parametrize("active", [False, True])
def test_body_fill_is_selected_bounded_and_preserves_active_job_inputs(tmp_path, monkeypatch, active):
    settings, factory, topic_id, article_id = seed(tmp_path)
    with session_scope(factory) as session:
        article = session.get(Article, article_id)
        article.body = ""
        article.url = "https://news.publisher.kr/1"
        before = article.content_hash
        if active:
            release = FeedRelease(snapshot_at=datetime.now(UTC), release_hash="queued", expected_count=1)
            session.add(release)
            session.flush()
            state = topic_input_state(session, settings, topic_id)
            session.add(AnalysisJob(release_id=release.id, topic_id=topic_id, status="queued", input_hash=state.input_hash,
                article_set_hash=state.article_set_hash, comment_set_hash=state.comment_set_hash))
    calls = []
    def fetch(*args):
        calls.append(args[1].id)
        return "정책 논쟁과 반론을 설명하는 기사 본문이다. " * 20
    monkeypatch.setattr("progcons.article_bodies._fetch_body", fetch)
    result = hydrate_topic_articles(factory, settings, [topic_id])
    assert calls == [article_id]
    assert result["updated"] == int(not active)
    with session_scope(factory) as session:
        article = session.get(Article, article_id)
        assert bool(article.body) == (not active)
        assert (article.content_hash == before) == active


def test_licensed_body_fetch_requires_full_text_permissions(tmp_path, monkeypatch):
    settings, factory, topic_id, article_id = seed(tmp_path)
    with session_scope(factory) as session:
        article = session.get(Article, article_id)
        article.body = ""
        article.url = "https://news.publisher.kr/1"
    settings.rights_profile = "licensed"
    settings.rights_dataset_confirmed = True
    monkeypatch.setattr("progcons.article_bodies._fetch_body", lambda *a: pytest.fail("unlicensed body fetched"))
    result = hydrate_topic_articles(factory, settings, [topic_id])
    assert result["fetched"] == 0 and result["skipped"] == 1


def test_unmapped_claims_require_valid_evidence_and_keep_legacy_bundles_readable():
    claim = TopicPerspectiveClaim(claim="정치적 책임을 요구했다고 보도됐다.", explanation="진영 논리가 확인되지 않는다.", article_ids=[7], evidence_ids=["A7:P001"])
    framing = TopicFramingOutput(issue_axes=[], progressive_claims=[], conservative_claims=[], neutral_claims=[],
        unmapped_claims=[claim], comparison_summary="책임 공방", limitations=[])
    assert topic_framing_evidence_ids(framing) == {"A7:P001"}
    clean = _sanitize_topic_framing(framing, valid_ids={"A8:P001"}, valid_article_ids={8})
    assert clean.unmapped_claims == [] and clean.limitations
    legacy = framing.model_dump()
    legacy.pop("unmapped_claims")
    assert TopicFramingOutput.model_validate(legacy).unmapped_claims == []


def test_inspection_cli_is_short_and_does_not_call_gpt(tmp_path, monkeypatch):
    settings, factory, topic_id, _ = seed(tmp_path)
    _, _, _, _, release_time = legacy_publication(settings, factory, topic_id)
    day = release_time.astimezone(__import__("zoneinfo").ZoneInfo(settings.feed_timezone)).date()
    monkeypatch.setattr("progcons.cli.read_context", lambda: (settings, factory))
    monkeypatch.setattr("progcons.cli.OpenAIResponsesGPT", lambda *a, **k: pytest.fail("GPT called"))
    result = CliRunner().invoke(app, ["inspect-article-framing", "--date", day.isoformat()])
    assert result.exit_code == 0, result.output
    assert "미기록" in result.output and str(topic_id) in result.output
    assert len(result.output.splitlines()) == 3
