from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from progcons.analysis_schemas import EditionBriefing, ReaderBriefing, TopicOpinionBundle
from progcons.briefing import build_editions, display_title, edition_fingerprint
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.models import (
    EditionReaderBriefing,
    FeedRelease,
    Topic,
    TopicAnalysisArtifact,
    TopicPublication,
    TopicReaderBriefing,
)
from progcons.reader_briefing_service import (
    apply_saved_reader_briefing,
    generate_day_overviews,
    generate_reader_briefing,
    rewrite_published_briefings,
)
from progcons.ui_support import demo_payload


def bundle():
    _, _, opinions, _ = demo_payload()
    data = {k: v for k, v in opinions[9001].items() if k not in ("status", "model")}
    return TopicOpinionBundle.model_validate(data)


class FakeEditor:
    def __init__(self, invalid=False):
        self.calls = 0
        self.invalid = invalid

    def parse(self, *, model, system_prompt, user_input, schema):
        self.calls += 1
        assert schema is ReaderBriefing
        return ReaderBriefing(
            short_title="교통 접근성과 비용 검증 논쟁",
            lead="교통 접근성 확대와 시범운행 비용 검증의 우선순위를 두고 평가가 갈린다.",
            paragraph="교통 접근성 확대와 비용 검증이 쟁점이다. 비용 검증 결과는 아직 나오지 않았다.",
            evidence_ids=["A999:P001" if self.invalid else "A102:P004"],
        )


def test_lists_and_clipped_titles_are_rejected():
    with pytest.raises(ValidationError):
        ReaderBriefing(short_title="원제목…", lead="무슨 일이 일어났는지 설명한다.",
                       paragraph="배경과 쟁점을 설명한다. 평가가 갈리는 이유도 설명한다.",
                       evidence_ids=["A102:P004"])
    with pytest.raises(ValidationError):
        EditionBriefing(summary="1. 원제목을 그대로 나열한다.", source_topic_ids=[1])


def test_invalid_reference_never_becomes_reader_copy():
    editor = FakeEditor(invalid=True)
    with pytest.raises(ValueError, match="검증"):
        generate_reader_briefing(editor, "test", "원래의 긴 제목", bundle())
    assert editor.calls == 2


def test_edition_uses_explanation_and_changes_signature_when_copy_changes():
    row = {"topic_id": 1, "category": "politics", "label": "복사하면 안 되는 제목",
           "published_at": datetime(2026, 10, 1, 1, tzinfo=UTC),
           "briefing_lead": "문건 공개와 수사 독립성이 함께 쟁점으로 제기됐다."}
    editions = build_editions([row], date(2026, 10, 1), "UTC",
                              now=datetime(2026, 10, 1, 7, tzinfo=UTC))
    assert editions["dawn"]["summary"] == row["briefing_lead"]
    assert row["label"] not in editions["dawn"]["summary"]
    before = edition_fingerprint([row])
    row["briefing_lead"] = "새로운 설명 문장이다."
    assert edition_fingerprint([row]) != before


def test_rewrite_works_without_articles_and_preserves_snapshot_and_counts(tmp_path):
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'reader.db'}", feed_timezone="UTC",
                        min_comments_per_article=0, require_both_perspectives=False)
    factory = build_session_factory(settings.database_url)
    original = bundle()
    frozen = original.model_dump_json()
    stamp = datetime(2026, 10, 1, 1, tzinfo=UTC)
    with session_scope(factory) as session:
        topic = Topic(snapshot_at=stamp, category="politics", cluster_key="test-reader",
                      label="원래의 긴 제목", keywords="교통", article_count=0, publisher_count=0,
                      volume_score=0, growth_score=0, diversity_score=0, engagement_score=0,
                      issue_score=0)
        release = FeedRelease(snapshot_at=stamp, release_hash="release-reader", status="ready",
                              published_at=stamp)
        session.add_all([topic, release])
        session.flush()
        original.topic_id = topic.id
        frozen = original.model_dump_json()
        artifact = TopicAnalysisArtifact(topic_id=topic.id, input_hash="reader-snapshot",
                                         bundle_json=frozen, article_framings_json="[]")
        session.add(artifact)
        session.flush()
        artifact_id = artifact.id
        session.add(TopicPublication(release_id=release.id, topic_id=topic.id,
                                     artifact_id=artifact.id))
    editor = FakeEditor()
    first = rewrite_published_briefings(factory, settings, editor, date(2026, 10, 1))
    second = rewrite_published_briefings(factory, settings, editor, date(2026, 10, 1))
    assert first["rewritten"] == 1 and second["skipped"] == 1
    assert editor.calls == 1
    with session_scope(factory) as session:
        artifact = session.get(TopicAnalysisArtifact, artifact_id)
        assert artifact.bundle_json == frozen
        restored = TopicOpinionBundle.model_validate_json(artifact.bundle_json)
        assert apply_saved_reader_briefing(session, artifact, restored)
        assert display_title("원래의 긴 제목", restored) == "교통 접근성과 비용 검증 논쟁"
        assert restored.comment_orientation_counts == original.comment_orientation_counts
        assert restored.keyword_impacts == original.keyword_impacts
        assert session.scalar(select(TopicReaderBriefing)).artifact_id == artifact_id


def test_multiple_issues_get_one_saved_overview_and_changed_inputs_generate_again(tmp_path, monkeypatch):
    from progcons import feed_service

    settings = Settings(database_url=f"sqlite:///{tmp_path / 'overview.db'}", feed_timezone="UTC")
    factory = build_session_factory(settings.database_url)
    rows = [{"topic_id": i, "category": "politics", "label": f"짧은 제목{i}",
             "brief": "저장된 사실과 쟁점에 대한 설명 문장이다.",
             "briefing_lead": "관련된 쟁점과 확인된 사실을 설명한다.",
             "published_at": datetime(2026, 10, 1, 1, tzinfo=UTC)} for i in (2, 1)]
    monkeypatch.setattr(feed_service, "home_payload", lambda *a, **k: {"all_categories": {"politics": rows}})

    class OverviewEditor:
        calls = 0

        def parse(self, **kwargs):
            self.calls += 1
            assert kwargs["schema"] is EditionBriefing
            return EditionBriefing(summary="두 사건에서는 자료 공개의 범위와 검증 절차가 쟁점이다.",
                                   source_topic_ids=[1, 2])

    editor = OverviewEditor()
    first = generate_day_overviews(factory, settings, editor, date(2026, 10, 1))
    second = generate_day_overviews(factory, settings, editor, date(2026, 10, 1))
    assert first["generated"] == 1 and second["generated"] == 0 and editor.calls == 1
    with factory() as session:
        saved = session.get(EditionReaderBriefing, edition_fingerprint(rows))
        assert EditionBriefing.model_validate_json(saved.result_json).source_topic_ids == [1, 2]
    rows[0]["brief"] = "수정된 설명 문장이다."
    assert generate_day_overviews(factory, settings, editor, date(2026, 10, 1))["generated"] == 1
    assert editor.calls == 2


def test_live_menu_overview_combines_time_slots_only_for_the_finished_field(tmp_path, monkeypatch):
    import json

    from progcons import feed_service
    settings = Settings(_env_file=None,database_url=f"sqlite:///{tmp_path / 'live-manager.db'}",category_agents_enabled=True)
    factory = build_session_factory(settings.database_url)
    rows = [{"topic_id":i,"category":"politics","label":f"사건 {i}","briefing_lead":"확인된 사실과 검증 쟁점을 설명한다.",
             "published_at":datetime(2026,10,1,hour,tzinfo=UTC)} for i,hour in ((2,12),(1,1))]
    monkeypatch.setattr(feed_service,"home_payload",lambda *a,**k:{"all_categories":{"politics":rows,"sports":rows}})
    calls=[]
    class Editor:
        def parse(self,**kwargs):
            assert kwargs["model"]==settings.manager_model
            calls.append(json.loads(kwargs["user_input"]))
            return EditionBriefing(summary="두 사건에서는 후속 조사와 검증 절차가 쟁점이다.",source_topic_ids=[2,1])
    result=generate_day_overviews(factory,settings,Editor(),date(2026,10,1),categories=["politics"],main=False)
    assert result["generated"]==1 and len(calls)==1
    assert [row["topic_id"] for row in calls[0]]==[2,1]
    with factory() as session:
        assert session.get(EditionReaderBriefing,edition_fingerprint(rows)).model==settings.manager_model


def test_ready_releases_accumulate_in_live_night_and_saved_category_copy_changes(tmp_path, monkeypatch):
    import json

    from progcons import feed_service

    timezone = ZoneInfo("Asia/Seoul")
    now = datetime(2026, 10, 1, 21, 30, tzinfo=timezone)
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'live.db'}",
                        feed_timezone="Asia/Seoul", min_comments_per_article=0, category_agents_enabled=False)
    factory = build_session_factory(settings.database_url)
    real_build = build_editions
    monkeypatch.setattr(feed_service, "build_editions",
                        lambda rows, day, tz, current=None: real_build(rows, day, tz, now=current or now))
    topic_ids = []
    with session_scope(factory) as session:
        for index, hour in enumerate((19, 21)):
            stamp = datetime(2026, 10, 1, hour, 27, tzinfo=timezone).astimezone(UTC)
            topic = Topic(snapshot_at=stamp, category="politics", cluster_key=f"live-{index}",
                          label=f"이슈 {index}", keywords="검증", article_count=0,
                          publisher_count=0, volume_score=0, growth_score=0,
                          diversity_score=0, engagement_score=0, issue_score=.2 + index * .7)
            release = FeedRelease(snapshot_at=stamp, release_hash=f"live-{index}",
                                  status="ready" if index == 0 else "building",
                                  published_at=stamp if index == 0 else None)
            session.add_all([topic, release])
            session.flush()
            snapshot = bundle()
            snapshot.topic_id = topic.id
            artifact = TopicAnalysisArtifact(topic_id=topic.id, input_hash=f"live-{index}",
                                             bundle_json=snapshot.model_dump_json(),
                                             article_framings_json="[]")
            session.add(artifact)
            session.flush()
            session.add(TopicPublication(release_id=release.id, topic_id=topic.id,
                                         artifact_id=artifact.id))
            topic_ids.append(topic.id)
            if index == 1:
                pending_release = release.id
    with session_scope(factory) as session:
        first = feed_service.home_payload(session, settings, now=now)["briefings"]["evening"]
        assert first["available"]
        assert [row["topic_id"] for row in first["top_issues"]] == topic_ids[:1]
        release = session.get(FeedRelease, pending_release)
        release.status = "ready"
        release.published_at = datetime(2026, 10, 1, 21, 27, 13, tzinfo=timezone).astimezone(UTC)
    class Editor:
        calls = 0

        def parse(self, **kwargs):
            self.calls += 1
            ids = [row["topic_id"] for row in json.loads(kwargs["user_input"])]
            return EditionBriefing(summary="새 이슈의 쟁점과 앞선 이슈의 검증 과정을 함께 설명한다.",
                                   source_topic_ids=ids)

    editor = Editor()
    assert generate_day_overviews(factory, settings, editor, now.date())["generated"] == 1
    assert generate_day_overviews(factory, settings, editor, now.date())["generated"] == 0
    assert editor.calls == 1  # Identical main/category input shares the saved synthesis.
    with session_scope(factory) as session:
        night = feed_service.home_payload(session, settings, now=now)["briefings"]["evening"]
        assert [row["topic_id"] for row in night["top_issues"]] == list(reversed(topic_ids))
        assert [row["topic_id"] for row in night["categories"]["politics"]] == list(reversed(topic_ids))
        assert night["category_summaries"]["politics"] == night["summary"]
        assert night["summary"] != first["summary"]
