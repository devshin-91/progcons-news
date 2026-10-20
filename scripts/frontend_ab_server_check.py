#!/usr/bin/env python3
"""Server-side bounded read/parity and existing-key TTL proof. Does not flush/invalidate caches."""
from __future__ import annotations
import argparse
import json
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from frontend_ab_model import HOME_QUERY, checked_plan, digest, response_digest


def check(plan, run_label, api_url, min_ttl):
    from pydantic_settings import BaseSettings, SettingsConfigDict
    from progcons import __version__
    from progcons.config import PROJECT_ENV_FILE, Settings
    from progcons.ui_support import ApiClient, LocalBackend
    from progcons.feed_cache import _prefix, _snapshot_key, _redis
    from progcons.read_trace import config_fingerprint
    from check_ui_transport import digest as normalized_digest
    class UiSettings(BaseSettings):
        model_config=SettingsConfigDict(env_file=PROJECT_ENV_FILE,extra='ignore')
        progcons_ui_force_api:bool|None=None
        progcons_screen_trace_file:str=''
    settings=Settings();ui=UiSettings();api=ApiClient(api_url);backend=None
    flags={'shared_snapshot':settings.home_shared_snapshot_enabled,'local_lazy':settings.progcons_local_backend_lazy,
           'session_navigation':settings.progcons_ui_session_navigation,'ui_force_api':ui.progcons_ui_force_api,
           'screen_trace':bool(ui.progcons_screen_trace_file),'read_trace':bool(settings.progcons_read_trace_file)}
    issues=[]
    if not all(flags[k] for k in ('shared_snapshot','local_lazy','session_navigation','screen_trace','read_trace')) or flags['ui_force_api'] is not False:
        issues.append('final local/session/snapshot configuration and tracing required')
    if settings.rights_profile not in {'research','licensed'}:issues.append('real-data profile required; portfolio is synthetic')
    if settings.rights_profile=='licensed' and not settings.rights_dataset_confirmed:issues.append('licensed dataset not confirmed')
    if __version__!=plan['backend_version']:issues.append('version differs from plan')
    day=date.fromisoformat(plan['date'])
    if day>=datetime.now(UTC).astimezone(ZoneInfo(settings.feed_timezone)).date():
        issues.append('use a past date for stable archive TTL')
    hashes={};equal=True
    try:
        backend=LocalBackend()
        a=api.get(HOME_QUERY.format(day=plan['date']));b=backend.home(top_limit=5,category_limit=100,ready_only=True,briefing_date=day)
        hashes['home']=response_digest(a);equal=normalized_digest(a)==normalized_digest(b)
        for key in plan['resources']:
            if not key.startswith('page:'):continue
            topic_id=int(key.split(':')[1]);a=api.get(f'/topics/{topic_id}/page');b=backend.page(topic_id)
            hashes[key]=response_digest(a);equal=equal and normalized_digest(a)==normalized_digest(b)
        if not equal:issues.append('API/local payload parity failed')
        changed_resources=sorted(key for key in set(hashes)|set(plan['resources']) if hashes.get(key)!=plan['resources'].get(key))
        if changed_resources:issues.append('plan response hashes changed: '+', '.join(changed_resources))
        client=_redis(settings)
        if client is None:raise ValueError('Redis required for cache-only comparison')
        raw=client.get(_prefix(settings)+':generation')
        if raw is None:raise ValueError('cache generation missing')
        generation=raw.decode('ascii')
        now=datetime.now(UTC)
        keys=[_snapshot_key(settings,generation,now,day)]
        keys.extend(f'{_prefix(settings)}:{generation}:topic:{k.split(":")[1]}:page' for k in plan['resources'] if k.startswith('page:'))
        ttls=[client._command('TTL',key) for key in keys]
        if not ttls or min(ttls)<min_ttl:issues.append('existing cache TTL below minimum; no TTL reset performed')
        if client.get(_prefix(settings)+':generation')!=raw:issues.append('generation changed during check')
        return {'passed':not issues,'issues':issues,'version':__version__,'run_label':run_label,'checked_at_utc':datetime.now(UTC).isoformat(),
          'plan_sha256':plan['plan_sha256'],'resources':hashes,'parity_equal':equal,'flags':flags,
          'backend_config_sha256':config_fingerprint(settings),'generation_sha256':digest(generation),
          'minimum_ttl_seconds':min(ttls),'checked_key_count':len(ttls),'required_minimum_ttl':min_ttl,
          'note':'Read-only data access; reads can populate cache misses. Existing TTLs are not extended. No DB/LLM write or cache-generation change.'}
    finally:
        if api._http is not None:api._http.close()
        if backend is not None:
            engine=backend.factory.peek_engine() if hasattr(backend.factory,'peek_engine') else backend.factory.kw['bind']
            if engine is not None:engine.dispose()


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--plan',type=Path,required=True);p.add_argument('--run-label',required=True)
    p.add_argument('--api-url',default='http://127.0.0.1:8000');p.add_argument('--minimum-ttl',type=int,default=900)
    p.add_argument('--output-json',type=Path,required=True);p.add_argument('--publish-json',type=Path)
    args=p.parse_args()
    try:
        if args.minimum_ttl<900:raise ValueError('minimum TTL cannot be below 900')
        plan=checked_plan(json.loads(args.plan.read_text(encoding='utf-8')))
        result=check(plan,args.run_label,args.api_url,args.minimum_ttl)
        args.output_json.parent.mkdir(parents=True,exist_ok=True)
        data=json.dumps(result,ensure_ascii=False,indent=2)+'\n'
        with args.output_json.open('x',encoding='utf-8') as handle:handle.write(data)
        if args.publish_json and result['passed']:
            # Explicit public metadata destination; never stores response bodies or credentials.
            args.publish_json.parent.mkdir(parents=True,exist_ok=True)
            temp=args.publish_json.with_name(args.publish_json.name+'.tmp');temp.write_text(data,encoding='utf-8');temp.replace(args.publish_json)
        print(json.dumps(result,ensure_ascii=False,indent=2));return 0 if result['passed'] else 2
    except Exception as exc:p.exit(2,f'Server A/B proof failed ({type(exc).__name__}); inspect settings and existing logs.\n')

if __name__=='__main__':raise SystemExit(main())
