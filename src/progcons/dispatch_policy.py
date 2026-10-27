"""Bound new inference by its owning cycle; harvesting never needs permission.

The index is a short-lived projection, not a new request identity or queue.
Deadline checks use wall time on every dispatch, even with a cached index.
"""
from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta

from .cycle_timing import aware, cycle_policy
from .llm_state import FreeBudgetDeferred, RouterState

PRIMARY = {'politics', 'international', 'society', 'economy'}
SECONDARY = {'culture', 'sports', 'tech_science'}
INDEX_KEY = 'dispatch_policy_v21'


class DispatchDeferred(FreeBudgetDeferred):
    """A checkpoint, not a failed analysis or permission to retry another model."""
    def __init__(self, key):
        super().__init__(key)
        self.reason = 'cycle_dispatch_held'


def build_index(settings, factory, *, now=None):
    from sqlalchemy import select

    from .analysis_admission import admission_reason, category_cap
    from .db import session_scope
    from .models import AnalysisJob, CategoryAgentRun, ManagerCycle, Topic
    actual = time.time() if now is None else now
    index = {'at': actual, 'cycles': {}, 'releases': {}, 'topics': {}, 'held_topics': {},
             'focus_topics': {}, 'focus_keys': []}
    with session_scope(factory) as session:
        for cycle in session.scalars(select(ManagerCycle)):
            report = json.loads(cycle.report_json or '{}')
            stored = report.get('execution', {}).get('timing_policy') or cycle_policy(settings)
            end = min(aware(cycle.started_at) + timedelta(seconds=stored['work_budget_seconds']),
                      aware(cycle.window_end) - timedelta(seconds=stored['reserve_seconds']))
            index['cycles'][str(cycle.id)] = {'cycle_id': cycle.id, 'until': end.timestamp()}
        for agent in session.scalars(select(CategoryAgentRun)):
            report = json.loads(agent.report_json or '{}')
            rid = report.get('release_id') or (report.get('publishing') or {}).get('release_id')
            if not isinstance(rid, int):
                continue
            context = {'cycle_id': agent.cycle_id, 'release_id': rid, 'category': agent.category}
            index['releases'][str(rid)] = context
            jobs = list(session.scalars(select(AnalysisJob).where(AnalysisJob.release_id == rid)))
            from .completion_policy import focus_job
            focus = focus_job(jobs)
            if focus:
                index['focus_topics'][str(rid)] = focus.topic_id
                if (focus.error or '').startswith('batch_pending:'):
                    index['focus_keys'].append(focus.error.removeprefix('batch_pending:'))
            for job in jobs:
                index['topics'][str(job.topic_id)] = {**context, 'topic_id': job.topic_id}
            if settings.secondary_analysis_gate_enabled and agent.category in SECONDARY:
                ready = sum(j.status == 'ready' for j in jobs)
                available = max(0, category_cap(settings, agent.category) - ready)
                candidates = []
                for job in jobs:
                    if job.status in {'ready', 'excluded'}:
                        continue
                    topic = session.get(Topic, job.topic_id)
                    if not topic:
                        continue
                    reason = admission_reason(session, settings, topic)
                    if reason:
                        index['held_topics'][str(topic.id)] = 'related_articles_below_threshold'
                    else:
                        candidates.append(topic)
                for topic in sorted(candidates, key=lambda t: (-t.issue_score, t.id))[available:]:
                    index['held_topics'][str(topic.id)] = 'secondary_cycle_cap'
    return index


class DispatchPolicy:
    def __init__(self, settings, state=None, *, factory=None):
        self.settings, self.factory = settings, factory
        self.enabled = settings.analysis_dispatch_cutoff_enabled
        self.state = state or (RouterState(settings) if self.enabled else None)
        self.index = None

    def _index(self, *, refresh=False):
        if self.index is not None and not refresh:
            return self.index
        saved = self.state.get(INDEX_KEY, {})
        if not refresh and saved and time.time() - saved['at'] < 15:
            self.index = saved
            return saved
        owned = self.factory is None
        factory = self.factory
        if owned:
            from .db import build_session_factory
            factory = build_session_factory(self.settings.database_url, create_schema=False)
        try:
            self.index = build_index(self.settings, factory)
            self.state.set(INDEX_KEY, self.index)
            return self.index
        finally:
            if owned:
                factory.kw['bind'].dispose()

    def context(self, context):
        if not self.enabled:
            return dict(context)
        index = self._index()
        linked = index['releases'].get(str(context.get('release_id'))) or index['topics'].get(str(context.get('topic_id'))) or {}
        # Durable release/topic ownership outranks the current runtime's cycle tag.
        return {**context, **linked}

    def decision(self, context, *, now=None):
        from .operations_policy import current
        if current(self.settings, self.state) and any(context.get(k) for k in
                ('research_run_id','research_job_id')):
            return {'allowed':False,'reason':'operations_research_disabled'}
        if not self.enabled:
            from .recovery_mode import scope_allowed
            if not scope_allowed(self.settings, context):
                return {'allowed': False, 'reason': 'recovery_only_other_cycle'}
            return {'allowed': True, 'reason': 'legacy_policy_disabled'}
        actual = time.time() if now is None else now
        try:
            from .operations_policy import issue_budget_blocked
            if issue_budget_blocked(self.settings,self.state,context):
                return {'allowed':False,'reason':'operations_issue_call_budget'}
            context = self.context(context)
            cid = context.get('cycle_id')
            from .fresh_policy import scope
            fresh = scope(self.settings, context, self.state)
            if fresh is not None and not fresh[0]:
                return {'allowed': False, 'reason': fresh[1]}
            from .recovery_mode import scope_allowed
            if not scope_allowed(self.settings, context, self.state):
                return {'allowed': False, 'reason': 'recovery_only_other_cycle'}
            # Research and explicitly unscoped API calls retain their own budgets.
            # Cycle-owned requests with an unresolved owner fail closed below.
            if cid is None and not context.get('release_id') and not context.get('topic_id'):
                return {'allowed': True, 'reason': 'outside_manager_cycle'}
            index = self._index()
            cycle = index['cycles'].get(str(cid))
            if cycle is None:
                index = self._index(refresh=True)
                context = self.context(context)
                cid = context.get('cycle_id')
                cycle = index['cycles'].get(str(cid))
            if cycle is None:
                return {'allowed': False, 'reason': 'cycle_owner_unresolved'}
            from .bounded_recovery import active
            bounded = active()
            if bounded is not None:
                selected = bounded.decision(context)
                if selected is not None:
                    return selected
            grant = self.state.get('dispatch_resume:' + str(cid), {})
            until = max(cycle['until'], grant.get('until', 0))
            bound = self.state.get('dispatch_window:' + str(cid), {})
            if bound.get('until') is not None:
                until = min(until, bound['until'])
            allowed_reason = 'within_cycle_budget'
            if actual >= until:
                from .selected_recovery import recovery_until
                recovered = recovery_until(self.settings, self.state, context, actual)
                if recovered is not None:
                    until = recovered
                    allowed_reason = 'explicit_selected_recovery'
            if actual >= until:
                return {'allowed': False, 'reason': 'cycle_grace_expired', 'until': until, 'cycle_id': cid}
            reason = index['held_topics'].get(str(context.get('topic_id')))
            if reason:
                return {'allowed': False, 'reason': reason, 'until': until, 'cycle_id': cid}
            return {'allowed': True, 'reason': allowed_reason, 'until': until, 'cycle_id': cid}
        except Exception:  # noqa: BLE001 - unavailable policy must never authorize a billable call
            return {'allowed': False, 'reason': 'dispatch_policy_unavailable'}

    def for_key(self, key):
        from .operations_policy import current
        if current(self.settings, self.state) and self.state is not None:
            with self.state.db() as db:
                row=db.execute('SELECT schema_name FROM llm_request_meta WHERE key=?',(key,)).fetchone()
            if row and (row[0] or '').startswith('Research'):
                return {'allowed':False,'reason':'operations_research_disabled'}
        if not self.enabled:
            return self.decision({})
        from .selected_recovery import HOLD_PREFIX
        if self.state.get(HOLD_PREFIX + key):
            return {'allowed': False, 'reason': 'input_refresh_requires_revalidation'}
        metadata = self.metadata(key)
        if not any(metadata.get(k) is not None for k in ('cycle_id', 'release_id', 'topic_id', 'research_run_id')):
            return {'allowed': False, 'reason': 'cycle_owner_unresolved'}
        return self.decision(metadata)

    def metadata(self, key):
        with self.state.db() as db:
            row = db.execute('SELECT context FROM llm_request_meta WHERE key=?', (key,)).fetchone()
        return json.loads(row[0]) if row else {}

    def priority(self, context):
        if not self.enabled:
            return (0,)
        try:
            context = self.context(context)
        except Exception:  # noqa: BLE001 - fail closed on unavailable policy
            return (2,)
        from .completion_policy import enabled
        primary = 0 if context.get('category') in PRIMARY else 1
        if enabled(self.settings):
            index = self._index()
            focus = index.get('focus_topics', {}).get(str(context.get('release_id')))
            cycle = index['cycles'].get(str(context.get('cycle_id')), {})
            return (primary, -cycle.get('until', 0), 0 if context.get('topic_id') == focus else 1)
        return (primary,)

    def select(self, rows):
        if not self.enabled:
            return rows
        selected = []
        for row in rows:
            decision = self.for_key(row['key'])
            if decision['allowed']:
                selected.append(row)
            else:
                self.note(row['key'], decision)
        from .completion_policy import enabled
        if enabled(self.settings):
            focus_keys = self._index().get('focus_keys', [])
            from .completion_frontier import priority_keys
            frontier = priority_keys(self.settings, self.state, selected, self.metadata)
            return sorted(selected, key=lambda row: (self.priority(self.context(self.metadata(row['key']))),
                          row['key'] not in frontier, row['key'] not in focus_keys, row['updated']))
        return sorted(selected, key=lambda row: self.priority(self.metadata(row['key'])))

    def note(self, key, decision):
        if not self.enabled:
            return
        marker = 'dispatch_hold:' + key
        if self.state.get(marker) != decision['reason']:
            self.state.set(marker, decision['reason'])
            self.state.event('dispatch_held', key=key, reason=decision['reason'], cycle_id=decision.get('cycle_id'))

    def blocked_topics(self, release_id):
        if not self.enabled:
            return []
        try:
            return [int(tid) for tid, context in self._index()['topics'].items()
                    if context['release_id'] == release_id and not self.decision(context)['allowed']]
        except Exception:  # noqa: BLE001 - fail closed on unavailable policy
            return []  # The release-level gate already fails closed on unavailable policy.

    def summary(self):
        if not self.enabled:
            return {'policy_enabled': False}
        with self.state.db() as db:
            rows = [dict(r) for r in db.execute("SELECT key,status FROM llm_requests WHERE status IN ('queued','free_retry','backup_queued')")]
        reasons = {}
        for row in rows:
            reason = self.for_key(row['key'])['reason']
            reasons[reason] = reasons.get(reason, 0) + 1
        return {'policy_enabled': True, 'request_counts_by_dispatch_reason': reasons}


def grant_resume(settings, cycle_id, minutes, *, factory=None):
    if not 1 <= minutes <= 60:
        raise ValueError('resume_minutes_must_be_1_to_60')
    if not settings.analysis_dispatch_cutoff_enabled:
        raise ValueError('install_and_configure_v21_first')
    policy = DispatchPolicy(settings, factory=factory)
    if str(cycle_id) not in policy._index(refresh=True)['cycles']:
        raise ValueError('cycle_not_found')
    grant = {'cycle_id': cycle_id, 'until': time.time() + minutes * 60,
             'expires_at': (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat(),
             'secondary_admission_still_enforced': True, 'scheduler_started': False}
    with policy.state.db() as db:
        db.execute('DELETE FROM routing_state WHERE key=?', ('dispatch_window:' + str(cycle_id),))
    policy.state.set('dispatch_resume:' + str(cycle_id), grant)
    return grant
