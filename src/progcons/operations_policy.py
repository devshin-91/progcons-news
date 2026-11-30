"""Versioned operations policy; old inputs and request identities remain immutable."""
from __future__ import annotations

import json
import sqlite3
import time
from collections import Counter
from pathlib import Path

KEY = 'operations_policy_v38'
INPUT = 'operations_input_v38:'
DEFAULTS = {'version':38,'enabled':True,'comment_sample_size':50,
    'comment_part_size':6,'comment_token_budget':32000,'primary_topics':2,
    'secondary_topics':1,'max_open_jobs':12,'paid_jobs_per_tick':20,
    'paid_tick_seconds':45,'recovery_poll_seconds':10,'research_enabled':False,
    'issue_paid_call_limit':80}


def current(settings, state=None):
    if state is not None:
        value = state.get(KEY)
    else:
        path = Path(settings.llm_state_file)
        if not path.is_file():
            return None
        try:
            with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=5) as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name='routing_state'").fetchone():
                    return None
                row=db.execute('SELECT value FROM routing_state WHERE key=?',(KEY,)).fetchone()
            value=json.loads(row[0]) if row else None
        except (sqlite3.Error,OSError,ValueError) as exc:
            raise ValueError('operations_policy_unavailable') from exc
    if value is None:
        return None
    if not isinstance(value,dict) or value.get('version')!=38 or type(value.get('enabled')) is not bool:
        raise ValueError('operations_policy_invalid')
    if not value['enabled']:
        return None
    if any(type(value.get(k)) is not type(v) or value[k]!=v for k,v in DEFAULTS.items()):
        raise ValueError('operations_policy_invalid')
    if type(value.get('legacy_topic_max')) is not int or value['legacy_topic_max']<0:
        raise ValueError('operations_watermark_invalid')
    return value


def sample(session, settings, topic_id, article_ids):
    from .eligibility import stratified_topic_comments
    p=current(settings)
    from .fresh_policy import new_input
    if not p or topic_id<=p['legacy_topic_max'] and not new_input(settings):
        return None
    return stratified_topic_comments(session,topic_id,article_ids,
        min(settings.max_comments_sent_to_gpt_per_topic,p['comment_sample_size']),engagement_fraction=.5)


def register_input(settings, key, topic_id):
    from .llm_state import RouterState
    p=current(settings)
    from .fresh_policy import new_input
    if p and (topic_id>p['legacy_topic_max'] or new_input(settings)):
        state=RouterState(settings)
        marker=INPUT+key
        if state.get(marker) is None:
            state.set(marker,{'version':38,'topic_id':topic_id,'input_hash':key,
                'sample_size':p['comment_sample_size'],'part_size':p['comment_part_size'],
                'token_budget':p['comment_token_budget']})


def request_policy(settings,state,context):
    p=current(settings,state)
    if not p or not context.get('input_hash'):
        return None
    saved=state.get(INPUT+context['input_hash'])
    if (isinstance(saved,dict) and saved.get('input_hash')==context['input_hash']
            and saved.get('topic_id')==context.get('topic_id')):
        return saved
    return None


def admit(session,settings,topics):
    from sqlalchemy import func, select

    from .dispatch_policy import PRIMARY
    from .models import AnalysisJob
    p=current(settings)
    if not p:
        return topics
    from .fresh_policy import new_input, read
    fresh = new_input(settings)
    watermark = read(settings)['job_watermark'] if fresh else None
    active=session.scalar(select(func.count()).select_from(AnalysisJob).where(
        AnalysisJob.id>watermark if fresh else AnalysisJob.topic_id>p['legacy_topic_max'],
        AnalysisJob.status.in_(['queued','running','waiting_batch']))) or 0
    available=max(0,p['max_open_jobs']-active)
    counts=Counter();chosen=[]
    for topic in sorted(topics,key=lambda t:(t.category not in PRIMARY,-t.issue_score,t.id)):
        if topic.id<=p['legacy_topic_max'] and not fresh:
            chosen.append(topic)
            continue
        cap=p['primary_topics'] if topic.category in PRIMARY else p['secondary_topics']
        if available and counts[topic.category]<cap:
            chosen.append(topic);counts[topic.category]+=1;available-=1
    return chosen


def fair_order(state,rows,metadata):
    """Finish near-complete issues; every fifth turn gives oldest work first."""
    if not rows:
        return []
    turn=state.get('operations_fair_turn_v38',0)
    age=sorted(rows,key=lambda r:(r['created'],r['key']))
    grouped={}
    # Existing policy supplies focus/frontier priority inside each issue.
    for row in rows:
        ctx=metadata(row['key']);group=(ctx.get('release_id'),ctx.get('topic_id'))
        grouped.setdefault(group,[]).append(row)
    slots=list(grouped)
    def remaining(group):
        context=metadata(grouped[group][0]['key'])
        value=state.get('operations_progress_v38:'+str(context.get('input_hash'))) or {}
        if value.get('job_id')==context.get('job_id') and value.get('topic_id')==context.get('topic_id'):
            return value.get('remaining',10**9)
        return 10**9
    oldest=metadata(age[0]['key'])
    focus=((oldest.get('release_id'),oldest.get('topic_id')) if turn%5==4 else min(slots,key=remaining))
    urgent=grouped[focus][:4]
    selected={r['key'] for r in urgent}
    return urgent+[r for r in age if r['key'] not in selected]


def issue_budget_blocked(settings,state,context,db=None):
    from .model_routing_policy import current as model_policy
    explicit = model_policy(settings, db=db)
    if explicit and explicit['issue_limit'] is None:
        return False
    p=request_policy(settings,state,context)
    if not p:
        return False
    def count(conn):
        return conn.execute("SELECT count(*) FROM llm_paid_attempts a JOIN llm_request_meta m ON m.key=a.request_key "
            "WHERE json_extract(m.context,'$.input_hash')=? AND json_extract(m.context,'$.job_id')=?",
            (context['input_hash'],context.get('job_id'))).fetchone()[0]
    if db is not None:
        total=count(db)
    else:
        with state.db() as conn:
            total=count(conn)
    return total >= (explicit['issue_limit'] if explicit else DEFAULTS['issue_paid_call_limit'])


def activate(settings,factory):
    from sqlalchemy import func, select

    from .db import session_scope
    from .llm_state import RouterState
    from .models import Topic
    state=RouterState(settings)
    existing=current(settings,state)
    if existing:
        return existing
    with session_scope(factory) as db:
        watermark=db.scalar(select(func.max(Topic.id))) or 0
    value={**DEFAULTS,'legacy_topic_max':watermark,'activated_at':time.time()}
    state.set(KEY,value)
    return value
