"""Real local TLS/Unix probes; no credentials, providers or service control."""
import importlib.util
import socketserver
import ssl
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

TOOL = Path(__file__).resolve().parents[1] / 'deploy/cicd/cicd.py'
SPEC = importlib.util.spec_from_file_location('oracle_delivery', TOOL)
cicd = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cicd)
HOST = 'progcons.example.test'
INDEX = b'<div id="root">synthetic frontend</div>'


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/redirect':
            self.send_response(308)
            self.send_header('Location', 'https://external.invalid/')
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        if self.path.endswith('/ready'):
            self.wfile.write(b'{"status":"ready"}')
        elif self.path == '/_app/mode':
            self.wfile.write(b'{"mode":"react"}')
        elif self.path == '/large':
            self.wfile.write(b'x' * (2 * 1024 * 1024 + 1))
        else:
            self.wfile.write(INDEX)

    def log_message(self, *args):
        pass


@pytest.fixture
def tls_server(tmp_path):
    key = tmp_path / 'key.pem'
    cert = tmp_path / 'cert.pem'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                    '-days', '1', '-keyout', str(key), '-out', str(cert),
                    '-subj', '/CN=' + HOST, '-addext', 'subjectAltName=DNS:' + HOST + ',IP:192.0.2.1'],
                   check=True, capture_output=True)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, cert
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def trust_test_certificate(monkeypatch, cert):
    original = ssl.create_default_context
    monkeypatch.setattr(cicd.ssl, 'create_default_context', lambda: original(cafile=str(cert)))


@pytest.fixture
def unix_server(tmp_path):
    class Server(socketserver.UnixStreamServer):
        pass
    path = tmp_path / 'api.sock'
    server = Server(str(path), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield path
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_real_unix_socket_checks_database_readiness(unix_server):
    config = {'probes': [{'url': 'http://localhost/ready', 'unix_socket': str(unix_server), 'kind': 'ready'}]}
    cicd.probes(config)


def test_verified_https_is_pinned_to_loopback_without_dns_or_proxy(tls_server, monkeypatch):
    port, cert = tls_server
    trust_test_certificate(monkeypatch, cert)
    monkeypatch.setenv('HTTPS_PROXY', 'http://unreachable.invalid:9')
    real_connect = cicd.socket.create_connection
    destinations = []

    def connect(address, *args, **kwargs):
        destinations.append(address)
        assert address == ('127.0.0.1', port)
        return real_connect(address, *args, **kwargs)

    monkeypatch.setattr(cicd.socket, 'create_connection', connect)
    base = f'https://{HOST}:{port}'
    config = {'https_hostname': HOST, 'probes': [
        {'url': base + '/api/ready', 'kind': 'ready'},
        {'url': base + '/_app/mode', 'kind': 'json', 'equals': {'mode': 'react'}}],
        'frontend_url': base + '/'}
    cicd.probes(config, cicd.sha(INDEX))
    assert len(destinations) == 3


def test_untrusted_tls_certificate_is_rejected(tls_server):
    port, _cert = tls_server
    with pytest.raises(ssl.SSLCertVerificationError):
        cicd.read_probe({'https_hostname': HOST}, f'https://{HOST}:{port}/ready')


def test_wrong_tls_hostname_is_rejected(tls_server, monkeypatch):
    port, cert = tls_server
    trust_test_certificate(monkeypatch, cert)
    with pytest.raises(ssl.SSLCertVerificationError):
        cicd.read_probe({'https_hostname': 'wrong.example.test'}, f'https://wrong.example.test:{port}/ready')


def test_tls_redirect_is_rejected_and_never_followed(tls_server, monkeypatch):
    port, cert = tls_server
    trust_test_certificate(monkeypatch, cert)
    config = {'https_hostname': HOST, 'probes': [{'url': f'https://{HOST}:{port}/redirect', 'kind': 'ready'}]}
    with pytest.raises(RuntimeError, match='response/status differs'):
        cicd.probes(config)


def test_tls_frontend_must_match_the_expected_artifact_hash(tls_server, monkeypatch):
    port, cert = tls_server
    trust_test_certificate(monkeypatch, cert)
    config = {'https_hostname': HOST, 'probes': [], 'frontend_url': f'https://{HOST}:{port}/'}
    with pytest.raises(RuntimeError, match='different frontend entry'):
        cicd.probes(config, cicd.sha(b'wrong artifact'))


def test_large_probe_body_is_rejected(unix_server):
    config = {'probes': [{'url': 'http://localhost/large', 'unix_socket': str(unix_server), 'kind': 'status'}]}
    with pytest.raises(RuntimeError, match='response/status differs'):
        cicd.probes(config)


@pytest.mark.parametrize('url', [
    'http://external.example.test/ready', 'https://other.example.test/ready',
    'https://user:password@progcons.example.test/ready', 'https://progcons.example.test/ready#fragment',
    'file:///etc/passwd', 'https://progcons.example.test/ready\nInjected: value',
])
def test_probe_urls_cannot_escape_the_declared_local_target(url):
    with pytest.raises(RuntimeError):
        cicd.validate_probe_url({'https_hostname': HOST}, url)


def test_unix_probe_rejects_socket_symlinks(unix_server, tmp_path):
    link = tmp_path / 'alias.sock'
    link.symlink_to(unix_server)
    with pytest.raises(RuntimeError, match='Canonical local Unix socket'):
        cicd.validate_probe_url({}, 'http://localhost/ready', str(link))


def test_legacy_loopback_url_still_validates():
    cicd.validate_probe_url({}, 'http://127.0.0.1:8000/ready')


def test_ip_certificate_is_verified_with_ip_san_and_loopback_transport(tls_server, monkeypatch):
    port, cert = tls_server
    trust_test_certificate(monkeypatch, cert)
    config = {'https_hostname': '192.0.2.1', 'probes': [
        {'url': f'https://192.0.2.1:{port}/ready', 'kind': 'ready'}]}
    cicd.probes(config)


def test_wrong_ip_san_is_rejected(tls_server, monkeypatch):
    port, cert = tls_server
    trust_test_certificate(monkeypatch, cert)
    with pytest.raises(ssl.SSLCertVerificationError):
        cicd.read_probe({'https_hostname': '192.0.2.2'}, f'https://192.0.2.2:{port}/ready')
