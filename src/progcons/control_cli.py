"""Typer lifecycle commands; implementation lives in pipeline_control."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from .config import PROJECT_ROOT

app = typer.Typer(no_args_is_help=True, help='수집·분석 스케줄러 시작·중지·재시작·상태·로그')
Root = Annotated[Path, typer.Option(help='ProgCons 프로젝트 경로')]
Now = Annotated[bool, typer.Option('--run-now', help='정규 스케줄러에 현재 회차 즉시 실행 요청')]
Wait = Annotated[int, typer.Option(min=1, max=60, help='로컬 워커 종료 대기 초')]
Json = Annotated[bool, typer.Option('--json', help='JSON 출력')]


def output(action, root, *, run_now=False, wait_seconds=60, json_output=False, cycle=None):
    from . import pipeline_control as control
    try:
        result = control.status(root, cycle=cycle) if action == 'status' else control.operate(
            root, action, run_now=run_now, wait_seconds=wait_seconds)
        typer.echo(json.dumps(result, ensure_ascii=False, indent=2, default=str) if json_output else control.render(result))
    except Exception as exc:  # noqa: BLE001 - no credential-bearing exception messages
        typer.echo('제어 실패: '+type(exc).__name__+'. 상태와 서비스 로그를 확인하세요.', err=True)
        raise typer.Exit(1) from None


@app.command()
def start(root: Root = PROJECT_ROOT, run_now: Now = False, json_output: Json = False):
    """백그라운드 스케줄러 시작. 이미 실행 중이면 유지."""
    output('start', root, run_now=run_now, json_output=json_output)


@app.command()
def stop(root: Root = PROJECT_ROOT, wait_seconds: Wait = 60, json_output: Json = False):
    """수동·서비스 워커 중지. API·저장 결과·원격 Batch 보존."""
    output('stop', root, wait_seconds=wait_seconds, json_output=json_output)


@app.command()
def restart(root: Root = PROJECT_ROOT, run_now: Now = False, wait_seconds: Wait = 60, json_output: Json = False):
    """중지 확인 후 재시작. 중지 실패 시 새 워커를 만들지 않음."""
    output('restart', root, run_now=run_now, wait_seconds=wait_seconds, json_output=json_output)


@app.command()
def status(root: Root = PROJECT_ROOT, cycle: Annotated[int | None, typer.Option(min=1)] = None,
           json_output: Json = False):
    """서비스 PID, 회차별 분석·편집 상태, 최근 즉시 실행 요청 조회."""
    output('status', root, cycle=cycle, json_output=json_output)


@app.command()
def logs(lines: Annotated[int, typer.Option(min=1, max=5000)] = 100,
         follow: Annotated[bool, typer.Option('--follow', '-f')] = False,
         job: Annotated[str, typer.Option(help='schedule, manager, api, ui, pipeline, prepare-feed, research, db, redis, nginx')] = 'schedule'):
    """선택 작업의 실제 실행 주체에서 로그 조회."""
    from .pipeline_control import logs as show_logs
    try:
        code = show_logs(lines=lines, follow=follow, job=job)
    except KeyboardInterrupt:
        raise typer.Exit(130) from None
    except Exception as exc:  # noqa: BLE001 - concise journal permission/errors
        typer.echo('로그 조회 실패: '+type(exc).__name__, err=True)
        raise typer.Exit(1) from None
    if code:
        raise typer.Exit(code)


@app.command('resume-cycle')
def resume_cycle(cycle: Annotated[int, typer.Argument(min=1)],
                 minutes: Annotated[int, typer.Option(min=1, max=60)] = 30,
                 root: Root = PROJECT_ROOT,
                 collection: Annotated[bool, typer.Option('--collection', help='동일 회차의 중단 수집·탐지부터 재개')] = False):
    """선택 회차의 새 호출을 지정 분 동안 허용. 서비스는 별도로 시작."""
    from .dispatch_policy import grant_resume
    from .pipeline_control import bootstrap, operation_lock
    try:
        root, settings = bootstrap(root)
        with operation_lock(root):
            if collection:
                from .collection_resume import enqueue_collection_resume
                from .pipeline_control import service_state
                if service_state()['state'] != 'active':
                    raise RuntimeError('start_scheduler_before_collection_resume')
                result = enqueue_collection_resume(root, settings, cycle, minutes)
            else:
                result = grant_resume(settings, cycle, minutes)
        typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
    except Exception as exc:  # noqa: BLE001 - operator error without provider payloads
        import re
        code = str(exc) if re.fullmatch(r'[a-z_]{1,120}', str(exc)) else type(exc).__name__
        typer.echo('재개 설정 실패: '+code, err=True)
        raise typer.Exit(1) from None
