"""One append-only observation stream for tail -F; no model or job mutations."""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from zoneinfo import ZoneInfo

MAX_BYTES = 10 * 1024 * 1024
_last_ready = {}
_last_progress = {}
_memory_lock = RLock()
_warned = False
FIELDS = {'cycle_id', 'release_id', 'topic_id', 'job_id', 'category', 'provider', 'model',
    'published','article_ready', 'manager_phase', 'collecting_agents', 'waiting_collection_agents',
    'collection_sources', 'collection_elapsed_seconds', 'fresh_paid_reserved', 'fresh_paid_limit',
    'output_limit', 'comment_count', 'success', 'reason', 'duration_seconds', 'request_key',
    'completed_comments', 'total_comments', 'remaining_comments', 'excluded_comments',
    'stage', 'completed', 'total', 'waiting', 'failed', 'queued', 'waiting_batch', 'running',
    'ready', 'excluded', 'ready_delta', 'baseline', 'paid_used', 'paid_remaining',
    'http_status', 'provider_error_code', 'request_id',
    'expected_ids', 'returned_ids', 'missing_ids', 'unexpected_ids', 'duplicate_ids',
    'paid_limit', 'paid_unlimited', 'unknown_paid', 'resets_at_local', 'recovery_profile_active', 'error_type'}


def path(settings):
    from .config import PROJECT_ROOT
    root = Path(settings.manager_agent_log_dir)
    return (root if root.is_absolute() else PROJECT_ROOT/root)/'analysis-live.log'


def _warning(exc):
    global _warned
    if not _warned:
        _warned = True
        logging.getLogger(__name__).warning('analysis-live log unavailable: %s', type(exc).__name__)


def append(settings, event, **details):
    """One locked JSON line, with bounded rotation; logging can never cancel inference."""
    try:
        safe = {k:v for k,v in details.items() if k in FIELDS and
            (v is None or isinstance(v, (int,float,bool)) or
             (isinstance(v,str) and re.fullmatch(r'[-\w.:/+]{1,128}',v)))}
        from .comment_contract import ID_FIELDS
        for field in ID_FIELDS:
            value = details.get(field)
            if isinstance(value,list) and len(value)<=100 and all(type(v) is int for v in value):
                safe[field] = value
        record = {'timestamp':datetime.now(ZoneInfo(settings.feed_timezone)).isoformat(),
                  'event':event, **safe}
        data = (json.dumps(record, ensure_ascii=False, separators=(',',':'))+'\n').encode()
        target = path(settings)
        target.parent.mkdir(parents=True, exist_ok=True)
        from .usage_audit import _append_lock
        fd = os.open(target.with_suffix('.lock'), os.O_CREAT|os.O_RDWR, 0o600)
        try:
            with _append_lock(fd):
                if target.exists() and target.stat().st_size+len(data) > MAX_BYTES:
                    for suffix, following in [('.1','.2'), ('','.1')]:
                        source = Path(str(target)+suffix)
                        if source.exists():
                            os.replace(source, Path(str(target)+following))
                output = os.open(target, os.O_WRONLY|os.O_CREAT|os.O_APPEND, 0o600)
                try:
                    original_size = os.fstat(output).st_size
                    if os.write(output,data) != len(data):
                        os.ftruncate(output,original_size)
                        raise OSError('incomplete observation append')
                finally:
                    os.close(output)
        finally:
            os.close(fd)
        return True
    except Exception as exc:  # noqa: BLE001 - observations must never interrupt work
        _warning(exc)
        return False


def owner(settings, key):
    fields = {'cycle_id','release_id','topic_id','job_id','category'}
    if key is None:
        from .llm_state import current_context
        return {k:v for k,v in current_context().items() if k in fields}
    source = Path(settings.llm_state_file).resolve()
    if not key or not source.is_file():
        return {}
    with sqlite3.connect(source.as_uri()+'?mode=ro', uri=True, timeout=0.1) as db:
        row = db.execute('SELECT context FROM llm_request_meta WHERE key=?',(key,)).fetchone()
    context = json.loads(row[0]) if row else {}
    return {k:v for k,v in context.items() if k in fields}


def call(settings, event, key, **details):
    try:
        return append(settings,event,**{**owner(settings,key),'request_key':key,**details})
    except Exception as exc:  # noqa: BLE001 - observation only
        _warning(exc)
        return False


def router_event(settings, kind, key, details):
    names = {'paid_attempt_failed':'paid_failure_detail', 'comment_contract_recovery':'comment_contract_recovery',
        'comment_job_requeued':'comment_job_requeued', 'paid_model_activated':'paid_model_activated',
        'comment_checkpoint_v32':'comment_progress', 'batch_stage_waiting':'stage_waiting',
        'analysis_resumed':'analysis_resumed', 'request_failed':'request_failed',
        'output_limit_split':'output_limit_split', 'token_job_requeued':'token_job_requeued',
        'paid_output_truncated':'output_truncated', 'model_permanently_excluded':'model_excluded'}
    if kind not in names:
        return
    values = dict(details)
    if kind == 'comment_checkpoint_v32':
        values = {'topic_id':details.get('topic_id'), 'total_comments':details.get('total'),
            'completed_comments':details.get('completed'), 'remaining_comments':details.get('waiting'),
            'excluded_comments':details.get('excluded')}
    if kind == 'paid_output_truncated':
        values.update(output_limit=details.get('token_limit'), comment_count=details.get('count'))
    if key is None:
        values = {**owner(settings, key), **values}
    if kind in {'comment_checkpoint_v32', 'batch_stage_waiting'}:
        # Periodic cycle_status remains the heartbeat. Progress observations
        # should change only when the checkpoint itself changes.
        identity = (str(path(settings)), kind, key, values.get('topic_id'), values.get('stage'))
        signature = json.dumps(values, sort_keys=True)
        with _memory_lock:
            if _last_progress.get(identity) == signature:
                return
            if call(settings,names[kind],key,**values):
                if len(_last_progress) >= 4096:
                    _last_progress.clear()
                _last_progress[identity] = signature
    else:
        call(settings,names[kind],key,**values)


def unknown_counts(settings, ownership):
    """Count explicit unknown outcomes; active running reservations are not unknown."""
    releases = {rid:cid for cid, rows in ownership.items() for rid in rows}
    counts = Counter()
    source = Path(settings.llm_state_file).resolve()
    with sqlite3.connect(source.as_uri()+'?mode=ro', uri=True, timeout=5) as db:
        rows = db.execute("SELECT r.key,m.context FROM llm_requests r JOIN llm_request_meta m ON m.key=r.key "
                          "WHERE r.status='backup_unknown'")
        from .resume_checkpoint import resolve_key
        for key, raw in rows:
            resolved = resolve_key(db, key)
            row = db.execute('SELECT status FROM llm_requests WHERE key=?', (resolved,)).fetchone()
            if resolved != key and row and row[0] == 'completed':
                continue
            context = json.loads(raw)
            cid = releases.get(context.get('release_id'))
            if cid is None and context.get('release_id') is None:
                cid = context.get('cycle_id')
            if cid in ownership:
                counts[cid] += 1
    return counts


def snapshot(settings, factory):
    """A periodic status line is a heartbeat, not a claim that a model completed work."""
    try:
        from sqlalchemy import select

        from .cycle_timing import aware
        from .db import session_scope
        from .models import (
            AnalysisJob,
            CategoryAgentRun,
            ManagerCycle,
            TopicAnalysisArtifact,
            TopicPublication,
        )
        from .recovery_mode import current
        from .selected_recovery import budget, profile
        mode = current(settings)
        if mode and mode.get('unknown'):
            append(settings,'status_unavailable',reason='recovery_mode_unavailable')
            return
        with session_scope(factory) as db:
            cycles = mode.get('cycle_ids', []) if mode and mode.get('enabled') else list(db.scalars(
                select(ManagerCycle.id).order_by(ManagerCycle.id.desc()).limit(1)))
            ownership = {cid:[] for cid in cycles}
            phases = {c.id: c.phase for c in db.scalars(select(ManagerCycle).where(ManagerCycle.id.in_(cycles)))}
            collection = {cid: {'collecting_agents': 0, 'waiting_collection_agents': 0, 'sources': [], 'elapsed': []} for cid in cycles}
            for agent in db.scalars(select(CategoryAgentRun).where(CategoryAgentRun.cycle_id.in_(cycles))):
                report = json.loads(agent.report_json or '{}')
                point = collection[agent.cycle_id]
                if agent.status == 'running' and agent.phase == 'collection':
                    point['collecting_agents'] += 1
                    source = (report.get('active_step') or {}).get('source_id')
                    if isinstance(source, str):
                        point['sources'].append(source)
                    if agent.started_at:
                        point['elapsed'].append(max(0, (datetime.now(UTC)-aware(agent.started_at)).total_seconds()))
                elif agent.status in {'waiting', 'running'} and agent.phase == 'waiting_for_collection':
                    point['waiting_collection_agents'] += 1
                rid = report.get('release_id') or (report.get('publishing') or {}).get('release_id')
                if isinstance(rid,int):
                    ownership[agent.cycle_id].append(rid)
            counts = {cid:Counter(db.scalars(select(AnalysisJob.status).where(
                AnalysisJob.release_id.in_(releases)))) for cid,releases in ownership.items()}
            publication_counts = {cid:Counter(db.scalars(select(TopicAnalysisArtifact.status)
                .join(TopicPublication,TopicPublication.artifact_id==TopicAnalysisArtifact.id)
                .where(TopicPublication.release_id.in_(releases)))) for cid,releases in ownership.items()}
        from .fresh_policy import read as fresh_state
        fresh = fresh_state(settings) or {}
        paid = budget(settings)
        unknown = unknown_counts(settings, ownership)
        saved = profile(settings) or {}
        active = bool(saved.get('enabled') and aware(saved['expires_at']) > datetime.now(UTC))
        for cid, values in counts.items():
            ready = values.get('ready',0)
            identity = (str(path(settings)),cid)
            with _memory_lock:
                before = _last_ready.get(identity)
            point = collection[cid]
            written = append(settings,'cycle_status',cycle_id=cid,
                manager_phase=phases.get(cid), collecting_agents=point['collecting_agents'],
                waiting_collection_agents=point['waiting_collection_agents'],
                collection_sources='+'.join(sorted(set(point['sources']))) or None,
                collection_elapsed_seconds=round(max(point['elapsed'], default=0), 1),
                fresh_paid_reserved=fresh.get('paid_reserved') if fresh.get('cycle_id') == cid else None,
                fresh_paid_limit=fresh.get('maximum_paid_attempts') if fresh.get('cycle_id') == cid else None,
                **{k:values.get(k,0) for k in ('ready','queued','waiting_batch','running','failed','excluded')},
                total=sum(values.values()), baseline=before is None,
                published=sum(publication_counts[cid].values()),article_ready=publication_counts[cid].get('article_ready',0),
                ready_delta=None if before is None else ready-before,
                paid_used=paid['used'], paid_limit=paid['limit'], paid_remaining=paid['remaining'],
                paid_unlimited=paid['unlimited'],
                unknown_paid=unknown[cid],
                resets_at_local=paid['resets_at_local'], recovery_profile_active=active,
                reason='paid_daily_limit' if paid['blocked'] else 'status_snapshot')
            if written:
                with _memory_lock:
                    _last_ready[identity] = ready
    except Exception as exc:  # noqa: BLE001 - status collection must never interrupt recovery
        append(settings,'status_unavailable',error_type=type(exc).__name__)
