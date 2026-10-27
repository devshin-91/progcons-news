#!/usr/bin/env python3
"""One entry point for deployment stages and existing ProgCons control tools."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

from common import OpsError, config, save_json, stamp


def execute(command, *, root, timeout, stream=None):
    process = subprocess.Popen(command, cwd=root, stdout=stream,
                               stderr=subprocess.STDOUT if stream is not None else None,
                               start_new_session=True)
    try:
        code = process.wait(timeout=timeout)
        return subprocess.CompletedProcess(command, code)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        # Terminate the local stage's children too; systemd-managed services retain
        # their own explicit lifecycle and are never blindly stopped here.
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
        raise


def arguments(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('profile', help='install, verify, diagnose, backup, providers, secrets, start, stop, restart, status, security, evidence, resume-collection, resume-analysis, admin, tls, or stage')
    p.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument('--config', type=Path, default=Path('ops/cloud.json'))
    p.add_argument('--apply', action='store_true', help='Execute the printed pipeline')
    p.add_argument('--stage', help='For profile=stage: one known stage')
    p.add_argument('--from-stage', help='Restart this profile at an explicit stage; prerequisites are still checked')
    p.add_argument('--cycle', type=int, help='Explicit current/existing cycle; never defaults to #8 or #9')
    p.add_argument('--minutes', type=int, default=30, choices=range(1, 61), metavar='1..60')
    p.add_argument('--key', action='append', default=[], help='Credential name to prompt for; repeatable')
    p.add_argument('--job', choices=('schedule', 'api', 'db', 'redis', 'nginx'), default='schedule')
    p.add_argument('--lines', type=int, default=100, choices=range(1, 5001), metavar='1..5000')
    return p.parse_args(argv)


def main(argv=None):
    a = arguments(argv)
    root = a.root.resolve()
    pipeline_path = Path(__file__).with_name('pipeline.json')
    pipeline = json.loads(pipeline_path.read_text())
    if a.profile == 'stage':
        if a.stage not in pipeline['timeouts']:
            raise OpsError('unknown_stage')
        stages = [a.stage]
    else:
        if a.profile not in pipeline['profiles']:
            raise OpsError('unknown_profile')
        stages = pipeline['profiles'][a.profile]
    if a.from_stage:
        if a.from_stage not in stages:
            raise OpsError('from_stage_not_in_profile')
        stages = stages[stages.index(a.from_stage):]
    requires_cycle = {'evidence', 'resume-collection', 'resume-analysis'}
    if requires_cycle.intersection(stages) and (a.cycle is None or a.cycle < 1):
        raise OpsError('explicit_positive_cycle_required')
    if a.profile in {'status', 'logs'}:
        a.apply = True
    _, cfg = config(root, a.config, require_file=a.apply)
    print(json.dumps({'mode': 'execute' if a.apply else 'plan', 'root': str(root),
        'profile': a.profile, 'stages': stages, 'cycle': a.cycle,
        'scheduler_started_by_install': False,
        'provider_calls': 'explicit synthetic inference' if 'providers' in stages else
                          'normal operational calls after start/resume' if
                          {'start', 'restart', 'resume-collection', 'resume-analysis'}.intersection(stages) else 0},
        ensure_ascii=False, indent=2), flush=True)
    if not a.apply:
        return 0
    if os.geteuid() == 0:
        raise OpsError('run_pipeline_as_deployment_operator_it_uses_scoped_sudo')
    directory = root / 'logs/cloud-ops-v28' / stamp()
    directory.mkdir(parents=True, mode=0o700)
    report_path = directory / 'report.json'
    report = {'status': 'running', 'profile': a.profile, 'root': str(root),
              'config_sha256': hashlib.sha256(cfg.read_bytes()).hexdigest(),
              'pipeline_sha256': hashlib.sha256(pipeline_path.read_bytes()).hexdigest(),
              'steps': [], 'all_analysis_complete': 'not_asserted'}
    save_json(report_path, report)
    lockpath = directory.parent / 'runner.lock'
    with lockpath.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise OpsError('another_ops_pipeline_is_running') from exc
        for stage in stages:
            interpreter = root / 'venv/bin/python'
            if not interpreter.is_file():
                interpreter = Path(sys.executable)
            command = [str(interpreter), str(root / 'ops/tasks.py'), stage,
                       '--root', str(root), '--config', str(cfg), '--output', str(directory)]
            if a.cycle:
                command += ['--cycle', str(a.cycle)]
            command += ['--minutes', str(a.minutes)]
            command += ['--job', a.job, '--lines', str(a.lines)]
            for key in a.key:
                command += ['--key', key]
            record = {'stage': stage, 'status': 'running'}
            report['steps'].append(record)
            save_json(report_path, report)
            print('START ' + stage, flush=True)
            try:
                if stage in {'admin', 'secrets', 'status', 'logs', 'evidence', 'handoff'}:
                    result = execute(command, root=root, timeout=pipeline['timeouts'][stage])
                else:
                    log = directory / (stage + '.log')
                    with log.open('wb') as stream:
                        log.chmod(0o600)
                        result = execute(command, root=root, stream=stream,
                            timeout=pipeline['timeouts'][stage])
                record.update(status='pass' if result.returncode == 0 else 'failed',
                              returncode=result.returncode)
                if result.returncode:
                    report['status'] = 'failed'
                    save_json(report_path, report)
                    print('STOP ' + stage + '; inspect private report: ' + str(report_path))
                    return result.returncode
            except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
                record.update(status='interrupted', error_type=type(exc).__name__)
                report['status'] = 'interrupted'
                save_json(report_path, report)
                print('Interrupted; later stages were not executed. Report: ' + str(report_path))
                return 130 if isinstance(exc, KeyboardInterrupt) else 1
            save_json(report_path, report)
            print('PASS ' + stage, flush=True)
    report['status'] = 'passed'
    save_json(report_path, report)
    print('Report: ' + str(report_path))
    return 0


if __name__ == '__main__':
    os.umask(0o077)
    try:
        raise SystemExit(main())
    except OpsError as exc:
        print('STOP: ' + str(exc), file=sys.stderr)
        raise SystemExit(1) from None
