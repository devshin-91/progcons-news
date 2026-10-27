import json
import multiprocessing as mp
import os
import time
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

import progcons.category_agents as agents
from progcons.category_agents import CATEGORIES, CycleWindow, SearchFinding, SearchPlan
from progcons.config import ONGOING_ISSUE_CATEGORIES, Settings
from progcons.db import build_session_factory, session_scope
from progcons.models import CategoryAgentRun

LIGHT_FIELDS = ("culture", "sports", "tech_science")
GROUPS = [[category] for category in ONGOING_ISSUE_CATEGORIES] + [list(LIGHT_FIELDS)]


def _ordering_worker(config, cycle_id, category, window, hints, mailbox, resume,
                     semaphore, permit_lock, permit_owned):
    """Real spawned processes and analysis barrier; no external API or news."""
    root = Path(config["manager_agent_log_dir"])
    root.mkdir(exist_ok=True, parents=True)
    factory = build_session_factory(config["database_url"], create_schema=False)
    start = time.time()
    agents._agent_state(factory, cycle_id, category, status="running", phase="discovery",
                        pid=os.getpid(), started_at=datetime.now(UTC))
    ids = [CATEGORIES.index(category) + 1] if config.get("__test_prefetch_ids") else []
    mailbox.put({"type": "discovered", "category": category, "topic_ids": ids})
    assert resume.wait(60), "Manager did not resume this stage's discovered field"
    with agents._worker_capacity(semaphore, permit_lock, permit_owned):
        analysis_start = time.time()
        (root / f"{category}.analysis").write_text(str(analysis_start), encoding="utf-8")
        if config["category_agent_execution_mode"] == "rolling_two":
            if category == "politics" and os.environ.get("PROGCONS_TEST_REFILL_BARRIER"):
                # Hold slot one until slot two is refilled. A paired barrier
                # would deadlock here; process startup speed is irrelevant.
                until = time.monotonic() + 30
                while not (root / "society.analysis").exists():
                    assert time.monotonic() < until, "The free analysis slot was not refilled"
                    time.sleep(.02)
            else:
                time.sleep({"politics": .9, "international": .1, "society": .5}.get(category, .15))
        if category == "politics" and os.environ.get("PROGCONS_TEST_ADVANCE_FIRST_AGENT"):
            mailbox.put({"type": "progress", "category": category,
                         "payload": {"event": "agent_phase", "message": "_test_long_field"}})
            time.sleep(.2)
        if category == "politics" and os.environ.get("PROGCONS_TEST_FIRST_AGENT_HANG"):
            mailbox.put({"type": "progress", "category": category,
                         "payload": {"event": "agent_phase", "message": "_test_ready_for_timeout"}})
            resume.clear()
            resume.wait()
        if category in LIGHT_FIELDS and config["category_agent_execution_mode"] == "sequential_then_parallel":
            until = time.monotonic() + 30
            while not all((root / f"{c}.analysis").exists() for c in LIGHT_FIELDS):
                assert time.monotonic() < until, "The light fields were not started together"
                time.sleep(.02)
        failed = category == "politics" and os.environ.get("PROGCONS_TEST_FIRST_AGENT_FAIL")
        detail = {"errors": ["synthetic analysis failure"] if failed else []}
        status = "completed_with_errors" if failed else "completed"
        finish = time.time()
        (root / f"{category}.timing").write_text(json.dumps({
            "start": start, "analysis_start": analysis_start, "finish": finish}), encoding="utf-8")
        agents._agent_state(factory, cycle_id, category, status=status, phase="done",
                            finished_at=datetime.now(UTC), report_json=json.dumps(detail))
    mailbox.put({"type": "done", "category": category, "status": status})
    factory.kw["bind"].dispose()


def _settings(tmp_path, mode="sequential_then_parallel"):
    sources = tmp_path / "sources.yaml"
    sources.write_text("sources: []\n", encoding="utf-8")
    return Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'ordered.db'}",
        sources_file=sources, rights_profile="research", openai_api_key=None, manager_cycle_hours=3,
        auto_collect_naver_comments=False, auto_import_comment_files=False,
        agent_web_search_enabled=False, category_agent_workers=7,
        category_collection_workers=0,
        category_agent_execution_mode=mode,
        category_agent_timeout_minutes=5, manager_agent_log_dir=tmp_path / "logs",
        # v54: five-minute test budget and isolated per-test routing state.
        manager_cycle_grace_minutes=0, feed_timezone="Asia/Seoul",
        llm_state_file=tmp_path / "llm-router.sqlite3")


@pytest.mark.process_integration
@pytest.mark.parametrize("first_failed", [False, True])
def test_full_heavy_agents_finish_in_order_before_all_light_fields_start(tmp_path, monkeypatch, first_failed):
    settings = _settings(tmp_path)
    factory = build_session_factory(settings.database_url)
    monkeypatch.setattr(agents, "_category_process", _ordering_worker)
    if first_failed:
        monkeypatch.setenv("PROGCONS_TEST_FIRST_AGENT_FAIL", "1")
    result = agents.run_manager_cycle(settings, factory, now=datetime(2026, 1, 15, 0, 0, tzinfo=UTC))
    assert result["report"]["execution"]["mode"] == "sequential_then_parallel"
    assert result["report"]["execution"]["groups"] == tuple(tuple(g) for g in GROUPS)
    timing = {c: json.loads((settings.manager_agent_log_dir / f"{c}.timing").read_text(encoding="utf-8")) for c in CATEGORIES}
    for previous, following in pairwise(ONGOING_ISSUE_CATEGORIES):
        assert timing[previous]["finish"] < timing[following]["start"]
    assert timing["economy"]["finish"] < min(timing[c]["start"] for c in LIGHT_FIELDS)
    assert max(timing[c]["analysis_start"] for c in LIGHT_FIELDS) <= min(timing[c]["finish"] for c in LIGHT_FIELDS)
    if first_failed:
        assert result["report"]["agent_results"]["politics"]["status"] == "completed_with_errors"
        assert any("synthetic analysis failure" in e for e in result["report"]["errors"])
    assert not [p for p in mp.active_children() if p.name.startswith("progcons-")]


@pytest.mark.process_integration
def test_all_seven_agents_finish_and_exit_before_next_starts(tmp_path, monkeypatch):
    settings = _settings(tmp_path, mode="sequential")
    factory = build_session_factory(settings.database_url)
    monkeypatch.setattr(agents, "_category_process", _ordering_worker)
    result = agents.run_manager_cycle(settings, factory, now=datetime(2026, 1, 15, 0, 0, tzinfo=UTC))
    assert result["report"]["execution"]["groups"] == tuple((c,) for c in CATEGORIES)
    assert result["report"]["runtime"]["cycle_hours"] == 3
    timing = {c: json.loads((settings.manager_agent_log_dir / f"{c}.timing").read_text(encoding="utf-8")) for c in CATEGORIES}
    for previous, following in pairwise(CATEGORIES):
        assert timing[previous]["finish"] < timing[following]["start"]
    assert all(r["status"] == "completed" for r in result["report"]["agent_results"].values())
    assert not [p for p in mp.active_children() if p.name.startswith("progcons-")]


@pytest.mark.process_integration
def test_parent_refreshes_each_category_after_done_before_next_worker_starts(tmp_path, monkeypatch):
    settings = _settings(tmp_path, mode="sequential").model_copy(update={"openai_api_key":"synthetic-test-key"})
    factory = build_session_factory(settings.database_url)
    monkeypatch.setattr(agents, "_category_process", _ordering_worker)
    monkeypatch.setattr(agents, "OpenAIResponsesGPT", lambda *a, **k: pytest.fail("No network calls in this regression"))
    edited = []
    parent_pid = os.getpid()
    def overview(*args, **kwargs):
        assert os.getpid() == parent_pid and kwargs["main"] is False
        category = kwargs["categories"][0]
        assert (settings.manager_agent_log_dir / f"{category}.timing").exists()
        next_index = CATEGORIES.index(category) + 1
        if next_index < len(CATEGORIES):
            assert not (settings.manager_agent_log_dir / f"{CATEGORIES[next_index]}.analysis").exists()
        edited.append(category)
        return {"generated":1,"failed":0,"errors":[]}
    monkeypatch.setattr("progcons.reader_briefing_service.generate_day_overviews", overview)
    result = agents.run_manager_cycle(settings, factory, now=datetime(2026, 1, 15, 0, 0, tzinfo=UTC))
    assert edited == list(CATEGORIES)
    assert list(result["report"]["category_overviews"]) == list(CATEGORIES)


@pytest.mark.process_integration
def test_cycle_timeout_stops_current_field_and_defers_unstarted_fields(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    factory = build_session_factory(settings.database_url)
    monkeypatch.setattr(agents, "_category_process", _ordering_worker)
    monkeypatch.setenv("PROGCONS_TEST_FIRST_AGENT_HANG", "1")
    clock = SimpleNamespace(advance=0)

    def progress(event):
        if "_test_ready_for_timeout" in event.get("message", ""):
            clock.advance = 320  # Exhaust the full five-minute cycle, plus cleanup grace.

    monkeypatch.setattr(agents, "time", SimpleNamespace(
        monotonic=lambda: time.monotonic() + clock.advance, sleep=time.sleep))
    result = agents.run_manager_cycle(settings, factory, progress=progress,
                                     now=datetime(2026, 1, 15, 0, 0, tzinfo=UTC))
    assert result["report"]["agent_results"]["politics"]["status"] == "timeout"
    assert not (settings.manager_agent_log_dir / "politics.timing").exists()
    assert all(result["report"]["agent_results"][c]["status"] == "deferred" for c in CATEGORIES if c != "politics")
    with session_scope(factory) as session:
        rows = {a.category: a for a in session.scalars(select(CategoryAgentRun))}
        assert rows["international"].started_at is None
        detail = json.loads(rows["politics"].report_json)["stop_detail"]
        assert detail["cause"] == "cycle_budget_exceeded"
        assert detail["cycle_elapsed_seconds"] >= 300 and detail["cycle_budget_seconds"] == 300
    assert not [p for p in mp.active_children() if p.name.startswith("progcons-")]


def _prefetch_worker(config, cycle_id, category, window, hints, mailbox, resume,
                     semaphore, permit_lock, permit_owned, collection_capacity):
    root = Path(config["manager_agent_log_dir"])
    root.mkdir(exist_ok=True, parents=True)
    with agents._worker_capacity(*collection_capacity):
        start = time.time()
        (root / f"{category}.collect_start").write_text(str(start), encoding="utf-8")
        until = time.monotonic() + 30
        while len(list(root.glob("*.collect_start"))) < 2:
            assert time.monotonic() < until
            time.sleep(.02)
        time.sleep(.1)
        (root / f"{category}.collection").write_text(json.dumps({"start": start, "end": time.time()}), encoding="utf-8")
    _ordering_worker({**config, "__test_prefetch_ids": True}, cycle_id, category, window, hints, mailbox, resume,
                     semaphore, permit_lock, permit_owned)


@pytest.mark.process_integration
def test_parallel_collection_is_bounded_then_all_analysis_is_sequential(tmp_path, monkeypatch):
    settings = _settings(tmp_path, mode="sequential").model_copy(update={"category_collection_workers": 2})
    factory = build_session_factory(settings.database_url)
    monkeypatch.setattr(agents, "_category_process", _prefetch_worker)
    registrations = []
    def register(factory, settings, ids):
        registrations.append(list(ids))
        return {"registered": len(ids)}
    monkeypatch.setattr("progcons.research_cohort.register_topic_ids", register)
    result = agents.run_manager_cycle(settings, factory, now=datetime(2026, 1, 15, 0, 0, tzinfo=UTC))
    timing = {c: json.loads((settings.manager_agent_log_dir / f"{c}.timing").read_text(encoding="utf-8")) for c in CATEGORIES}
    collected = {c: json.loads((settings.manager_agent_log_dir / f"{c}.collection").read_text(encoding="utf-8")) for c in CATEGORIES}
    assert max(v["end"] for v in collected.values()) < min(v["analysis_start"] for v in timing.values())
    for previous, following in pairwise(CATEGORIES):
        assert timing[previous]["finish"] < timing[following]["analysis_start"]
    running = high = 0
    for _, delta in sorted([(v[key], delta) for v in collected.values() for key, delta in (("start", 1), ("end", -1))]):
        running += delta
        high = max(high, running)
    assert high == 2 and running == 0
    assert len(registrations) == 1 and set(registrations[0]) == set(range(1, 8))
    assert result["report"]["runtime"]["timeout_scope"] == "cycle_from_manager_start"
    assert all(r["status"] == "completed" for r in result["report"]["agent_results"].values())


@pytest.mark.process_integration
@pytest.mark.parametrize("first_failed", [False, True])
def test_two_analysis_slots_refill_without_a_pair_barrier(tmp_path, monkeypatch, first_failed):
    monkeypatch.setenv("PROGCONS_TEST_REFILL_BARRIER", "1")
    settings = _settings(tmp_path, mode="rolling_two").model_copy(update={"category_collection_workers": 2})
    factory = build_session_factory(settings.database_url)
    monkeypatch.setattr(agents, "_category_process", _prefetch_worker)
    monkeypatch.setattr("progcons.research_cohort.register_topic_ids",
        lambda *args: {"registered": 7})
    if first_failed:
        monkeypatch.setenv("PROGCONS_TEST_FIRST_AGENT_FAIL", "1")
    result = agents.run_manager_cycle(settings, factory, now=datetime(2026, 1, 15, 0, 0, tzinfo=UTC))
    timing = {c: json.loads((settings.manager_agent_log_dir / f"{c}.timing").read_text(encoding="utf-8")) for c in CATEGORIES}
    collection = [json.loads(p.read_text(encoding="utf-8")) for p in settings.manager_agent_log_dir.glob("*.collection")]
    assert max(r["end"] for r in collection) < min(r["analysis_start"] for r in timing.values())
    assert timing["international"]["finish"] < timing["society"]["analysis_start"] < timing["politics"]["finish"]
    running = high = 0
    for _, delta in sorted((r[key], delta) for r in timing.values()
                           for key, delta in (("analysis_start", 1), ("finish", -1))):
        running += delta
        high = max(high, running)
    assert high == 2 and running == 0
    assert result["report"]["runtime"]["max_parallel_agents"] == 2
    assert len(result["report"]["registration_batches"]) == 1
    assert result["report"]["agent_results"]["tech_science"]["status"] == "completed"
    assert not [p for p in mp.active_children() if p.name.startswith("progcons-")]


def test_manager_searches_one_field_at_a_time_and_preserves_other_hints_after_failure():
    now = datetime.now(UTC)
    window = CycleWindow.at(now, "Asia/Seoul")
    seen = []

    def search(**kwargs):
        fields = list(json.loads(kwargs["user_input"])["categories"])
        assert len(fields) == 1
        category = fields[0]
        seen.append(category)
        if category == "politics":
            raise RuntimeError("synthetic 429")
        return SearchPlan(issues=[SearchFinding(category=category, title="Synthetic event",
            query="synthetic query", reason="New event", source_url="https://example.com/event",
            published_at=now - timedelta(minutes=1))])

    result = agents.search_issues(Settings(_env_file=None, openai_api_key="test"), window,
                                 CATEGORIES, manager=True, gpt=SimpleNamespace(search=search))
    assert seen == list(ONGOING_ISSUE_CATEGORIES + LIGHT_FIELDS)
    assert len(result["issues"]) == 6
    assert result["by_category"]["politics"]["errors"] == ["RuntimeError: synthetic 429"]
    assert all(not result["by_category"][c]["errors"] for c in CATEGORIES if c != "politics")


def test_manager_search_shares_one_planning_budget_and_leaves_config_fallback(monkeypatch):
    now = datetime.now(UTC)
    clock = SimpleNamespace(value=0)
    seen = []

    def search(**kwargs):
        seen.extend(json.loads(kwargs["user_input"])["categories"])
        clock.value = 121
        return SearchPlan(issues=[])

    monkeypatch.setattr(agents, "time", SimpleNamespace(monotonic=lambda: clock.value))
    result = agents.search_issues(Settings(_env_file=None, openai_api_key="test"),
        CycleWindow.at(now, "Asia/Seoul"), CATEGORIES, manager=True, gpt=SimpleNamespace(search=search))
    assert seen == ["politics"]
    assert len(result["by_category"]) == 7 and result["errors"] == []
    assert all(result["by_category"][c]["status"] == "fallback" for c in CATEGORIES[1:])
    assert all("잔여 예산 부족" in result["by_category"][c]["reason"] for c in CATEGORIES[1:])


@pytest.mark.process_integration
def test_long_first_analysis_keeps_full_remaining_cycle_budget(tmp_path, monkeypatch):
    settings = _settings(tmp_path, mode="sequential")
    factory = build_session_factory(settings.database_url)
    monkeypatch.setattr(agents, "_category_process", _ordering_worker)
    monkeypatch.setenv("PROGCONS_TEST_ADVANCE_FIRST_AGENT", "1")
    clock = SimpleNamespace(advance=0)
    def progress(event):
        if "_test_long_field" in event.get("message", ""):
            clock.advance = 70  # Exceeds the removed ~54-second weighted quota.
    monkeypatch.setattr(agents, "time", SimpleNamespace(
        monotonic=lambda: time.monotonic() + clock.advance, sleep=time.sleep))
    result = agents.run_manager_cycle(settings, factory, progress=progress, now=datetime(2026, 1, 15, 0, 0, tzinfo=UTC))
    assert result["report"]["execution"]["stages"][0]["budget_seconds"] > 290
    assert all(r["status"] == "completed" for r in result["report"]["agent_results"].values())


def test_late_calendar_start_defers_before_reserved_window_end(tmp_path, monkeypatch):
    settings = _settings(tmp_path, mode="sequential")
    factory = build_session_factory(settings.database_url)
    monkeypatch.setattr(agents, "_category_process", _ordering_worker)
    fixed = datetime(2026, 10, 3, 14, 59, 59, tzinfo=UTC)
    result = agents.run_manager_cycle(settings, factory, now=fixed)
    assert result["report"]["execution"]["timing_policy"]["work_budget_seconds"] == 0
    assert all(r["status"] == "deferred" for r in result["report"]["agent_results"].values())
    assert not list(settings.manager_agent_log_dir.glob("*.timing"))
    assert not [p for p in mp.active_children() if p.name.startswith("progcons-")]


def test_manager_does_not_start_a_search_with_four_seconds_left(monkeypatch):
    clock = SimpleNamespace(value=0)
    calls = []
    def search(**kwargs):
        calls.append(kwargs)
        clock.value = 116.1
        return SearchPlan(issues=[])
    monkeypatch.setattr(agents, 'time', SimpleNamespace(monotonic=lambda:clock.value))
    result = agents.search_issues(Settings(_env_file=None, openai_api_key='test'),
        CycleWindow.at(datetime.now(UTC), 'Asia/Seoul'), CATEGORIES, manager=True,
        gpt=SimpleNamespace(search=search))
    assert len(calls) == 1 and result['errors'] == []
    assert all(result['by_category'][c]['status'] == 'fallback' for c in CATEGORIES[1:])


def test_manager_briefing_retries_with_a_bounded_independent_editorial_budget(monkeypatch):
    calls = []
    def client(*args, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(parse=lambda **kwargs: 'brief', client=SimpleNamespace(close=lambda:None))
    monkeypatch.setattr(agents, 'OpenAIResponsesGPT', client)
    deadline = time.monotonic()+120
    assert agents._DeadlineGPT(Settings(_env_file=None, openai_api_key='test'), deadline, 'medium').parse() == 'brief'
    assert calls[0]['max_attempts'] == 2 and calls[0]['timeout_seconds'] == 90
    assert calls[0]['deadline'] == deadline
