#!/usr/bin/env python3
"""Executed as progcons-web: read-only probes without worker credentials."""
from __future__ import annotations

import argparse
import json
import os

from verify import UnixHTTP


def inspect(root):
    from pathlib import Path

    from dotenv import dotenv_values
    from sqlalchemy import create_engine, text

    root = Path(root)
    identity = os.getuid() == 60000 and os.getgid() == 60000 and set(os.getgroups()) <= {60000}
    protected = all(not os.access(root / name, os.R_OK)
                    for name in ('.env.worker', '.env.compose'))
    config = dotenv_values(root / '.env', interpolate=False)
    provider_keys = [k for k, v in config.items() if v and (k.endswith('_API_KEY') or k in {'NAVER_CLIENT_SECRET', 'API_WRITE_TOKEN'})]
    engine = create_engine(config['DATABASE_URL'])
    try:
        with engine.connect() as conn:
            flags = conn.execute(text('SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls '
                                      'FROM pg_roles WHERE rolname=current_user')).one()
            writes = conn.scalar(text("SELECT count(*) FROM pg_tables WHERE schemaname='public' AND "
                "(has_table_privilege(current_user,schemaname||'.'||tablename,'INSERT') OR "
                "has_table_privilege(current_user,schemaname||'.'||tablename,'UPDATE') OR "
                "has_table_privilege(current_user,schemaname||'.'||tablename,'DELETE'))"))
            role_ok = not any(flags) and writes == 0
    finally:
        engine.dispose()
    socket_checks = []
    for path, expected in [('/ready', 200), ('/admin', 401), ('/admin/status', 401)]:
        connection = UnixHTTP('/run/progcons-api/api.sock')
        try:
            connection.request('GET', path)
            response = connection.getresponse()
            socket_checks.append(response.status == expected)
            response.read()
        finally:
            connection.close()
    result = {'identity': identity, 'worker_secrets_unreadable': protected,
              'api_provider_credentials_absent': not provider_keys,
              'api_database_read_only': role_ok, 'socket_checks_pass': all(socket_checks)}
    result['pass'] = all(result.values())
    return result


if __name__ == '__main__':
    from pathlib import Path
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    args = parser.parse_args()
    try:
        result = inspect(args.root)
        print(json.dumps(result))
        raise SystemExit(0 if result['pass'] else 1)
    except Exception as exc:  # noqa: BLE001 - report type only, never connection strings
        print(json.dumps({'pass': False, 'error_type': type(exc).__name__}))
        raise SystemExit(1) from None
