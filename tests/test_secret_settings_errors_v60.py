"""Credential failures expose stable codes without backend input values."""
import json
import sys
import traceback
from types import SimpleNamespace

import pytest

from progcons import secret_settings as secrets

PROFILE = 'operations.worker'
PRIVATE = 'synthetic-private-value-v60'


def fail_backend(*args, **kwargs):
    raise RuntimeError(PRIVATE)


def assert_sanitized(operation, code):
    with pytest.raises(secrets.SecretStoreError, match=f'^{code}$') as caught:
        operation()
    assert PRIVATE not in ''.join(traceback.format_exception(caught.value))


def test_native_backend_discovery_sanitizes_plugin_errors(monkeypatch):
    monkeypatch.setitem(sys.modules, 'keyring', SimpleNamespace(get_keyring=fail_backend))
    assert_sanitized(secrets.native_keyring, 'keyring_backend_unavailable')


def test_keyring_manifest_read_sanitizes_backend_errors(monkeypatch):
    monkeypatch.setattr(secrets, 'native_keyring', lambda: SimpleNamespace(get_password=fail_backend))
    assert_sanitized(lambda: secrets.keyring_read(PROFILE), 'keyring_locked_or_unavailable')


@pytest.mark.parametrize('stored_value', [None, 123])
def test_keyring_field_types_fail_with_the_same_public_code(monkeypatch, stored_value):
    manifest = json.dumps({'version': 1, 'profile': PROFILE, 'generation': 'a' * 32,
                           'fields': ['database_url'], 'null_fields': []})
    backend = SimpleNamespace(get_password=lambda service, user: manifest if user == 'manifest' else stored_value)
    monkeypatch.setattr(secrets, 'native_keyring', lambda: backend)
    assert_sanitized(lambda: secrets.keyring_read(PROFILE), 'keyring_payload_unavailable')


def test_keyring_field_read_sanitizes_backend_errors(monkeypatch):
    manifest = json.dumps({'version': 1, 'profile': PROFILE, 'generation': 'a' * 32,
                           'fields': ['database_url'], 'null_fields': []})

    def read(service, user):
        if user == 'manifest':
            return manifest
        return fail_backend()

    monkeypatch.setattr(secrets, 'native_keyring', lambda: SimpleNamespace(get_password=read))
    assert_sanitized(lambda: secrets.keyring_read(PROFILE), 'keyring_payload_unavailable')


def test_keyring_write_sanitizes_backend_errors(monkeypatch):
    monkeypatch.setattr(secrets, 'native_keyring', lambda: SimpleNamespace(set_password=fail_backend))
    assert_sanitized(lambda: secrets.keyring_write(PROFILE, {'database_url': PRIVATE}), 'keyring_write_failed')


def test_keyring_round_trip_preserves_strings_and_optional_nulls(monkeypatch):
    stored = {}
    backend = SimpleNamespace(
        set_password=lambda service, user, value: stored.__setitem__((service, user), value),
        get_password=lambda service, user: stored.get((service, user)),
    )
    monkeypatch.setattr(secrets, 'native_keyring', lambda: backend)
    values = {'database_url': 'sqlite:///synthetic.db', 'openai_api_key': None}
    secrets.keyring_write(PROFILE, values)
    assert secrets.keyring_read(PROFILE) == values


@pytest.mark.parametrize('reader,expected', [
    (secrets.managed_dotenv, 'worker'), (secrets.managed_api_dotenv, 'api'),
])
def test_valid_maintenance_payload_preserves_compatibility_precedence(
    tmp_path, monkeypatch, reader, expected,
):
    monkeypatch.setenv('PROGCONS_SECRET_BACKEND', 'systemd')
    monkeypatch.setenv('CREDENTIALS_DIRECTORY', str(tmp_path))
    (tmp_path / secrets.CREDENTIAL).write_text(json.dumps({
        'compat': {'.env': {'OPTION': 'worker'}},
        'compat_api': {'.env': {'OPTION': 'api'}},
    }))
    env_file = tmp_path / '.env'
    env_file.write_text('OPTION=ordinary\nUNCHANGED=yes\n')
    assert reader(env_file) == {'OPTION': expected, 'UNCHANGED': 'yes'}


@pytest.mark.parametrize('reader,code', [
    (secrets.managed_dotenv, 'maintenance_credential_unavailable'),
    (secrets.managed_api_dotenv, 'api_identity_credential_unavailable'),
])
@pytest.mark.parametrize('payload', [PRIVATE, '[]', '{"compat": [], "compat_api": []}',
                                     '{"compat": {".env": 7}, "compat_api": {".env": 7}}'])
def test_maintenance_rejects_malformed_credentials_without_leaking_input(
    tmp_path, monkeypatch, reader, code, payload,
):
    monkeypatch.setenv('PROGCONS_SECRET_BACKEND', 'systemd')
    monkeypatch.setenv('CREDENTIALS_DIRECTORY', str(tmp_path))
    (tmp_path / secrets.CREDENTIAL).write_text(payload)
    env_file = tmp_path / '.env'
    env_file.write_text('# ordinary settings only\n')
    if reader is secrets.managed_api_dotenv:
        monkeypatch.setattr(secrets, 'managed_dotenv', lambda path: {})
    assert_sanitized(lambda: reader(env_file), code)


def test_api_maintenance_missing_context_keeps_a_sanitized_error(tmp_path, monkeypatch):
    monkeypatch.setenv('PROGCONS_SECRET_BACKEND', 'systemd')
    monkeypatch.delenv('CREDENTIALS_DIRECTORY', raising=False)
    monkeypatch.setattr(secrets, 'managed_dotenv', lambda path: {})
    assert_sanitized(lambda: secrets.managed_api_dotenv(tmp_path / '.env'),
                     'api_identity_credential_unavailable')


@pytest.mark.parametrize('reader,code', [
    (secrets.managed_dotenv, 'maintenance_credential_unavailable'),
    (secrets.managed_api_dotenv, 'api_identity_credential_unavailable'),
])
def test_maintenance_missing_credential_file_keeps_a_sanitized_error(
    tmp_path, monkeypatch, reader, code,
):
    monkeypatch.setenv('PROGCONS_SECRET_BACKEND', 'systemd')
    monkeypatch.setenv('CREDENTIALS_DIRECTORY', str(tmp_path))
    env_file = tmp_path / '.env'
    env_file.write_text('# ordinary settings only\n')
    if reader is secrets.managed_api_dotenv:
        monkeypatch.setattr(secrets, 'managed_dotenv', lambda path: {})
    assert_sanitized(lambda: reader(env_file), code)
