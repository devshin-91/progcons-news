from __future__ import annotations

import getpass
import json
import os
import re
import secrets

from common import OpsError, atomic, private_env, save_json, stamp

KEYS = ('OPENAI_API_KEY', 'OPENROUTER_API_KEY', 'GROQ_API_KEY', 'GEMINI_API_KEY',
        'ANTHROPIC_API_KEY', 'GEMINI_PAID_API_KEY', 'NAVER_CLIENT_ID', 'NAVER_CLIENT_SECRET',
        'KAKAO_REST_API_KEY')


def missing_collector_credentials(root, values):
    import yaml

    path = root / 'config/sources.yaml'
    if not path.is_file():
        raise OpsError('collection_source_configuration_missing')
    data = yaml.safe_load(path.read_text())
    sources = data.get('sources', []) if isinstance(data, dict) else data
    required = set()
    for source in sources:
        if not source.get('enabled', True):
            continue
        if source.get('kind') == 'naver':
            required.update(('NAVER_CLIENT_ID', 'NAVER_CLIENT_SECRET'))
        if source.get('kind') == 'daum':
            required.add('KAKAO_REST_API_KEY')
    return sorted(key for key in required if not values.get(key))


def updated(text, values):
    lines = [line for line in text.splitlines()
             if not (m := re.match(r'^\s*(?:export\s+)?([A-Za-z_]\w*)\s*=', line))
             or m[1] not in values]
    return '\n'.join(lines + [k + '=' + str(v) for k, v in values.items()]) + '\n'


def make_files(root, cfg):
    paths = [root / x for x in ('.env.compose', '.env.worker', '.env')]
    if any(p.exists() or p.is_symlink() for p in paths):
        if not all(p.is_file() and not p.is_symlink() for p in paths):
            raise OpsError('partial_environment_refused_no_overwrite')
        for p in paths:
            private_env(root, p.name)
        print('Existing split environments preserved; no key, timing, rights or DB URL changes')
        return
    bootstrap, writer, reader = [secrets.token_hex(32) for _ in range(3)]
    writer_url = f'postgresql+psycopg://progcons:{writer}@127.0.0.1:5432/progcons'
    reader_url = f'postgresql+psycopg://progcons_api:{reader}@127.0.0.1:5432/progcons'
    template = (root / '.env.example').read_text()
    # Explicit values for a NEW deployment reproduce v19/v21/v26 policy.
    overrides = {
        'DATABASE_URL': writer_url, 'POSTGRES_DATABASE_URL': writer_url,
        'REDIS_URL': 'redis://127.0.0.1:6379/0', 'API_WRITE_TOKEN': '',
        'ADMIN_PASSWORD': '', 'RIGHTS_PROFILE': cfg['rights_profile'],
        'LLM_ROUTING_MODE': 'free_first_batch', 'MANAGER_CYCLE_HOURS': 6,
        'MANAGER_FIXED_BRIEFING_SCHEDULE': 'true',
        'CATEGORY_AGENT_TIMEOUT_MINUTES': 180, 'MANAGER_CYCLE_GRACE_MINUTES': 150,
        'MANAGER_CYCLE_RESERVE_MINUTES': 30,
        'ANALYSIS_DISPATCH_CUTOFF_ENABLED': 'true', 'SECONDARY_ANALYSIS_GATE_ENABLED': 'true',
        'SECONDARY_MIN_ARTICLES': 5, 'SECONDARY_MIN_PUBLISHERS': 3,
        'SECONDARY_TOPICS_PER_CYCLE': 2,
        'LLM_LATENCY_POLICY_ENABLED': 'true', 'LLM_OPENAI_DIRECT_ENABLED': 'true',
        'LLM_FREE_TOTAL_SECONDS': 30, 'LLM_FREE_TOTAL_ATTEMPTS': 2,
        'LLM_COMMENT_PART_SIZE': 4, 'LLM_PAID_BACKUP_ENABLED': 'true',
        'LLM_PAID_BACKUP_DAILY_REQUEST_LIMIT': 100,
        'MANAGER_SHARED_DISCOVERY_ENABLED': 'true',
        'GROQ_FREE_PLAN_CONFIRMED': str(cfg['groq_free_plan_confirmed']).lower(),
        'GEMINI_UNBILLED_PROJECT_CONFIRMED': str(cfg['gemini_unbilled_project_confirmed']).lower(),
    }
    # Administrator DB credentials are never retained in the worker template.
    for key in ('POSTGRES_USER', 'POSTGRES_PASSWORD', 'POSTGRES_DB'):
        template = updated(template, {key: ''})
    worker = updated(template, overrides)
    api = '\n'.join([
        'DATABASE_URL=' + reader_url, 'POSTGRES_DATABASE_URL=' + reader_url,
        'REDIS_URL=redis://127.0.0.1:6379/0', 'RIGHTS_PROFILE=' + cfg['rights_profile'],
        'RIGHTS_DATASET_CONFIRMED=false', 'RIGHTS_COMMENTS_CONFIRMED=false',
        'API_WRITE_TOKEN=', 'ADMIN_PASSWORD=',
        'PROGCONS_READ_TRACE_ENABLED=false',
    ]) + '\n'
    operator = '\n'.join([
        'POSTGRES_USER=pgbootstrap', 'POSTGRES_PASSWORD=' + bootstrap,
        'POSTGRES_DB=progcons', 'POSTGRES_BIND_ADDRESS=127.0.0.1', 'POSTGRES_PORT=5432',
        'REDIS_PORT=6379', 'PROGCONS_HTTP_PORT=80', 'PROGCONS_PUBLIC_IP=' + cfg['public_ip'],
    ]) + '\n'
    created = []
    try:
        for p, text in zip(paths, (operator, worker, api)):
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            created.append(p)
            with os.fdopen(fd, 'w') as stream:
                stream.write(text)
    except Exception:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    save_json(root / 'ops/state/new-environment.json', {
        'created_at': stamp(), 'split_credentials': True, 'database_initialized': False})
    print('Created operator/worker/API files with distinct DB credentials; secrets were not printed')


def prompt_keys(root, selected):
    import sys
    if not sys.stdin.isatty():
        raise OpsError('interactive_terminal_required')
    selected = selected or list(KEYS)
    if any(k not in KEYS for k in selected):
        raise OpsError('unsupported_secret_name')
    path = root / '.env.worker'
    private_env(root, '.env.worker')
    before = path.read_bytes()
    values = {}
    for key in selected:
        value = getpass.getpass(key + ' (입력 숨김, 빈 값이면 기존 값 유지): ')
        if not value:
            continue
        if not re.fullmatch(r'[A-Za-z0-9_.:/+@=\-]+', value):
            raise OpsError('unsupported_control_or_interpolation_character_in_key')
        values[key] = value
    if not values:
        print('No credentials changed')
        return
    backup = root / 'logs/cloud-ops-secrets' / stamp() / 'worker-before.env'
    atomic(backup, before)
    if path.read_bytes() != before:
        raise OpsError('worker_environment_changed_during_prompt')
    atomic(path, updated(before.decode(), values))
    print(json.dumps({'updated_names': list(values), 'values_printed': False,
                      'restart_required_if_scheduler_is_running': True}))
