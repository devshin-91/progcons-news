"""Retire a fixed, reviewed unpublished backlog without inference or data deletion."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import tempfile
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select

from .db import session_scope
from .llm_state import digest
from .models import (
    AnalysisJob,
    CategoryAgentRun,
    FeedRelease,
    IssueDecision,
    Topic,
    TopicPublication,
)

STAGE = 'operator_backlog_cleanup'
VERSION = 'v46'
FIELDS = ('id', 'release_id', 'topic_id', 'input_hash', 'article_set_hash', 'comment_set_hash',
          'status', 'force_recompute', 'attempts', 'worker_id', 'artifact_id', 'error',
          'created_at', 'started_at', 'finished_at')
# FIXED_PLAN is embedded from the reviewed V45 inventory below.


class CleanupBlocked(ValueError):
    def __init__(self, reason, *, request_key=None, status=None):
        super().__init__(reason)
        self.details = {'request_key': request_key, 'request_status': status}


def image(job):
    def clean(value):
        if isinstance(value, datetime):
            return value.replace(tzinfo=UTC).isoformat() if value.tzinfo is None else value.astimezone(UTC).isoformat()
        return value
    return {name: clean(getattr(job, name)) for name in FIELDS}


def audit_for(db, job):
    return db.scalar(select(IssueDecision).where(IssueDecision.stage == STAGE,
        IssueDecision.entity_key == str(job.id), IssueDecision.input_hash == job.input_hash,
        IssueDecision.decision_version == VERSION))


def targets(db, settings, *, lock=False, restore=False):
    from .recovery_mode import current
    plan = FIXED_PLAN
    mode = current(settings)
    releases = {j['release_id'] for j in plan['jobs']}
    if (not mode or mode.get('enabled') is not True or mode.get('unknown')
            or not set(plan['cycle_ids']).issubset(mode.get('cycle_ids') or [])
            or not releases.issubset(mode.get('release_ids') or [])):
        raise ValueError('verified_recovery_only_scope_required')
    owners = defaultdict(set)
    for agent in db.scalars(select(CategoryAgentRun)):
        report = json.loads(agent.report_json or '{}')
        release = report.get('release_id') or (report.get('publishing') or {}).get('release_id')
        if type(release) is int:
            owners[release].add((agent.cycle_id, agent.category))
    query = select(AnalysisJob).where(AnalysisJob.id.in_([j['job_id'] for j in plan['jobs']])).order_by(AnalysisJob.id)
    if lock:
        query = query.with_for_update()
    actual = {j.id: j for j in db.scalars(query)}
    result = []
    for wanted in plan['jobs']:
        job = actual.get(wanted['job_id'])
        if not job or any(getattr(job, k) != wanted[k] for k in ('release_id', 'topic_id', 'input_hash')):
            raise ValueError('selected_job_identity_changed_no_changes')
        if owners[job.release_id] != {(wanted['cycle_id'], wanted['category'])}:
            raise ValueError('selected_release_ownership_changed_no_changes')
        topic = db.get(Topic, job.topic_id)
        if not topic or topic.label != wanted['title']:
            raise ValueError('selected_topic_changed_no_changes')
        audit = audit_for(db, job)
        receipt = json.loads(audit.reason_detail) if audit else None
        if receipt and receipt.get('plan_hash') != digest(plan):
            raise ValueError('cleanup_audit_scope_changed_no_changes')
        published = db.scalar(select(TopicPublication.id).where(
            TopicPublication.release_id == job.release_id, TopicPublication.topic_id == job.topic_id))
        if restore:
            if receipt is None:
                action = 'not_retired'
            elif receipt.get('restored_at'):
                action = 'already_restored'
            elif published or image(job) != receipt['after']:
                raise ValueError('retired_job_changed_restore_refused_no_changes')
            else:
                action = 'restore'
        elif receipt and receipt.get('restored_at'):
            # A prior explicit undo is not silently cancelled by reapplying a ZIP.
            action = 'restored_preserved'
        elif receipt:
            if image(job) != receipt['after']:
                raise ValueError('retired_job_changed_no_changes')
            action = 'already_retired'
        elif job.status == 'ready' or published:
            action = 'published_or_completed_preserved'
        elif job.status != 'queued' or job.worker_id is not None:
            raise ValueError('selected_job_not_idle_no_changes')
        else:
            action = 'retire'
        result.append((wanted, job, audit, receipt, action))
    return result, mode


def verify_no_pending_requests(settings, jobs):
    """No orphaned pending requests may remain eligible in an independent worker."""
    if not jobs:
        return
    from .resume_checkpoint import resolve_key
    ids = {j.id for j in jobs}
    pairs = {(j.release_id, j.topic_id) for j in jobs}
    pointers = {(j.error or '').split(':', 1)[1] for j in jobs
        if (j.error or '').startswith(('batch_pending:', 'cached_response_missing:'))}
    source = Path(settings.llm_state_file).resolve()
    with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True, timeout=5) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        owned = set(pointers)
        for key, raw in db.execute('SELECT key,context FROM llm_request_meta'):
            context = json.loads(raw or '{}')
            if context.get('job_id') in ids or (context.get('release_id'), context.get('topic_id')) in pairs:
                owned.add(key)
        for key in owned:
            resolved = resolve_key(db, key)
            row = db.execute('SELECT status FROM llm_requests WHERE key=?', (resolved,)).fetchone()
            if row and row[0] not in {'completed', 'failed', 'backup_failed', 'cancelled', 'expired'}:
                raise CleanupBlocked('selected_pending_provider_request_no_changes', request_key=key, status=row[0])
            # A paid outcome without a saved, verified replacement stays unknown.
            running = db.execute("SELECT 1 FROM llm_paid_attempts WHERE request_key=? AND status='running' LIMIT 1",
                (key,)).fetchone()
            if running and (not row or row[0] != 'completed'):
                raise CleanupBlocked('selected_unknown_paid_outcome_no_changes', request_key=key, status='paid_running_without_completed_result')


def add_audit(db, wanted, job, before, now):
    receipt = {'plan_hash': digest(FIXED_PLAN), 'cycle_id': wanted['cycle_id'],
        'before': before, 'after': image(job), 'applied_at': now.isoformat()}
    db.add(IssueDecision(entity_type='analysis_job', entity_key=str(job.id), topic_id=job.topic_id,
        stage=STAGE, decision='exclude', reason_code=FIXED_PLAN['reason'],
        reason_detail=json.dumps(receipt, ensure_ascii=False), title=wanted['title'],
        normalized_title=wanted['title'], title_fingerprint=digest(wanted['title']),
        input_hash=job.input_hash, decision_version=VERSION,
        blocks_collection=False, blocks_analysis=False, terminal=False))


def update_releases(db, ids):
    for rid in sorted(ids):
        release = db.scalar(select(FeedRelease).where(FeedRelease.id == rid).with_for_update())
        if release is None:
            raise ValueError('selected_release_missing_no_changes')
        count = db.scalar(select(func.count()).select_from(TopicPublication).where(TopicPublication.release_id == rid)) or 0
        pending = db.scalar(select(func.count()).select_from(AnalysisJob).where(
            AnalysisJob.release_id == rid, AnalysisJob.status.in_({'queued', 'running', 'waiting_batch', 'failed'}))) or 0
        release.ready_count = count
        release.status = 'ready' if count else 'building' if pending else 'empty'
        # No publication is created/removed here; preserve every first-publication timestamp.


def execute(settings, factory, *, apply=False, restore=False):
    if apply and restore:
        raise ValueError('apply_and_restore_are_exclusive')
    from .recovery_mode import current
    mutate = apply or restore
    changes, receipts = [], []
    with factory.begin() as db:
        rows, mode = targets(db, settings, lock=mutate, restore=restore)
        todo = [job for _, job, _, _, action in rows if action == 'retire']
        verify_no_pending_requests(settings, todo)
        now = datetime.now(UTC)
        for wanted, job, audit, receipt, action in rows:
            before = image(job)
            if apply and action == 'retire':
                job.status, job.worker_id, job.error, job.finished_at = 'excluded', None, None, now
                add_audit(db, wanted, job, before, now)
            elif restore and action == 'restore':
                for name in ('status', 'worker_id', 'error', 'started_at', 'finished_at'):
                    value = receipt['before'][name]
                    if name.endswith('_at') and value is not None:
                        value = datetime.fromisoformat(value)
                    setattr(job, name, value)
                receipt['restored_at'] = now.isoformat()
                audit.reason_detail = json.dumps(receipt, ensure_ascii=False)
                audit.decision = 'restore'
            changes.append({**wanted, 'action': action, 'before_status': before['status'],
                'after_status': job.status, 'audit_preserved': True})
        if mutate:
            db.flush()
            update_releases(db, {row['release_id'] for row in changes
                if row['action'] == ('restore' if restore else 'retire')})
        if mutate:
            receipts = [json.loads(a.reason_detail) for a in db.scalars(select(IssueDecision).where(
                IssueDecision.stage == STAGE, IssueDecision.decision_version == VERSION,
                IssueDecision.entity_key.in_([str(row[1].id) for row in rows])))]
        if mode != current(settings):
            raise ValueError('recovery_mode_changed_no_changes')
    with session_scope(factory) as db:
        statuses = list(db.scalars(select(AnalysisJob.status).where(
            AnalysisJob.release_id.in_(mode['release_ids']))))
        publications = db.scalar(select(func.count()).select_from(TopicPublication).where(
            TopicPublication.release_id.in_(mode['release_ids']))) or 0
    return {'version': 46, 'status': 'restored' if restore else 'applied' if apply else 'plan',
        'plan_hash': digest(FIXED_PLAN), 'selected_jobs': len(rows), 'jobs': changes,
        'audit_records': receipts,
        'newly_retired': sum(j['action'] == 'retire' for j in changes) if apply else 0,
        'restored': sum(j['action'] == 'restore' for j in changes) if restore else 0,
        'counts': dict(Counter(statuses)), 'published': publications,
        'new_model_calls': 0, 'publications_removed': 0, 'results_reset': False,
        'router_ledger_changed': False, 'regular_schedule_resumed': False}


def write_report(root, report):
    directory = Path(root)/'logs/backlog-cleanup-v46'/datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')
    directory.mkdir(parents=True, mode=0o700)
    path = directory/'result.json'
    fd, name = tempfile.mkstemp(prefix='.result-', dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as file:
            json.dump(report, file, ensure_ascii=False, indent=2)
            file.write('\n')
            file.flush()
            os.fsync(file.fileno())
        os.chmod(name, 0o600)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)
    return str(path)


def command(root, argv):
    parser = argparse.ArgumentParser(prog='background cleanup schedule', description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--apply', action='store_true')
    group.add_argument('--restore', action='store_true')
    parser.add_argument('--brief', action='store_true')
    args = parser.parse_args(argv)
    from .cached_recovery import no_http, stopped_owner
    from .db import build_session_factory
    from .pipeline_control import bootstrap
    root, settings = bootstrap(root)
    if os.geteuid() == 0 and (args.apply or args.restore):
        raise ValueError('run_as_ubuntu_without_sudo')
    from sqlalchemy.engine import make_url
    if make_url(settings.database_url).get_backend_name() != 'postgresql':
        raise ValueError('expected_deployed_postgresql')
    factory = build_session_factory(settings.database_url, create_schema=False)
    try:
        with no_http():
            if args.apply or args.restore:
                with stopped_owner(root, settings, factory):
                    report = execute(settings, factory, apply=args.apply, restore=args.restore)
                    from .admin_status import update_admin_status
                    report['admin_snapshot'] = update_admin_status(settings, factory)
                # Durable PostgreSQL audit is committed with the job changes. A
                # report/snapshot failure never requires resetting completed work.
                try:
                    report['report_file'] = write_report(root, report)
                except OSError as exc:
                    report['report_write_error'] = type(exc).__name__
            else:
                report = execute(settings, factory)
        shown = {k: v for k, v in report.items() if k not in {'jobs', 'audit_records'}} if args.brief else report
        print(json.dumps(shown, ensure_ascii=False, indent=2))
        return 0
    except ValueError as exc:
        from .cached_recovery import safe_reason
        print(json.dumps({'version': 46, 'status': 'blocked', 'reason': safe_reason(exc),
            'details': getattr(exc, 'details', None), 'new_model_calls': 0}, ensure_ascii=False, indent=2))
        return 1
    finally:
        factory.kw['bind'].dispose()


FIXED_PLAN = json.loads('{"version": 46, "cycle_ids": [10, 11, 12, 13], "jobs": [{"cycle_id": 10, "release_id": 47, "job_id": 284, "topic_id": 531, "input_hash": "ab68cdc05bdc4302f644bfb74b4e7862be46bd1f20ae488aeeca4263bbcb3ddf", "category": "culture", "title": "\\"앞으로 네 몸은 내가 열고 닫아\\" 김지원, 장승조 완벽 응징…\'닥터X\' 최..."}, {"cycle_id": 10, "release_id": 47, "job_id": 285, "topic_id": 532, "input_hash": "0e87c2d82c8777808ed03bd5277762bc23e00bd3480108467d942fdb011f2cbd", "category": "culture", "title": "이미주, 교사 아버지 반대 뚫고 데뷔…“연예인 꿈도 꾸지 마”"}, {"cycle_id": 10, "release_id": 48, "job_id": 286, "topic_id": 541, "input_hash": "cdc51eae516500926382046127bafde9653d50113bc3e622f273722c1d608330", "category": "tech_science", "title": "투모로우바이투게더, 미니 9집 \'PERFECT STORM\' 트랙리스트 공개… 타이..."}, {"cycle_id": 11, "release_id": 50, "job_id": 313, "topic_id": 627, "input_hash": "9145cc3f461c85b74609fe0e6e9f77272f4be9268795e48818e5132a68b4a75d", "category": "society", "title": "빅뱅 출신 승리 측 \\"소주병 휘두른 적 없어\\"…특수폭행 혐의 부인."}, {"cycle_id": 11, "release_id": 51, "job_id": 317, "topic_id": 561, "input_hash": "4d79e7cce7d040dc8c31d532cd67854d8a60d8e5e1137fd3472d2f1be4131762", "category": "culture", "title": "정준하, \'낮에 먹은 새우\' 10년 만에 후속 자작시 공개"}, {"cycle_id": 11, "release_id": 51, "job_id": 318, "topic_id": 563, "input_hash": "6f00f2828208fe4b83f437750c2f617afd55953fd443e5d5d8bfd39bb9927daf", "category": "culture", "title": "\'파이널 테이블\' 안효섭, 천재 셰프 등판 (첫방) [T-데이]"}, {"cycle_id": 11, "release_id": 52, "job_id": 320, "topic_id": 613, "input_hash": "3c1e90e59c2985a5d62b03ca17491a9319ab4d86235121bc1b3bab39f1c80785", "category": "sports", "title": "“46세에 현역이라니, 역시 외계인”···‘브라질 축구 레전드’ 호나..."}, {"cycle_id": 12, "release_id": 57, "job_id": 354, "topic_id": 661, "input_hash": "620fca295ab1f29e6c8bcdaf59ab2e007ae2a4c7170b0d659be89facc677d066", "category": "culture", "title": "정해인, \'D.P.\' 시즌3 공개 러브콜…\\"안준호 전역 시켜줬으면\\""}, {"cycle_id": 12, "release_id": 57, "job_id": 355, "topic_id": 662, "input_hash": "1936ed5c73c4f200143df5145d152ebf7d4653512ab46c2504e82532a2b9bb2f", "category": "culture", "title": "1247회 로또당첨번호조회…1등 당첨금액 36억 3,743만원 8명(3보)"}, {"cycle_id": 12, "release_id": 58, "job_id": 356, "topic_id": 632, "input_hash": "2248532f0e40cae674d6baac2f94cbcab40b7c112049ca0d73a398063e9699b6", "category": "sports", "title": "FC서울, 10년 만의 K리그1 우승 축포…통산 7번째 우승별(종합)"}, {"cycle_id": 12, "release_id": 58, "job_id": 357, "topic_id": 634, "input_hash": "8767c9fec1d95c7f8e2afdc7afa18b2e61864271f40a44cc0441a7ae1f9550ea", "category": "sports", "title": "FC서울, 강원과 비기고 우승 축포…10년 만에 통산 7번째 우승(종합2보)"}, {"cycle_id": 13, "release_id": 63, "job_id": 388, "topic_id": 722, "input_hash": "1c84538346e8674090a357622b25f8c97e7c9ac4f087a0be4bfde9737618555f", "category": "culture", "title": "박진영, 김유정 향한 김중희 접근 막았다 \\"급한 일로 찾아\\"(\'100일의 거짓..."}, {"cycle_id": 13, "release_id": 63, "job_id": 389, "topic_id": 723, "input_hash": "59635c359e85a80d45d2a908ff33ba53bef5ca755e5b25295258b4a53ff179fa", "category": "culture", "title": "\\"명품 배우 김지원, 5·18 광주 민주화 운동 피해자 구하나\\"… \'닥터X\' 뇌..."}], "expected_selected_count": 13, "reason": "operator_low_priority_unpublished", "new_model_calls": 0}')
