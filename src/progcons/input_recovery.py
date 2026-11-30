"""Explicit input refresh for selected jobs; preserve paid history and completed work."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from . import frozen_inputs
from .db import advisory_lock, session_scope
from .eligibility import meets_comment_threshold
from .models import AnalysisJob, Topic
from .publishing import input_change_fields


def outstanding(settings, job):
    """Inspect only; never initialize/migrate the routing database during a plan."""
    path = Path(settings.llm_state_file)
    if not path.is_file():
        return []
    with sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=5) as db:
        db.row_factory = sqlite3.Row
        keys = set()
        error = job.error or ''
        if error.startswith('batch_pending:'):
            key = error.split(':', 1)[1]
            if re.fullmatch('[a-f0-9]{64}', key):
                keys.add(key)
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'llm_request_meta' not in tables:
            return ['routing_metadata_unavailable']
        for row in db.execute('SELECT key,context FROM llm_request_meta'):
            context = json.loads(row['context'] or '{}')
            if context.get('job_id') == job.id or (
                    context.get('topic_id') == job.topic_id and
                    context.get('release_id') == job.release_id):
                keys.add(row['key'])
        blocked = []
        for key in keys:
            request = db.execute('SELECT status,group_id,lease FROM llm_requests WHERE key=?', (key,)).fetchone()
            if request and (request['status'] in {'backup_unknown','submission_unknown','free_running'}
                    or request['lease'] > datetime.now(UTC).timestamp()
                    or request['group_id'] and request['status'] not in {'completed','failed'}):
                blocked.append(key)
            if 'llm_paid_attempts' in tables and db.execute(
                    "SELECT 1 FROM llm_paid_attempts WHERE request_key=? AND status IN ('running','unknown')",
                    (key,)).fetchone():
                blocked.append(key)
        return sorted(set(blocked))


def refresh(root, settings, factory, release_ids, *, apply=False):
    from contextlib import ExitStack

    from .control_requests import save as save_report
    from .pipeline_control import operation_lock
    from .scheduler import _schedule_lock
    if not settings.analysis_frozen_inputs_enabled:
        raise ValueError('frozen_input_patch_must_be_enabled')
    selected = sorted(set(release_ids))
    if not selected or any(i < 1 for i in selected):
        raise ValueError('explicit_release_ids_required')
    result = {'apply':apply, 'release_ids': selected, 'changed':[], 'skipped':[],
              'paid_attempts_deleted':False, 'completed_results_reset':False}
    with ExitStack() as stack:
        if apply:
            stack.enter_context(operation_lock(root))
            from .pipeline_control import service_state
            service = service_state()
            if service.get('state') not in {'inactive','failed'}:
                raise ValueError('stop_scheduler_with_control_before_input_recovery')
            if not stack.enter_context(_schedule_lock(factory)) or not stack.enter_context(
                    advisory_lock(factory,'progcons-category-manager')):
                raise ValueError('active_owner_input_recovery_refused')
        with session_scope(factory) as db:
            statement = select(AnalysisJob).where(AnalysisJob.release_id.in_(selected)).order_by(AnalysisJob.id)
            if apply:
                statement = statement.with_for_update()
            jobs = list(db.scalars(statement))
            if any(j.status == 'running' for j in jobs):
                raise ValueError('running_job_input_recovery_refused')
            for job in jobs:
                reason = None
                if not (job.status == 'queued' or job.status == 'failed' and 'InputChangedError:' in (job.error or '')
                        or job.status == 'waiting_batch' and (job.error or '').startswith('batch_pending:')):
                    continue
                try:
                    if frozen_inputs.load(settings,job.input_hash) is not None:
                        reason = 'already_frozen_no_refresh_needed'
                    inputs = frozen_inputs.current(db,settings,job.topic_id)
                    current = frozen_inputs.state(settings,inputs)
                    fields = input_change_fields(job,current)
                    if not reason and not fields:
                        reason = 'current_input_unchanged'
                    topic = db.get(Topic,job.topic_id)
                    if not reason and (not inputs[1] or not meets_comment_threshold(db,job.topic_id,
                            settings.publication_comment_minimum(topic.category))):
                        reason = 'current_input_missing_or_below_comment_threshold'
                    if not reason and db.scalar(select(AnalysisJob.id).where(
                            AnalysisJob.id != job.id, AnalysisJob.topic_id == job.topic_id,
                            AnalysisJob.input_hash == current.input_hash)):
                        reason = 'same_input_already_has_job_no_duplicate'
                    if not reason and outstanding(settings,job):
                        reason = 'active_or_unknown_request_preserved'
                except ValueError as exc:
                    reason = str(exc)
                if reason:
                    result['skipped'].append({'job_id':job.id,'topic_id':job.topic_id,'reason':reason})
                    continue
                row = {'job_id':job.id,'topic_id':job.topic_id,'release_id':job.release_id,
                       'previous_status':job.status,'previous_error':job.error,'attempts':job.attempts,
                       'previous_input_hash':job.input_hash,'input_hash':current.input_hash,
                       'changed_fields':fields}
                if apply:
                    frozen_inputs.save(settings,current.input_hash,inputs)
                    job.input_hash = current.input_hash
                    job.article_set_hash = current.article_set_hash
                    job.comment_set_hash = current.comment_set_hash
                    job.status = 'queued'; job.error = None
                    job.worker_id = None; job.started_at = None; job.finished_at = None
                result['changed'].append(row)
            if apply:
                # Durable audit precedes commit; an orphan report after rollback is explicitly a plan.
                folder = Path(root)/'logs/input-recovery-v29'
                folder.mkdir(parents=True,exist_ok=True,mode=0o700)
                report = folder/(datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')+'.json')
                save_report(report,{**result,'status':'prepared_transaction_not_yet_committed'})
        if apply:
            from .free_budget import wake_release
            for rid in sorted({row['release_id'] for row in result['changed']}):
                wake_release(settings,rid)
            result['status']='inputs_refreshed_no_inference_or_deadline_extension'
            save_report(report,result)
            result['report_path']=str(report)
    return result
