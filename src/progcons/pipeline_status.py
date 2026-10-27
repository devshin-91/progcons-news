"""Operator-only, read-only view joining historical Agents and live LLM/publication state."""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from .category_agents import manager_dashboard
from .runtime_logs import RuntimeLog


def pipeline_snapshot(settings, factory):
    from .dashboard_progress import enrich, selected_ids
    from .recovery_mode import current
    from .schedule_status import schedule_status
    mode = current(settings)
    report = {'observed_at': datetime.now(UTC).isoformat(),
              **manager_dashboard(factory, limit=10, cycle_ids=selected_ids(mode)),
              'recovery_only_mode': mode,
              'schedule': schedule_status(settings),
              'llm': {'requests': {}, 'stages': {}, 'batches': [], 'events': []}}
    report['analysis_policy'] = {
        'frozen_inputs_enabled': settings.analysis_frozen_inputs_enabled,
        'qualified_free_only': settings.llm_qualified_free_only,
        'qualified_free_models': settings.llm_qualified_free_models,
        'no_approved_models_action': 'existing_paid_fallback_with_operator_budget_policy',
    }
    from .cycle_timing import cycle_timing
    for cycle in report['cycles']:
        cycle['timing'] = cycle_timing(settings, cycle)
    path = Path(settings.llm_state_file).resolve()
    from .fresh_policy import read as read_fresh
    from .fresh_policy import summary as fresh_summary
    report['llm']['fresh_canary'] = fresh_summary(read_fresh(settings))
    if not path.is_file():
        report['llm']['state'] = 'not_created'
        return RuntimeLog(settings, 'manager')._redact(report)
    with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5) as db:
        db.row_factory = sqlite3.Row
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        metadata = {r['key']: dict(r) for r in db.execute('SELECT * FROM llm_request_meta')} if 'llm_request_meta' in tables else {}
        requests, counts, stages, topics = {}, Counter(), {}, {}
        for row in db.execute('SELECT key,status,options,error,group_id,created,updated FROM llm_requests'):
            item = dict(row)
            # Legacy rows have no metadata yet; NULL options are normal after completion.
            options = json.loads(item.pop('options') or '{}')
            meta = metadata.get(item['key'], {})
            item['schema'] = meta.get('schema_name') or ((options.get('text') or {}).get('format') or {}).get('name') or 'unknown_legacy'
            item['model'] = meta.get('model') or options.get('model')
            item['context'] = json.loads(meta.get('context') or '{}')
            topic_id = item['context'].get('topic_id')
            if topic_id is not None:
                topic_stage = topics.setdefault(str(topic_id), {}).setdefault(item['schema'], Counter())
                topic_stage[item['status']] += 1
            counts[item['status']] += 1
            stage = stages.setdefault(item['schema'], Counter())
            stage[item['status']] += 1
            requests[item['key']] = item
        llm = report['llm']
        from .dashboard_progress import bounded_budget
        llm['bounded_recovery'] = bounded_budget(db, tables, settings.feed_timezone)
        llm.update(state='available', requests=dict(counts), stages={k: dict(v) for k, v in stages.items()},
                   failed_requests=sorted([r for r in requests.values() if r['status'] in
                       {'failed', 'backup_failed', 'backup_unknown'}], key=lambda r: r['updated'], reverse=True)[:30],
                   free_providers={p: {'key_configured': bool(getattr(settings, p+'_api_key')),
                       'free_tier_confirmed': (True if p == 'openrouter' else getattr(settings,
                           'groq_free_plan_confirmed' if p == 'groq' else 'gemini_unbilled_project_confirmed'))}
                       for p in ('openrouter', 'groq', 'gemini')})
        # Cache-only mode can record identity/schema before a response row exists.
        # Keep that stage visible without inventing a provider request or failure.
        for key, meta in metadata.items():
            if key not in requests:
                requests[key] = {'key': key, 'status': 'response_missing',
                    'schema': meta['schema_name'], 'model': meta.get('model'),
                    'context': json.loads(meta.get('context') or '{}'),
                    'group_id': None, 'created': None, 'updated': None,
                    'error': None, 'metadata_only': True}
        for row in db.execute("SELECT * FROM llm_batches ORDER BY "
                              "CASE WHEN status IN ('completed','failed','expired','cancelled') THEN 1 ELSE 0 END, "
                              "updated DESC LIMIT 30"):
            item = dict(row)
            progress = db.execute('SELECT value FROM routing_state WHERE key=?', ('batch_progress:' + item['id'],)).fetchone()
            item['progress'] = json.loads(progress[0]) if progress else None
            members = [r for r in requests.values() if r['group_id'] == item['id']]
            item['stages'] = dict(Counter(r['schema'] for r in members))
            item['topic_ids'] = sorted({r['context']['topic_id'] for r in members
                                       if r['context'].get('topic_id') is not None})
            item['oldest_request_at'] = min((r['created'] for r in members), default=None)
            terminal = item['status'] in {'completed', 'failed', 'expired', 'cancelled'}
            end = item['updated'] if terminal else datetime.now(UTC).timestamp()
            item['elapsed_seconds'] = max(0, int(end - item['oldest_request_at'])) if item['oldest_request_at'] else None
            item['elapsed_kind'] = 'app_terminal_duration' if terminal else 'pending_age'
            item['deadline_warning'] = item['status'] not in {'completed', 'failed', 'expired', 'cancelled'}
            llm['batches'].append(item)
        if 'llm_events' in tables:
            llm['events'] = [{**dict(r), 'details': json.loads(r['details'])} for r in db.execute(
                'SELECT * FROM llm_events ORDER BY id DESC LIMIT 60')]
            for failure in llm['failed_requests']:
                failure['events'] = [{**dict(r), 'details': json.loads(r['details'])} for r in db.execute(
                    'SELECT * FROM llm_events WHERE request_key=? ORDER BY id DESC LIMIT 4', (failure['key'],))]
        if 'llm_paid_attempts' in tables:
            from .paid_budget_policy import describe
            llm['paid_budget'] = describe(settings, db)
            llm['paid_attempts'] = [dict(r) for r in db.execute(
                'SELECT * FROM llm_paid_attempts ORDER BY started DESC LIMIT 30')]
        history_keys = {r[0] for r in db.execute('SELECT source_key FROM llm_request_recoveries')} if 'llm_request_recoveries' in tables else set()
        editorial = [dict(r) for r in db.execute('SELECT id,cycle_id,kind,status,request_key,updated,error '
            'FROM llm_editorial_tasks ORDER BY updated DESC')] if 'llm_editorial_tasks' in tables else []
        llm['editorial'] = editorial[:100]
        for cycle in report['cycles']:
            cycle_tasks = [t for t in editorial if t['cycle_id'] == cycle['cycle_id']]
            cycle['editorial_counts'] = dict(Counter(t['status'] for t in cycle_tasks))
            cycle['timing'] = cycle_timing(settings, cycle, editorial=cycle_tasks)
            for agent in cycle['agents']:
                release_id = agent['pipeline'].get('release_id')
                for job in agent['pipeline']['jobs']:
                    def belongs(item, topic_id=job['topic_id'], release_id=release_id, cycle_id=cycle['cycle_id'],
                            owner=job):
                        job_id, input_hash = owner.get('job_id'), owner.get('input_hash')
                        context = item['context']
                        if context.get('topic_id') != topic_id:
                            return False
                        if job_id is not None and context.get('job_id') is not None and context['job_id'] != job_id:
                            return False
                        if input_hash is not None and context.get('input_hash') is not None and context['input_hash'] != input_hash:
                            return False
                        if context.get('release_id') is not None:
                            return context['release_id'] == release_id
                        if context.get('cycle_id') is not None:
                            return context['cycle_id'] == cycle_id
                        return True  # Legacy identity is shown explicitly, never reassigned.
                    relevant = [r for r in requests.values() if belongs(r)]
                    active, history = {}, {}
                    for item in relevant:
                        target = history if item['key'] in history_keys else active
                        target.setdefault(item['schema'], Counter())[item['status']] += 1
                    from .resume_checkpoint import resolve_key
                    job['llm'] = requests.get(resolve_key(db, job.get('request_key')))
                    item = job['llm'] or {}
                    job['pending_reason'] = ('paid_daily_limit' if item.get('status') == 'backup_queued'
                        and llm.get('paid_budget', {}).get('blocked', False)
                        else job.get('hold_reason') or item.get('status'))
                    job['llm_stages'] = {k: dict(v) for k, v in active.items()}
                    job['historical_llm_stages'] = {k: dict(v) for k, v in history.items()}
                    job['article_requests'] = [{'article_id': r['context'].get('article_id'),
                        'schema': r['schema'], 'status': r['status'], 'request_key': r['key']}
                        for r in relevant if r['key'] not in history_keys and r['context'].get('article_id') is not None]
        enrich(report, db, requests)
    # Stored legacy errors can contain exception text; apply the same credential redaction as runtime logs.
    from .fresh_policy import annotate_cycles
    annotate_cycles(report, report['llm'].get('fresh_canary'))
    return RuntimeLog(settings, 'manager')._redact(report)


def render_pipeline(report, timezone):
    from zoneinfo import ZoneInfo
    def stamp(value):
        if not value:
            return '—'
        if isinstance(value, (float, int)):
            value = datetime.fromtimestamp(value, UTC)
        elif isinstance(value, str):
            value = datetime.fromisoformat(value)
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(ZoneInfo(timezone)).strftime('%m-%d %H:%M:%S')

    lines = [stamp(report['observed_at']) + ' · 조회만 수행 · Ctrl+C 종료']
    for cycle in report['cycles']:
        lines.append(f"\nManager #{cycle['cycle_id']} 실행 기록: {cycle['status']} / {cycle['phase']}")
        timing = cycle.get('timing') or {}
        if timing:
            minutes = round(timing['wall_elapsed_seconds'] / 60, 1)
            lines.append(f"  전체 경과={minutes}분 | 상태={timing['state']} | "
                         f"목표={timing['target_seconds']/60:g}분 | grace={timing['grace_seconds']/60:g}분 | "
                         f"grace 종료={stamp(timing['grace_until'])} | "
                         f"남은 분석={timing['pending_analysis_jobs']} | 편집={timing['pending_editorial_tasks']}")
            lines.append('  전체 경과에는 서비스 중지 시간이 포함됩니다. Manager 종료는 전체 분석 완료와 다릅니다.')
        if cycle.get('editorial_counts'):
            lines.append('  편집 작업 현재 상태: ' + json.dumps(cycle['editorial_counts'], ensure_ascii=False))
        step = cycle['report'].get('active_step') or {}
        if step:
            lines.append('  최근 작업: ' + json.dumps(step, ensure_ascii=False))
        for error in cycle['report'].get('errors', []):
            lines.append('  당시 오류: ' + str(error))
        for agent in cycle['agents']:
            pipeline = agent['pipeline']
            lines.append(f"\n{agent['label']}: 현재 분석={pipeline['status']} | 실행 기록={agent['status']}")
            if pipeline.get('release_id'):
                lines.append(f"  릴리스 #{pipeline['release_id']}={pipeline.get('release_status')} "
                             f"준비={pipeline.get('ready_count')}/{pipeline.get('expected_count')} "
                             f"게시={stamp(pipeline.get('published_at'))}")
            step = agent['report'].get('active_step') or {}
            if step:
                lines.append('  최근 작업: ' + json.dumps(step, ensure_ascii=False))
            search = agent['report'].get('search') or {}
            if search:
                lines.append(f"  탐색={search.get('status', 'legacy')} 이유={search.get('reason', '—')} 후보={search.get('candidate_count', '—')}")
            for error in agent['report'].get('errors', []):
                lines.append('  당시 오류: ' + str(error))
            for job in pipeline['jobs']:
                llm = job.get('llm') or {}
                lines.append(f"  토픽 {job['topic_id']}: {job['status']} | 단계={llm.get('schema', '—')} "
                             f"| LLM={llm.get('status', '—')} | 변경={stamp(llm.get('updated'))}")
                if job.get('pending_reason'):
                    lines.append('    현재 대기 사유=' + job['pending_reason'])
                if job['request_key']:
                    lines.append('    요청=' + job['request_key'])
                if job.get('llm_stages'):
                    lines.append('    이 토픽의 단계별 요청=' + json.dumps(job['llm_stages'], ensure_ascii=False))
                for article in job.get('article_requests', []):
                    lines.append(f"    기사 {article['article_id']} | {article['schema']} | {article['status']}")
                if job['error']:
                    lines.append('    오류=' + job['error'])
                if llm.get('error'):
                    lines.append('    LLM 오류=' + llm['error'])
    llm = report['llm']
    lines.append('\n유료 호출 일일 한도: ' + json.dumps(llm.get('paid_budget', {}), ensure_ascii=False))
    lines.append('\n무료 공급자 설정: ' + json.dumps(llm.get('free_providers', {}), ensure_ascii=False))
    lines.append('\n단계별 저장 요청: ' + json.dumps(llm['stages'], ensure_ascii=False))
    for batch in llm['batches']:
        progress = batch['progress'] or {}
        lines.append(f"\nBatch {batch['batch_id']} | 앱={batch['status']} | 마지막 조회={stamp(progress.get('polled_at'))}")
        lines.append(f"  원격={progress.get('status', '아직 기록 없음')} | 전체={progress.get('total', '—')} "
                     f"성공={progress.get('completed', '—')} 실패={progress.get('failed', '—')}")
        if batch['error']:
            lines.append('  조회/처리 오류=' + batch['error'])
    lines.append('\n최근 공급자·Batch 이벤트 (상세 기록: llm_events 테이블):')
    for event in reversed(llm['events']):
        lines.append(stamp(event['at']) + ' ' + event['kind'] + ' ' +
                     (event['request_key'] or '')[:12] + ' ' + json.dumps(event['details'], ensure_ascii=False))
    return '\n'.join(lines)
