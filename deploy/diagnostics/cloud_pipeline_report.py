#!/usr/bin/env python3
"""Save current publication delays, failed jobs and Batch reasons without inference."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from batchcheck.common import Report, error_details, load_environment, readonly_state
from batchcheck.inputs import readonly_application


def failure_evidence(settings):
    """Recheck retained failed responses locally; never include their text in reports."""
    from batchcheck.audit import schema_registry
    from progcons.gpt_client import StructuredResponseError, _response_result
    from progcons.runtime_logs import RuntimeLog

    if not settings.llm_state_file.is_file():
        return []
    registry, output = schema_registry(), []
    with readonly_state(settings.llm_state_file) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for row in db.execute("SELECT key,status,error,group_id,created,updated,result FROM llm_requests "
                              "WHERE status IN ('failed','backup_failed','backup_unknown') ORDER BY updated DESC LIMIT 30"):
            item = dict(row)
            raw = item.pop('result')
            if 'llm_request_meta' in tables:
                meta = db.execute('SELECT schema_name,model,context FROM llm_request_meta WHERE key=?', (item['key'],)).fetchone()
                if meta:
                    item.update(schema=meta['schema_name'], model=meta['model'], context=json.loads(meta['context'] or '{}'))
            if 'llm_events' in tables:
                item['events'] = [{**dict(r), 'details':json.loads(r['details'])} for r in db.execute(
                    'SELECT * FROM llm_events WHERE request_key=? ORDER BY id DESC LIMIT 4', (item['key'],))]
            if 'llm_paid_attempts' in tables:
                item['paid_attempts'] = [dict(r) for r in db.execute(
                    'SELECT * FROM llm_paid_attempts WHERE request_key=?', (item['key'],))]
            schema = registry.get(item.get('schema'))
            if raw and schema and len(raw) < 2_000_000:
                details = {}
                try:
                    _response_result(json.loads(raw), schema, details)
                    item['local_validation'] = {'status':'schema_valid_domain_checks_not_repeated'}
                except StructuredResponseError as exc:
                    item['local_validation'] = {'reason':exc.reason,
                                                'validation':exc.diagnostics.get('validation'),
                                                'usage':exc.diagnostics.get('usage')}
                except (ValueError, TypeError, KeyError):
                    item['local_validation'] = {'reason':'invalid_stored_response_container'}
            output.append(item)
    return RuntimeLog(settings, 'manager')._redact(output)


def collect(settings, factory):
    from progcons.pipeline_status import pipeline_snapshot

    with readonly_application(factory) as readers:
        snapshot = pipeline_snapshot(settings, readers)
    findings = []
    if settings.category_agents_enabled and settings.manager_fixed_briefing_schedule and settings.manager_cycle_hours == 6:
        local = datetime.now(ZoneInfo(settings.feed_timezone))
        due = local.replace(hour=local.hour//6*6, minute=0, second=0, microsecond=0)
        if not any((c['report'].get('window', {}).get('main_scheduled_at')
                    and datetime.fromisoformat(c['report']['window']['main_scheduled_at']) == due)
                   for c in snapshot['cycles']):
            findings.append({'kind': 'manager_cycle_missing_for_due_edition', 'scheduled_at': due.isoformat()})
    for cycle in snapshot['cycles']:
        pub = cycle.get('publication', {})
        if pub.get('overdue_seconds'):
            findings.append({'kind': 'publication_overdue', 'cycle_id': cycle['cycle_id'], **pub})
        for agent in cycle['agents']:
            for job in agent['pipeline']['jobs']:
                if job['status'] == 'failed':
                    findings.append({'kind': 'analysis_failed', 'cycle_id': cycle['cycle_id'],
                        'category': agent['category'], **job})
    llm = snapshot['llm']
    llm['failed_requests'] = failure_evidence(settings)
    return json.loads(json.dumps({'observed_at': datetime.now(UTC).isoformat(),
        'scope': 'read_only_no_provider_calls_no_resume', 'findings': findings,
        'cycles': snapshot['cycles'], 'llm': llm,
        'main_publications': snapshot.get('main_publications', []),
        'policy': {'routing_mode': settings.llm_routing_mode,
            'batch_completion_window_hours': 24, 'three_hour_completion_guaranteed': False, 'cycle_grace_minutes': settings.manager_cycle_grace_minutes, 'cycle_target_minutes': settings.category_agent_timeout_minutes,
            'paid_backup_enabled': settings.llm_paid_backup_enabled,
            'paid_backup_on_delay_alone': False,
            'batch_wait_limit_seconds': settings.llm_batch_max_wait_seconds,
            'paid_backup_after_confirmed_batch_termination': True}}, default=lambda value: value.isoformat()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args()
    root = args.root.resolve()
    report = Report(root, 'cloud-pipeline-report')
    factory = None
    try:
        settings = load_environment(root, require_openai=False)
        from progcons.db import build_session_factory
        factory = build_session_factory(settings.database_url, create_schema=False)
        payload = collect(settings, factory)
        report.save('PASS', **payload)
        report.event('report_saved', findings=len(payload['findings']),
                     failed_requests=len(payload['llm'].get('failed_requests', [])),
                     report=str(report.path / 'report.json'))
    except Exception as exc:  # noqa: BLE001 - persist safe diagnostic details and return failure
        report.save('FAIL', error=error_details(exc))
        report.event('report_failed', error=error_details(exc))
        return 1
    finally:
        if factory is not None:
            factory.kw['bind'].dispose()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
