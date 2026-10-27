"""Explicit recovery of an existing cycle; no new collection or paid inference."""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select

from .briefing import aware
from .db import advisory_lock, session_scope
from .gpt_client import OpenAIResponsesGPT, _response_result
from .llm_state import BatchPending, RouterState, digest, request_context
from .models import AnalysisJob, CategoryAgentRun, ManagerCycle


class InputReconstructionMismatch(ValueError):
    pass


class EditorialProbe(ValueError):
    pass


class SavedOnlyGPT(OpenAIResponsesGPT):
    """Use the installed parser to rebuild options, then check their exact hash.

    _request never calls a provider. Even an input mismatch cannot launch a new
    request. The original raw result remains in SQLite on every path.
    """
    def __init__(self, settings, state, request_key, cycle_id, *, probe=False):
        super().__init__(settings.openai_api_key or 'local-cache-only', settings=settings,
                         reasoning_effort=settings.manager_reasoning_effort, max_attempts=2)
        self.saved_state, self.expected_key, self.cycle_id = state, request_key, cycle_id
        self.probe, self.verified = probe, False
        self.local_status = None

    def _request(self, *, schema, budget=None, reduce_batch=False, **options):
        canonical = {**options, 'model': 'gpt-6-luna', 'reasoning': {'effort': 'none'}}
        legacy = digest({'routing_version': 1, 'options': canonical})
        scoped = digest({'routing_version': 2, 'scope': {'cycle_id': self.cycle_id}, 'legacy_key': legacy})
        if self.expected_key not in {legacy, scoped}:
            raise InputReconstructionMismatch('editorial_input_hash_changed_no_request_sent')
        row = self.saved_state.request(self.expected_key)
        if not row:
            raise ValueError('editorial_request_missing')
        self.verified, self.local_status = True, row['status']
        if row['status'] == 'completed':
            output = _response_result(json.loads(row['result']), schema, {})
            if self.probe:
                raise EditorialProbe('exact_cached_request_verified')
            return output
        if self.probe:
            raise EditorialProbe('exact_pending_request_verified')
        if row['status'] == 'failed':
            raise ValueError('known_failed_editorial_request_not_reopened')
        raise BatchPending(self.expected_key)


def _window(report):
    from .category_agents import CycleWindow
    window = report['window']
    return CycleWindow(aware(window['start']), aware(window['end']), aware(window['source_start']),
                       aware(window['main_scheduled_at']) if window.get('main_scheduled_at') else None)


def seed_editorial(settings, factory, cycle_id, *, apply=False):
    """Verify original request keys against historical inputs before attaching results."""
    from .category_agents import _main_snapshot
    from .editorial_queue import resume_editorial_tasks
    from .reader_briefing_service import generate_day_overviews
    from .runtime_logs import runtime_logging

    state = RouterState(settings)
    with session_scope(factory) as session:
        cycle = session.get(ManagerCycle, cycle_id)
        if cycle is None or not cycle.finished_at:
            raise ValueError('existing_finished_cycle_required')
        report = json.loads(cycle.report_json)
    targets = []
    for category, overview in report.get('category_overviews', {}).items():
        for error in overview.get('errors', []):
            if 'Luna Batch 결과 대기:' in error.get('reason', ''):
                match = re.search(r'\b[a-f0-9]{64}\b', error['reason'])
                if match:
                    targets.append(('overview', category, match[0]))
    for error in report.get('errors', []):
        if error.startswith('주요 이슈 편집 실패: BatchPending:'):
            match = re.search(r'\b[a-f0-9]{64}\b', error)
            if match:
                targets.append(('main', None, match[0]))
    results = []
    # A probe bypasses the new queue and never returns output to a writer.
    probe_settings = settings.model_copy(update={'llm_routing_mode': 'openai'})
    for kind, category, key in dict.fromkeys(targets):
        row = state.request(key)
        item = {'kind': kind, 'category': category, 'request_key': key,
                'request_status': row['status'] if row else 'missing', 'verified': False}
        results.append(item)
        if not row or row['status'] in {'failed', 'backup_unknown'}:
            item['skipped'] = 'missing_failed_or_unknown_request_preserved'
            continue
        as_of = datetime.fromtimestamp(row['created'], UTC)

        def replay(gpt, config, kind=kind, category=category, as_of=as_of):
            with request_context(cycle_id=cycle_id):
                if kind == 'overview':
                    return generate_day_overviews(factory, config, gpt,
                        as_of.astimezone(ZoneInfo(settings.feed_timezone)).date(),
                        categories=[category], main=False, as_of=as_of)
                return _main_snapshot(factory, config, _window(report),
                    {'errors': [], 'editing_categories': report.get('editing_categories', [])},
                    gpt=gpt, now=as_of)

        probe = SavedOnlyGPT(settings, state, key, cycle_id, probe=True)
        try:
            replay(probe, probe_settings)
            item['verified'] = probe.verified
        finally:
            probe.client.close()
        if not probe.verified:
            item['skipped'] = 'historical_input_hash_mismatch_or_input_no_longer_available'
            continue
        if apply:
            with runtime_logging(settings, 'manager', cycle_id=cycle_id):
                client = SavedOnlyGPT(settings, state, key, cycle_id)
                try:
                    replay(client, settings)
                finally:
                    client.client.close()
            item['attached'] = True
    # These result applications are local writes and strictly avoid API calls.
    applied = resume_editorial_tasks(settings, factory, cycle_id=cycle_id, cached_only=True) if apply else None
    return {'cycle_id': cycle_id, 'targets': results, 'result_application': applied, 'provider_calls': 0}


def recover_cycle(settings, factory, cycle_id, *, apply=False):
    """Preserve waiting Batch identities, wake queued jobs, requeue only interrupted owners."""
    from .scheduler import _schedule_lock
    state = RouterState(settings)
    with _schedule_lock(factory) as schedule, advisory_lock(factory, 'progcons-category-manager') as manager:
        if not schedule or not manager:
            raise RuntimeError('active_worker_lock_recovery_refused')
        with session_scope(factory) as session:
            cycle = session.get(ManagerCycle, cycle_id)
            if cycle is None or cycle.status == 'running' or not cycle.finished_at:
                raise ValueError('existing_finished_cycle_required')
            releases = set()
            for agent in session.scalars(select(CategoryAgentRun).where(CategoryAgentRun.cycle_id == cycle_id)):
                detail = json.loads(agent.report_json)
                release = detail.get('release_id') or (detail.get('publishing') or {}).get('release_id')
                if isinstance(release, int):
                    releases.add(release)
            jobs = list(session.scalars(select(AnalysisJob).where(
                AnalysisJob.release_id.in_(releases)).with_for_update()))
            before = [{'job_id': j.id, 'release_id': j.release_id, 'topic_id': j.topic_id,
                       'status': j.status, 'attempts': j.attempts,
                       'request_key': j.error.removeprefix('batch_pending:') if (j.error or '').startswith('batch_pending:') else None}
                      for j in jobs]
            interrupted = [j for j in jobs if j.status == 'running']
            if apply:
                # Wake-up intent precedes the application transition. Waiting jobs
                # retain their keys; only known completion can make them runnable.
                state.set('batch_resume_releases', sorted(set(state.get('batch_resume_releases', [])) | releases))
                for job in interrupted:
                    job.status, job.worker_id, job.error = 'queued', None, None
                    job.started_at = job.finished_at = None
    editorial = seed_editorial(settings, factory, cycle_id, apply=apply)
    return {'cycle_id': cycle_id, 'applied': apply, 'release_ids': sorted(releases), 'jobs_before': before,
            'running_requeued': len(interrupted) if apply else 0,
            'waiting_batch_preserved': sum(j['status'] == 'waiting_batch' for j in before),
            'editorial': editorial, 'provider_calls': 0, 'historical_cycle_preserved': True,
            'ready_results_preserved': True, 'paid_backup_configured': bool(settings.llm_paid_backup_enabled and
                (settings.anthropic_api_key or settings.gemini_paid_api_key))}
