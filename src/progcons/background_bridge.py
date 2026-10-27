"""Keep background commands compatible while respecting the actual owner."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from .service_inventory import inventory, render_component

FALLBACK = 64
JOBS = ('pipeline', 'prepare-feed', 'schedule', 'manager', 'research', 'api', 'ui')
INFRA_JOBS = ('db', 'redis', 'nginx')


def credential_command(root, action, job, args):
    """Reconnect migrated Linux CLI calls to the existing OS credential runner."""
    if not sys.platform.startswith('linux') or os.environ.get('CREDENTIALS_DIRECTORY'):
        return None
    ordinary = action in {'start', 'stop', 'restart', 'status', 'logs'} and job in {
        *JOBS, 'analyze-research', 'all'}
    schedule = job == 'schedule' and action in {
        'fresh', 'cleanup', 'efficiency', 'pause', 'resume', 'budget', 'recover'}
    if not (ordinary or schedule):
        return None
    try:
        from .secret_settings import SecretStoreError, selectors
    except ImportError:
        return None  # Checkouts before the optional credential migration.
    from types import SimpleNamespace

    from dotenv import dotenv_values
    root = Path(root).resolve()
    # Read selector references only; no Settings construction or secret export.
    public = {}
    for name in ('.env', '.env.worker'):
        for key, value in dotenv_values(root / name, interpolate=False).items():
            if key.lower() in {'progcons_secret_backend', 'progcons_secret_profile'}:
                public[key.lower()] = value
    backend, profile = selectors(SimpleNamespace(env_vars=public))
    if backend != 'systemd':
        return None
    if profile not in {'operations.api', 'operations.worker'}:
        raise SecretStoreError('background_auto_credentials_requires_operations_profile')
    python = root / 'venv/bin/python'
    runner = root / 'deploy/scripts/secrets_run.py'
    if not python.is_file() or not runner.is_file():
        raise SecretStoreError('systemd_credential_runner_missing')
    command = [str(python), '-B', str(runner), '--root', str(root), '--',
               str(python), '-u', '-m', 'progcons.cli', 'background', action, job, *args]
    return (['sudo'] if os.geteuid() != 0 else []) + command


def legacy(root, action, job, args=()):
    return subprocess.run(['bash', str(Path(root)/'deploy/scripts/background.sh'), action, job, *args],
        cwd=root, env={**os.environ, 'PROGCONS_BACKGROUND_LEGACY_ONLY': '1',
                       'PROGCONS_PYTHON': sys.executable}, check=False).returncode


def show_status(root, job, services):
    item = services.get(job)
    if job == 'schedule' and (Path(root)/'logs/fresh-v47').is_dir():
        from .fresh_policy import read, summary
        from .fresh_run import alive
        from .pipeline_control import bootstrap
        value = read(bootstrap(root)[1])
        if value and not value.get('invalid'):
            print('[schedule] 새 회차 검증: '+str(summary(value))+' · process_alive='+str(alive(value)), flush=True)
    if job in INFRA_JOBS and item is None:
        print(f'[{job}] 상태 확인 불가 | no_container_metadata', flush=True)
        return 0
    if item and (item['owner'] in {'systemd', 'docker_static', 'docker'} or job in INFRA_JOBS or item['owner'] == 'unknown' and (Path(root)/'.env.worker').is_file()):
        print(render_component(job, item), flush=True)
        if job == 'schedule':
            try:
                from .pipeline_control import bootstrap
                from .recovery_mode import current
                mode = current(bootstrap(root)[1])
                if mode and mode.get('enabled'):
                    print('[schedule] 정규 회차 보류 · 복구 전용: '+str(mode.get('cycle_ids', [])), flush=True)
            except Exception:  # noqa: BLE001 - status must not expose private settings errors
                print('[schedule] 복구 전용 모드 조회 불가', flush=True)
        return 0
    code = legacy(root, 'status', job)
    if item and item['owner'] == 'unknown':
        print(render_component(job, item), flush=True)
    if job == 'manager' and services['schedule']['owner'] == 'systemd':
        print('[manager] 통합 회차는 schedule 서비스 내부에서 실행 · 회차 상태: control status', flush=True)
    return code


def show_logs(root, job, *, services=None, lines=100, follow=False):
    if job not in (*JOBS, *INFRA_JOBS) or not 1 <= lines <= 5000:
        raise ValueError('invalid_log_target_or_lines')
    if job in {'schedule', 'manager'} and (Path(root)/'logs/fresh-v47').is_dir():
        from .fresh_policy import read
        from .pipeline_control import bootstrap
        value = read(bootstrap(root)[1])
        if value and not value.get('invalid') and value.get('phase') != 'promoted':
            path = Path(root)/'logs/fresh-v47'/value['nonce']/'schedule.log'
            if path.is_file():
                return subprocess.run(['tail', '-n', str(lines), *(['-F'] if follow else []), str(path)], check=False).returncode
    services = services or inventory(root)
    owner_job = 'schedule' if job == 'manager' and services['schedule']['owner'] == 'systemd' else job
    item = services.get(owner_job, {})
    if item.get('owner') == 'systemd':
        command = ['journalctl', '-u', item['unit'], '--no-pager', '--lines', str(lines)]
        if follow:
            command.append('--follow')
    elif item.get('owner') in {'docker_static', 'docker'}:
        command = ['docker', 'logs', '--tail', str(lines)]
        if item.get('read_method') == 'sudo_noninteractive_local_socket':
            command = ['sudo', '-n', '--', 'docker', '--host', 'unix:///var/run/docker.sock', 'logs', '--tail', str(lines)]
        if follow:
            command.append('--follow')
        command.append(item['container_id'])
    else:
        path = Path(root)/'logs'/f'{job}.log'
        if not path.is_file():
            print(f'[{job}] 로컬 로그 없음; 서비스 조회 상태: {item.get("reason", "unmanaged")}', file=sys.stderr)
            return 1
        command = ['tail', '-n', str(lines), *(['-F'] if follow else []), str(path)]
    return subprocess.run(command, check=False).returncode


def dispatch(root, action, job, args=(), *, services=None):
    args = list(args)
    if args and args[0] == '--':
        args = args[1:]
    secured = credential_command(root, action, job, args)
    if secured is not None:
        return subprocess.run(secured, cwd=root, check=False).returncode
    if action == 'fresh' and job == 'schedule':
        from .fresh_run import command
        return command(root, args)
    if action == 'cleanup' and job == 'schedule':
        from .backlog_cleanup import command
        return command(root, args)
    if action == 'efficiency' and job == 'schedule':
        from .operations_report import command
        return command(root, args)
    if action in {'pause', 'resume'} and job == 'schedule':
        from .recovery_mode import command
        return command(root, action, args)
    if action == 'budget' and job == 'schedule':
        from .paid_budget_policy import command
        return command(root, args)
    if action == 'recover' and job == 'schedule':
        from .selected_recovery import command
        return command(root, args)
    if action not in {'start', 'stop', 'restart', 'status', 'logs'}:
        return FALLBACK
    if job == 'analyze-research':
        job = 'research'
    if job not in {*JOBS, *INFRA_JOBS, 'all'} or job == 'all' and action != 'status':
        return FALLBACK
    services = services or inventory(root)
    if action == 'status':
        if args:
            return FALLBACK
        return max(show_status(root, target, services) for target in ((*JOBS, *INFRA_JOBS) if job == 'all' else (job,)))
    item = services.get(job, {})
    if action == 'logs':
        # Original background logs followed by default. --no-follow gives a finite read.
        parser = argparse.ArgumentParser(prog=f'background logs {job}')
        parser.add_argument('--lines', type=int, default=100)
        parser.add_argument('--follow', '-f', dest='follow', action='store_true', default=True)
        parser.add_argument('--no-follow', dest='follow', action='store_false')
        parsed = parser.parse_args(list(args))
        return show_logs(root, job, services=services, lines=parsed.lines, follow=parsed.follow)
    if job in INFRA_JOBS:
        print(f'[{job}] 인프라 대상은 status/logs 조회만 지원합니다. 실행 변경은 기존 Compose 배포 절차를 사용하세요.', file=sys.stderr)
        return 2
    if job in {'pipeline', 'prepare-feed', 'manager'} and action == 'start' and services['schedule']['owner'] == 'systemd':
        print(f'[{job}] 통합 스케줄러가 관리하는 작업입니다. background start schedule --run-now 또는 선택 회차 복구를 사용하세요.', file=sys.stderr)
        return 2
    if job == 'schedule' and action in {'start', 'restart', 'stop'} and (Path(root)/'logs/fresh-v47').is_dir():
        from .fresh_policy import read
        from .fresh_run import alive, stop
        from .pipeline_control import bootstrap
        settings = bootstrap(root)[1]
        value = read(settings)
        if value and value.get('phase') != 'promoted':
            if action == 'stop' and alive(value):
                print(stop(root, settings), flush=True)
                return 0
            if action in {'start', 'restart'}:
                print('[schedule] 새 회차 검증 단계입니다. background fresh schedule --brief로 확인하세요.', flush=True)
                return 2
    if job == 'schedule' and item.get('owner') == 'systemd':
        if args not in ((), [], ('--run-now',), ['--run-now']) or action == 'stop' and args:
            print('[schedule] 서비스 실행 옵션은 기존 설정을 사용합니다. start/restart에는 --run-now만 지원합니다.', file=sys.stderr)
            return 2
        from .pipeline_control import operate, render
        print(render(operate(root, action, run_now='--run-now' in args)), flush=True)
        return 0
    if job == 'api' and item.get('owner') == 'systemd':
        if args:
            print('[api] systemd 실행 옵션을 유지합니다. 명령줄 옵션을 덮어쓰지 않습니다.', file=sys.stderr)
            return 2
        from .pipeline_control import operation_lock
        with operation_lock(Path(root)):
            command = ['systemctl', action, item['unit']]
            if os.geteuid() != 0:
                command.insert(0, 'sudo')
            return subprocess.run(command, check=False).returncode
    if job == 'ui' and item.get('owner') == 'docker_static':
        if action == 'start' and item['state'] == 'running' and not args:
            print(render_component(job, item), flush=True)
            return 0
        print('[ui] React 정적 UI에는 별도 시작·중지·재시작 프로세스가 없습니다. '
              'nginx는 API 프록시와 공유하므로 이 명령으로 변경하지 않습니다. status/logs를 사용할 수 있습니다.', file=sys.stderr)
        return 2
    if job in {'api', 'schedule', 'ui'} and item.get('owner') not in {'systemd', 'docker_static'}:
        # Local Linux without systemd/Docker retains its legacy mode. A cloud
        # checkout must not accidentally launch replacements when observation fails.
        cloud = (Path(root)/'.env.worker').is_file()
        if item.get('configured') or cloud:
            print(f'[{job}] 서비스 소유자를 확인할 수 없어 실행 변경을 보류합니다: {item.get("reason")}', file=sys.stderr)
            return 2
    return FALLBACK


def main(argv=None):
    from .config import PROJECT_ROOT
    values = list(sys.argv[1:] if argv is None else argv)
    if len(values) < 2:
        return FALLBACK
    try:
        return dispatch(PROJECT_ROOT, values[0], values[1], values[2:])
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001 - no credentials from subprocess/provider errors
        print('background 제어 실패: '+type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
