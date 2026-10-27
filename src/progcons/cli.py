from __future__ import annotations

import asyncio
import json
import os
import statistics
import subprocess
import sys
import time
from datetime import UTC, date, datetime
from datetime import time as day_time
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

import typer
from sqlalchemy import desc, func, or_, select, text
from sqlalchemy.engine import make_url

from .analysis_service import ArticleAnalysisWorkflow
from .collection import collect_all
from .comment_candidates import collect_naver_comment_candidates
from .comments import import_comment_inbox, import_comments, load_comment_items
from .config import PROJECT_ENV_FILE, PROJECT_ROOT, Settings, ensure_explicit_database
from .control_cli import app as lifecycle_app
from .control_plane import agent_advice, health_report
from .db import build_session_factory, session_scope
from .decision_ledger import decision_audit, decision_summary
from .feed_cache import refresh_feed_cache, restore_target_matches_settings
from .feed_service import feed_day_bounds, home_payload
from .gpt_client import OpenAIResponsesGPT
from .migration import migrate_database
from .models import (
    AnalysisJob,
    Article,
    ArticlePlatformRef,
    FeedRelease,
    PublisherProfile,
    Topic,
    TopicAnalysisRecord,
    TopicOpinionRecord,
    TopicPublication,
)
from .naver_comments import sync_naver_comments
from .normalizer import infer_publisher
from .opinion_service import OpinionAnalysisWorkflow
from .pipeline import run_full_pipeline
from .postgres_backup import PostgresBackupError, backup_postgres, restore_postgres
from .presentation_service import load_home
from .progress import stage_progress
from .publication_dedup import dedupe_published_topics
from .publishing import (
    NoPublishableTopics,
    backfill_publications,
    prepare_latest_release,
    resume_stalled_release_jobs,
    retry_failed_release_jobs,
    run_release_jobs,
)
from .read_benchmark import measure_read_api
from .reader_briefing_service import rewrite_published_briefings
from .research_cohort import (
    reconcile_research_families,
    register_latest_topics,
    repair_missing_research_metrics,
    research_family_audit,
    research_report,
    research_summary,
)
from .research_judgement import ResearchJudgementWorkflow
from .research_metrics import (
    compute_topic_metric,
    division_severity_band,
    division_severity_interpretation,
    division_severity_ratio,
)
from .research_worker import run_research_worker
from .scheduler import run_scheduler
from .source_cache import prune_source_cache
from .topics import discover_topics

app = typer.Typer(no_args_is_help=True, help="Prog & Cons 뉴스 이슈 탐지")
app.add_typer(lifecycle_app, name="control")


@app.command(
    "background", context_settings={"allow_extra_args": True, "ignore_unknown_options": True}
)
def background_command(
    ctx: typer.Context,
    action: Annotated[str, typer.Argument(help="start, status, logs, stop, restart, recover, cleanup, fresh, pause, resume, budget (schedule 복구·정리·유료 호출 한도)")],
    job: Annotated[
        str,
        typer.Argument(help="pipeline, prepare-feed, schedule, manager, research, api, ui; db/redis/nginx는 status/logs, status all 가능"),
    ],
) -> None:
    """기존 작업 명령을 유지하며 Linux 서비스와 로컬/Windows 실행을 통합 제어한다."""
    if os.name == "nt":
        from .windows_background import BackgroundError, run_background

        try:
            run_background(action, job, list(ctx.args))
        except BackgroundError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=exc.exit_code) from exc
        return
    if os.name != "posix" or not Path("/proc").is_dir():
        raise typer.BadParameter("background는 Windows 또는 /proc을 제공하는 Linux에서 사용하세요.")
    script = PROJECT_ROOT / "deploy" / "scripts" / "background.sh"
    if not script.is_file():
        raise typer.BadParameter(f"실행 스크립트를 찾지 못했습니다: {script}")
    result = subprocess.run(
        ["bash", str(script), action, job, *ctx.args],
        cwd=PROJECT_ROOT,
        env={**os.environ, "PROGCONS_PYTHON": sys.executable},
        check=False,
    )
    if result.returncode:
        raise typer.Exit(code=result.returncode)


@app.command("windows-task")
def windows_task_command(
    action: Annotated[str, typer.Argument(help="install, status, remove")],
) -> None:
    """Windows 로그인 시 기존 정기 스케줄러를 자동으로 시작하도록 등록한다."""
    if os.name != "nt":
        raise typer.BadParameter("windows-task는 Windows에서만 사용하세요.")
    if action not in {"install", "status", "remove"}:
        raise typer.BadParameter("install, status, remove 중 하나를 지정하세요.")
    from .windows_background import install_windows_task

    result = install_windows_task(action)
    if result:
        raise typer.Exit(code=result)

STAGE_LABELS = {
    "collection": "기사 수집",
    "comments": "댓글 수집·적재",
    "discovery": "이슈 탐지",
    "publishing": "GPT 분석·게시",
}


def _duration(seconds: float | None) -> str:
    value = max(0, int(seconds or 0))
    minutes, remaining = divmod(value, 60)
    if minutes:
        return f"{minutes}분 {remaining}초"
    return f"{remaining}초"


def _progress_printer(event: dict) -> None:
    kind = event["event"]
    if kind.startswith("manager_") or kind == "agent_report":
        typer.echo(f"[Manager] {event.get('message', kind)}", err=True)
    elif kind == "prepare_stage_start":
        typer.echo(f"  [prepare-feed] {event['stage']} 시작", err=True)
    elif kind == "prepare_stage_wait":
        typer.echo(
            f"  [prepare-feed] {event['stage']} 처리 중 "
            f"({_duration(event['duration_seconds'])} 경과)",
            err=True,
        )
    elif kind == "prepare_stage_done":
        typer.echo(
            f"  [prepare-feed] {event['stage']} 완료 "
            f"({_duration(event['duration_seconds'])})",
            err=True,
        )
    elif kind == "prepare_stage_failed":
        typer.echo(
            f"  [prepare-feed] {event['stage']} 실패 "
            f"({_duration(event['duration_seconds'])})",
            err=True,
        )
    elif kind == "prepare_stage_skipped":
        selection = event.get("selection") or {}
        counts = (
            f" · 최신 이슈 {selection['latest_snapshot_topics']}개"
            f" → 댓글 통과 {selection['comment_eligible_topics']}개"
            f" → family 통합 {selection['unique_candidate_families']}개"
            f" → 기존 게시 {selection['already_published_family_topics']}개"
            f" · 판정 제외 {selection['decision_ledger_rejected_topics']}개"
            f" → 최종 {selection['selected_topics']}개"
            if selection else ""
        )
        typer.echo(
            f"  [prepare-feed] {event['stage']} 건너뜀 "
            f"({_duration(event['duration_seconds'])}){counts}\n"
            f"    └ 사유: {event['reason']}",
            err=True,
        )
    elif kind.startswith("schedule_phase_"):
        phase = kind.removeprefix("schedule_phase_")
        if phase == "start":
            typer.echo(f"  [schedule] {event['stage']} 시작...", err=True)
        elif phase == "wait":
            typer.echo(
                f"  [schedule] {event['stage']} 처리 중 "
                f"({_duration(event['duration_seconds'])} 경과)", err=True,
            )
        else:
            result = {"done": "완료", "failed": "실패", "skipped": "건너뜀"}.get(phase, phase)
            detail = f" · 사유: {event['reason']}" if event.get("reason") else ""
            typer.echo(
                f"  [schedule] {event['stage']} {result} "
                f"({_duration(event['duration_seconds'])}){detail}", err=True,
            )
    elif kind == "schedule_ready":
        typer.echo(f"[schedule] 시작: {event['at']:%Y-%m-%d %H:%M:%S %Z}", err=True)
    elif kind == "schedule_wait":
        typer.echo(
            f"[schedule] 대기: {event['job']} 다음 예약 {event['at']:%Y-%m-%d %H:%M:%S %Z}",
            err=True,
        )
    elif kind == "schedule_run_now":
        typer.echo(
            f"[schedule] --run-now 즉시 수집·분석 주기: {event['at']:%Y-%m-%d %H:%M:%S %Z}",
            err=True,
        )
    elif kind == "schedule_job_due":
        typer.echo(
            f"[schedule] 예약 도래: {event['job']} 예정 {event['at']:%Y-%m-%d %H:%M:%S %Z}",
            err=True,
        )
    elif kind == "schedule_job_wait":
        typer.echo(
            f"[schedule] 순서 대기: {event['job']} "
            "(앞선 수집·분석이 끝나면 실행)", err=True,
        )
    elif kind == "schedule_job_start":
        typer.echo(
            f"[schedule] 실행 시작: {event['job']} 실제 {event['at']:%Y-%m-%d %H:%M:%S %Z}",
            err=True,
        )
    elif kind == "schedule_job_end":
        result = "실패" if event["failed"] else "완료"
        typer.echo(
            f"[schedule] {result}: {event['job']} {event['at']:%Y-%m-%d %H:%M:%S %Z}",
            err=True,
        )
    elif kind == "schedule_job_skipped":
        typer.echo(f"[schedule] 건너뜀: {event['job']} ({event['reason']})", err=True)
    elif kind == "schedule_publishing_result":
        typer.echo(
            f"[schedule] 게시 분석 {event['status']}: {event['reason']}", err=True
        )
    elif kind == "pipeline_start":
        typer.echo(
            f"[pipeline] 시작: method={event['method']}, 분야별 top-k={event['top_k']}",
            err=True,
        )
    elif kind == "stage_start":
        typer.echo(
            f"[{event['step']}/{event['total_steps']}] {STAGE_LABELS[event['stage']]} 시작...",
            err=True,
        )
    elif kind == "stage_done":
        detail = ""
        if "inserted" in event:
            detail = f", 신규 {event['inserted']}개"
        elif "topic_count" in event:
            detail = f", 이슈 {event['topic_count']}개"
        typer.echo(
            f"[{event['step']}/{event['total_steps']}] "
            f"{STAGE_LABELS[event['stage']]} {event['status']} "
            f"({_duration(event['duration_seconds'])}{detail})",
            err=True,
        )
        if event.get("reason"):
            typer.echo(f"    └ 사유: {event['reason']}", err=True)
    elif kind == "collection_source_start":
        typer.echo(
            f"  [수집 {event['index']}/{event['total']}] {event['source_id']} 요청...",
            err=True,
        )
    elif kind == "collection_source_done":
        error_text = str(event.get("error") or "")
        error = error_text.splitlines()[0] if error_text else ""
        error_detail = f" · error={error[:240]}" if error else ""
        typer.echo(
            f"  [수집 {event['index']}/{event['total']}] {event['source_id']} "
            f"{event['status']} (조회 {event['fetched']}, 신규 {event['inserted']})"
            f"{error_detail}",
            err=True,
        )
        performance = event.get("performance")
        if performance:
            typer.echo(
                f"    [수집 측정] {event['source_id']} "
                f"네트워크={performance['fetch_seconds']:.2f}초 "
                f"제목색인={performance['index_seconds']:.2f}초 "
                f"저장·판정={performance['store_seconds']:.2f}초 "
                f"후보={performance['processed']} "
                f"색인기사={performance['recent_titles']} "
                f"제목검사={performance['title_lookups']} "
                f"비교={performance['title_comparisons']} "
                f"DB재시도={performance['db_retries']}",
                err=True,
            )
    elif kind == "naver_comments_start":
        typer.echo(
            f"  NAVER 댓글 수 사전 확인 대상 {event['total']}개",
            err=True,
        )
    elif kind == "comment_candidates_start":
        typer.echo("  NAVER 댓글 후보 기사 검색 중...", err=True)
    elif kind == "comment_candidates_done":
        typer.echo(
            "  NAVER 댓글 후보 처리 완료: "
            f"조회={event['fetched']}, 기존기사 연결={event['matched_existing_articles']}, "
            f"후보기사 생성={event['articles_created']}, 참조 생성={event['refs_created']}, "
            f"중복충돌 건너뜀={event['ref_conflicts_skipped']}",
            err=True,
        )
    elif kind == "naver_comments_progress":
        should_print = (
            event["index"] == 1
            or event["index"] == event["total"]
            or event["index"] % 25 == 0
            or event["eligible"]
        )
        if should_print:
            verdict = "수집 대상" if event["eligible"] else "기준 미달"
            typer.echo(
                f"  [댓글 {event['index']}/{event['total']}] "
                f"article_id={event['article_id']} 댓글 {event['comment_count']}개 · "
                f"{verdict} · 신규 {event['inserted']}개",
                err=True,
            )
    elif kind == "naver_comments_done":
        typer.echo(
            "  NAVER 댓글 처리 완료: "
            f"확인={event['checked']}, 기준충족={event['eligible']}, "
            f"신규={event['inserted']}, 오류={event['errors']}",
            err=True,
        )
    elif kind == "comment_inbox_start":
        typer.echo("  댓글 inbox 파일 확인·적재 중...", err=True)
    elif kind == "comment_inbox_done":
        detail = f" · 사유: {event['reason']}" if event.get("reason") else ""
        typer.echo(
            f"  댓글 inbox {event['status']}: "
            f"파일={event['files']}, 신규={event['inserted']}{detail}",
            err=True,
        )
    elif kind == "comment_inbox_skipped":
        typer.echo(f"  댓글 inbox 건너뜀: {event['reason']}", err=True)
    elif kind == "analysis_queue":
        typer.echo(
            f"  분석 작업 {event['queued_count']}개를 처리합니다. "
            "첫 이슈 완료 후 예상 남은 시간을 표시합니다.",
            err=True,
        )
    elif kind == "release_selection":
        typer.echo(
            "  GPT 후보 선별: "
            f"최신 이슈 {event['latest_snapshot_topics']}개 → "
            f"댓글 {event['min_comments_per_article']}개 조건 "
            f"{event['comment_eligible_topics']}개 → "
            f"분야별 상한 {event['per_category_cap']} 적용 "
            f"{event['after_category_cap_topics']}개 → "
            f"최종 {event['selected_topics']}개 "
            f"(기존 결과 {event['reused_artifacts']}개, 처리 큐 {event['queued_jobs']}개)",
            err=True,
        )
        for category, counts in event["by_category"].items():
            if counts["comment_eligible"] or counts["selected"]:
                typer.echo(
                    f"    └ {category}: 탐지 {counts['discovered']} / "
                    f"댓글 통과 {counts['comment_eligible']} / 선택 {counts['selected']}",
                    err=True,
                )
        if event["category_cap_rejected_topics"]:
            typer.echo(
                "    └ 분야별 상한으로 "
                f"{event['category_cap_rejected_topics']}개 제외됨. 더 분석하려면 "
                ".env의 PUBLISHED_TOPICS_PER_CATEGORY를 늘리세요.",
                err=True,
            )
    elif kind == "topic_start":
        typer.echo(
            f"  [분석 {event['index']}/{event['total']}] topic_id={event['topic_id']} 시작...",
            err=True,
        )
    elif kind == "analysis_detail":
        typer.echo(f"    └ {event['message']}", err=True)
    elif kind == "topic_done":
        index, total = event.get("index"), event.get("total")
        label = f"분석 {index}/{total}" if index is not None and total is not None else "분석"
        duration = event.get("duration_seconds")
        timing = f" ({_duration(duration)})" if duration is not None else ""
        if event["status"] == "waiting_batch":
            detail = " · 저장된 분석 요청 처리 대기 · 완료 시각 미정"
        elif event.get("eta_seconds") is not None:
            detail = f" · 예상 남은 시간 {_duration(event['eta_seconds'])}"
        else:
            detail = ""
        typer.echo(
            f"  [{label}] topic_id={event['topic_id']} {event['status']}{timing}{detail}",
            err=True,
        )
        reason = event.get("reason") or event.get("message")
        if reason:
            typer.echo(f"    └ 사유: {reason}", err=True)
    elif kind == "release_done":
        typer.echo(
            "  릴리스 처리 완료: "
            f"게시={event['ready_count']}, 제외={event['excluded_count']}, "
            f"오류={event['error_count']}",
            err=True,
        )
    elif kind == "pipeline_done":
        typer.echo(f"[pipeline] 종료: {event['status']}", err=True)


def context():
    settings = Settings()
    ensure_explicit_database(settings)
    return settings, build_session_factory(settings.database_url)


def read_context():
    settings = Settings()
    ensure_explicit_database(settings)
    return settings, build_session_factory(settings.database_url, create_schema=False)


@app.command("init-db")
def init_db() -> None:
    """빈 PostgreSQL에 앱 테이블을 한 번 준비한다."""
    settings, _ = context()
    typer.echo(
        f"DB 스키마 준비 완료: {make_url(settings.database_url).render_as_string(hide_password=True)}"
    )


@app.command("upgrade-schema")
def upgrade_schema() -> None:
    """기존 데이터는 보존하고 Manager·Agent·재사용·게시 이력 테이블을 추가한다."""
    from .models import (
        AnalysisReuseRecord,
        Base,
        CategoryAgentRun,
        ManagerCycle,
        PublishedTopicHistory,
    )
    _, factory = read_context()
    Base.metadata.create_all(factory.kw["bind"], tables=[ManagerCycle.__table__, CategoryAgentRun.__table__,
        AnalysisReuseRecord.__table__, PublishedTopicHistory.__table__])
    typer.echo("Manager·Agent·재사용·게시 이력 테이블 준비 완료 (기존 테이블과 데이터 보존)")


@app.command("manager-run")
def manager_run(progress: bool = True) -> None:
    """현재 작업 구간의 7개 분야 작업과 주요 이슈 편집을 실행한다."""
    from .category_agents import run_manager_cycle
    settings, factory = context()
    result = run_manager_cycle(settings, factory, progress=_progress_printer if progress else None)
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command("manager-status")
def manager_status() -> None:
    from .category_agents import manager_dashboard
    from .worker_settings import read_worker_settings
    settings = read_worker_settings()
    ensure_explicit_database(settings)
    factory = build_session_factory(settings.database_url, create_schema=False)
    typer.echo(json.dumps(manager_dashboard(factory), ensure_ascii=False, indent=2, default=str))


@app.command("runtime-info")
def runtime_info_command() -> None:
    """실행 버전·경로·순서·간격·API 예산을 확인한다 (비밀 값 제외)."""
    from .category_agents import runtime_info
    typer.echo(json.dumps(runtime_info(Settings()), ensure_ascii=False, indent=2))


@app.command("manager-mark-stopped", hidden=True)
def manager_mark_stopped(pid: int, job: str = "manager") -> None:
    """OS launcher hook, called only after the process tree exits."""
    from .manager_runtime import sync_background_stop
    result = sync_background_stop(pid, job)
    typer.echo(json.dumps(result, ensure_ascii=False))


def _report_command(category, cycle_id, output):
    from .category_agents import operation_report
    from .runtime_logs import normalize_category
    try:
        category = normalize_category(category) if category else None
        _, factory = read_context()
        result = operation_report(factory, category=category, cycle_id=cycle_id)
        text = json.dumps(result, ensure_ascii=False, indent=2, default=str)
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(text + "\n", encoding="utf-8")
            typer.echo(f"보고서 저장: {output}")
        else:
            typer.echo(text)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command("manager-report")
def manager_report(
    cycle_id: Annotated[int | None, typer.Option(min=1, help="생략하면 최신 실행 보고서")] = None,
    output: Annotated[Path | None, typer.Option(help="UTF-8 JSON으로 저장할 경로")] = None,
) -> None:
    """Manager 자체 보고서·오류·완료 보고를 조회한다."""
    _report_command(None, cycle_id, output)


@app.command("agent-report")
def agent_report(
    category: Annotated[str, typer.Argument(help="분야 코드 또는 한글 분야명")],
    cycle_id: Annotated[int | None, typer.Option(min=1, help="생략하면 해당 분야 최신 보고서")] = None,
    output: Annotated[Path | None, typer.Option(help="UTF-8 JSON으로 저장할 경로")] = None,
) -> None:
    """지정한 Agent 자체 보고서만 조회한다."""
    _report_command(category, cycle_id, output)


def _runtime_logs_command(role: str, category: str | None, cycle_id: int | None,
                          lines: int, follow: bool) -> None:
    from .runtime_logs import runtime_log_path, show_runtime_log

    try:
        path = runtime_log_path(Settings(), role, category=category, cycle_id=cycle_id)
        typer.echo(f"로그: {path}", err=True)
        show_runtime_log(path, lines=lines, follow=follow)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    except OSError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc


@app.command("manager-logs")
def manager_logs(
    cycle_id: Annotated[int | None, typer.Option(min=1, help="Manager 회차 ID; 생략하면 누적 로그")] = None,
    lines: Annotated[int, typer.Option(min=1, max=10000, help="마지막으로 표시할 줄 수")] = 100,
    follow: Annotated[bool, typer.Option(help="새 로그를 계속 표시; Ctrl+C로 조회만 종료")] = False,
) -> None:
    """예약·수동 실행에 관계없이 Manager 자체 로그를 조회한다."""
    _runtime_logs_command("manager", None, cycle_id, lines, follow)


@app.command("agent-logs")
def agent_logs(
    category: Annotated[str, typer.Argument(help="politics, international, economy, society, culture, sports, tech_science; 한글 분야명도 가능")],
    cycle_id: Annotated[int | None, typer.Option(min=1, help="Manager 회차 ID; 생략하면 해당 분야 누적 로그")] = None,
    lines: Annotated[int, typer.Option(min=1, max=10000, help="마지막으로 표시할 줄 수")] = 100,
    follow: Annotated[bool, typer.Option(help="새 로그를 계속 표시; Ctrl+C로 조회만 종료")] = False,
) -> None:
    """지정한 분야 Agent의 단계·진행·오류·완료 로그를 조회한다."""
    _runtime_logs_command("agent", category, cycle_id, lines, follow)


@app.command("prune-source-cache")
def prune_source_cache_command() -> None:
    """만료된 수집 원문·댓글과 중복 판정 캐시를 삭제한다."""
    settings, factory = context()
    typer.echo(json.dumps(prune_source_cache(factory, settings), ensure_ascii=False, indent=2))


@app.command("db-info")
def db_info() -> None:
    """DB를 열거나 생성하지 않고 실제 설정 출처와 연결 대상을 출력한다."""
    settings = Settings()
    url = make_url(settings.database_url)
    typer.echo(
        json.dumps(
            {
                "project_root": str(PROJECT_ROOT),
                "current_working_directory": str(Path.cwd()),
                "env_file": str(PROJECT_ENV_FILE),
                "env_file_exists": PROJECT_ENV_FILE.is_file(),
                "database_backend": url.get_backend_name(),
                "database_url": url.render_as_string(hide_password=True),
                "cohort_database_url": url.render_as_string(hide_password=True),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


@app.command("bench-db")
def bench_db(
    rounds: Annotated[
        int, typer.Option(min=1, max=30, help="연결을 재사용하며 측정할 조회 횟수")
    ] = 5,
    home: Annotated[bool, typer.Option("--home", help="캐시를 거치지 않는 홈 조회도 측정")] = False,
) -> None:
    """DB의 첫 연결과 재사용 연결 응답 시간을 읽기 전용으로 측정한다."""
    settings = Settings()
    ensure_explicit_database(settings)
    factory = build_session_factory(settings.database_url, create_schema=False)

    def probe() -> float:
        started = time.perf_counter()
        with factory() as session:
            session.execute(text("SELECT 1")).scalar_one()
        return round((time.perf_counter() - started) * 1000, 2)

    first_ms = probe()
    warm_ms = [probe() for _ in range(rounds)]
    result = {
        "database_url": make_url(settings.database_url).render_as_string(hide_password=True),
        "first_query_ms": first_ms,
        "warm_query_median_ms": round(statistics.median(warm_ms), 2),
        "samples": rounds,
    }
    if home:
        started = time.perf_counter()
        load_home(factory, settings, 3, 6, ready_only=True)
        result["uncached_home_ms"] = round((time.perf_counter() - started) * 1000, 2)
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command("bench-read-api")
def bench_read_api(
    base_url: Annotated[str, typer.Option(help="API 주소, Nginx 사용 시 /api 포함")] =
    "http://127.0.0.1:8000",
    briefing_date: Annotated[str | None, typer.Option(help="선택할 브리핑 날짜 (YYYY-MM-DD)")] = None,
    users: Annotated[int, typer.Option(min=1, max=500, help="동시 가상 사용자 수")] = 20,
    rate: Annotated[float, typer.Option(min=0.1, max=1000, help="전체 요청/초 목표")] = 10.0,
    duration: Annotated[float, typer.Option(min=0.1, max=3600, help="측정 초")] = 60.0,
    timeout: Annotated[float, typer.Option(min=0.1, max=120, help="요청 제한 시간(초)")] = 10.0,
    samples_csv: Annotated[Path | None, typer.Option(help="요청별 UTC 시각·지연 CSV 저장")] = None,
    output_json: Annotated[Path | None, typer.Option(help="전체 결과 JSON 저장")] = None,
    window_seconds: Annotated[float, typer.Option(min=0.1, max=3600,
                                               help="완료 요청 집계 구간(초)")] = 10.0,
) -> None:
    """날짜별 홈·이슈·관점 API를 읽기 전용으로 부하 측정한다."""
    try:
        selected_day = date.fromisoformat(briefing_date) if briefing_date else None
    except ValueError as exc:
        raise typer.BadParameter("YYYY-MM-DD 형식의 날짜를 지정하세요.") from exc
    try:
        result = asyncio.run(measure_read_api(base_url, briefing_date=selected_day,
                                              users=users, rate=rate, duration=duration,
                                              timeout=timeout, samples_csv=samples_csv,
                                              window_seconds=window_seconds))
    except Exception as exc:
        # No credentials, response bodies or URL query strings are printed.
        typer.echo(f"읽기 API 측정 실패: {type(exc).__name__}", err=True)
        raise typer.Exit(code=2) from exc
    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if output_json is not None:
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text(rendered + "\n", encoding="utf-8")
    typer.echo(rendered)
    if result["errors"]:
        raise typer.Exit(code=1)


@app.command()
def collect() -> None:
    """활성화된 모든 source에서 새 기사를 수집한다."""
    settings, factory = context()
    runs = collect_all(settings, factory)
    for run in runs:
        typer.echo(
            f"{run.source_id}: {run.status} fetched={run.fetched_count} inserted={run.inserted_count}"
            + (f" error={run.error}" if run.error else "")
        )


@app.command()
def discover(
    method: str = "tfidf",
    top_k: int | None = typer.Option(
        None,
        help="분야별 최대 이슈 후보 수. 미지정 시 TOPICS_PER_CATEGORY 사용",
    ),
) -> None:
    """최근 기사에서 분야별 주요 이슈를 만든다."""
    settings, factory = context()
    topics = discover_topics(
        settings,
        factory,
        method=method,
        top_k=top_k or settings.topics_per_category,
    )
    typer.echo(f"created {len(topics)} topics")
    with session_scope(factory) as session:
        latest = list(
            session.scalars(
                select(Topic).order_by(desc(Topic.snapshot_at), desc(Topic.issue_score)).limit(50)
            )
        )
        for row in latest:
            typer.echo(
                f"id={row.id} [{row.category}] {row.issue_score:.3f} {row.label} ({row.article_count})"
            )


@app.command()
def status(agent: bool = False) -> None:
    """수집기 상태와 복구 제안을 출력한다."""
    settings, factory = context()
    report = health_report(factory)
    typer.echo(
        agent_advice(settings, report)
        if agent
        else json.dumps(report, ensure_ascii=False, indent=2)
    )


@app.command("source-coverage")
def source_coverage() -> None:
    """기사 원천과 플랫폼별 노출 수, 멀티 플랫폼 중복 통합 수를 출력한다."""
    _, factory = context()
    with session_scope(factory) as session:
        article_counts = dict(
            session.execute(
                select(Article.source_kind, func.count(Article.id)).group_by(Article.source_kind)
            ).all()
        )
        platform_counts = dict(
            session.execute(
                select(ArticlePlatformRef.platform, func.count(ArticlePlatformRef.id)).group_by(
                    ArticlePlatformRef.platform
                )
            ).all()
        )
        per_article = (
            select(
                ArticlePlatformRef.article_id,
                func.count(func.distinct(ArticlePlatformRef.platform)).label("platform_count"),
            )
            .group_by(ArticlePlatformRef.article_id)
            .subquery()
        )
        multi_platform_articles = int(
            session.scalar(
                select(func.count())
                .select_from(per_article)
                .where(per_article.c.platform_count > 1)
            )
            or 0
        )
    typer.echo(
        json.dumps(
            {
                "article_source_counts": article_counts,
                "platform_exposure_counts": platform_counts,
                "multi_platform_articles": multi_platform_articles,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


@app.command()
def schedule(run_now: bool = False, progress: bool = True) -> None:
    """설정한 주기(기본 3시간)마다 Manager 수집·분석·게시를 예약한다."""
    settings, _ = context()
    progress_callback = _progress_printer if progress else None
    started_at = datetime.now(ZoneInfo(settings.feed_timezone))
    if run_now:
        _progress_printer({"event": "schedule_run_now", "at": started_at})
    run_scheduler(
        settings,
        progress=progress_callback,
        status=_progress_printer,
        run_now_at=started_at if run_now else None,
    )


@app.command("analyze-topic")
def analyze_topic(topic_id: int, force: bool = False, no_verify: bool = False) -> None:
    """수집·군집화된 Topic의 기사들을 GPT API로 분석한다."""
    settings, factory = context()
    if not settings.openai_api_key:
        raise typer.BadParameter(".env에 OPENAI_API_KEY를 설정하세요.")
    workflow = ArticleAnalysisWorkflow(
        settings, factory, OpenAIResponsesGPT(settings.openai_api_key, settings=settings)
    )
    bundle = workflow.analyze_topic(topic_id, force=force, verify=not no_verify)
    typer.echo(bundle.model_dump_json(indent=2))


@app.command("show-analysis")
def show_analysis(topic_id: int) -> None:
    """저장된 최신 Topic 분석 결과를 출력한다."""
    _, factory = context()
    with session_scope(factory) as session:
        record = session.scalar(
            select(TopicAnalysisRecord)
            .where(TopicAnalysisRecord.topic_id == topic_id)
            .order_by(desc(TopicAnalysisRecord.created_at))
        )
    if record is None:
        raise typer.BadParameter(f"topic_id={topic_id}의 분석 결과가 없습니다.")
    typer.echo(json.dumps(json.loads(record.result_json), ensure_ascii=False, indent=2))


@app.command("analyze-opinions")
def analyze_opinions(topic_id: int, force: bool = False) -> None:
    """기사 프레임·댓글 입장·키워드 임팩트를 통합 분석한다."""
    settings, factory = context()
    if not settings.openai_api_key:
        raise typer.BadParameter(".env에 OPENAI_API_KEY를 설정하세요.")
    workflow = OpinionAnalysisWorkflow(
        settings, factory, OpenAIResponsesGPT(settings.openai_api_key, settings=settings)
    )
    bundle = workflow.analyze_topic(topic_id, force=force)
    typer.echo(bundle.model_dump_json(indent=2))


@app.command("show-opinions")
def show_opinions(topic_id: int) -> None:
    """저장된 최신 기사·댓글 관점 분석 결과를 출력한다."""
    _, factory = context()
    with session_scope(factory) as session:
        record = session.scalar(
            select(TopicOpinionRecord)
            .where(TopicOpinionRecord.topic_id == topic_id)
            .order_by(desc(TopicOpinionRecord.created_at))
        )
    if record is None:
        raise typer.BadParameter(f"topic_id={topic_id}의 관점 분석 결과가 없습니다.")
    typer.echo(json.dumps(json.loads(record.result_json), ensure_ascii=False, indent=2))


@app.command("rewrite-briefings")
def rewrite_briefings(
    briefing_date: Annotated[str, typer.Option("--date", help="게시일 YYYY-MM-DD (한국 시간)")],
    force: bool = False,
) -> None:
    """저장된 게시 분석으로 짧은 제목·서술형 브리핑을 작성한다. 이슈별 GPT 호출이 발생한다."""
    try:
        day = date.fromisoformat(briefing_date)
    except ValueError as exc:
        raise typer.BadParameter("--date는 YYYY-MM-DD 형식이어야 합니다.") from exc
    settings, factory = context()
    if not settings.openai_api_key:
        raise typer.BadParameter(".env에 OPENAI_API_KEY를 설정하세요.")
    result = rewrite_published_briefings(
        factory, settings, OpenAIResponsesGPT(settings.openai_api_key, settings=settings), day,
        force=force, progress=typer.echo,
    )
    if result["rewritten"] or result["overviews"]["generated"]:
        refresh_feed_cache(factory, settings)
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
    if result["failed"] or result["overviews"]["failed"]:
        raise typer.Exit(code=1)


@app.command("inspect-article-framing")
def inspect_article_framing(
    framing_date: Annotated[str, typer.Option("--date", help="게시일 YYYY-MM-DD")],
    limit: Annotated[int, typer.Option(min=1, max=100)] = 20,
) -> None:
    """빈 기사 비교란의 저장된 근거 범위를 짧게 조회한다. GPT 호출 없음."""
    from .framing_repair import published_framing_rows
    try:
        day = date.fromisoformat(framing_date)
    except ValueError as exc:
        raise typer.BadParameter("--date는 YYYY-MM-DD 형식이어야 합니다.") from exc
    settings, factory = read_context()
    rows = published_framing_rows(factory, settings, day, limit=limit)
    typer.echo("Topic  진보 보수  본문 요약 제목  이슈")
    for row in rows:
        counts = row["coverage"]
        if not counts:
            counts = row["current_input_coverage"]
            coverage = f'미기록 (현재 {counts.get("body", 0)}/{counts.get("summary", 0)}/{counts.get("title", 0)})'
        else:
            coverage = f'{counts.get("body", 0):>2} {counts.get("summary", 0):>2} {counts.get("title", 0):>2}'
        typer.echo(f'{row["topic_id"]:>5}  {row["progressive"]:>2} {row["conservative"]:>2}  {coverage}  {row["title"][:45]}')
    typer.echo(f"표시={len(rows)} (양쪽 중 하나 이상 빈 이슈 · 최대 {limit}개)")


@app.command("repair-article-framing")
def repair_article_framing(
    framing_date: Annotated[str, typer.Option("--date", help="게시일 YYYY-MM-DD")],
    topic_id: Annotated[list[int] | None, typer.Option("--topic-id", help="지정 이슈만 보완 (여러 번 지정 가능)")] = None,
    limit: Annotated[int, typer.Option(min=1, max=100)] = 5,
    force: Annotated[bool, typer.Option(help="새 프롬프트로 보완한 이슈도 다시 기사 관점 분석")] = False,
) -> None:
    """게시된 빈 기사 비교란을 보완한다. 댓글은 기존 캐시를 사용하며 GPT 호출 발생."""
    from .framing_repair import repair_published_framing
    try:
        day = date.fromisoformat(framing_date)
    except ValueError as exc:
        raise typer.BadParameter("--date는 YYYY-MM-DD 형식이어야 합니다.") from exc
    settings, factory = context()
    if not settings.openai_api_key:
        raise typer.BadParameter(".env에 OPENAI_API_KEY를 설정하세요.")
    try:
        result = repair_published_framing(factory, settings,
            OpenAIResponsesGPT(settings.openai_api_key, settings=settings), day,
            topic_ids=topic_id, limit=limit, force=force, progress=typer.echo)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
    if result["failed"]:
        raise typer.Exit(code=1)


@app.command("inspect-topic")
def inspect_topic(topic_id: int) -> None:
    """GPT 호출 없이 게시 작업 상태와 저장된 양측 주장을 함께 확인한다."""
    _, factory = context()
    with session_scope(factory) as session:
        topic = session.get(Topic, topic_id)
        if topic is None:
            raise typer.BadParameter(f"topic_id={topic_id}를 찾을 수 없습니다.")
        job = session.scalar(
            select(AnalysisJob)
            .where(AnalysisJob.topic_id == topic_id)
            .order_by(desc(AnalysisJob.id))
        )
        opinion = session.scalar(
            select(TopicOpinionRecord)
            .where(TopicOpinionRecord.topic_id == topic_id)
            .order_by(desc(TopicOpinionRecord.created_at), desc(TopicOpinionRecord.id))
        )
        neutral = session.scalar(
            select(TopicAnalysisRecord)
            .where(TopicAnalysisRecord.topic_id == topic_id)
            .order_by(desc(TopicAnalysisRecord.created_at), desc(TopicAnalysisRecord.id))
        )
        published = bool(
            session.scalar(
                select(TopicPublication.id)
                .join(FeedRelease, FeedRelease.id == TopicPublication.release_id)
                .where(
                    TopicPublication.topic_id == topic_id,
                    FeedRelease.status == "ready",
                )
            )
        )
        bundle_data = json.loads(opinion.result_json) if opinion else None
        framing = bundle_data.get("framing", {}) if bundle_data else None
        neutral_result = json.loads(neutral.result_json) if neutral else None
        result = {
            "topic_id": topic_id,
            "label": topic.label,
            "category": topic.category,
            "published": published,
            "latest_job": (
                {
                    "release_id": job.release_id,
                    "status": job.status,
                    "attempts": job.attempts,
                    "started_at": job.started_at.isoformat() if job.started_at else None,
                    "worker_id": job.worker_id,
                    "reason": job.error,
                    "finished_at": job.finished_at.isoformat() if job.finished_at else None,
                }
                if job else None
            ),
            "neutral_brief": (
                neutral_result.get("brief", {}).get("statement") if neutral_result else None
            ),
            "opinion": (
                {
                    "record_id": opinion.id,
                    "status": opinion.status,
                    "issue_axes": framing.get("issue_axes", []),
                    "progressive_claims": framing.get("progressive_claims", []),
                    "conservative_claims": framing.get("conservative_claims", []),
                    "unmapped_claims": framing.get("unmapped_claims", []),
                    "article_input_coverage": bundle_data.get("article_input_coverage", []),
                    "limitations": framing.get("limitations", []),
                    "missing_perspectives": [
                        side
                        for side, key in (
                            ("progressive", "progressive_claims"),
                            ("conservative", "conservative_claims"),
                        )
                        if not framing.get(key)
                    ],
                    "orientation_counts": bundle_data.get("orientation_counts", {}),
                    "comment_analysis_count": bundle_data.get("comment_analysis_count", 0),
                }
                if opinion else None
            ),
        }
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command("list-feeds")
def list_feeds(
    limit: Annotated[int, typer.Option(min=1, max=100)] = 20,
    briefing_date: str | None = None,
) -> None:
    """최근 릴리스 ID와 최종 상태를 조회한다. 날짜는 한국 시간 등 피드 시간대 기준이다."""
    settings, factory = read_context()
    query = select(FeedRelease)
    if briefing_date is not None:
        try:
            selected = date.fromisoformat(briefing_date)
        except ValueError as exc:
            raise typer.BadParameter("YYYY-MM-DD 형식으로 입력하세요.") from exc
        noon = datetime.combine(selected, day_time(hour=12), tzinfo=ZoneInfo(settings.feed_timezone))
        day_start, day_end, _ = feed_day_bounds(settings.feed_timezone, noon)
        query = query.where(
            or_(
                (FeedRelease.created_at >= day_start) & (FeedRelease.created_at < day_end),
                (FeedRelease.published_at >= day_start) & (FeedRelease.published_at < day_end),
            )
        )
    with factory() as session:
        releases = list(session.scalars(query.order_by(desc(FeedRelease.id)).limit(limit)))
        ids = [release.id for release in releases]
        publications = dict(
            session.execute(
                select(TopicPublication.release_id, func.count(TopicPublication.id))
                .where(TopicPublication.release_id.in_(ids))
                .group_by(TopicPublication.release_id)
            ).all()
        ) if ids else {}
        jobs: dict[int, dict[str, int]] = {}
        if ids:
            for release_id, status, count in session.execute(
                select(AnalysisJob.release_id, AnalysisJob.status, func.count(AnalysisJob.id))
                .where(AnalysisJob.release_id.in_(ids))
                .group_by(AnalysisJob.release_id, AnalysisJob.status)
            ):
                jobs.setdefault(release_id, {})[status] = count

    zone = ZoneInfo(settings.feed_timezone)

    def local(value: datetime | None) -> str | None:
        if value is None:
            return None
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(zone).isoformat()

    typer.echo(json.dumps([
        {
            "release_id": release.id,
            "created_at": local(release.created_at),
            "published_at": local(release.published_at),
            "status": release.status,
            "publication_count": publications.get(release.id, 0),
            "job_status_counts": jobs.get(release.id, {}),
        }
        for release in releases
    ], ensure_ascii=False, indent=2))


@app.command("inspect-feed")
def inspect_feed(release_id: int, brief: bool = False,
                 check_inputs: Annotated[bool, typer.Option(help="미완료 작업의 현재 입력·설정 일치 여부를 읽기 전용으로 검사")] = False) -> None:
    """릴리스의 공개 여부와 각 작업의 완료 상태·사유를 조회한다."""
    settings, factory = read_context()
    with session_scope(factory) as session:
        release = session.get(FeedRelease, release_id)
        if release is None:
            raise typer.BadParameter(f"release_id={release_id}를 찾을 수 없습니다.")
        jobs = list(
            session.execute(
                select(AnalysisJob, Topic.label)
                .join(Topic, Topic.id == AnalysisJob.topic_id)
                .where(AnalysisJob.release_id == release_id)
                .order_by(AnalysisJob.id)
            )
        )
        published_topic_ids = list(
            session.scalars(
                select(TopicPublication.topic_id)
                .where(TopicPublication.release_id == release_id)
                .order_by(TopicPublication.id)
            )
        )
        result = {
            "release_id": release.id,
            "status": release.status,
            "expected_count": release.expected_count,
            "ready_count": release.ready_count,
            "published_at": release.published_at.isoformat() if release.published_at else None,
            "published_topic_ids": published_topic_ids,
            "publication_count": len(published_topic_ids),
            "jobs": [
                {
                    "topic_id": job.topic_id,
                    "label": label,
                    "status": job.status,
                    "attempts": job.attempts,
                    "reason": job.error,
                }
                for job, label in jobs
            ],
        }
        if check_inputs:
            from .publishing import input_change_fields, topic_input_state
            for (job, _label), row in zip(jobs, result["jobs"], strict=True):
                if job.status == "ready":
                    continue
                try:
                    current = topic_input_state(session, settings, job.topic_id)
                    fields = input_change_fields(job, current)
                    row["input_check"] = {"status": "changed" if fields else "current",
                                          "changed_fields": fields}
                    from .frozen_inputs import load
                    try:
                        frozen = load(settings, job.input_hash)
                        row["input_check"]["frozen"] = "available" if frozen is not None else "missing"
                    except ValueError as exc:
                        row["input_check"]["frozen"] = str(exc)
                except Exception as exc:  # noqa: BLE001 - retain other jobs' read-only checks
                    row["input_check"] = {"status": "unavailable", "error_type": type(exc).__name__}
    if brief:
        typer.echo(f"release_id={release_id} status={result['status']} "
                   f"ready={result['ready_count']} jobs={len(result['jobs'])}")
        for job in result["jobs"]:
            if job["status"] == "ready":
                continue
            reason = " ".join((job["reason"] or "").split())[:140]
            check = job.get("input_check", {})
            suffix = (f" input={check['status']}" +
                      ("(" + ",".join(check.get("changed_fields", [])) + ")" if check.get("changed_fields") else "")) if check else ""
            if check.get('frozen'):
                suffix += " frozen=" + check['frozen']
            typer.echo(f"  topic_id={job['topic_id']} status={job['status']} {reason}{suffix}")
        if any(job["status"] == "failed" and job.get("input_check", {}).get("status") == "changed"
               for job in result["jobs"]):
            typer.echo(f"  입력 변경 failed 작업: retry-feed {release_id} --refresh-inputs (READY 보존)")
        return
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command("import-comments")
def import_comments_command(article_id: int, path: Path) -> None:
    """허용된 API/내보내기에서 받은 JSON 또는 JSONL 댓글을 적재한다."""
    settings, factory = context()
    if not path.exists():
        raise typer.BadParameter(f"파일을 찾을 수 없습니다: {path}")
    items = load_comment_items(path)
    result = import_comments(factory, article_id, items, settings=settings)
    typer.echo(result.model_dump_json(indent=2))


@app.command("import-comment-inbox")
def import_comment_inbox_command(path: Path | None = None) -> None:
    """article-<기사ID>.json/jsonl 댓글 파일을 일괄 적재한다."""
    settings, factory = context()
    result = import_comment_inbox(factory, path or settings.comment_inbox_dir, settings=settings)
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command("collect-naver-comments")
def collect_naver_comments_command(
    force: bool = typer.Option(False, help="TTL과 이전 확인 상태를 무시하고 다시 확인"),
    progress: bool = typer.Option(True, help="기사별 댓글 확인 진행 상황 출력"),
) -> None:
    """댓글 후보를 찾고 기준 충족 NAVER 기사의 댓글을 적재한다."""
    settings, factory = context()
    candidates = collect_naver_comment_candidates(
        factory,
        settings,
        progress=_progress_printer if progress else None,
    )
    comments = sync_naver_comments(
        factory,
        settings,
        force=force,
        progress=_progress_printer if progress else None,
    )
    result = {"candidates": candidates, "comments": comments}
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command("collect-comment-candidates")
def collect_comment_candidates_command(
    progress: bool = typer.Option(True, help="후보 수집 진행 상황 출력"),
) -> None:
    """댓글 랭킹에서 NAVER 기사 ID를 찾아 기존 기사와 연결한다."""
    settings, factory = context()
    result = collect_naver_comment_candidates(
        factory,
        settings,
        progress=_progress_printer if progress else None,
    )
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command("set-publisher")
def set_publisher(
    publisher: str,
    orientation: str,
    confidence: float = 0.5,
    basis: str = "",
    reference_url: str | None = None,
) -> None:
    """언론사 성향 사전정보를 등록한다. 개별 기사 판정을 강제하지 않는다."""
    if orientation not in {"progressive", "conservative", "neutral", "mixed", "unclear"}:
        raise typer.BadParameter("orientation 값이 올바르지 않습니다.")
    if not 0 <= confidence <= 1:
        raise typer.BadParameter("confidence는 0~1이어야 합니다.")
    _, factory = context()
    with session_scope(factory) as session:
        profile = session.scalar(
            select(PublisherProfile).where(PublisherProfile.publisher == publisher)
        ) or PublisherProfile(publisher=publisher)
        profile.orientation = orientation
        profile.confidence = confidence
        profile.basis = basis
        profile.reference_url = reference_url
        session.add(profile)
    typer.echo(f"saved publisher={publisher} orientation={orientation} confidence={confidence:.2f}")


@app.command("show-home")
def show_home(
    top_limit: int = 3,
    category_limit: int = 5,
    briefing_date: str | None = None,
) -> None:
    """선택 날짜의 시간대별 주요 이슈와 날짜 전체 분야 목록을 출력한다."""
    settings, factory = read_context()
    selected_date = None
    if briefing_date is not None:
        try:
            selected_date = date.fromisoformat(briefing_date)
        except ValueError as exc:
            raise typer.BadParameter("YYYY-MM-DD 형식으로 입력하세요.") from exc
    with session_scope(factory) as session:
        payload = home_payload(
            session, settings, top_limit=top_limit, category_limit=category_limit, briefing_date=selected_date
        )
    typer.echo(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


@app.command("repair-publishers")
def repair_publishers() -> None:
    """기존 NAVER placeholder 언론사명을 원문 URL 도메인 기준으로 보정한다."""
    _, factory = context()
    updated = 0
    with session_scope(factory) as session:
        rows = list(
            session.scalars(
                select(Article).where(Article.publisher == "NAVER Search / original publisher")
            )
        )
        for article in rows:
            article.publisher = infer_publisher(article.url)
            updated += 1
    typer.echo(f"updated={updated}; 변경 후 discover를 다시 실행하세요.")


@app.command("prepare-feed")
def prepare_feed(
    force: bool = False,
    limit: int | None = None,
    progress: bool = True,
) -> None:
    """최신 snapshot을 작업 큐로 분석하고 완성된 릴리스를 원자적으로 게시한다."""
    callback = _progress_printer if progress else None
    with stage_progress(callback, "설정·DB 연결"):
        settings, factory = context()
    if not settings.openai_api_key:
        raise typer.BadParameter(".env에 OPENAI_API_KEY를 설정하세요.")
    try:
        result = prepare_latest_release(
            factory,
            settings,
            force=force,
            limit=limit,
            progress=callback,
        )
    except NoPublishableTopics as exc:
        with stage_progress(callback, "분석 후 연구 family 동기화"):
            reconcile_research_families(factory, settings)
        typer.echo(json.dumps(
            {"status": "skipped", "reason": str(exc), "selection": exc.selection},
            ensure_ascii=False, indent=2,
        ))
        return
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    with stage_progress(callback, "분석 후 연구 family 동기화"):
        reconcile_research_families(factory, settings)
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
    if result["errors"]:
        raise typer.Exit(code=1)


@app.command("work-feed")
def work_feed(
    release_id: int,
    worker_id: str | None = None,
    progress: bool = True,
) -> None:
    """큐에 등록된 분석 작업을 안전하게 선점해 처리한다."""
    settings, factory = context()
    result = run_release_jobs(
        factory,
        settings,
        release_id,
        worker_id=worker_id,
        progress=_progress_printer if progress else None,
    )
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
    if result["errors"]:
        raise typer.Exit(code=1)


@app.command("retry-feed")
def retry_feed(release_id: int, progress: bool = True,
               refresh_inputs: Annotated[bool, typer.Option(help="failed 작업만 현재 기사·댓글·프롬프트로 재검증·등록")] = False) -> None:
    """미완료 릴리스의 failed 작업만 재시도하고 준비된 분석은 재사용한다."""
    settings, factory = context()
    try:
        result = retry_failed_release_jobs(
            factory, settings, release_id, progress=_progress_printer if progress else None,
            refresh_inputs=refresh_inputs,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
    if result["errors"]:
        raise typer.Exit(code=1)


@app.command("prompt-audit")
def prompt_audit() -> None:
    """검토한 템플릿 버전과 해시를 조회한다. API 호출·정책 승인 판정은 하지 않는다."""
    from .prompt_review import audit_prompts

    typer.echo(json.dumps(audit_prompts(), ensure_ascii=False, indent=2))


@app.command("retry-credit-failures")
def retry_credit_failures(
    execute: Annotated[bool, typer.Option(help="지정한 릴리스의 재분석 실행 (기본은 조회만)")] = False,
    from_release: Annotated[int, typer.Option(min=1)] = 1,
    to_release: Annotated[int | None, typer.Option(min=1)] = None,
    limit_releases: Annotated[int, typer.Option(min=1, max=100)] = 1,
    progress: bool = True,
) -> None:
    """크레딧 실패 릴리스를 조회하고 선택한 범위만 순차 재시도한다."""
    from .credit_recovery import credit_failure_releases
    if to_release is not None and to_release < from_release:
        raise typer.BadParameter("to-release는 from-release 이상이어야 합니다.")
    settings, factory = read_context()
    rows = credit_failure_releases(factory, from_release=from_release, to_release=to_release)
    eligible = [row for row in rows if row["status"] in {"building", "ready"}
                and not row["other_failed_jobs"] and not row["job_status_counts"].get("running")]
    selected = eligible[:limit_releases]
    typer.echo(json.dumps({"mode": "execute" if execute else "preview", "releases": rows,
        "credit_failed_jobs": sum(row["credit_failed_jobs"] for row in rows),
        "selected_release_ids": [row["release_id"] for row in selected]},
        ensure_ascii=False, indent=2, default=str))
    if not execute:
        return
    # Create additive cache/history tables before the worker uses them.
    settings, factory = context()
    # A live Manager owns this same lock. Do not compete with its Agent workers.
    from .db import advisory_lock
    with advisory_lock(factory, "progcons-category-manager") as acquired:
        if not acquired:
            raise typer.BadParameter("Manager 실행 중입니다. 종료 후 재시도하세요.")
        if selected:
            from .credit_pause import clear_pause
            clear_pause(settings)
        for row in selected:
            try:
                result = retry_failed_release_jobs(factory, settings, row["release_id"],
                    progress=_progress_printer if progress else None)
            except ValueError as exc:
                raise typer.BadParameter(str(exc)) from exc
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2, default=str))
            if result["errors"]:
                raise typer.Exit(code=1)


@app.command("usage-report")
def usage_report(
    log_dir: Annotated[Path | None, typer.Option(help="api_usage JSONL 폴더")] = None,
    from_date: Annotated[str | None, typer.Option(help="KST 시작일 YYYY-MM-DD")] = None,
    to_date: Annotated[str | None, typer.Option(help="KST 종료일 미포함 YYYY-MM-DD")] = None,
) -> None:
    from datetime import datetime, timedelta, timezone

    from .usage_audit import summarize_usage
    settings = Settings()
    root = log_dir or (settings.manager_agent_log_dir / "api_usage")
    from .config import PROJECT_ROOT
    if not root.is_absolute():
        root = PROJECT_ROOT / root
    def stamp(value):
        return datetime.strptime(value, "%Y-%m-%d").replace(
            tzinfo=timezone(timedelta(hours=9))) if value else None
    try:
        since, until = stamp(from_date), stamp(to_date)
    except ValueError as exc:
        raise typer.BadParameter("날짜는 YYYY-MM-DD 형식이어야 합니다.") from exc
    if since and until and until <= since:
        raise typer.BadParameter("종료일은 시작일 이후여야 합니다.")
    typer.echo(json.dumps(summarize_usage(root, since=since, until=until), ensure_ascii=False, indent=2))


@app.command("repair-publication-history")
def repair_history(
    day_text: Annotated[str, typer.Option("--date", help="과거 게시 날짜 YYYY-MM-DD")],
    execute: Annotated[bool, typer.Option(help="조회한 게시 증명 복구 (LLM 호출 없음)")] = False,
) -> None:
    from datetime import date

    from .publication_history import repair_publication_history
    try:
        day = date.fromisoformat(day_text)
    except ValueError as exc:
        raise typer.BadParameter("날짜는 YYYY-MM-DD 형식이어야 합니다.") from exc
    settings, factory = context()
    result = repair_publication_history(factory, settings, day, apply=execute)
    if execute:
        from .feed_cache import refresh_feed_cache
        refresh_feed_cache(factory, settings)
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command("diagnose-page")
def diagnose_page(
    briefing_date: Annotated[str, typer.Option("--date", help="조회 날짜 YYYY-MM-DD")],
    slot: Annotated[str, typer.Option(help="dawn, morning, afternoon, evening")] = "evening",
    topic_id: Annotated[int | None, typer.Option(min=1)] = None,
    limit: Annotated[int, typer.Option(min=1, max=20)] = 5,
) -> None:
    """날짜 피드·상세 조회의 오류 유형과 시간을 확인한다. LLM 호출 없음."""
    from .read_diagnostics import diagnose_reader
    try:
        day = date.fromisoformat(briefing_date)
    except ValueError as exc:
        raise typer.BadParameter("날짜는 YYYY-MM-DD 형식이어야 합니다.") from exc
    if slot not in {"dawn", "morning", "afternoon", "evening"}:
        raise typer.BadParameter("slot은 dawn, morning, afternoon, evening 중 하나여야 합니다.")
    settings, factory = read_context()
    result = diagnose_reader(factory, settings, day, slot=slot, topic_id=topic_id, limit=limit)
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
    if any(row["status"] == "error" for row in result["stages"]):
        raise typer.Exit(code=1)


@app.command("resume-feed")
def resume_feed(release_id: int, progress: bool = True) -> None:
    """중단되어 제한 시간이 지난 running 작업만 원래 릴리스에서 재개한다."""
    settings, factory = context()
    try:
        result = resume_stalled_release_jobs(
            factory, settings, release_id, progress=_progress_printer if progress else None
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
    if result["errors"]:
        raise typer.Exit(code=1)


@app.command("backfill-publications")
def backfill_publications_command() -> None:
    """기존 완료 분석을 불변 아티팩트와 공개 릴리스로 등록한다."""
    settings, factory = context()
    result = backfill_publications(factory, settings)
    if result["releases"] or result["artifacts"]:
        refresh_feed_cache(factory, settings)
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command("migrate-postgres")
def migrate_postgres(
    source_url: str | None = None,
    target_url: str | None = None,
) -> None:
    """SQLite 기사·분석·게시 데이터를 PostgreSQL로 검증하며 이전한다."""
    settings = Settings()
    source = source_url or settings.migration_source_url
    target = target_url or settings.postgres_database_url
    if not target:
        raise typer.BadParameter("POSTGRES_DATABASE_URL 또는 --target-url이 필요합니다.")
    result = migrate_database(source, target, settings)
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command("backup-postgres")
def backup_postgres_command(
    output_dir: Annotated[
        Path | None,
        typer.Option(
            "--output-dir", "-o", help="Windows D:/..., 외장 드라이브 또는 Ubuntu 절대 경로"
        ),
    ] = None,
    retention_days: Annotated[
        int | None,
        typer.Option(
            min=0,
            max=3_650,
            help="이 일수보다 오래된 progcons-*.dump 삭제. 0이면 자동 삭제 안 함",
        ),
    ] = None,
    compose_file: Annotated[Path | None, typer.Option(help="로컬 Docker Compose 파일")] = None,
    service: Annotated[str, typer.Option(help="PostgreSQL Compose service 이름")] = "db",
    backend: Annotated[
        str, typer.Option(help="DB 실행 방식: docker 또는 local (Windows 직접 설치)")
    ] = "docker",
    pg_bin_dir: Annotated[
        Path | None, typer.Option(help="local 방식의 PostgreSQL bin 폴더 (PATH에 없을 때)")
    ] = None,
    database_user: Annotated[str, typer.Option(help="PostgreSQL 사용자")] = "progcons",
    database_name: Annotated[str, typer.Option(help="PostgreSQL 데이터베이스")] = "progcons",
) -> None:
    """Docker 또는 직접 설치한 PostgreSQL을 호스트 경로에 백업한다."""
    settings = Settings()
    if backend not in {"docker", "local"}:
        raise typer.BadParameter("--backend는 docker 또는 local이어야 합니다.")
    try:
        result = backup_postgres(
            output_dir or settings.local_postgres_backup_dir,
            compose_file=compose_file or settings.local_postgres_compose_file,
            service=service,
            backend=backend,
            database_url=settings.database_url if backend == "local" else None,
            pg_bin_dir=pg_bin_dir,
            database_user=database_user,
            database_name=database_name,
            retention_days=(
                retention_days
                if retention_days is not None
                else settings.local_postgres_backup_retention_days
            ),
        )
    except PostgresBackupError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command("restore-postgres")
def restore_postgres_command(
    backup_file: Annotated[Path, typer.Argument(help="복원할 .dump 파일")],
    safety_backup_dir: Annotated[
        Path | None,
        typer.Option(help="복원 직전 현재 DB를 저장할 경로. 미지정 시 복원 파일과 같은 폴더"),
    ] = None,
    compose_file: Annotated[Path | None, typer.Option(help="로컬 Docker Compose 파일")] = None,
    service: Annotated[str, typer.Option(help="PostgreSQL Compose service 이름")] = "db",
    backend: Annotated[
        str, typer.Option(help="DB 실행 방식: docker 또는 local (Windows 직접 설치)")
    ] = "docker",
    pg_bin_dir: Annotated[
        Path | None, typer.Option(help="local 방식의 PostgreSQL bin 폴더 (PATH에 없을 때)")
    ] = None,
    database_user: Annotated[str, typer.Option(help="PostgreSQL 사용자")] = "progcons",
    database_name: Annotated[str, typer.Option(help="PostgreSQL 데이터베이스")] = "progcons",
    yes: Annotated[bool, typer.Option("--yes", help="대화형 확인 없이 복원")] = False,
) -> None:
    """백업을 검증하고 현재 DB 안전 백업 후 단일 트랜잭션으로 복원한다."""
    settings = Settings()
    if backend not in {"docker", "local"}:
        raise typer.BadParameter("--backend는 docker 또는 local이어야 합니다.")
    if backend == "local" and make_url(settings.database_url).drivername.startswith("sqlite"):
        raise typer.BadParameter(
            "--backend local 사용 전 .env의 DATABASE_URL을 PostgreSQL로 설정하세요."
        )
    if not yes:
        typer.echo("주의: scheduler와 Streamlit/FastAPI 쓰기 작업을 먼저 중지하세요.", err=True)
        typer.confirm(
            f"현재 PostgreSQL을 {backup_file}의 내용으로 복원할까요?",
            abort=True,
        )
    try:
        result = restore_postgres(
            backup_file,
            compose_file=compose_file or settings.local_postgres_compose_file,
            service=service,
            backend=backend,
            database_url=settings.database_url if backend == "local" else None,
            pg_bin_dir=pg_bin_dir,
            database_user=database_user,
            database_name=database_name,
            safety_backup_dir=safety_backup_dir,
        )
    except PostgresBackupError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if settings.redis_url:
        if restore_target_matches_settings(settings, backend, database_name):
            factory = build_session_factory(settings.database_url, create_schema=False)
            result["cache"] = refresh_feed_cache(factory, settings)
        else:
            result["cache"] = {
                "status": "skipped",
                "reason": "DATABASE_URL과 복원 대상이 다릅니다. URL을 확인한 뒤 warm-feed-cache를 실행하세요.",
            }
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command("warm-feed-cache")
def warm_feed_cache_command() -> None:
    """수동/외부 DB 복원 후 이전 홈 캐시를 무효화하고 새 피드를 준비한다."""
    settings = Settings()
    ensure_explicit_database(settings)
    factory = build_session_factory(settings.database_url, create_schema=False)
    typer.echo(json.dumps(refresh_feed_cache(factory, settings), ensure_ascii=False))


@app.command("register-research")
def register_research(limit: int | None = None) -> None:
    """최신 snapshot의 모든 Topic을 공개 여부와 무관하게 연구 코호트에 등록한다."""
    settings, factory = context()
    result = register_latest_topics(factory, settings, limit=limit)
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command("analyze-research")
def analyze_research(
    limit: int | None = typer.Option(
        None,
        help="이번 실행에서 분석할 연구 Topic 수. 미지정 시 RESEARCH_TOPICS_PER_RUN 사용",
    ),
    force: bool = False,
    progress: bool = True,
) -> None:
    """독립 family의 대표 Topic만 분석하고 지표를 저장한다."""
    settings, factory = context()
    if not settings.openai_api_key:
        raise typer.BadParameter(".env에 OPENAI_API_KEY를 설정하세요.")
    result = run_research_worker(
        settings,
        factory,
        limit=limit,
        force=force,
        progress=_progress_printer if progress else None,
    )
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
    if result.get("failed"):
        raise typer.Exit(code=1)


@app.command("reconcile-research")
def reconcile_research() -> None:
    """기존 코호트를 LLM 호출 없이 독립 Topic family로 다시 묶는다."""
    settings, factory = context()
    result = reconcile_research_families(factory, settings)
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command("research-family-audit")
def research_family_audit_command(
    limit: int | None = typer.Option(None, help="출력할 family 수. 미지정 시 전체"),
) -> None:
    """family별 대표 Topic·구성원과 경계선 중복 후보를 출력한다."""
    settings, factory = context()
    result = research_family_audit(factory, settings, limit=limit)
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command("compute-research-metric")
def compute_research_metric(topic_id: int) -> None:
    """저장된 댓글별 판정으로 한 Topic의 Division/Severity를 재계산한다."""
    settings, factory = context()
    prepared = ResearchJudgementWorkflow(settings, factory, gpt=None).prepare(topic_id)
    try:
        metric = compute_topic_metric(
            factory,
            settings,
            topic_id,
            comment_ids={comment.id for comment in prepared.comments},
            context_hash=prepared.context_hash,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(
        json.dumps(
            {
                "topic_id": metric.topic_id,
                "status": metric.status,
                "n_total": metric.n_total,
                "n_relevant": metric.n_relevant,
                "n_progressive": metric.n_progressive,
                "n_conservative": metric.n_conservative,
                "n_neutral": metric.n_neutral,
                "division_score": metric.division_score,
                "division_ci": [metric.division_ci_low, metric.division_ci_high],
                "severity_score": metric.severity_score,
                "combined_severity_score": json.loads(metric.components_json).get("combined_severity_score"),
                "severity_ci": [metric.severity_ci_low, metric.severity_ci_high],
                "division_severity_ratio": division_severity_ratio(metric),
                "division_severity_band": division_severity_band(division_severity_ratio(metric)),
                "division_severity_interpretation": division_severity_interpretation(
                    division_severity_ratio(metric)
                ),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


@app.command("repair-research-metrics")
def repair_research_metrics_command() -> None:
    """기존 one_sided/NULL 지표를 저장된 댓글 판정으로 일괄 보정한다 (LLM 미호출)."""
    settings, factory = context()
    reconcile_research_families(factory, settings)
    result = repair_missing_research_metrics(factory, settings)
    if result["repaired_topic_ids"]:
        reconcile_research_families(factory, settings)
    typer.echo(json.dumps(result, ensure_ascii=True, indent=2))


@app.command("research-status")
def research_status() -> None:
    """두 원점수가 있는 독립 family 200개 목표와 분열·표현위험 지표를 출력한다."""
    settings, factory = context()
    typer.echo(json.dumps(research_summary(factory, settings), ensure_ascii=False, indent=2))


@app.command("research-report")
def research_report_command(
    limit: int | None = typer.Option(None, help="출력할 family 수. 미지정 시 전체"),
) -> None:
    """독립 family별 대표 Topic 판정·표본·두 점수와 전체 평균을 출력한다."""
    settings, factory = context()
    # ASCII JSON survives Windows cp949 stdout and still decodes to Unicode in PowerShell.
    typer.echo(
        json.dumps(research_report(factory, settings, limit=limit), ensure_ascii=True, indent=2)
    )


@app.command("dedupe-published")
def dedupe_published(
    apply: bool = typer.Option(
        False,
        "--apply",
        help="중복 게시 연결을 실제로 정리합니다. 생략하면 점검 결과만 출력합니다.",
    ),
) -> None:
    """원본 자료는 보존하고 issue family별 최적 게시물 하나만 남긴다."""
    settings, factory = context()
    result = dedupe_published_topics(factory, settings, apply=apply)
    if apply and result["removed_count"]:
        refresh_feed_cache(factory, settings)
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command("decision-status")
def decision_status() -> None:
    """반려·보류·중복 판정 캐시의 상태와 재사용 횟수를 출력한다."""
    settings, factory = context()
    typer.echo(json.dumps(decision_summary(factory, settings), ensure_ascii=False, indent=2))


@app.command("decision-audit")
def decision_audit_command(
    limit: int = typer.Option(100, min=1, help="최근 판정 출력 수"),
) -> None:
    """최근 Decision Ledger 근거와 재검사 시각을 출력한다."""
    settings, factory = context()
    typer.echo(
        json.dumps(decision_audit(factory, settings, limit=limit), ensure_ascii=False, indent=2)
    )


def _run_pipeline_command(
    *,
    analyze: bool | None,
    method: str,
    top_k: int | None,
    force: bool,
    limit: int | None,
    progress: bool,
) -> None:
    settings, factory = context()
    try:
        result = run_full_pipeline(
            settings,
            factory,
            analyze=analyze,
            method=method,
            top_k=top_k,
            force=force,
            limit=limit,
            progress=_progress_printer if progress else None,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command("pipeline")
def pipeline_command(
    analyze: bool = typer.Option(False, "--analyze", help="설정과 관계없이 GPT 분석·게시 실행"),
    no_analyze: bool = typer.Option(False, "--no-analyze", help="GPT 분석·게시 생략"),
    method: str = "tfidf",
    top_k: int | None = typer.Option(
        None,
        help="분야별 최대 이슈 후보 수. 미지정 시 TOPICS_PER_CATEGORY 사용",
    ),
    force: bool = False,
    limit: int | None = typer.Option(
        None,
        help="분야별 게시 상한 적용 후 분석할 전체 적격 이슈의 최대 수",
    ),
    progress: bool = typer.Option(
        True,
        help="단계·세부 분석·예상 남은 시간 출력",
    ),
) -> None:
    """수집 → 이슈 탐지 → 적격 이슈 분석 → 원자적 게시를 한 번에 실행한다."""
    if analyze and no_analyze:
        raise typer.BadParameter("--analyze와 --no-analyze를 함께 지정할 수 없습니다.")
    _run_pipeline_command(
        analyze=True if analyze else False if no_analyze else None,
        method=method,
        top_k=top_k,
        force=force,
        limit=limit,
        progress=progress,
    )


@app.command("run-pipeline", hidden=True)
def run_pipeline_legacy(
    analyze: bool = typer.Option(False, "--analyze"),
    no_analyze: bool = typer.Option(False, "--no-analyze"),
    method: str = "tfidf",
    top_k: int | None = None,
    force: bool = False,
    limit: int | None = None,
    progress: bool = True,
) -> None:
    """이전 버전 호환용 pipeline 별칭."""
    if analyze and no_analyze:
        raise typer.BadParameter("--analyze와 --no-analyze를 함께 지정할 수 없습니다.")
    _run_pipeline_command(
        analyze=True if analyze else False if no_analyze else None,
        method=method,
        top_k=top_k,
        force=force,
        limit=limit,
        progress=progress,
    )


@app.command('llm-status')
def llm_status(refresh_catalogs: bool = False) -> None:
    """무료 라우터·Batch 상태 확인. 옵션 지정 시 현재 무료 모델만 조회한다."""
    from .free_llm_router import FreeFirstRouter
    from .llm_state import RouterState
    from .worker_settings import read_worker_settings
    settings = read_worker_settings()
    from .paid_budget_policy import status as paid_budget_status
    report = {'mode': settings.llm_routing_mode, **RouterState(settings).summary(),
              'paid_backup': {'enabled': settings.llm_paid_backup_enabled,
                  'anthropic_configured': bool(settings.anthropic_api_key),
                  'gemini_paid_configured': bool(settings.gemini_paid_api_key),
                  'anthropic_model': settings.llm_anthropic_backup_model,
                  'gemini_model': settings.llm_gemini_paid_backup_model,
                  'daily_request_limit': paid_budget_status(settings)['limit']}}
    report['latency_policy'] = {'enabled': settings.llm_latency_policy_enabled,
        'free_total_seconds': settings.llm_free_total_seconds,
        'free_total_attempts': settings.llm_free_total_attempts,
        'comment_part_size': settings.llm_comment_part_size,
        'openai_direct_enabled': settings.llm_openai_direct_enabled,
        'openai_configured': bool(settings.openai_api_key),
        'settings_source': 'worker' if (PROJECT_ROOT / '.env.worker').is_file() else 'application'}
    from .selected_recovery import budget, profile
    report['paid_budget'] = budget(settings)
    report['selected_recovery'] = profile(settings)
    from .recovery_mode import current
    report['recovery_only_mode'] = current(settings)
    report['analysis_policy'] = {'qualified_free_only': settings.llm_qualified_free_only,
        'qualified_free_models': settings.llm_qualified_free_models,
        'frozen_inputs_enabled': settings.analysis_frozen_inputs_enabled}
    if refresh_catalogs:
        router = FreeFirstRouter(settings)
        try:
            report['eligible_models'] = {p: router.catalog(p) for p in ('openrouter', 'groq', 'gemini')}
        finally:
            router.close()
    typer.echo(json.dumps(report, ensure_ascii=False, indent=2))


@app.command('llm-batch-tick')
def llm_batch_tick(resume: bool = True, prefetch: bool = False) -> None:
    """Luna Batch·유료 비상 백업을 처리하고 완료된 게시·연구 분석을 재개한다."""
    from .llm_batch import run_batch_cycle
    settings, factory = context()
    if settings.llm_routing_mode != 'free_first_batch':
        raise typer.BadParameter('LLM_ROUTING_MODE=free_first_batch 설정이 필요합니다.')
    report = run_batch_cycle(settings, factory, resume=resume, prefetch=prefetch)
    typer.echo(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    app()
