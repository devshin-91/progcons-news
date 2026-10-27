import json
import os
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from progcons.admin import admin_router
from progcons.briefing import build_editions, slot_for
from progcons.category_agents import (
    CATEGORIES,
    CycleWindow,
    SearchFinding,
    SearchPlan,
    apply_manager_editions,
    manager_dashboard,
    run_manager_cycle,
    search_issues,
)
from progcons.config import Settings
from progcons.db import build_session_factory, session_scope
from progcons.eligibility import publication_exclusion_reason
from progcons.models import Article, CategoryAgentRun, ManagerCycle, Topic
from progcons.topics import discover_topics

TZ = ZoneInfo("Asia/Seoul")


@pytest.mark.parametrize("hour", range(0, 24, 3))
def test_eight_three_hour_cycles_preserve_six_hour_main_edition_boundaries(hour):
    start = datetime(2026, 10, 3, hour, 17, tzinfo=TZ)
    window = CycleWindow.at(start, "Asia/Seoul")
    assert window.start.hour == hour and window.start.minute == 0
    assert window.end - window.start == timedelta(hours=3)
    assert window.source_start == window.start - timedelta(hours=3)
    completed = window.start + timedelta(minutes=90)
    assert window.visible_at(completed) == (window.end if hour in {3, 9, 15, 21} else completed)
    if hour == 21:
        assert slot_for(window.visible_at(completed)) == "dawn"
        assert window.visible_at(completed).date().isoformat() == "2026-10-04"


@pytest.mark.parametrize("hour", range(0, 24, 2))
def test_all_twelve_cycles_publish_immediately_except_edition_openers(hour):
    start = datetime(2026, 10, 2, hour, tzinfo=TZ)
    window = CycleWindow.at(start, "Asia/Seoul", hours=2)
    completed = start + timedelta(minutes=45)
    target = window.visible_at(completed)
    expected = start + timedelta(hours=2) if hour in {4, 10, 16, 22} else completed
    assert target == expected
    assert slot_for(target) == {0: "dawn", 1: "morning", 2: "afternoon", 3: "evening"}[target.hour // 6]
    if hour == 22:
        assert target.date().isoformat() == "2026-10-03"


def test_late_result_uses_actual_open_edition_instead_of_backdating():
    window = CycleWindow.at(datetime(2026, 10, 2, 10, tzinfo=TZ), "Asia/Seoul", hours=2)
    late = datetime(2026, 10, 2, 12, 5, tzinfo=TZ)
    assert window.visible_at(late) == late
    assert slot_for(late) == "afternoon"


def test_manager_cannot_select_a_database_issue_omitted_from_its_actual_input(tmp_path, monkeypatch):
    import json

    from progcons import feed_service
    from progcons.category_agents import MainSelection, _main_snapshot

    factory = build_session_factory(f"sqlite:///{tmp_path / 'main-selection.db'}")
    now = datetime.now(UTC)
    rows = [{"topic_id": i, "category": "culture", "label": f"자체 작성 사건 {i}",
             "display_score": 100-i, "published_at": now.isoformat(),
             "briefing_lead": "새로운 사건의 핵심과 배경을 설명한다."} for i in range(1, 81)]
    monkeypatch.setattr(feed_service, "category_archive", lambda *args, **kwargs: ({"culture": rows}, {}))
    inputs = []

    def parse(**kwargs):
        inputs.extend(json.loads(kwargs["user_input"]))
        return MainSelection(topic_ids=[80], summary="자료에 없는 사건을 선택한 예시 응답이다.")

    report = {"errors": [], "completed_categories": ["culture"]}
    _, selected, _ = _main_snapshot(factory, Settings(_env_file=None, openai_api_key="test"),
        CycleWindow.at(now, "Asia/Seoul"), report, gpt=SimpleNamespace(parse=parse))
    assert len(inputs) == 70 and 80 not in {r["topic_id"] for r in inputs}
    assert [r["topic_id"] for r in selected] == [1, 2, 3, 4, 5]
    assert any("입력에 없는 이슈" in error for error in report["errors"])


def test_next_edition_is_hidden_until_boundary_and_agent_posts_do_not_publish_main(tmp_path):
    factory = build_session_factory(f"sqlite:///{tmp_path / 'manager.db'}")
    day = datetime(2026, 10, 2, tzinfo=TZ).date()
    visible = datetime(2026, 10, 2, 6, tzinfo=TZ)
    row = {"topic_id": 5, "category": "culture", "label": "작품 논쟁",
           "published_at": "2026-10-02T05:20:00+09:00"}
    import json

    with session_scope(factory) as session:
        session.add(ManagerCycle(window_key="morning-opener", window_end=visible,
            status="completed", main_visible_at=visible, main_rows_json=json.dumps([row]),
            main_summary="작품의 표현과 역사 해석을 둘러싸고 평가가 갈렸다."))
    before = datetime(2026, 10, 2, 5, 59, tzinfo=TZ)
    with session_scope(factory) as session:
        editions = build_editions([row], day, "Asia/Seoul", before)
        apply_manager_editions(session, editions, day, "Asia/Seoul", before, manager_only=True)
        assert not any(e["top_issues"] for e in editions.values())
        assert editions["dawn"]["categories"]["culture"][0]["topic_id"] == 5
        editions = build_editions([row], day, "Asia/Seoul", visible)
        apply_manager_editions(session, editions, day, "Asia/Seoul", visible, manager_only=True)
        assert editions["morning"]["top_issues"][0]["topic_id"] == 5
        assert editions["morning"]["summary"].startswith("작품의 표현")


@pytest.mark.parametrize("password", ["private-test-password", "운영자-비밀번호-한글"])
def test_admin_requires_configured_password_and_never_exposes_it(tmp_path, password):
    factory = build_session_factory(f"sqlite:///{tmp_path / 'admin.db'}")
    app = FastAPI()
    app.include_router(admin_router(Settings(_env_file=None, admin_password=password), factory))
    with TestClient(app) as client:
        assert client.get("/admin").status_code == 401
        assert client.get("/admin/status").status_code == 401
        assert client.get("/admin", auth=("admin", "wrong")).status_code == 401
        assert client.get("/admin", auth=("other", password)).status_code == 401
        assert client.get("/admin", headers={"Authorization": "Basic !!!"}).status_code == 401
        response = client.get("/admin", auth=("admin", password))
        assert response.status_code == 200
        assert password not in response.text
        status = client.get("/admin/status", auth=("admin", password))
        assert status.status_code == 200 and status.json()["cycles"] == []
        assert status.headers["cache-control"] == "no-store"
    app = FastAPI()
    app.include_router(admin_router(Settings(_env_file=None, admin_password=""), factory))
    assert TestClient(app).get("/admin").status_code == 503


def test_discovery_excludes_old_articles_and_other_categories(tmp_path):
    factory = build_session_factory(f"sqlite:///{tmp_path / 'topics.db'}")
    now = datetime.now(UTC)
    with session_scope(factory) as session:
        for i, (category, stamp) in enumerate((('culture', now - timedelta(hours=1)),
                                              ('culture', now - timedelta(days=1)),
                                              ('sports', now - timedelta(hours=1)))):
            session.add(Article(source_id="sample", source_kind="rss", publisher="예시 매체",
                category=category, title=f"독립 사건 {i}", summary="사건의 내용과 배경을 설명한다.",
                body="", url=f"https://example.com/{i}", canonical_url=f"https://example.com/{i}",
                content_hash=str(i), published_at=stamp))
    topics = discover_topics(Settings(_env_file=None), factory, category="culture", snapshot_at=now,
                             published_after=now-timedelta(hours=2), published_before=now)
    assert len(topics) == 1 and topics[0].category == "culture"
    assert topics[0].label == "독립 사건 0" and topics[0].article_count == 1


def test_search_hints_without_verified_time_or_from_another_field_are_not_priorities():
    now = datetime.now(UTC)
    window = CycleWindow.at(now, "Asia/Seoul")
    fresh = now - timedelta(minutes=1)
    template = {"category": "culture", "title": "작품의 표현 논쟁", "query": "작품 표현 논쟁",
                "reason": "확인된 표현에 대한 평가가 다르다.", "source_url": "https://example.com/news"}
    plan = SearchPlan(issues=[SearchFinding(**template, published_at=fresh),
        SearchFinding(**template, published_at=None),
        SearchFinding(**{**template, "category": "sports"}, published_at=fresh),
        SearchFinding(**template, published_at=now-timedelta(days=2))])
    client = SimpleNamespace(search=lambda **kwargs: plan)
    result = search_issues(Settings(_env_file=None, openai_api_key="test"), window, ["culture"], gpt=client)
    assert len(result["issues"]) == 1 and len(result["unverified"]) == 3


def test_factual_and_one_sided_issues_are_publishable_without_inventing_the_other_side():
    from progcons.analysis_schemas import TopicOpinionBundle
    from progcons.ui_support import demo_payload

    data = {k: v for k, v in demo_payload()[2][9001].items() if k not in {"status", "model"}}
    bundle = TopicOpinionBundle.model_validate(data)
    bundle.framing.progressive_claims = []
    bundle.framing.conservative_claims = []
    settings = Settings(_env_file=None)
    assert publication_exclusion_reason(bundle, settings) is None
    assert settings.publication_comment_minimum("culture") == 0
    assert settings.publication_comment_minimum("sports") == 0
    assert settings.publication_comment_minimum("tech_science") == 0
    assert settings.publication_comment_minimum("politics") == 50
    bundle.framing.issue_assessment.newsworthy = False
    bundle.framing.issue_assessment.reason = "새로운 사건이나 변화가 확인되지 않는다."
    assert "이슈 가치 부족" in publication_exclusion_reason(bundle, settings)
    bundle.framing.issue_assessment.newsworthy = True
    bundle.framing.neutral_claims = []
    assert "근거 없음" in publication_exclusion_reason(bundle, settings)


@pytest.mark.process_integration
def test_seven_spawned_agents_report_independently_and_do_not_repeat_a_window(tmp_path):
    source_file = tmp_path / "sources.yaml"
    source_file.write_text("sources: []\n", encoding="utf-8")
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'workers.db'}",
        sources_file=source_file, rights_profile="research", openai_api_key=None,
        auto_collect_naver_comments=False, auto_import_comment_files=False,
        agent_web_search_enabled=False, category_agents_enabled=True,
        manager_agent_log_dir=tmp_path / "logs")
    factory = build_session_factory(settings.database_url)
    now = datetime.now(UTC)
    run_at = now + timedelta(hours=2)  # A full worker budget even near the real clock boundary.
    with session_scope(factory) as session:
        for category in CATEGORIES:
            session.add(Article(source_id="sample", source_kind="rss", publisher="예시 매체",
                category=category, title=f"{category} 분야 사건", summary="분야별로 독립적인 새 사건이다.",
                body="", url=f"https://example.com/{category}", canonical_url=f"https://example.com/{category}",
                content_hash=category, published_at=now))
    events = []
    result = run_manager_cycle(settings, factory, now=run_at, progress=events.append)
    assert result["status"] == "completed_with_errors"  # Missing key is recorded; no API calls.
    agents = manager_dashboard(factory)["cycles"][0]["agents"]
    assert len(agents) == 7
    assert not any("naver_comments_progress" in e.get("message", "") or "collection_source" in e.get("message", "") for e in events)
    assert len({a["pid"] for a in agents}) == 7
    assert all(a["status"] == "completed_with_errors" for a in agents)
    manager_log = [json.loads(line) for line in (tmp_path / "logs/manager/cycle-1.log").read_text(encoding="utf-8").splitlines()]
    assert not any(row["event"] == "search_error" for row in manager_log)
    assert result["report"]["search"]["reason"] == "agent_web_search_disabled"
    assert any(row["event"] == "manager_done" for row in manager_log)
    for agent in agents:
        category = agent["category"]
        path = tmp_path / f"logs/agents/{category}/cycle-1.log"
        records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        assert all(row["category"] == category and row["cycle_id"] == 1 for row in records)
        assert all(row["pid"] == agent["pid"] for row in records)
        assert not any(row["event"] == "search_error" for row in records)
        assert agent["report"]["search"]["reason"] == "agent_web_search_disabled"
        assert any(row["event"] == "agent_done" for row in records)
        assert all(event.get("event") != "done" for event in agent["report"]["events"])
        assert any(event.get("event") == "agent_phase" for event in agent["report"]["events"])
        assert (tmp_path / f"logs/agents/{category}.log").read_bytes() == path.read_bytes()
    with session_scope(factory) as session:
        assert {t.category for t in session.scalars(select(Topic))} == set(CATEGORIES)
        assert len(list(session.scalars(select(CategoryAgentRun)))) == 7
    assert run_manager_cycle(settings, factory, now=run_at)["status"] == "skipped"


def _slow_or_failed_worker(config, cycle_id, category, window, hints, mailbox, resume,
                           semaphore, permit_lock, permit_owned):
    from progcons.category_agents import _agent_state, _worker_capacity

    startup_delay = float(os.environ.get("PROGCONS_TEST_SPAWN_DELAY_SECONDS", "0"))
    if startup_delay:
        time.sleep(startup_delay)
    factory = build_session_factory(config["database_url"], create_schema=False)
    _agent_state(factory, cycle_id, category, pid=os.getpid(), status="running", phase="discovery")
    mailbox.put({"type": "discovered", "category": category, "topic_ids": []})
    resume.wait()
    with _worker_capacity(semaphore, permit_lock, permit_owned):
        if category == "culture":
            # Tell the parent the permit is occupied, then hang until terminated.
            mailbox.put({"type": "progress", "category": category, "payload": {
                "event": "agent_phase", "message": "_test_hanging_worker_ready"}})
            resume.clear()
            resume.wait()
        status = "failed" if category == "tech_science" else "completed"
        _agent_state(factory, cycle_id, category, status=status, phase="done",
                     report_json='{"errors":["예시 분석 실패"]}' if status == "failed" else '{}')
    mailbox.put({"type": "done", "category": category, "status": status})
    factory.kw["bind"].dispose()


@pytest.mark.process_integration
@pytest.mark.parametrize("startup_delay", [0, 7])
def test_unresponsive_category_is_terminated_and_other_reports_are_preserved(
    tmp_path, monkeypatch, startup_delay
):
    import multiprocessing as mp

    import progcons.category_agents as module

    source_file = tmp_path / "sources.yaml"
    source_file.write_text("sources: []\n", encoding="utf-8")
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'timeout.db'}",
        sources_file=source_file, rights_profile="research", openai_api_key=None,
        auto_collect_naver_comments=False, auto_import_comment_files=False,
        agent_web_search_enabled=False, category_agent_workers=2,
        category_collection_workers=0,
        category_agent_timeout_minutes=1, manager_cycle_grace_minutes=0, category_agent_execution_mode="parallel", manager_agent_log_dir=tmp_path / "logs")
    factory = build_session_factory(settings.database_url)
    monkeypatch.setenv("PROGCONS_TEST_SPAWN_DELAY_SECONDS", str(startup_delay))
    monkeypatch.setattr(module, "_category_process", _slow_or_failed_worker)
    # Allow real spawn/import time on Windows. Expire the test clock only after
    # six final reports and the hanging worker's occupied permit are observed.
    terminal_reports = set()
    clock = SimpleNamespace(expired=False, hanging=False)

    def progress(event):
        message = event.get("message", "")
        if event["event"] == "agent_report" and message.endswith((" completed", " failed")):
            terminal_reports.add(message)
        if event["event"] == "manager_progress" and "_test_hanging_worker_ready" in message:
            clock.hanging = True
        clock.expired = clock.hanging and len(terminal_reports) == 6

    monkeypatch.setattr(module, "time", SimpleNamespace(
        monotonic=lambda: time.monotonic() + (120 if clock.expired else 0), sleep=time.sleep))
    result = run_manager_cycle(settings, factory, progress=progress,
                               now=datetime.now(UTC) + timedelta(hours=2))
    assert result["status"] == "completed_with_errors"
    agents = {a["category"]: a for a in manager_dashboard(factory)["cycles"][0]["agents"]}
    assert agents["culture"]["status"] == "timeout"
    stopped_log = [json.loads(line) for line in (tmp_path / "logs/agents/culture/cycle-1.log").read_text(encoding="utf-8").splitlines()]
    assert stopped_log[-1]["event"] == "agent_stopped"
    assert stopped_log[-1]["status"] == "timeout"
    assert agents["tech_science"]["status"] == "failed"
    assert sum(a["status"] == "completed" for a in agents.values()) == 5
    assert clock.expired and len(terminal_reports) == 6
    assert any("회차 시간 예산 초과" in error for error in result["report"]["errors"])
    assert not [p for p in mp.active_children() if p.name.startswith("progcons-")]


def test_main_snapshot_uses_latest_family_update_when_category_history_keeps_two_slots(tmp_path, monkeypatch):
    from progcons import feed_service
    from progcons.category_agents import _main_snapshot
    factory = build_session_factory(f"sqlite:///{tmp_path / 'main-family.db'}")
    now = datetime.now(UTC)
    rows = [{"topic_id": 1, "category": "culture", "label": "같은 사건 이전 보도", "family_key": "shared",
             "display_score": .95, "published_at": now-timedelta(minutes=20)},
            {"topic_id": 2, "category": "culture", "label": "같은 사건 최신 보도", "family_key": "shared",
             "display_score": .7, "published_at": now-timedelta(minutes=5)}]
    monkeypatch.setattr(feed_service, "category_archive", lambda *args, **kwargs: ({"culture": rows}, {}))
    from progcons.category_agents import MainSelection
    settings = Settings(_env_file=None, openai_api_key="synthetic-key")
    report = {"errors": []}
    gpt = SimpleNamespace(parse=lambda **kwargs: MainSelection(topic_ids=[2], summary="최신 보도에서 확인된 표현에 대한 서로 다른 평가를 설명한다."))
    _, selected, _ = _main_snapshot(factory, settings, CycleWindow.at(now, "Asia/Seoul"), report, gpt=gpt)
    assert [row["topic_id"] for row in selected] == [2]
    assert report["errors"] == []


def test_six_hour_cycle_uses_previous_six_hours_and_next_edition_boundary():
    start = datetime(2026, 10, 6, 12, tzinfo=TZ)
    window = CycleWindow.at(start, 'Asia/Seoul', hours=6)
    assert window.source_start == start - timedelta(hours=6)
    assert window.end == start + timedelta(hours=6)
    assert window.visible_at(start + timedelta(minutes=90)) == window.end
