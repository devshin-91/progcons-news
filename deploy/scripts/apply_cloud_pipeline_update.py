#!/usr/bin/env python3
"""Apply the packaged runtime fix with a before-report, backups, checks and restart."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'diagnostics'))
from batchcheck.common import Report, error_details, load_environment


def steps(root, bundle):
    python = str(root / 'venv/bin/python')
    scripts = root / 'deploy/scripts'
    return [
        ('stop_schedule', ['sudo', 'systemctl', 'stop', 'progcons-cloud-schedule.service']),
        ('before_report', [python, str(bundle / 'deploy/diagnostics/cloud_pipeline_report.py'), '--root', str(root)]),
        ('install_files', [python, str(bundle / 'deploy/scripts/install_provider_patch.py'), '--root', str(root)]),
        ('upgrade_publication_table', [python, str(scripts / 'upgrade_main_publication.py')]),
        ('recover_stopped_jobs', [python, str(scripts / 'recover_stopped_analysis.py'), '--apply']),
        ('recover_unqueued_agents', [python, str(scripts / 'recover_unqueued_agents.py'), '--apply']),
        ('recover_output_failures', [python, str(scripts / 'recover_output_failures.py'), '--apply']),
        ('publish_ready_editions', [python, str(scripts / 'publish_due_main.py'), '--apply']),
        ('refresh_status', [python, str(scripts / 'refresh_admin_status.py')]),
        ('restart_api', ['sudo', 'systemctl', 'restart', 'progcons-api.service']),
        ('start_schedule', ['sudo', python, str(scripts / 'start_cloud_schedule.py')]),
    ]


def apply_steps(plan, report, redact):
    completed = []
    for name, command in plan:
        report.event('step_started', step=name)
        result = subprocess.run(command, capture_output=True, text=True, timeout=180, check=False)
        output = redact(result.stdout + '\n' + result.stderr)
        (report.path / f'{name}.log').write_text(output, encoding='utf-8')
        report.event('step_finished', step=name, exit_code=result.returncode,
                     log=str(report.path / f'{name}.log'))
        if result.returncode:
            report.save('FAIL', completed_steps=completed, failed_step=name, exit_code=result.returncode)
            raise RuntimeError('update_step_failed:' + name)
        if name == 'before_report':
            for line in result.stdout.splitlines():
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get('event') == 'report_saved':
                    evidence = Path(event['report']).resolve()
                    root = Path(command[-1]).resolve()
                    if evidence.is_relative_to(root / 'logs') and evidence.is_file() and evidence.stat().st_size < 5_000_000:
                        report.data['before_diagnostics'] = json.loads(redact(evidence.read_text()))
        completed.append(name)
    report.save('PASS', completed_steps=completed, live_full_cycle_verified=False,
                batch_three_hour_completion_guaranteed=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('/home/ubuntu/progcons-news-cloud'))
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    root, bundle = args.root.resolve(), Path(__file__).resolve().parents[2]
    plan = steps(root, bundle)
    if not args.apply:
        print(json.dumps({'mode': 'plan', 'steps': [name for name, _ in plan],
                          'root': str(root), 'settings_and_keys': 'preserved'}, ensure_ascii=False, indent=2))
        return 0
    report = Report(root, 'apply-cloud-pipeline-update')
    try:
        settings = load_environment(root, require_openai=False)
        from progcons.runtime_logs import RuntimeLog
        redact = RuntimeLog(settings, 'manager')._redact
        apply_steps(plan, report, redact)
        report.event('update_finished', report=str(report.path / 'report.json'),
                     before_evidence=str(report.path / 'before_report.log'))
    except Exception as exc:  # noqa: BLE001 - save safe failure metadata; never continue a failed install
        if report.data.get('status') != 'FAIL':
            report.save('FAIL', error=error_details(exc))
        report.event('update_failed', error=error_details(exc), report=str(report.path / 'report.json'))
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
