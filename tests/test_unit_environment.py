"""Unit tests load no operational credentials and never call a live provider."""
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import httpx
import pytest

from progcons.config import PROJECT_ROOT, Settings
from progcons.secret_settings import SecretStoreError


def test_live_http_transport_fails_immediately_without_dns_or_retries():
    with (
        httpx.Client() as client,
        pytest.raises(pytest.fail.Exception, match='Unmocked HTTP transport'),
    ):
        client.get('https://external.invalid/never-send')


def test_mock_transport_accepts_provider_urls_without_network():
    seen = []
    def response(request):
        seen.append(request.url.host)
        return httpx.Response(200, json={'synthetic': True})
    with httpx.Client(transport=httpx.MockTransport(response)) as client:
        assert client.get('https://api.openai.com/synthetic').json() == {'synthetic': True}
    assert seen == ['api.openai.com']


def test_local_test_server_remains_usable():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'test-only')
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(trust_env=False) as client:
            assert client.get(f'http://127.0.0.1:{server.server_port}/', timeout=2).text == 'test-only'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_database_is_temporary_without_overriding_default_project_paths():
    settings = Settings(_env_file=None)
    assert 'progcons-pytest-' in settings.database_url
    assert settings.comment_inbox_dir == PROJECT_ROOT / 'data/comment_inbox'
    assert settings.local_postgres_backup_dir == PROJECT_ROOT / 'backups'
    assert settings.openai_api_key is None and settings.anthropic_api_key is None
    assert 'CREDENTIALS_DIRECTORY' not in os.environ


def test_explicit_secure_backend_still_requires_real_credential_context(monkeypatch):
    monkeypatch.setenv('PROGCONS_SECRET_BACKEND', 'systemd')
    monkeypatch.delenv('CREDENTIALS_DIRECTORY', raising=False)
    with pytest.raises(SecretStoreError, match='systemd_credential_context_required'):
        Settings(_env_file=None)
