from __future__ import annotations

import http.client
import json
import socket
import subprocess
import urllib.error
import urllib.request

from common import OpsError, save_json


class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__('localhost', timeout=8)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def request(url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(urllib.request.Request(url, method='GET'), timeout=10) as response:
            return response.status, response.read(256000)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(4096)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def verify(root, cfg, out, *, security=False):
    checks = []
    origin = 'https://' + cfg['public_ip']
    for path, expected in [('/', 200), ('/api/health', 200), ('/api/ready', 200),
                           ('/_app/mode', 200), ('/admin', 403), ('/api/admin', 403)]:
        try:
            status, body = request(origin + path)
            ok = status == expected
            extra = {}
            if path == '/api/ready' and ok:
                value = json.loads(body)
                # Actual ready handler returns database=ok in this source.
                ok = value.get('database') == 'ok'
                extra = {'database': value.get('database')}
            if path == '/_app/mode' and ok:
                ok = json.loads(body).get('mode') == 'react'
            checks.append({'check': path, 'status': status, 'expected': expected, 'pass': ok, **extra})
        except (OSError, ValueError) as exc:
            checks.append({'check': path, 'pass': False, 'error_type': type(exc).__name__})
    # Check the socket as the API account; the operator may need a NEW login for group membership.
    probe = subprocess.run(['sudo', '-n', '-u', 'progcons-web', str(root / 'venv/bin/python'),
        str(root / 'ops/verify_local.py'), '--root', str(root)],
        capture_output=True, text=True, timeout=30, check=False)
    try:
        local = json.loads(probe.stdout) if probe.returncode == 0 else {'pass': False, 'reason': 'local_account_probe_failed'}
    except ValueError:
        local = {'pass': False, 'reason': 'local_probe_invalid_output'}
    checks.append({'check': 'service_identity_socket_credentials_db_permissions', **local})
    if security:
        listeners = subprocess.run(['ss', '-lntH'], capture_output=True, text=True, check=True, timeout=10).stdout
        public_internal = []
        for line in listeners.splitlines():
            cols = line.split()
            if len(cols) < 4:
                continue
            address = cols[3]
            host, _, port = address.rpartition(':')
            if port in {'8000', '5432', '6379', '8081', '8787'} and host not in {'127.0.0.1', '[::1]', '::1'}:
                public_internal.append(address)
        checks.append({'check': 'no_public_internal_tcp_listeners', 'pass': not public_internal,
                       'observed_addresses': public_internal, 'external_observer': False})
    passed = all(row.get('pass') is True for row in checks)
    save_json(out / ('security.json' if security else 'verify.json'), {
        'status': 'PASS' if passed else 'FAIL', 'checks': checks,
        'scope': 'deployment boundary and readiness; not full collection/analysis completion',
        'browser_visual_check': False, 'new_inference_calls': 0})
    if not passed:
        raise OpsError('deployment_verification_failed_see_private_report')
    print('Deployment readiness and access boundaries passed; full analysis completion is a separate status')
