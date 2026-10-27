"""OS keyring/systemd credential source. No values are copied into os.environ."""
from __future__ import annotations

import json
import os
import re
import stat
import uuid
from pathlib import Path

CREDENTIAL = 'progcons-secrets'
MAX_BYTES = 128 * 1024
FIELDS = frozenset(('database_url','postgres_database_url','migration_source_url','redis_url',
    'naver_client_id','naver_client_secret','kakao_rest_api_key','openai_api_key',
    'anthropic_api_key','gemini_paid_api_key','openrouter_api_key','groq_api_key','gemini_api_key',
    'admin_password','admin_password_file','api_write_token'))
ENV_NAMES = frozenset(n.upper() for n in FIELDS) | {'POSTGRES_PASSWORD','POSTGRES_USER','POSTGRES_DB',
    'DB_PASSWORD','DB_USER','DB_NAME','DATABASE_PASSWORD','DATABASE_USER','DATABASE_NAME'}
NATIVE_BACKENDS = frozenset(('keyring.backends.Windows.WinVaultKeyring',
    'keyring.backends.SecretService.Keyring','keyring.backends.macOS.Keyring'))


class SecretStoreError(RuntimeError):
    """Codes and field names only; never wrap an exception containing its input."""


def validate_profile(profile):
    if not isinstance(profile,str) or not re.fullmatch(r'(operations|experiment)\.(api|worker)',profile):
        raise SecretStoreError('secret_profile_invalid')
    return profile


def decode(raw,profile,*,require_database=True):
    try:
        if isinstance(raw,bytes):raw=raw.decode('utf-8')
        if len(raw.encode('utf-8')) > MAX_BYTES:raise ValueError()
        value=json.loads(raw)
        if (not isinstance(value,dict) or value.get('version') != 1 or value.get('profile') != profile
                or not isinstance(value.get('values'),dict)):
            raise ValueError()
        values=value['values']
        if any(k not in FIELDS or (v is not None and not isinstance(v,str)) for k,v in values.items()):
            raise ValueError()
    except (ValueError,UnicodeError,TypeError,AttributeError):
        raise SecretStoreError('secret_payload_invalid') from None
    if require_database and not values.get('database_url'):
        raise SecretStoreError('secret_missing:database_url')
    return values


def encode(profile,values):
    validate_profile(profile)
    raw=json.dumps({'version':1,'profile':profile,'values':values},ensure_ascii=False)
    decode(raw,profile,require_database=False)
    return raw


def native_keyring():
    try:
        import keyring
        backend=keyring.get_keyring()
        name=type(backend).__module__+'.'+type(backend).__name__
    except Exception:  # noqa: BLE001 - native backend discovery errors must not expose secret input
        raise SecretStoreError('keyring_backend_unavailable') from None
    if name not in NATIVE_BACKENDS:
        raise SecretStoreError('keyring_native_backend_required')
    return backend


def keyring_read(profile,*,require_database=True):
    profile=validate_profile(profile)
    try:
        backend=native_keyring()
        raw=backend.get_password('progcons.'+profile,'manifest')
    except SecretStoreError:raise
    except Exception:  # noqa: BLE001 - backend-specific errors must be sanitized
        raise SecretStoreError('keyring_locked_or_unavailable') from None
    if raw is None:raise SecretStoreError('keyring_profile_missing')
    try:
        manifest=json.loads(raw);generation=manifest['generation']
        if (manifest.get('version')!=1 or manifest.get('profile')!=profile
                or not re.fullmatch(r'[0-9a-f]{32}',generation)
                or not isinstance(manifest.get('fields'),list) or not isinstance(manifest.get('null_fields'),list)
                or any(k not in FIELDS for k in manifest['fields']+manifest['null_fields'])):
            raise ValueError()
        values={name:None for name in manifest['null_fields']}
        for name in manifest['fields']:
            value=backend.get_password('progcons.'+profile+'.'+generation+'.'+name,'secret')
            if not isinstance(value,str):raise TypeError()
            values[name]=value
    except Exception:  # noqa: BLE001 - malformed manifests and backend errors must be sanitized
        raise SecretStoreError('keyring_payload_unavailable') from None
    return decode(encode(profile,values),profile,require_database=require_database)


def keyring_write(profile,values):
    profile=validate_profile(profile);encode(profile,values)
    try:
        backend=native_keyring()
        generation=uuid.uuid4().hex
        # One native item per field avoids Windows CredentialBlob size limits.
        names=[];nulls=[]
        for name,value in values.items():
            if value is None:nulls.append(name);continue
            if type(backend).__module__=='keyring.backends.Windows' and len(value.encode('utf-16-le'))>2400:
                raise SecretStoreError('keyring_field_too_large:'+name)
            service='progcons.'+profile+'.'+generation+'.'+name
            backend.set_password(service,'secret',value)
            if backend.get_password(service,'secret')!=value:raise SecretStoreError('keyring_write_verification_failed')
            names.append(name)
        raw=json.dumps({'version':1,'profile':profile,'generation':generation,'fields':names,'null_fields':nulls})
        # Commit the generation only after every item has passed readback.
        backend.set_password('progcons.'+profile,'manifest',raw)
        if backend.get_password('progcons.'+profile,'manifest')!=raw:raise SecretStoreError('keyring_write_verification_failed')
    except SecretStoreError:raise
    except Exception:  # noqa: BLE001 - backend-specific write errors must be sanitized
        raise SecretStoreError('keyring_write_failed') from None


def credential_read(profile):
    validate_profile(profile)
    directory=os.environ.get('CREDENTIALS_DIRECTORY')
    if not directory:raise SecretStoreError('systemd_credential_context_required')
    path=Path(directory)/CREDENTIAL
    try:
        fd=os.open(path,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0))
        with os.fdopen(fd,'rb') as stream:
            info=os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o007:
                raise SecretStoreError('credential_file_permissions_invalid')
            raw=stream.read(MAX_BYTES+1)
    except SecretStoreError:raise
    except OSError:raise SecretStoreError('systemd_credential_unavailable') from None
    return decode(raw,profile)


def selectors(dotenv_source):
    # Selector values are references, never authentication values.
    raw=getattr(dotenv_source,'env_vars',{})
    def read(name,default=None):
        return os.environ.get(name) or raw.get(name.lower()) or raw.get(name) or default
    backend=read('PROGCONS_SECRET_BACKEND')
    if not backend:
        backend='systemd' if os.environ.get('CREDENTIALS_DIRECTORY') else 'legacy'
    if backend not in {'legacy','systemd','keyring'}:raise SecretStoreError('secret_backend_invalid')
    profile=read('PROGCONS_SECRET_PROFILE','operations.worker')
    if backend != 'legacy':validate_profile(profile)
    return backend,profile


def configure(Settings):
    if getattr(Settings,'_progcons_secret_source_v52',False):return
    original=Settings.settings_customise_sources
    @classmethod
    def sources(cls,settings_cls,init_settings,env_settings,dotenv_settings,file_secret_settings):
        backend,profile=selectors(dotenv_settings)
        if backend=='legacy':
            return original(settings_cls,init_settings,env_settings,dotenv_settings,file_secret_settings)
        values=credential_read(profile) if backend=='systemd' else keyring_read(profile)
        values={k:v for k,v in values.items() if k in settings_cls.model_fields}
        def filtered(source):
            def result():return {k:v for k,v in source().items() if k.lower() not in FIELDS}
            return result
        # Init is trusted in-process configuration, including existing spawned
        # workers' Settings payloads. Environment/dotenv cannot override secrets.
        return (init_settings,lambda:values,filtered(env_settings),filtered(dotenv_settings),filtered(file_secret_settings))
    Settings.settings_customise_sources=sources
    Settings.model_config['hide_input_in_errors']=True
    for name in FIELDS:
        if name in Settings.model_fields:Settings.model_fields[name].repr=False
    Settings.model_rebuild(force=True)
    Settings._progcons_secret_source_v52=True


def managed_dotenv(path):
    """Compatibility for maintenance consumers; operator credentials are opt-in."""
    from dotenv import dotenv_values
    path=Path(path)
    ordinary=dict(dotenv_values(path,interpolate=False))
    backend=os.environ.get('PROGCONS_SECRET_BACKEND') or ordinary.get('PROGCONS_SECRET_BACKEND','legacy')
    if backend=='legacy':return ordinary
    if backend!='systemd':raise SecretStoreError('maintenance_requires_systemd_credentials')
    directory=os.environ.get('CREDENTIALS_DIRECTORY')
    if not directory:raise SecretStoreError('systemd_credential_context_required')
    try:
        if path.name=='.env.compose':
            from io import StringIO
            raw=(Path(directory)/'progcons-compose-env').read_text()
            return dict(dotenv_values(stream=StringIO(raw),interpolate=False))
        payload=json.loads((Path(directory)/CREDENTIAL).read_text())
        saved=payload.get('compat',{}).get(path.name,{})
        return {**ordinary,**saved}
    except (OSError, ValueError, TypeError, AttributeError):
        raise SecretStoreError('maintenance_credential_unavailable') from None


def managed_api_dotenv(path):
    """Read-only API identity for the existing schema-grant maintenance task."""
    result=managed_dotenv(path)
    if os.environ.get('PROGCONS_SECRET_BACKEND')=='systemd':
        try:
            payload=json.loads((Path(os.environ['CREDENTIALS_DIRECTORY'])/CREDENTIAL).read_text())
            result.update(payload.get('compat_api',{}).get(Path(path).name,{}))
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            raise SecretStoreError('api_identity_credential_unavailable') from None
    return result


def protect_environment_loader(loader):
    """Legacy diagnostic loaders must not leave secret env exports behind."""
    from functools import wraps
    @wraps(loader)
    def wrapped(*args,**kwargs):
        try:return loader(*args,**kwargs)
        finally:
            if os.environ.get('PROGCONS_SECRET_BACKEND') in {'systemd','keyring'}:
                for name in ENV_NAMES:os.environ.pop(name,None)
    return wrapped
