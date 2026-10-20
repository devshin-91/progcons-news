"""Deterministic targets and conservative comparison gates; standard library only."""
from __future__ import annotations
import hashlib
import json
import math
import re
import statistics
from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from pathlib import Path
from simulation_model import ui_plan, validate_base_url

VERSION = '2026-10-18.2'
RESPONSE_HASH_VERSION = 'utc-iso-v1'
HOME_QUERY = '/home?briefing_date={day}&top_limit=5&category_limit=100&ready_only=true'


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def normalize_response(value):
    """Canonicalize timestamps without removing any response fields.

    As in existing API/local parity checks, naive database timestamps mean UTC.
    Plan checksums themselves still use the exact serialized plan.
    """
    if isinstance(value, datetime):
        stamp = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return stamp.isoformat(timespec='microseconds')
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: normalize_response(item) for key, item in value.items()}
    if isinstance(value, list):
        return [normalize_response(item) for item in value]
    if isinstance(value, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?', value):
        try:
            return normalize_response(datetime.fromisoformat(value))
        except ValueError:
            pass
    return value


def response_digest(value):
    return digest(normalize_response(value))


def plan_digest(plan):
    return digest({k: v for k, v in plan.items() if k != 'plan_sha256'})


def checked_plan(plan):
    if plan.get('schema') != 1 or plan.get('plan_sha256') != plan_digest(plan):
        raise ValueError('invalid plan checksum/schema')
    if plan.get('response_hash_version') != RESPONSE_HASH_VERSION:
        raise ValueError('old response hash format; update both machines and create a new plan')
    if not plan.get('visits') or not plan.get('resources') or not plan.get('backend_version'):
        raise ValueError('empty workload/response evidence')
    return plan


def make_plan(home, pages, *, day, backend_version, visits=12, timeline=180, users=5, seed=42, dwell=None):
    if not 1 <= users <= 100 or not 1 <= visits <= 10000 or not 0 < timeline <= 86400:
        raise ValueError('bounded positive users/visits/timeline required')
    if dwell is not None and (not math.isfinite(dwell) or not 0 <= dwell <= 3600):
        raise ValueError('dwell must be finite in [0,3600]')
    categories = home.get('all_categories', home.get('categories', {}))
    targets = {}
    for key in home.get('menu_order', categories):
        for row in categories.get(key, []):
            page = pages.get(str(row['topic_id']))
            if page and page.get('opinion') and page['opinion'].get('keyword_impacts'):
                targets[key] = {'menu': key, 'topic': row['topic_id'], 'label': page['topic']['label']}
                break
    if not targets:
        raise ValueError('need at least one published detail with stored keywords')
    editions = home.get('briefings', {})
    available = [k for k, v in editions.items() if v.get('available')]
    slot = max(available, key=lambda k: editions[k].get('opens_at', '')) if available else 'morning'
    import random
    rng = random.Random(seed)
    specs = ui_plan('growth', visits, timeline, seed, dwell_override=dwell)
    rows = []
    for spec in specs:
        target = targets[rng.choice(list(targets))]
        rows.append({**spec.__dict__, **target,
                     'actions': ['home', 'menu', 'detail_full', 'sources', 'graph', 'back']
                     if spec.persona in {'deep_reader', 'explorer'} else ['home']})
    resources = {'home': response_digest(home), **{f'page:{v["topic"]}': response_digest(pages[str(v['topic'])]) for v in targets.values()}}
    plan = {'schema': 1, 'runner_version': VERSION, 'backend_version': backend_version,
            'response_hash_version': RESPONSE_HASH_VERSION,
            'date': day, 'slot': slot, 'theme': 'light', 'users': users, 'seed': seed,
            'timeline_seconds': timeline, 'detail_contract': 'stored-facts-perspectives-comments-keywords',
            'visits': rows, 'resources': resources}
    plan['plan_sha256'] = plan_digest(plan)
    return plan


def expected_targets(plan):
    return [[spec['visit'],action,'top' if action=='home' else spec['menu'],spec['topic'] if action in {'detail_full','sources','graph'} else None] for spec in plan['visits'] for action in spec['actions']]


def stats(values):
    if not values:
        return {'samples': 0, 'mean': None, 'p50': None, 'p95': None, 'p99': None}
    values = sorted(values)
    return {'samples': len(values), 'mean': round(statistics.mean(values), 3),
            **{f'p{p}': round(values[max(0, math.ceil(len(values)*p/100)-1)], 3) for p in (50, 95, 99)}}


def read_jsonl(path):
    with Path(path).open(encoding='utf-8') as handle:
        return [json.loads(line) for line in handle if line.strip()]


def compare_runs(folders, *, server_reads=None, server_screens=None):
    summaries, events = [], []
    issues = []
    for folder in folders:
        folder = Path(folder)
        s = json.loads((folder/'summary.json').read_text(encoding='utf-8'))
        plan=checked_plan(json.loads((folder/'plan.json').read_text(encoding='utf-8')))
        if s.get('plan_sha256')!=plan['plan_sha256']:issues.append('summary/plan checksum mismatch')
        e = read_jsonl(folder/'events.jsonl')
        summaries.append(s); events.append(e)
        if not s.get('completed') or s.get('visit_failures') or s.get('skipped_capacity') or s.get('cleanup_errors'):
            issues.append(f'{s.get("run_label")}: failed/skipped/incomplete run')
        if not s.get('responses_stable') or not s.get('server_evidence_valid'):
            issues.append(f'{s.get("run_label")}: response/server preflight evidence failed')
        if any(row.get('status') != 'ok' for row in e):
            issues.append(f'{s.get("run_label")}: failed browser action')
        actual = Counter((r['visit'], r['action']) for r in e)
        expected = Counter(tuple(x) for x in s.get('expected_actions', []))
        if not expected or actual != expected:
            issues.append(f'{s.get("run_label")}: missing/duplicate/unplanned actions')
        actual_targets=Counter((r['visit'],r['action'],r.get('menu'),r.get('topic')) for r in e)
        if actual_targets!=Counter(tuple(t) for t in expected_targets(plan)):
            issues.append(f'{s.get("run_label")}: actual menu/topic targets differ from plan')
        if not s.get('cache_window_valid'):
            issues.append(f'{s.get("run_label")}: preflight TTL did not cover full measured window')
    if {s.get('variant') for s in summaries} != {'streamlit', 'react'}:
        issues.append('need both streamlit and react runs')
    for key in ('plan_sha256', 'backend_version', 'browser_version', 'browser_settings', 'resources', 'cache_generation_sha256'):
        values = [s.get(key) for s in summaries]
        if any(v is None for v in values) or len({digest(v) for v in values}) != 1:
            issues.append(f'different/missing {key}')
    builds = [s.get('react_build') for s in summaries if s.get('variant') == 'react']
    if not builds or any(not b for b in builds) or len({digest(b) for b in builds}) != 1:
        issues.append('React build identity missing/different')
    reads = {r['trace_id']: r for r in read_jsonl(server_reads)} if server_reads else {}
    screens = {r['render_id']: r for r in read_jsonl(server_screens)} if server_screens else {}
    if not reads or not screens:
        issues.append('server read/screen logs required to verify actual read paths and cache-only condition')
    joined = Counter();configs=set()
    for s, rows in zip(summaries, events):
        for row in rows:
            if row.get('status') != 'ok' or row['action'] == 'sources':
                continue
            if s['variant'] == 'streamlit':
                screen = screens.get(row.get('render_id'))
                if not screen or screen.get('mode') != '로컬 DB 직접 연결' or screen.get('navigation_mode') != 'session' or screen.get('outcome') != 'ok':
                    issues.append(f'{s["run_label"]}: missing/wrong Streamlit screen/transport')
                    continue
                refs = screen.get('reads', [])
            else:
                refs = [r for r in row.get('reads', []) if r.get('trace_sent') and not r.get('cached')]
            # Local-only React menu/graph/back can legitimately have no API read.
            if not refs and (s['variant'] == 'streamlit' or row['action'] in {'home', 'detail_full'}):
                issues.append(f'{s["run_label"]}: missing expected linked read')
            for ref in refs:
                r = reads.get(ref['trace_id'])
                if not r or r.get('sql_observed') is not True or r.get('sql_queries') != 0 or r.get('sql_errors') != 0 or r.get('error_type'):
                    issues.append(f'{s["run_label"]}: linked cache-only read unverified/failed')
                    continue
                configs.add(r.get('backend_config_sha256'))
                expected = ('ui', 'local') if s['variant'] == 'streamlit' else ('api', 'service')
                if (r.get('source'), r.get('transport')) != expected or r.get('version') != s['backend_version']:
                    issues.append(f'{s["run_label"]}: wrong linked read path/version')
                if s['variant'] == 'streamlit' and r.get('engine_initialized') is not False:
                    issues.append(f'{s["run_label"]}: local reader DB initialization differs')
                joined[s['variant']] += 1
    if len(configs)!=1 or None in configs:issues.append('linked backend configuration differs/unverified')
    pooled = {variant: defaultdict(list) for variant in ('streamlit', 'react')}
    for s, rows in zip(summaries, events):
        for row in rows:
            if row.get('status') == 'ok':
                pooled[s['variant']][row['action']].append(row['latency_ms'])
    measurements = {v: {a: stats(xs) for a, xs in data.items()} for v, data in pooled.items()}
    reductions = {}
    if not issues:
        for action in sorted(set(measurements['streamlit']) & set(measurements['react'])):
            a, b = measurements['streamlit'][action], measurements['react'][action]
            if a['samples'] != b['samples']:
                issues.append('different action sample counts'); continue
            reductions[action] = {k: round((a[k]-b[k])/a[k]*100, 3) if a[k] else None for k in ('mean', 'p50', 'p95', 'p99')}
    return {'eligible_for_comparison': not issues, 'issues': sorted(set(issues)),
            'runs': [{'run': s['run_label'], 'variant': s['variant']} for s in summaries],
            'actions': measurements, 'linked_reads': dict(joined),
            'reduction_percent': reductions if not issues else {},
            'confidence_interval': None,
            'note': 'Descriptive measured comparison. No statistical significance or CI claimed. '
                    'Shared deployment keeps Streamlit running in B; no decommissioning-memory/capacity claim.'}


def markdown_report(result):
    lines=['# Streamlit / React A/B 결과','',f"비교 적격: {result['eligible_for_comparison']}",'']
    if result['issues']:
        lines+=['조건을 충족하지 않아 개선율을 계산하지 않았습니다.','']+['- '+s for s in result['issues']]+['']
    lines+=['| 행동 | A 표본 | B 표본 | A 평균 ms | B 평균 ms | A p95 ms | B p95 ms | 평균 감소율 % |','|---|---:|---:|---:|---:|---:|---:|---:|']
    for action in sorted(set(result['actions']['streamlit'])|set(result['actions']['react'])):
        a=result['actions']['streamlit'].get(action,stats([]));b=result['actions']['react'].get(action,stats([]))
        reduction=result['reduction_percent'].get(action,{}).get('mean')
        lines.append(f"| {action} | {a['samples']} | {b['samples']} | {a['mean']} | {b['mean']} | {a['p95']} | {b['p95']} | {reduction if reduction is not None else '미산출'} |")
    lines+=['','음수 감소율은 React가 느려졌다는 뜻입니다. 작은 표본의 p95/p99를 용량 한계나 통계적 유의성으로 해석하지 않습니다.','',result['note'],'']
    return '\n'.join(lines)
