#!/usr/bin/env python3
"""Install the v23 bundle; back up SQLite, link v16 requests, never mass-retry jobs."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path


def run(command, *, cwd=None):
    subprocess.run(command, cwd=cwd, check=True, timeout=180)


def plan(root, bundle, restart=False, cycle=4, target=180, grace=150, reserve=30):
    python = sys.executable
    steps = [
        ('capture_before_stop', [python, str(bundle / 'deploy/scripts/capture_cycle_evidence.py'), '--root', str(root), '--cycle', str(cycle)]),
        ('stop_workers', ['sudo', python, str(bundle / 'deploy/scripts/pause_cloud_workers.py'), '--root', str(root)]),
        ('ensure_idle', [python, str(bundle / 'deploy/scripts/check_scheduler_exclusive.py')]),
        ('install_files', [python, str(bundle / 'deploy/scripts/install_provider_patch.py'), '--root', str(root)]),
        ('configure_grace', [python, str(root / 'deploy/scripts/configure_cycle_grace.py'), '--root', str(root),
            '--target-minutes', str(target), '--grace-minutes', str(grace), '--reserve-minutes', str(reserve), '--apply']),
        ('migrate_context', [python, str(root / 'deploy/scripts/migrate_request_context.py'), '--apply']),
        ('configure_dispatch', [python, str(root / 'deploy/scripts/configure_dispatch_policy.py'), '--root', str(root), '--apply']),
        ('compile', [python, '-m', 'compileall', '-q', str(root / 'src/progcons')]),
        ('refresh_status', [python, str(root / 'deploy/scripts/refresh_admin_status.py')]),
    ]
    if restart:
        steps += [('restart_api', ['sudo', 'systemctl', 'restart', 'progcons-api.service']),
                  ('start_schedule', ['sudo', python, str(root / 'deploy/scripts/start_cloud_schedule.py')])]
    return steps


def sqlite_backup(root, python, destination):
    # Use the target environment's exact Settings resolution, without exposing keys.
    code = """from pathlib import Path
import sqlite3, sys
sys.path.insert(0, str(Path.cwd()/'deploy/diagnostics'))
from batchcheck.common import load_environment
settings=load_environment(Path.cwd(),require_openai=False)
source=Path(settings.llm_state_file)
if source.is_file():
    with sqlite3.connect(source.as_uri()+'?mode=ro', uri=True) as src:
        with sqlite3.connect(sys.argv[1]) as dst: src.backup(dst)
    Path(sys.argv[1]).chmod(0o600)
else:
    print('No existing routing database; schema will be initialized on startup.')
"""
    run([python, '-c', code, str(destination)], cwd=root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('/home/ubuntu/progcons-news-cloud'))
    parser.add_argument('--bundle', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--cycle', type=int, required=True, help='existing Manager cycle for operator reference; no automatic retry')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--restart', action='store_true', help='restart API and scheduler after a successful install')
    parser.add_argument('--target-minutes', type=int, default=180)
    parser.add_argument('--grace-minutes', type=int, default=150)
    parser.add_argument('--reserve-minutes', type=int, default=30)
    parser.add_argument('--resume-collection', action='store_true', help='queue selected current pre-analysis cycle after restart')
    parser.add_argument('--resume-minutes', type=int, default=30)
    args = parser.parse_args()
    if args.resume_collection and not args.restart:
        parser.error('--resume-collection requires --restart')
    if not 1 <= args.resume_minutes <= 60:
        parser.error('--resume-minutes must be 1..60')
    root, bundle = args.root.resolve(), args.bundle.resolve()
    if args.cycle < 1:
        parser.error('--cycle must be positive')
    if not (1 <= args.target_minutes <= 360 and 0 <= args.grace_minutes <= 360 and 5 <= args.reserve_minutes <= 60):
        parser.error('invalid target/grace/reserve minutes')
    steps = plan(root, bundle, args.restart, args.cycle, args.target_minutes, args.grace_minutes, args.reserve_minutes)
    if args.resume_collection:
        steps.append(('queue_collection_resume', [sys.executable, '-m', 'progcons.cli', 'control', 'resume-cycle', str(args.cycle), '--collection', '--minutes', str(args.resume_minutes)]))
    if not args.apply:
        print(json.dumps({'mode': 'plan', 'steps': [n for n, _ in steps],
                          'sqlite_backup': True, 'root': str(root), 'observed_cycle': args.cycle, 'collection_recovery_requested': args.resume_collection, 'new_collection': False}, indent=2))
        return 0
    os.umask(0o077)
    import progcons
    if not Path(progcons.__file__).resolve().is_relative_to(root / 'src/progcons'):
        parser.error('activate the target project virtual environment before applying')
    manifest = json.loads((bundle / 'deploy/diagnostics/manifest.json').read_text())
    if manifest.get('version') != 23:
        parser.error('--bundle must contain v23')
    directory = root / 'logs/provider-v23' / datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')
    directory.mkdir(parents=True, mode=0o700)
    report = {'status': 'running', 'completed': [], 'root': str(root), 'workers_restarted': False}
    path = directory / 'apply-report.json'
    path.write_text(json.dumps(report, indent=2))
    try:
        for name, command in steps:
            report['current_step'] = name
            print(name, flush=True)
            run(command, cwd=root)
            if name == 'ensure_idle':
                sqlite_backup(root, sys.executable, directory / 'routing-before.sqlite3')
            report['completed'].append(name)
            if name == 'start_schedule':
                report['workers_restarted'] = True
            path.write_text(json.dumps(report, indent=2))
        report.update(status='installed', workers_restarted=args.restart,
                      live_full_cycle_verified=False, observed_cycle=args.cycle, expired_work_automatically_resumed=False, collection_recovery_requested=args.resume_collection, new_collection=False)
        path.write_text(json.dumps(report, indent=2))
        print(path)
    except Exception as exc:  # noqa: BLE001 - abort install and retain report
        report.update(status='failed', error_type=type(exc).__name__, failed_step=report.get('current_step'))
        path.write_text(json.dumps(report, indent=2))
        print('Installation stopped; inspect ' + str(path), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
