"""Attach v16 request metadata to uniquely evidenced application releases."""
from __future__ import annotations

import json
import re
from collections import defaultdict


def migrate_release_context(state, factory, *, apply=False):
    from sqlalchemy import select

    from .db import session_scope
    from .models import AnalysisJob, CategoryAgentRun

    by_key, by_cycle_topic = defaultdict(set), defaultdict(set)
    with session_scope(factory) as session:
        agents = list(session.scalars(select(CategoryAgentRun)))
        release_cycles = defaultdict(set)
        for agent in agents:
            report = json.loads(agent.report_json or '{}')
            release = report.get('release_id') or (report.get('publishing') or {}).get('release_id')
            if isinstance(release, int):
                release_cycles[release].add(agent.cycle_id)
        for job in session.scalars(select(AnalysisJob)):
            identity = (job.release_id, job.id, job.topic_id)
            for key in re.findall(r'\b[a-f0-9]{64}\b', job.error or ''):
                by_key[key].add(identity)
            for cycle in release_cycles[job.release_id]:
                by_cycle_topic[(cycle, job.topic_id)].add(identity)
    plan, ambiguous = [], 0
    with state.db() as db:
        db.execute('BEGIN IMMEDIATE')
        for meta in db.execute('SELECT key,context FROM llm_request_meta').fetchall():
            context = json.loads(meta['context'])
            if context.get('release_id') is not None:
                continue
            matches = by_key[meta['key']] or by_cycle_topic[(context.get('cycle_id'), context.get('topic_id'))]
            if len(matches) != 1:
                ambiguous += bool(matches)
                continue
            release, job, topic = next(iter(matches))
            if context.get('topic_id') not in {None, topic}:
                ambiguous += 1
                continue
            updated = {**context, 'release_id': release, 'job_id': job, 'topic_id': topic}
            plan.append({'request_key': meta['key'], 'release_id': release, 'job_id': job})
            if apply:
                db.execute('UPDATE llm_request_meta SET context=? WHERE key=?',
                           (json.dumps(updated), meta['key']))
    exclusions = set()
    refusals = {'refusal', 'policy_blocked', 'content_filter', 'content_policy_violation',
                'safety', 'prohibited_content'}
    with state.db() as db:
        for event in db.execute("SELECT details FROM llm_events WHERE kind='free_error'"):
            details = json.loads(event[0])
            reason = details.get('provider_error_code') or details.get('reason')
            if reason in refusals and details.get('provider') and details.get('model'):
                exclusions.add((details['provider'], details['model'], reason))
        for row in db.execute("SELECT error FROM llm_requests WHERE status='failed' AND group_id IS NOT NULL"):
            if row['error'] in refusals:
                exclusions.add(('openai', 'gpt-6-luna', row['error']))
        for event in db.execute("SELECT e.details FROM llm_events e JOIN llm_requests r "
                                "ON r.key=e.request_key WHERE e.kind='saved_output_invalid' AND r.group_id IS NOT NULL"):
            reason = json.loads(event[0]).get('reason')
            if reason in refusals:
                exclusions.add(('openai', 'gpt-6-luna', reason))
        for attempt in db.execute("SELECT provider,model,error FROM llm_paid_attempts WHERE status='failed'"):
            if attempt['error'] in refusals:
                exclusions.add((attempt['provider'], attempt['model'], attempt['error']))
    if apply:
        for provider, model, reason in sorted(exclusions):
            state.exclude_model(provider, model, reason)
    return {'applied': apply, 'linked': plan, 'ambiguous_skipped': ambiguous,
            'historical_model_exclusions': [{'provider': p, 'model': m, 'reason': r}
                                            for p, m, r in sorted(exclusions)]}
