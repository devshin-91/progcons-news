#!/usr/bin/env python3
"""Add only the main-edition snapshot table and SELECT for the existing API role."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'diagnostics'))
from batchcheck.common import Report, error_details, load_environment


def upgrade(settings, factory, root):
    from progcons.secret_settings import managed_api_dotenv as dotenv_values
    from sqlalchemy import text
    from sqlalchemy.engine import make_url

    from progcons.models import MainEditionSnapshot

    api = make_url(dotenv_values(root / '.env')['DATABASE_URL'])
    worker = make_url(settings.database_url)
    if (api.host, api.port or 5432, api.database) != (worker.host, worker.port or 5432, worker.database):
        raise RuntimeError('api_and_worker_database_do_not_match')
    engine = factory.kw['bind']
    with engine.begin() as connection:
        MainEditionSnapshot.__table__.create(connection, checkfirst=True)
        if connection.dialect.name == 'postgresql' and api.username != worker.username:
            role = connection.dialect.identifier_preparer.quote(api.username)
            connection.execute(text('GRANT SELECT ON public.main_edition_snapshots TO ' + role))
    return {'table': 'main_edition_snapshots', 'existing_data': 'preserved',
            'api_access': 'select_only', 'provider_calls': 0}


def main():
    root = Path(__file__).resolve().parents[2]
    from install_provider_patch import ensure_paused
    ensure_paused()
    report = Report(root, 'upgrade-main-publication')
    factory = None
    try:
        settings = load_environment(root, require_openai=False)
        from progcons.db import build_session_factory
        factory = build_session_factory(settings.database_url, create_schema=False)
        result = upgrade(settings, factory, root)
        report.save('PASS', **result)
        report.event('schema_ready', **result)
    except Exception as exc:  # noqa: BLE001 - connection errors may contain private settings
        report.save('FAIL', error=error_details(exc))
        report.event('schema_failed', error=error_details(exc))
        return 1
    finally:
        if factory:
            factory.kw['bind'].dispose()
    print(json.dumps({'status': 'PASS', 'report': str(report.path / 'report.json')}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
