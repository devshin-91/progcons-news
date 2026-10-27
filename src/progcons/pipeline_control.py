"""One lifecycle implementation shared by the CLI and standalone launchers.

The systemd scheduler owns background work. A run-now request is consumed by
that same scheduler, rather than creating another foreground scheduler.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

SERVICE = 'progcons-cloud-schedule.service'


def helper(root, name):
    path = root / 'deploy/scripts' / (name+'.py')
    spec = importlib.util.spec_from_file_location('_progcons_control_'+name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def bootstrap(root):
    root = Path(root).resolve()
    sys.path.insert(0, str(root / 'deploy/diagnostics'))
    from batchcheck.common import load_environment
    return root, load_environment(root, require_openai=False)


def service_state():
    result = subprocess.run(['systemctl', 'show', SERVICE, '--no-pager',
        '--property=ActiveState,SubState,MainPID'], capture_output=True, text=True, check=True, timeout=10)
    fields = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    return {'state': fields.get('ActiveState', 'unknown'), 'substate': fields.get('SubState'),
            'pid': int(fields.get('MainPID') or 0)}


@contextmanager
def operation_lock(root):
    import fcntl
    path = root / 'logs/pipeline-control'
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd = os.open(path / 'operation.lock', os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('another_control_operation_is_running') from exc
        yield
    finally:
        os.close(fd)


def run_script(root, name, *, privileged=False, args=(), timeout=180):
    command = [sys.executable, str(root / 'deploy/scripts' / (name+'.py')), *args]
    if privileged and os.geteuid() != 0:
        command.insert(0, 'sudo')
    # Keep --json stdout parseable; child diagnostics belong to a private log.
    print('[control] '+name, file=sys.stderr, flush=True)
    try:
        result = subprocess.run(command, cwd=root, check=True, timeout=timeout,
                                capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        record_stage(root, name, exc.stdout or '', exc.stderr or '')
        raise
    record_stage(root, name, getattr(result, 'stdout', '') or '', getattr(result, 'stderr', '') or '')


def record_stage(root, name, stdout, stderr):
    directory = root / 'logs/pipeline-control'
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd = os.open(directory / 'last-operation.log', os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, 'w') as stream:
        stream.write('\n['+name+']\n'+stdout+stderr)


def _stop(root, *, wait_seconds):
    from .control_requests import cancel_pending
    run_script(root, 'pause_cloud_workers', privileged=True,
               args=('--root', str(root), '--wait-seconds', str(wait_seconds)), timeout=wait_seconds+90)
    cancel_pending(root)
    return {'status': 'stopped', 'remote_batches_preserved': True, 'api_preserved': True}


def _start(root, settings, *, run_now):
    from .control_requests import enqueue, save
    service = service_state()
    workers = helper(root, 'pause_cloud_workers').local_workers(root)
    if service['state'] in {'activating', 'deactivating', 'reloading'}:
        raise RuntimeError('scheduler_service_is_transitioning_retry_after_status')
    if service['state'] != 'active' and workers:
        raise RuntimeError('manual_worker_exists_use_control_restart')
    if service['state'] != 'active':
        # Confirm all owners have stopped before requeuing only interrupted work.
        run_script(root, 'check_scheduler_exclusive', timeout=30)
        run_script(root, 'recover_stopped_analysis', args=('--apply',))
    request = enqueue(root, settings) if run_now else None
    try:
        if service['state'] != 'active':
            run_script(root, 'start_cloud_schedule', privileged=True)
    except Exception:
        if request:
            from .control_requests import directory
            request['status'] = 'start_failed'
            path = directory(root)
            save(path / (request['id']+'.receipt'), request)
            (path / (request['id']+'.json')).unlink(missing_ok=True)
        raise
    return {'status': 'already_running' if service['state'] == 'active' else 'started',
            'service': SERVICE, 'run_now_request': request,
            'note': 'run-now is queued; Manager completion and full analysis completion are separate'}


def operate(root, action, *, run_now=False, wait_seconds=60):
    if action not in {'start', 'stop', 'restart'} or not 1 <= wait_seconds <= 60:
        raise ValueError('invalid_control_action_or_wait')
    if run_now and action == 'stop':
        raise ValueError('run_now_is_only_valid_for_start_or_restart')
    root, settings = bootstrap(root)
    with operation_lock(root):
        if action in {'stop', 'restart'}:
            result = _stop(root, wait_seconds=wait_seconds)
            if action == 'stop':
                return result
        return _start(root, settings, run_now=run_now)


def status(root, *, cycle=None):
    from .control_requests import directory
    from .db import build_session_factory
    from .pipeline_status import pipeline_snapshot
    root, settings = bootstrap(root)
    from .service_inventory import inventory
    result = {'components': inventory(root), 'control_integration_version': 25, 'service': service_state(), 'workers': list(helper(root, 'pause_cloud_workers').local_workers(root).values())}
    receipts = sorted(directory(root).glob('*.receipt'), key=lambda p: p.stat().st_mtime, reverse=True)
    result['last_request'] = json.loads(receipts[0].read_text()) if receipts else None
    factory = build_session_factory(settings.database_url, create_schema=False)
    try:
        snapshot = pipeline_snapshot(settings, factory)
        result['observed_at'] = snapshot['observed_at']
        result['cycles'] = [{'cycle_id': c['cycle_id'], 'status': c['status'], 'phase': c['phase'],
            'timing': c.get('timing', {}), 'counts': {
                key: sum(a.get('pipeline', {}).get('counts', {}).get(key, 0) for a in c['agents'])
                for key in ('queued', 'running', 'waiting_batch', 'ready', 'excluded', 'failed')},
            'editorial_counts': c.get('editorial_counts', {}),
            'historical_manager_errors': c.get('report', {}).get('errors', [])}
            for c in snapshot['cycles'] if cycle is None or c['cycle_id'] == cycle]
        result['cycle_found'] = bool(result['cycles'])
        from .dispatch_policy import DispatchPolicy
        policy = DispatchPolicy(settings, factory=factory)
        result['dispatch'] = policy.summary()
        for cycle_row in result['cycles']:
            cycle_row['dispatch'] = policy.decision({'cycle_id': cycle_row['cycle_id']})
        return result
    finally:
        factory.kw['bind'].dispose()


def render(result):
    if 'cycles' not in result:
        request = result.get('run_now_request')
        return result['status'] + (f" | 즉시 실행 요청 {request['id']} ({request['status']})" if request else '')
    service = result['service']
    lines = [f"스케줄러 {service['state']} | PID {service['pid']} | 로컬 워커 {len(result['workers'])}개"]
    if result.get('components'):
        from .service_inventory import render_component
        lines.extend(render_component(job, item) for job, item in result['components'].items())
    if result.get('dispatch'):
        lines.append('추론 대기 요청: '+str(result['dispatch']))
    if result.get('last_request'):
        request = result['last_request']
        lines.append(f"최근 제어 요청 {request['id']} | {request['status']} | {request.get('result', {})} {request.get('reason', '')}")
    if not result['cycles']:
        lines.append('조회 범위에 실행 기록 없음')
    for c in result['cycles']:
        t = c['timing']
        if c.get('dispatch'):
            lines.append(f"회차 #{c['cycle_id']} 새 호출: {c['dispatch']['reason']}")
        lines.append(f"회차 #{c['cycle_id']} | Manager {c['status']} | 분석 {c['counts']} | 편집 {c['editorial_counts']}")
        if t:
            lines.append(f"  전체 경과 {round(t['wall_elapsed_seconds']/60, 1)}분 | {t['state']} | 전체 종료={t['all_work_terminal']} | 분석 완료={t.get('all_analysis_complete', False)}")
        for error in c['historical_manager_errors'][-3:]:
            lines.append('  당시 Manager 오류: '+str(error))
    return '\n'.join(lines)


def logs(*, lines=100, follow=False, job="schedule", root=None):
    if not 1 <= lines <= 5000:
        raise ValueError('lines_must_be_1_to_5000')
    if job != 'schedule':
        from .background_bridge import show_logs
        from .config import PROJECT_ROOT
        return show_logs(root or PROJECT_ROOT, job, lines=lines, follow=follow)
    command = ['journalctl', '-u', SERVICE, '--no-pager', '--lines', str(lines)]
    if follow:
        command.append('--follow')
    return subprocess.run(command, check=True).returncode


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['start', 'stop', 'restart', 'status', 'logs'])
    parser.add_argument('--root', type=Path, default=Path('/home/ubuntu/progcons-news-cloud'))
    parser.add_argument('--run-now', action='store_true')
    parser.add_argument('--wait-seconds', type=int, default=60, choices=range(1, 61), metavar='1..60')
    parser.add_argument('--cycle', type=int)
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--follow', action='store_true')
    parser.add_argument('--lines', type=int, default=100)
    parser.add_argument('--job', choices=['schedule','manager','api','ui','pipeline','prepare-feed','research','db','redis','nginx'], default='schedule')
    args = parser.parse_args(argv)
    if args.run_now and args.action not in {'start', 'restart'}:
        parser.error('--run-now requires start or restart')
    try:
        if args.action == 'logs':
            return logs(lines=args.lines, follow=args.follow, job=args.job, root=args.root)
        result = status(args.root, cycle=args.cycle) if args.action == 'status' else operate(
            args.root, args.action, run_now=args.run_now, wait_seconds=args.wait_seconds)
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str) if args.json else render(result))
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001 - safe operator error, no credentials
        print('제어 실패: '+type(exc).__name__+'. 상태와 서비스 로그를 확인하세요.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
