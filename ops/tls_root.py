#!/usr/bin/env python3
"""Issue/reuse an IP certificate and activate the existing TLS Compose topology."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from common import OpsError, atomic, compose, config, run


def install_same(source, target, mode):
    source, target = Path(source), Path(target)
    data = source.read_bytes()
    if target.is_symlink() or (target.exists() and target.read_bytes() != data):
        raise OpsError('existing_certificate_system_file_differs')
    if not target.exists():
        atomic(target, data, mode)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--root', type=Path, required=True)
    p.add_argument('--config', type=Path, required=True)
    a = p.parse_args()
    if os.geteuid() != 0:
        raise OpsError('tls_setup_requires_sudo')
    root = a.root.resolve()
    cfg, _ = config(root, a.config)
    if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', cfg['acme_email']):
        raise OpsError('valid_acme_email_required')
    certbot = Path('/opt/progcons-certbot/bin/certbot')
    if not certbot.exists():
        if Path('/opt/progcons-certbot').exists():
            raise OpsError('partial_certbot_installation_refused')
        run(['python3', '-m', 'venv', '/opt/progcons-certbot'])
        run(['/opt/progcons-certbot/bin/python', '-m', 'pip', 'install',
             'certbot==' + cfg['certbot_version'], '--disable-pip-version-check'], timeout=500)
    result = run([certbot, '--version'], capture=True)
    match = re.search(rb'(\d+)\.(\d+)', result.stdout + result.stderr)
    if match is None or tuple(map(int, match.groups())) < (5, 4):
        raise OpsError('certbot_5_4_or_newer_required_for_ip_webroot')
    cert = Path('/etc/letsencrypt/live/progcons-ip/fullchain.pem')
    if cert.exists():
        run(['openssl', 'x509', '-in', cert, '-noout', '-checkip', cfg['public_ip']])
        run(['openssl', 'x509', '-in', cert, '-noout', '-checkend', '3600'])
        print('Existing IP certificate reused; no forced reissue')
    else:
        # The HTTP bootstrap must already serve this webroot on public TCP 80.
        run([certbot, 'certonly', '--non-interactive', '--agree-tos', '--email', cfg['acme_email'],
             '--webroot', '--webroot-path', '/var/lib/letsencrypt', '--cert-name', 'progcons-ip',
             '--ip-address', cfg['public_ip'], '--required-profile', 'shortlived'], timeout=240)
    overlay = root / 'ops/state/compose.identity.json'
    atomic(overlay, json.dumps({'services': {'nginx': {'environment': {
        'PROGCONS_PUBLIC_IP': cfg['public_ip']}}}}) + '\n', 0o644)
    uid, gid = root.stat().st_uid, root.stat().st_gid
    os.chown(overlay, uid, gid)
    os.chown(overlay.parent, uid, gid)
    run(compose(root, 'config', '--quiet'))
    run(compose(root, 'up', '-d', '--no-build', 'nginx'))
    run(compose(root, 'exec', '-T', 'nginx', 'nginx', '-t'))
    run(['install', '-d', '-m', '0755', '/etc/letsencrypt/renewal-hooks/deploy'])
    install_same(root / 'deploy/scripts/reload_cloud_nginx.sh',
                 '/etc/letsencrypt/renewal-hooks/deploy/progcons-nginx.sh', 0o755)
    for name in ('progcons-cert-renew.service', 'progcons-cert-renew.timer'):
        install_same(root / 'deploy/systemd' / name, Path('/etc/systemd/system') / name, 0o644)
    run(['systemctl', 'daemon-reload'])
    run(['systemctl', 'enable', '--now', 'progcons-cert-renew.timer'])
    run([certbot, 'renew', '--cert-name', 'progcons-ip', '--dry-run'], timeout=240)
    print('TLS, renewal timer and reload hook ready')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - do not print credential-bearing child exceptions
        print('STOP: ' + (str(exc) if isinstance(exc, OpsError) else type(exc).__name__), file=sys.stderr)
        raise SystemExit(1) from None
