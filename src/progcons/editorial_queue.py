"""Durable editorial continuation, separate from immutable analysis/history.

SQLite records intent/results; PostgreSQL writes are insert-only for overview
fingerprints and guarded for main editions. Replaying after a crash is safe.
"""
from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from .analysis_schemas import EditionBriefing
from .briefing import aware
from .db import advisory_lock, session_scope
from .gpt_client import StructuredResponseError, _response_result
from .llm_state import (
    BatchPending,
    RouterState,
    current_context,
    digest,
    request_context,
)
from .models import (
    EditionReaderBriefing,
    FeedRelease,
    MainEditionSnapshot,
    ManagerCycle,
    TopicPublication,
)


class EditorialDeferred(BatchPending):
    def __init__(self, task_id):
        self.key, self.task_id = None, task_id
        self.reason = 'editorial_budget_deferred'
        RuntimeError.__init__(self, '편집 시간 예산 종료: 저장된 작업을 다음 처리에서 이어갑니다.')


def _json(value):
    return json.dumps(value, ensure_ascii=False, default=lambda v: v.isoformat())


def _save(state, key, status, **fields):
    allowed = {'request_key', 'result', 'error'}
    if not fields.keys() <= allowed:
        raise ValueError('invalid_editorial_update')
    with state.db() as db:
        db.execute('UPDATE llm_editorial_tasks SET status=?,updated=?' +
                   ''.join(',' + name + '=?' for name in fields) + ' WHERE id=?',
                   (status, time.time(), *fields.values(), key))
        if status in {'completed', 'superseded', 'failed'}:
            db.execute('UPDATE llm_editorial_tasks SET call_args=NULL WHERE id=?', (key,))


def editorial_parse(gpt, settings, *, kind, payload, **kwargs):
    """Store exact replay arguments BEFORE inference; never count waiting as failure."""
    if settings.llm_routing_mode != 'free_first_batch':
        return gpt.parse(**kwargs)
    from .runtime_logs import require_manager_editor
    require_manager_editor()
    state = RouterState(settings)
    context = current_context()
    payload = json.loads(_json(payload))
    args = {k: v for k, v in kwargs.items() if k != 'schema'}
    args['schema_name'] = kwargs['schema'].__name__
    task_id = digest({'editorial_v': 1, 'cycle_id': context.get('cycle_id'),
                      'kind': kind, 'payload': payload, 'args': args})
    with state.db() as db:
        now = time.time()
        db.execute("INSERT OR IGNORE INTO llm_editorial_tasks "
                   "(id,cycle_id,kind,status,payload,call_args,created,updated) VALUES (?,?,?,'queued',?,?,?,?)",
                   (task_id, context.get('cycle_id'), kind, _json(payload), _json(args), now, now))
    try:
        with request_context(editorial_task_id=task_id):
            output = gpt.parse(**kwargs)
    except TimeoutError:
        _save(state, task_id, 'queued')
        raise EditorialDeferred(task_id) from None
    except BatchPending as exc:
        _save(state, task_id, 'waiting', request_key=exc.key)
        raise
    except Exception as exc:
        _save(state, task_id, 'failed', error=getattr(exc, 'reason', type(exc).__name__))
        raise
    else:
        with state.db() as db:
            # Keep a completed receipt stable when its foreground caller repeats.
            db.execute("UPDATE llm_editorial_tasks SET status='result_ready',result=?,updated=? "
                       "WHERE id=? AND status NOT IN ('completed','superseded')",
                       (output.model_dump_json(), time.time(), task_id))
        return output


def _schema(kind):
    if kind == 'overview':
        return EditionBriefing
    from .category_agents import MainSelection
    if kind == 'main':
        return MainSelection
    raise ValueError('unknown_editorial_kind')


def _apply(factory, state, task, output, *, now):
    payload = json.loads(task['payload'])
    if task['kind'] == 'overview':
        ids = output.source_topic_ids
        if len(ids) != len(set(ids)) or set(ids) - set(payload['topic_ids']):
            raise ValueError('editorial_source_id_mismatch')
        with session_scope(factory) as session:
            saved = session.get(EditionReaderBriefing, payload['fingerprint'])
            if saved is None:
                session.add(EditionReaderBriefing(fingerprint=payload['fingerprint'],
                            result_json=output.model_dump_json(), model=payload['model']))
        return 'completed'  # Existing copy is intentionally never overwritten.
    with advisory_lock(factory, 'progcons-main-snapshot') as acquired:
        if not acquired:
            return 'result_ready'
        return _apply_main(factory, state, task, output, payload, now=now)


def _apply_main(factory, state, task, output, payload, *, now):
    rows = payload['rows']
    by_id = {row['topic_id']: row for row in rows}
    if len(output.topic_ids) != len(set(output.topic_ids)) or set(output.topic_ids) - by_id.keys():
        raise ValueError('editorial_source_id_mismatch')
    EditionBriefing(summary=output.summary, source_topic_ids=output.topic_ids)
    planned, as_of = aware(payload['scheduled_at']), aware(payload['as_of'])
    if planned > now:
        return 'result_ready'  # Do not create a future published snapshot.
    with session_scope(factory) as session:
        from .main_publication import cycle_has_pending_analysis, scheduled_at
        cycle = session.get(ManagerCycle, task['cycle_id'])
        if cycle is None:
            return 'superseded'
        # Another Manager may own the same edition. Historical results cannot
        # replace that newer owner's output.
        for newer in session.scalars(select(ManagerCycle).where(ManagerCycle.id > cycle.id)):
            if scheduled_at(newer, json.loads(newer.report_json)) == planned:
                return 'superseded'
        latest = session.scalar(select(TopicPublication.published_at)
            .join(FeedRelease, FeedRelease.id == TopicPublication.release_id)
            .where(FeedRelease.status == 'ready',
                   TopicPublication.published_at >= aware(payload['source_start']),
                   TopicPublication.published_at <= min(now, aware(payload['window_stop'])))
            .order_by(TopicPublication.published_at.desc()).limit(1))
        if latest and aware(latest) > as_of:
            return 'superseded'  # New ready analysis requires a fresh candidate input.
        saved = session.scalar(select(MainEditionSnapshot).where(
            MainEditionSnapshot.scheduled_at == planned).with_for_update())
        watermark = state.get('editorial_watermark:' + planned.isoformat(), {})
        if watermark and aware(watermark['as_of']) > as_of:
            return 'superseded'
        if saved and saved.cycle_id not in {None, cycle.id}:
            return 'superseded'
        selected = [by_id[tid] for tid in output.topic_ids]
        encoded = _json(selected)
        partial = cycle_has_pending_analysis(session, cycle.id)
        if saved and saved.rows_json == encoded and saved.summary == output.summary and saved.partial == partial:
            return 'completed'
        if saved is None:
            saved = MainEditionSnapshot(scheduled_at=planned)
            session.add(saved)
        saved.rows_json, saved.summary = encoded, output.summary
        saved.cycle_id, saved.status, saved.updated_at, saved.partial = cycle.id, 'published', now, partial
    state.set('editorial_watermark:' + planned.isoformat(), {'as_of': as_of.isoformat(), 'task_id': task['id']})
    return 'completed'


def resume_editorial_tasks(settings, factory, *, cycle_id=None, cached_only=False, now=None, limit=20, manager_owned=False):
    """The Manager actor consumes durable results; Batch pollers never edit copy."""
    from contextlib import nullcontext

    from .dispatch_policy import DispatchPolicy
    from .runtime_logs import runtime_logging
    actual = aware(now or datetime.now(UTC))
    state = RouterState(settings)
    report = {'completed': 0, 'waiting': 0, 'failed': 0, 'superseded': 0}
    manager_lock = nullcontext(True) if manager_owned else advisory_lock(factory, 'progcons-category-manager')
    with manager_lock as manager, \
            advisory_lock(factory, 'progcons-editorial-recovery') as owner:
        if not manager or not owner:
            return {**report, 'status': 'busy'}
        from .recovery_mode import current
        mode = current(settings, state)
        selected = tuple(mode.get('cycle_ids', [])) if mode and mode.get('enabled') else None
        if selected == ():
            return {**report, 'status': 'held', 'reason': 'recovery_only_mode'}
        clause = ('AND cycle_id IN ('+','.join('?' for _ in selected)+') ') if selected else ''
        params = ((cycle_id,) if cycle_id is not None else ()) + (selected or ()) + (limit,)
        with state.db() as db:
            tasks = [dict(r) for r in db.execute(
                "SELECT * FROM llm_editorial_tasks WHERE status IN ('queued','waiting','result_ready') " +
                ('AND cycle_id=? ' if cycle_id is not None else '') + clause + 'ORDER BY created LIMIT ?', params)]
        deadline = time.monotonic() + min(settings.llm_batch_resume_seconds, 30)
        for task in tasks:
            from .fresh_policy import scope
            fresh = scope(settings, {'cycle_id': task['cycle_id']}, state)
            if fresh is not None and not fresh[0]:
                continue
            if time.monotonic() >= deadline:
                break
            with runtime_logging(settings, 'manager', cycle_id=task['cycle_id']), \
                    request_context(cycle_id=task['cycle_id'], editorial_task_id=task['id']):
                try:
                    schema = _schema(task['kind'])
                    if not task['request_key']:
                        with state.db() as db:
                            linked = [r['key'] for r in db.execute('SELECT key,context FROM llm_request_meta')
                                      if json.loads(r['context']).get('editorial_task_id') == task['id']]
                        if len(linked) == 1:
                            task['request_key'] = linked[0]
                            _save(state, task['id'], 'waiting', request_key=linked[0])
                    from .resume_checkpoint import resolved_request
                    request = resolved_request(state, task['request_key']) if task['request_key'] else None
                    if task['result'] is not None:
                        output = schema.model_validate_json(task['result'])
                    elif request and request['status'] == 'completed':
                        output = _response_result(json.loads(request['result']), schema, {})
                        _save(state, task['id'], 'result_ready', result=output.model_dump_json())
                    elif request and request['status'] == 'failed':
                        _save(state, task['id'], 'failed', error=request['error'])
                        report['failed'] += 1
                        continue
                    elif not cached_only and task['call_args'] and (
                            DispatchPolicy(
                                settings, state, factory=factory).decision({'cycle_id': task['cycle_id']})['allowed']) and (
                            request is None or request['status'] == 'free_retry'):
                        if time.time()-task['created'] > settings.llm_queued_input_retention_hours*3600:
                            raise ValueError('editorial_input_expired')
                        from .category_agents import _DeadlineGPT
                        args = json.loads(task['call_args'])
                        args.pop('schema_name')
                        with request_context(expected_request_key=task['request_key']):
                            output = _DeadlineGPT(settings, deadline, settings.manager_reasoning_effort).parse(
                                schema=schema, **args)
                        _save(state, task['id'], 'result_ready', result=output.model_dump_json())
                    else:
                        report['waiting'] += 1
                        continue
                    status = _apply(factory, state, task, output, now=actual)
                    if status == 'result_ready':
                        report['waiting'] += 1
                    else:
                        _save(state, task['id'], status)
                        report[status] += 1
                except BatchPending as exc:
                    _save(state, task['id'], 'waiting', request_key=exc.key)
                    report['waiting'] += 1
                except (StructuredResponseError, ValueError, KeyError, TypeError) as exc:
                    _save(state, task['id'], 'failed', error=getattr(exc, 'reason', type(exc).__name__))
                    report['failed'] += 1
    if report['completed']:
        from .feed_cache import refresh_feed_cache
        refresh_feed_cache(factory, settings)
    return report


def continue_published_editing(settings, factory, release_ids):
    """Newly ready posts receive fresh copy; never recollect/reanalyse a cycle."""
    if not release_ids or not settings.openai_api_key:
        return []
    from .category_agents import CATEGORIES, CycleWindow, _DeadlineGPT, _main_snapshot
    from .models import CategoryAgentRun
    from .reader_briefing_service import generate_day_overviews
    from .runtime_logs import runtime_logging
    output = []
    with advisory_lock(factory, 'progcons-category-manager') as acquired:
        if not acquired:
            return []
        with session_scope(factory) as session:
            candidates = []
            for agent in session.scalars(select(CategoryAgentRun)):
                detail = json.loads(agent.report_json)
                release = detail.get('release_id') or (detail.get('publishing') or {}).get('release_id')
                if release in release_ids:
                    cycle = session.get(ManagerCycle, agent.cycle_id)
                    if cycle and cycle.finished_at:
                        candidates.append((cycle.id, agent.category, json.loads(cycle.report_json)))
        actual = datetime.now(UTC)
        deadline = time.monotonic() + min(settings.llm_batch_resume_seconds, 30)
        cycles = {}
        for cid, category, detail in candidates:
            cycles.setdefault(cid, (set(), detail))[0].add(category)
        from .dispatch_policy import DispatchPolicy
        policy = DispatchPolicy(settings, factory=factory)
        for cid, (categories, detail) in cycles.items():
            if not policy.decision({'cycle_id': cid})['allowed']:
                continue
            if time.monotonic() >= deadline:
                break
            with runtime_logging(settings, 'manager', cycle_id=cid), request_context(cycle_id=cid):
                gpt = _DeadlineGPT(settings, deadline, settings.manager_reasoning_effort)
                overview = generate_day_overviews(factory, settings, gpt,
                    actual.astimezone(ZoneInfo(settings.feed_timezone)).date(),
                    categories=sorted(categories), main=False)
                window = detail.get('window', {})
                if all(window.get(k) for k in ('start', 'end', 'source_start')):
                    timing = CycleWindow(aware(window['start']), aware(window['end']), aware(window['source_start']),
                        aware(window['main_scheduled_at']) if window.get('main_scheduled_at') else None)
                    report = {'errors': [], 'editing_categories': list(CATEGORIES)}
                    _main_snapshot(factory, settings, timing, report, gpt=gpt,
                        now=min(actual, timing.main_scheduled_at + timedelta(hours=6))
                            if timing.main_scheduled_at else actual)
                output.append({'cycle_id': cid, 'overview': overview})
    return output
