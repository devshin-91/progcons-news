"""Read-only per-job spend attribution, keeping missing usage explicitly unknown."""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import Counter
from pathlib import Path


def attribution(value,jobs,cycles):
    if value.get('billing_mode')=='paid_probe':
        return 'validation',None
    if (value.get('schema') in {'EditionBriefing','MainSelection'} and value.get('job_id') is None
            and value.get('cycle_id') in cycles):
        return 'editorial',None
    job=jobs.get(value.get('job_id'))
    if job is None:
        return ('outside' if value.get('job_id') is not None else 'unattributed'),None
    if value.get('topic_id')!=job['topic_id'] or value.get('release_id')!=job['release_id']:
        return 'unattributed',None
    key=value.get('input_hash')
    if key is None or key=='':
        return 'job_only',job
    if key==job['input_hash']:
        return 'verified_input',job
    if isinstance(key,str) and re.fullmatch('[a-f0-9]{64}',key):
        return 'superseded_input',job
    return 'unattributed',None


def report(settings,factory):
    from sqlalchemy import select

    from .config import PROJECT_ROOT
    from .cycle_timing import aware
    from .db import session_scope
    from .models import (
        AnalysisJob,
        ManagerCycle,
        TopicAnalysisArtifact,
        TopicPublication,
    )
    from .operations_policy import current
    from .recovery_mode import current as mode
    selected=mode(settings) or {}
    with session_scope(factory) as db:
        cycles=set(selected.get('cycle_ids',[])) if selected.get('enabled') else set(db.scalars(select(ManagerCycle.id)))
        query=select(AnalysisJob)
        if selected.get('enabled'):
            query=query.where(AnalysisJob.release_id.in_(selected.get('release_ids',[])))
        jobs={j.id:{'job_id':j.id,'release_id':j.release_id,'topic_id':j.topic_id,
                    'input_hash':j.input_hash,'status':j.status,'paid_calls':0,'failed_calls':0,
                    'usage_missing':0,'tokens':{},'published':False,'article_ready':False,
                    'input_verified_paid_calls':0,'input_unverified_paid_calls':0,'superseded_input_paid_calls':0,
                    'created_at':j.created_at.isoformat(),'finished_at':j.finished_at.isoformat() if j.finished_at else None}
              for j in db.scalars(query)}
        by_scope={(j['release_id'],j['topic_id']):j for j in jobs.values()}
        for publication,artifact in db.execute(select(TopicPublication,TopicAnalysisArtifact).join(
                TopicAnalysisArtifact,TopicAnalysisArtifact.id==TopicPublication.artifact_id)):
            row=by_scope.get((publication.release_id,publication.topic_id))
            if row is not None:
                row.update(published=True,article_ready=artifact.status=='article_ready',
                    published_at=publication.published_at.isoformat())
                row['seconds_to_first_publication']=(aware(publication.published_at)-aware(row['created_at'])).total_seconds()
    state_path=Path(settings.llm_state_file)
    unknown=[]
    resolved_unknown=0
    if state_path.is_file():
        with sqlite3.connect(state_path.resolve().as_uri()+'?mode=ro',uri=True,timeout=5) as conn:
            for row in jobs.values():
                count=conn.execute("SELECT count(*) FROM llm_paid_attempts a JOIN llm_request_meta m ON m.key=a.request_key "
                    "WHERE json_extract(m.context,'$.job_id')=? AND json_extract(m.context,'$.input_hash')=?",
                    (row['job_id'],row['input_hash'])).fetchone()[0]
                row['ledger_paid_attempts']=count
                marker=conn.execute('SELECT value FROM routing_state WHERE key=?',('operations_input_v38:'+row['input_hash'],)).fetchone()
                row['issue_budget_held']=bool(marker and count>=80)
            for key,error,schema,raw in conn.execute("SELECT r.key,r.error,m.schema_name,m.context FROM llm_requests r "
                    "LEFT JOIN llm_request_meta m ON m.key=r.key WHERE r.status='backup_unknown'"):
                try:
                    context=json.loads(raw or '{}')
                except ValueError:
                    context={}
                if selected.get('enabled') and context.get('cycle_id') not in cycles and context.get('job_id') not in jobs:
                    continue
                from .resume_checkpoint import resolve_key
                resolved=resolve_key(conn,key)
                completed=conn.execute("SELECT status FROM llm_requests WHERE key=?",(resolved,)).fetchone()
                if resolved!=key and completed and completed[0]=='completed':
                    resolved_unknown+=1
                    continue
                unknown.append({'request_key':key,'reason':error,'schema':schema,
                    **{field:context.get(field) for field in ['cycle_id','release_id','topic_id','job_id','input_hash']}})
    folder=Path(settings.manager_agent_log_dir)
    folder=(folder if folder.is_absolute() else PROJECT_ROOT/folder)/'api_usage'
    seen=set();unattributed=malformed=outside=0
    breakdown=Counter();shared={k:{'calls':0,'usage_missing':0,'tokens':{}} for k in ['editorial','validation']}
    for path in sorted(folder.glob('*.jsonl')):
        with path.open() as source:
            for line in source:
                try:
                    value=json.loads(line)
                    if value.get('event')!='api_usage' or value.get('billing_mode') not in {'paid_backup','paid_probe'}:
                        continue
                    identity=value.get('call_id')
                    if not isinstance(identity,str) or not identity:
                        raise ValueError('missing_call_id')
                    if identity in seen:
                        continue
                    seen.add(identity)
                    scope,row=attribution(value,jobs,cycles)
                    breakdown[scope]+=1
                    if scope in {'editorial','validation'}:
                        item=shared[scope];item['calls']+=1
                        item['usage_missing']+=not bool(value.get('usage_reported'))
                        for field in ['input','output','cached_input','cache_write']:
                            count=(value.get('usage') or {}).get(field)
                            if isinstance(count,(int,float)) and not isinstance(count,bool):
                                item['tokens'][field]=item['tokens'].get(field,0)+count
                        continue
                    if scope=='outside':
                        outside+=1
                        continue
                    if scope=='unattributed':
                        unattributed+=1
                        continue
                    row[{'verified_input':'input_verified_paid_calls','job_only':'input_unverified_paid_calls',
                         'superseded_input':'superseded_input_paid_calls'}[scope]]+=1
                    row['paid_calls']+=1;row['failed_calls']+=not bool(value.get('success'))
                    usage=value.get('usage') or {}
                    if not value.get('usage_reported'):
                        row['usage_missing']+=1
                    for field in ['input','output','cached_input','cache_write']:
                        count=usage.get(field)
                        if isinstance(count,(int,float)) and not isinstance(count,bool):
                            row['tokens'][field]=row['tokens'].get(field,0)+count
                except (ValueError,TypeError,AttributeError):
                    malformed+=1
    buckets=Counter()
    for row in jobs.values():
        bucket='completed' if row['status']=='ready' else 'excluded' if row['status']=='excluded' else 'unfinished'
        buckets[bucket]+=row['paid_calls']
    return {'efficiency_report_version':42,'operations_policy':current(settings),'jobs':list(jobs.values()),
        'published':sum(j['published'] for j in jobs.values()),
        'article_ready':sum(j['article_ready'] for j in jobs.values()),
        'fully_ready':sum(j['status']=='ready' for j in jobs.values()),
        'paid_calls_by_final_state':dict(buckets),'unattributed_paid_calls':unattributed,
        'outside_selected_jobs_calls':outside,'malformed_lines':malformed,
        'attribution_breakdown':dict(breakdown),'shared_paid_usage':shared,
        'unknown_paid_count':len(unknown),'unknown_paid_requests':unknown,
        'resolved_unknown_paid_count':resolved_unknown,'original_unknown_requests_preserved':True,
        'cost_currency':None,'note':'Job-only and superseded-input spending is separate from verified input. Shared editorial/validation is not assigned to a post. No price table configured.',
        'new_model_calls':0}


def command(root,argv):
    from .db import build_session_factory
    from .pipeline_control import bootstrap
    parser=argparse.ArgumentParser(prog='background efficiency schedule')
    parser.add_argument('--brief',action='store_true')
    args=parser.parse_args(argv)
    root,settings=bootstrap(root)
    factory=build_session_factory(settings.database_url,create_schema=False)
    try:
        value=report(settings,factory)
        if args.brief:
            value.pop('jobs')
            value.pop('unknown_paid_requests')
        print(json.dumps(value,ensure_ascii=False,indent=2))
        return 0
    finally:
        factory.kw['bind'].dispose()
