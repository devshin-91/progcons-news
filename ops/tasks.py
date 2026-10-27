#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import platform
import sys
from pathlib import Path

from common import OpsError, compose, config, private_env, python, run, save_json


def control(root, action, *args):
    run([python(root), '-m', 'progcons.cli', 'control', action, '--root', root, *args],
        root=root, timeout=180)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('stage')
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--cycle', type=int)
    parser.add_argument('--minutes', type=int, default=30)
    parser.add_argument('--key', action='append', default=[])
    parser.add_argument('--job', default='schedule')
    parser.add_argument('--lines', type=int, default=100)
    a = parser.parse_args()
    root = a.root.resolve()
    cfg, _ = config(root, a.config)
    os.chdir(root)
    sys.path.insert(0, str(root / 'src'))
    stage = a.stage
    if stage == 'preflight':
        os_info = dict(line.strip().split('=', 1) for line in Path('/etc/os-release').read_text().splitlines() if '=' in line)
        if os_info.get('ID', '').strip('"') != 'ubuntu' or os_info.get('VERSION_ID', '').strip('"') != cfg['os_version']:
            raise OpsError('unsupported_os_for_this_deployment_profile')
        if platform.machine() != cfg['architecture'] or platform.machine() != 'x86_64':
            raise OpsError('amd64_images_cannot_be_reused_on_oracle_arm')
        if not Path('/run/systemd/system').exists():
            raise OpsError('host_systemd_required')
        if (root / '.env').exists() and not (root / 'ops/state/new-environment.json').exists():
            raise OpsError('existing_deployment_use_tools_mode_and_verify_not_install')
        run(['sudo', 'docker', 'version'], timeout=30)
        run(['sudo', 'docker', 'compose', 'version'], timeout=30)
        save_json(a.output / 'host.json', {'machine': platform.machine(), 'os': os_info.get('PRETTY_NAME'),
            'python': sys.version.split()[0], 'cpu_logical': os.cpu_count(), 'expected_memory_gib': 8})
    elif stage == 'venv':
        if not (root / 'venv/bin/python').exists():
            run(['python3', '-m', 'venv', str(root / 'venv')])
        run([python(root), '-m', 'pip', 'install', '-c', str(root / 'ci/constraints.txt'),
             '-e', str(root) + '[api]', '--disable-pip-version-check'], timeout=800)
        run([python(root), '-m', 'pip', 'check'])
        result = run([python(root), '-m', 'pip', 'freeze'], capture=True)
        (a.output / 'python-freeze.txt').write_bytes(result.stdout)
    elif stage == 'configure':
        from configure import make_files
        make_files(root, cfg)
    elif stage == 'secrets':
        from configure import prompt_keys
        prompt_keys(root, a.key)
    elif stage == 'images':
        run(compose(root, 'config', '--quiet'))
        run(compose(root, 'build', 'db', 'redis', 'nginx'), timeout=1700)
    elif stage == 'data':
        run(['bash', str(root / 'deploy/scripts/start_cloud_data.sh')], root=root, timeout=230)
    elif stage == 'database':
        from db_tools import prepare
        prepare(root, cfg)
    elif stage == 'api-install':
        run(['sudo', 'bash', str(root / 'deploy/scripts/install_cloud_api.sh')], root=root, timeout=240)
        # Existing API install grants src/config/venv. The probe adds only read access to ops.
        run(['sudo', 'setfacl', '-R', '-m', 'u:progcons-web:rX', str(root / 'ops')], timeout=60)
    elif stage == 'api-start':
        run(['sudo', 'systemctl', 'enable', '--now', 'progcons-api.service'])
    elif stage == 'http-bootstrap':
        if Path('/etc/letsencrypt/live/progcons-ip/fullchain.pem').exists():
            print('Existing certificate detected; TLS stage verifies it without reverting public HTTPS')
        else:
            run(['sudo', 'install', '-d', '-m', '0755', '/var/lib/letsencrypt/.well-known/acme-challenge'])
            run(compose(root, 'up', '-d', '--no-build', 'nginx', http=True))
    elif stage == 'tls':
        run(['sudo', python(root), str(root / 'ops/tls_root.py'), '--root', root,
             '--config', a.config], root=root, timeout=850)
    elif stage == 'admin':
        run(['sudo', python(root), str(root / 'deploy/scripts/configure_cloud_admin.py'),
             '--root', root, '--apply'], root=root, timeout=590)
    elif stage in {'verify', 'security'}:
        from verify import verify
        verify(root, cfg, a.output, security=stage == 'security')
    elif stage == 'diagnose':
        run([python(root), str(root / 'deploy/diagnostics/diagnose_deployment.py'),
             '--root', root, '--output', a.output / 'deployment.json'], root=root, timeout=50)
        control(root, 'status', '--json')
        run([python(root), '-m', 'progcons.cli', 'llm-status'], root=root, timeout=30)
        run([python(root), '-m', 'progcons.cli', 'manager-status'], root=root, timeout=30)
    elif stage == 'backup':
        from db_tools import backup
        backup(root, a.output)
    elif stage == 'providers':
        from providers import probe
        probe(root, cfg, a.output)
    elif stage == 'status':
        args = ['--json'] + (['--cycle', str(a.cycle)] if a.cycle else [])
        control(root, 'status', *args)
    elif stage == 'logs':
        run([python(root), '-m', 'progcons.cli', 'control', 'logs', '--job', a.job,
             '--lines', str(a.lines)], root=root, timeout=35)
    elif stage in {'start', 'stop', 'restart'}:
        if stage != 'stop':
            values = private_env(root, '.env.worker')
            if not values.get('OPENAI_API_KEY'):
                raise OpsError('configure_worker_credentials_before_start')
            from configure import missing_collector_credentials
            missing = missing_collector_credentials(root, values)
            if missing:
                raise OpsError('configured_collectors_missing_credentials:' + ','.join(missing))
        control(root, stage)
    elif stage == 'evidence':
        run([python(root), str(root / 'deploy/scripts/capture_cycle_evidence.py'),
             '--root', root, '--cycle', str(a.cycle)], root=root, timeout=110)
    elif stage == 'handoff':
        from context_export import export
        export(root, a.output)
    elif stage == 'resume-collection':
        run([python(root), str(root / 'ops/resume_current_cycle.py'), '--root', root,
             '--cycle', str(a.cycle), '--apply'], root=root, timeout=140)
    elif stage == 'resume-analysis':
        control(root, 'resume-cycle', str(a.cycle), '--minutes', str(a.minutes))
    else:
        raise OpsError('unknown_stage')
    return 0


if __name__ == '__main__':
    os.umask(0o077)
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001 - child errors can include private connection strings
        reason = str(exc) if isinstance(exc, OpsError) else type(exc).__name__
        print('STOP: ' + reason, file=sys.stderr)
        raise SystemExit(1) from None
