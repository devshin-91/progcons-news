from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

from common import OpsError, compose, private_env, save_json, stamp, worker_environment


def database_values(root):
    from sqlalchemy.engine import make_url
    operator = private_env(root, '.env.compose')
    worker = private_env(root, '.env.worker')
    api = private_env(root, '.env')
    urls = [make_url(values['DATABASE_URL']) for values in (worker, api)]
    for url in urls:
        if (url.drivername, url.host, url.port, url.database) != (
                'postgresql+psycopg', '127.0.0.1', 5432, 'progcons') or not url.password:
            raise OpsError('unexpected_database_target')
    if [u.username for u in urls] != ['progcons', 'progcons_api']:
        raise OpsError('expected_separate_writer_and_reader_roles')
    if operator.get('POSTGRES_USER') != 'pgbootstrap' or operator.get('POSTGRES_DB') != 'progcons':
        raise OpsError('unexpected_database_bootstrap_role')
    if len({urls[0].password, urls[1].password, operator.get('POSTGRES_PASSWORD')}) != 3:
        raise OpsError('database_passwords_must_be_distinct')
    return operator, urls


def prepare(root, cfg):
    import psycopg
    from psycopg import sql
    from sqlalchemy import create_engine

    marker = root / 'ops/state/database-ready.json'
    if not (root / 'ops/state/new-environment.json').is_file():
        raise OpsError('database_bootstrap_is_for_this_new_deployment_only')
    operator, urls = database_values(root)
    connect = {'host': '127.0.0.1', 'port': 5432, 'dbname': 'progcons', 'connect_timeout': 10}
    expected = (False, False, False, False, False, True)
    with psycopg.connect(**connect, user='pgbootstrap', password=operator['POSTGRES_PASSWORD']) as admin:
        count = admin.execute("SELECT count(*) FROM pg_tables WHERE schemaname='public'").fetchone()[0]
        if count and not marker.is_file():
            raise OpsError('nonempty_database_refused_no_initialize_or_restore')
        if marker.is_file():
            if not count:
                raise OpsError('database_marker_exists_but_database_is_empty')
            print('Existing completed bootstrap preserved; verifying credentials and grants')
        for url in urls:
            row = admin.execute('SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls,rolcanlogin '
                                'FROM pg_roles WHERE rolname=%s', (url.username,)).fetchone()
            if row is None:
                admin.execute(sql.SQL('CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
                    'NOREPLICATION NOBYPASSRLS PASSWORD {}').format(sql.Identifier(url.username), sql.Literal(url.password)))
            elif row != expected:
                raise OpsError('existing_database_role_has_unexpected_privileges')
            memberships = admin.execute('SELECT count(*) FROM pg_auth_members '
                'WHERE member=(SELECT oid FROM pg_roles WHERE rolname=%s)', (url.username,)).fetchone()[0]
            if memberships:
                raise OpsError('unexpected_database_role_membership')
            admin.execute(sql.SQL('GRANT CONNECT ON DATABASE progcons TO {}').format(sql.Identifier(url.username)))
        admin.execute('REVOKE CREATE ON SCHEMA public FROM PUBLIC')
        admin.execute('GRANT USAGE,CREATE ON SCHEMA public TO progcons')
        admin.execute('GRANT USAGE ON SCHEMA public TO progcons_api')
        admin.execute('ALTER ROLE progcons_api IN DATABASE progcons SET default_transaction_read_only=on')
    # Existing mismatched passwords are never silently rotated.
    for url in urls:
        with psycopg.connect(**connect, user=url.username, password=url.password) as db:
            db.execute('SELECT 1')
    if not marker.is_file():
        if cfg['database_mode'] == 'restore':
            backup = Path(cfg['database_backup']).resolve()
            if not backup.is_file() or backup.is_symlink():
                raise OpsError('database_backup_missing')
            subprocess.run(compose(root, 'exec', '-T', 'db', 'pg_restore', '--list'),
                stdin=backup.open('rb'), stdout=subprocess.DEVNULL, check=True, timeout=60)
            with backup.open('rb') as stream:
                subprocess.run(compose(root, 'exec', '-T', 'db', 'pg_restore', '--no-owner', '--no-acl',
                    '--role=progcons', '--exit-on-error', '-U', 'pgbootstrap', '-d', 'progcons'),
                    stdin=stream, check=True, timeout=600)
        # Current metadata only adds absent tables after an empty-target restore.
        # It does not drop tables, migrate incompatible columns or erase rows.
        import sys
        sys.path.insert(0, str(root / 'src'))
        from sqlalchemy import inspect

        from progcons.models import Base
        engine = create_engine(urls[0])
        try:
            Base.metadata.create_all(engine)
            inspector = inspect(engine)
            for table in Base.metadata.sorted_tables:
                present = {c['name'] for c in inspector.get_columns(table.name)}
                if set(table.columns.keys()) - present:
                    raise OpsError('restored_schema_missing_current_columns_use_compatible_backup')
        finally:
            engine.dispose()
        if cfg['database_mode'] == 'restore':
            restore_router(root, Path(cfg['router_backup']).resolve())
    with psycopg.connect(**connect, user='pgbootstrap', password=operator['POSTGRES_PASSWORD']) as admin:
        admin.execute('GRANT SELECT ON ALL TABLES IN SCHEMA public TO progcons_api')
        admin.execute('ALTER DEFAULT PRIVILEGES FOR ROLE progcons IN SCHEMA public GRANT SELECT ON TABLES TO progcons_api')
        invalid = admin.execute("SELECT count(*) FROM pg_tables WHERE schemaname='public' AND "
            "(has_table_privilege('progcons_api',schemaname||'.'||tablename,'INSERT') OR "
            "has_table_privilege('progcons_api',schemaname||'.'||tablename,'UPDATE') OR "
            "has_table_privilege('progcons_api',schemaname||'.'||tablename,'DELETE'))").fetchone()[0]
        if invalid:
            raise OpsError('api_database_write_privilege_detected')
        count = admin.execute("SELECT count(*) FROM pg_tables WHERE schemaname='public'").fetchone()[0]
    save_json(marker, {'status': 'ready', 'mode': cfg['database_mode'], 'public_tables': count,
                       'data_reset': False, 'api_permissions': 'SELECT only', 'observed_at': stamp()})
    print('Database ready; reader has no INSERT/UPDATE/DELETE privilege')


def router_path(root):
    env = worker_environment(root)
    old = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(env)
        from progcons.config import Settings
        return Path(Settings().llm_state_file).resolve()
    finally:
        os.environ.clear()
        os.environ.update(old)


def restore_router(root, source):
    target = router_path(root)
    if not source.is_file() or source.is_symlink() or not target.is_relative_to(root):
        raise OpsError('invalid_router_backup_or_target')
    if target.exists() or Path(str(target) + '-wal').exists():
        raise OpsError('router_restore_requires_absent_destination_no_overwrite')
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True) as saved, sqlite3.connect(target) as destination:
            if saved.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise OpsError('router_backup_integrity_failed')
            saved.backup(destination)
        target.chmod(0o600)
    except Exception:
        target.unlink(missing_ok=True)
        raise


def backup(root, out):
    directory = out / 'private-backup'
    directory.mkdir(mode=0o700)
    dump = directory / 'postgres.dump'
    with dump.open('wb') as stream:
        dump.chmod(0o600)
        subprocess.run(compose(root, 'exec', '-T', 'db', 'pg_dump', '-U', 'pgbootstrap',
            '-d', 'progcons', '--format=custom', '--no-owner', '--no-acl'),
            stdout=stream, check=True, timeout=600)
    with dump.open('rb') as stream:
        subprocess.run(compose(root, 'exec', '-T', 'db', 'pg_restore', '--list'), stdin=stream,
            stdout=subprocess.DEVNULL, check=True, timeout=60)
    for name in ('.env.compose', '.env.worker', '.env', '.admin-password'):
        source = root / name
        if source.is_symlink():
            raise OpsError('secret_backup_symlink_refused')
        if source.is_file():
            shutil.copy2(source, directory / name)
            (directory / name).chmod(0o600)
    # SQLite backup API includes committed WAL pages; copying the .db file does not.
    state = router_path(root)
    state_saved = False
    if state.is_file():
        with sqlite3.connect(state.as_uri() + '?mode=ro', uri=True) as source, sqlite3.connect(directory / 'llm-router.sqlite3') as target:
            source.backup(target)
        (directory / 'llm-router.sqlite3').chmod(0o600)
        state_saved = True
    files = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in directory.iterdir() if f.is_file()}
    save_json(directory / 'manifest.json', {
        'root': str(root), 'created_at': stamp(), 'sha256': files,
        'router_state_saved': state_saved, 'contains_private_credentials': True,
        'consistency': 'PostgreSQL dump and SQLite are individually consistent, not one distributed snapshot',
        'remote_paid_outcomes_must_be_reconciled_before_resuming': True})
    print('Private backup: ' + str(directory))
