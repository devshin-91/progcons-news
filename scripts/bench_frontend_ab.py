#!/usr/bin/env python3
"""One immutable plan, two browser adapters. GET-only; no model/DB/cache mutation commands."""
from __future__ import annotations
import argparse
import asyncio
import json
import re
import time
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, build_opener
from frontend_ab_model import HOME_QUERY, VERSION, checked_plan, compare_runs, response_digest, make_plan, markdown_report, validate_base_url


class PreflightError(ValueError):
    """Controlled diagnostics that contain no response bodies or credentials."""


def get_json(url):
    validate_base_url(url.split('?', 1)[0])
    with build_opener(ProxyHandler({})).open(url, timeout=20) as response:
        return json.load(response)


def write_json(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2); handle.write('\n')


def capture(api, day, topic_ids=None):
    validate_base_url(api)
    version = get_json(api.rstrip('/')+'/health')['version']
    home = get_json(api.rstrip('/')+HOME_QUERY.format(day=day))
    if home.get('feed_date') != day:
        raise ValueError('home date mismatch')
    if topic_ids is None:
        # Bounded representative candidates. The actual plan freezes chosen IDs.
        topic_ids = list(dict.fromkeys(row['topic_id'] for rows in home.get('all_categories', home.get('categories', {})).values() for row in rows[:3]))
    pages = {str(i): get_json(api.rstrip('/')+f'/topics/{i}/page') for i in topic_ids}
    for topic_id, page in pages.items():
        if page.get('topic', {}).get('topic_id') != int(topic_id):
            raise ValueError('topic ID mismatch')
    return version, home, pages


def resources(api, plan):
    version, home, pages = capture(api, plan['date'], [int(k.split(':')[1]) for k in plan['resources'] if k.startswith('page:')])
    return version, {'home': response_digest(home), **{f'page:{i}': response_digest(page) for i, page in pages.items()}}


def check_evidence(proof, plan, run_label, now=None):
    now = now or datetime.now(UTC)
    reasons = []
    if not proof.get('passed') or proof.get('run_label') != run_label:
        reasons.append('server proof failed or belongs to another run')
    if proof.get('plan_sha256') != plan['plan_sha256'] or proof.get('resources') != plan['resources']:
        reasons.append('server proof target/hash mismatch')
    if proof.get('version') != plan['backend_version']:
        reasons.append('server proof backend version mismatch')
    age = (now-datetime.fromisoformat(proof['checked_at_utc'])).total_seconds()
    if not 0 <= age <= 300:
        reasons.append('server proof older than 5 min or clock mismatch')
    if proof.get('minimum_ttl_seconds', 0) < 900:
        reasons.append('server proof TTL below 900 seconds')
    return reasons


MARKER = """() => {
 const n=[...document.querySelectorAll('[data-progcons-render]')].at(-1); if(!n)return null;
 const p={};for(const k of ['render','run','menu','topic','date','slot','theme','navigation','outcome','layer','mode','cache','detail-layout'])p[k]=n.getAttribute('data-progcons-'+k);
 p.time_origin=performance.timeOrigin;return p;
}"""
FRESH = """arg => {
 const n=[...document.querySelectorAll('[data-progcons-render]')].at(-1);if(!n)return false;
 return n.getAttribute('data-progcons-render')!==arg.previous &&
 n.getAttribute('data-progcons-date')===arg.day && n.getAttribute('data-progcons-menu')===arg.menu &&
 (n.getAttribute('data-progcons-topic')||'')===arg.topic;
}"""


class Adapter:
    def __init__(self, variant, plan, run_label):
        self.variant, self.plan, self.run = variant, plan, run_label

    def url(self, base):
        q = {'menu': 'top', 'date': self.plan['date'], 'slot': self.plan['slot'], 'theme': self.plan['theme']}
        if self.variant == 'react': q['ab_run'] = self.run
        return base.rstrip('/')+'/?'+urlencode(q)

    async def ready(self, page, target, previous=None, *, fresh=True):
        if fresh:
            await page.wait_for_function(FRESH, arg={'previous': previous, 'day': self.plan['date'],
                                                    'menu': target.get('menu', 'top'), 'topic': str(target.get('topic', ''))})
        marker = await page.evaluate(MARKER)
        if not marker or marker['outcome'] != 'ok' or marker['navigation'] != ('spa' if self.variant == 'react' else 'session'):
            raise RuntimeError('wrong/failed completion marker; enable Streamlit screen trace and session navigation')
        if marker['slot'] != self.plan['slot'] or marker['theme'] != self.plan['theme']:
            raise RuntimeError('slot/theme differs from plan')
        if self.variant == 'react' and (marker['run'] != self.run or marker['mode'] != 'api' or marker['cache'] != 'off' or marker['detail-layout'] != 'full'):
            raise RuntimeError('React must use the API/off/full A/B build')
        q = await page.evaluate("() => Object.fromEntries(new URL(location.href).searchParams)")
        if q.get('menu', 'top') != target.get('menu', 'top') or q.get('topic', '') != str(target.get('topic', '')) or q.get('date') != self.plan['date']:
            raise RuntimeError('URL target differs from plan')
        if target.get('topic'):
            await page.get_by_role('heading', name=target['label'], exact=True).wait_for(state='visible')
            # A renders these with the detail; B full mode must do the same.
            cloud = '.keyword-cloud-words' if self.variant == 'streamlit' else '[data-progcons-visual-mode="cloud"]'
            await page.locator(cloud).first.wait_for(state='visible')
        else:
            await page.locator('.briefing-banner' if self.variant == 'streamlit' else '[data-testid="feed-list"]').wait_for(state='visible')
        await page.evaluate('() => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')
        return marker

    async def menu(self, page, key):
        if self.variant == 'react':
            await page.locator(f'button[data-progcons-menu-target="{key}"]').click()
        else:
            target = page.locator(f'[data-progcons-menu-target="{key}"]')
            label = await target.get_attribute('data-label')
            if not label: raise RuntimeError('missing Streamlit session target')
            await page.get_by_role('button', name=label, exact=True).click()

    async def detail(self, page, topic):
        if self.variant == 'react':
            await page.locator(f'button[data-progcons-topic-target="{topic}"]').click()
        else:
            targets=page.locator('[data-progcons-topic-target]')
            ids=await targets.evaluate_all("nodes=>nodes.map(n=>n.getAttribute('data-progcons-topic-target'))")
            if str(topic) not in ids:raise RuntimeError('planned detail target absent')
            await page.get_by_role('button',name='관점 보기 ↗',exact=True).nth(ids.index(str(topic))).click()

    async def sources(self, page):
        if self.variant == 'react':
            detail = page.locator('details[data-testid="sources"]')
            await detail.locator('summary').click()
            await page.wait_for_function("() => document.querySelector('details[data-testid=sources]')?.open === true")
        else:
            await page.get_by_text('자료 출처', exact=True).click()
            expander = page.get_by_test_id('stExpander').filter(has=page.get_by_text('자료 출처', exact=True))
            await expander.locator('details[open]').wait_for(state='attached')

    async def graph(self, page, target, previous):
        if self.variant == 'react':
            await page.get_by_role('button', name='관계 그래프', exact=True).click()
            await page.locator('[data-progcons-visual-mode="graph"]').wait_for(state='visible')
        else:
            # Streamlit's React Aria input can be covered by its radio group.
            # Click the visible label with normal pointer actionability checks.
            graph_label = page.get_by_text('Knowledge Graph', exact=True)
            await graph_label.evaluate("node => node.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'})")
            await graph_label.click()
            if not await page.get_by_role('radio', name='Knowledge Graph', exact=True).is_checked():
                raise RuntimeError('graph radio was not selected after clicking its label')
            await page.locator('.keyword-cloud-words').first.wait_for(state='hidden')
            await page.get_by_test_id('stPlotlyChart').last.wait_for(state='visible')
        await page.wait_for_function(FRESH, arg={'previous':previous,'day':self.plan['date'],'menu':target['menu'],'topic':str(target['topic'])})
        marker=await page.evaluate(MARKER)
        if not marker or marker['outcome']!='ok':raise RuntimeError('graph render failed')
        await page.evaluate('() => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')
        return marker


async def run(args):
    from playwright.async_api import async_playwright
    try:
        plan = checked_plan(json.loads(args.plan.read_text(encoding='utf-8')))
    except ValueError as exc:
        raise PreflightError('invalid/old plan; update both machines and create a new plan') from exc
    if args.output.exists(): raise PreflightError('output exists; use a new run folder')
    proof = get_json(args.server_evidence_url)
    reasons = check_evidence(proof, plan, args.run_label)
    if reasons: raise PreflightError('; '.join(reasons))
    before_version, before_hashes = resources(args.api_url, plan)
    if before_version != plan['backend_version'] or before_hashes != plan['resources']:
        raise PreflightError('preflight API version/response hashes differ from frozen plan')
    build = get_json(args.base_url.rstrip('/')+'/build-info.json') if args.variant=='react' else None
    if build and (build.get('build_kind')!='frontend-ab' or build['settings'].get('VITE_DETAIL_LAYOUT')!='full' or build['settings'].get('VITE_CACHE_MODE')!='off'):
        raise PreflightError('wrong React build')
    args.output.mkdir(parents=True)
    events, visits, cleanup_errors = [], [], []
    active = peak = 0
    adapter = Adapter(args.variant,plan,args.run_label)
    settings={'headless':not args.headed,'viewport':{'width':1365,'height':900},'locale':'ko-KR','timezone_id':'Asia/Seoul','cache':'new context per visit'}
    began=time.perf_counter(); started=datetime.now(UTC)
    with (args.output/'events.jsonl').open('x',encoding='utf-8') as output:
        async with async_playwright() as p:
            browser=await p.chromium.launch(headless=not args.headed)
            browser_version=browser.version
            began=time.perf_counter();started=datetime.now(UTC)
            async def visit(spec):
                nonlocal active,peak
                await asyncio.sleep(max(0,began+spec['planned_seconds']-time.perf_counter()))
                if active>=plan['users']:
                    visits.append({'visit':spec['visit'],'status':'skipped-capacity'});return
                active+=1;peak=max(peak,active);context=None
                row={'visit':spec['visit'],'status':'error','arrival_lag_ms':max(0,time.perf_counter()-began-spec['planned_seconds'])*1000}
                try:
                    context=await browser.new_context(**{k:settings[k] for k in ('viewport','locale','timezone_id')})
                    page=await context.new_page();page.set_default_timeout(args.timeout*1000)
                    counters=Counter();ws_counts=Counter()
                    page.on('requestfinished',lambda _r:counters.update(['http_finished']))
                    page.on('requestfailed',lambda _r:counters.update(['http_failed']))
                    def websocket(socket):
                        ws_counts.update(['opened'])
                        socket.on('framereceived',lambda value:ws_counts.update({'frames_received':1,'payload_bytes':len(value if isinstance(value,bytes) else value.encode())}))
                    page.on('websocket',websocket)
                    target={'menu':'top'}
                    async def action(name, operation, destination, fresh=True):
                        previous=await page.evaluate(MARKER);old_ws=dict(ws_counts);old_http=dict(counters)
                        t=time.perf_counter();stamp=datetime.now(UTC).isoformat();status='ok';marker=None
                        try:
                            await operation(previous)
                            if name=='graph':marker=await page.evaluate(MARKER)
                            else:marker=await adapter.ready(page,destination,(previous or {}).get('render'),fresh=fresh)
                            if name not in {'home','sources'} and previous and marker['time_origin']!=previous['time_origin']:
                                raise RuntimeError('unexpected document reload during in-session navigation')
                        except Exception as exc:
                            status=type(exc).__name__;raise
                        finally:
                            elapsed=(time.perf_counter()-t)*1000
                            reads=[]
                            if marker and args.variant=='react':
                                data=await page.evaluate('() => window.__progconsMetricsSnapshot?.() || []')
                                matches=[v for v in data if v.get('name')=='view_ready_ms' and v.get('render_id')==marker['render']]
                                reads=matches[-1].get('reads',[]) if matches else []
                            event={'timestamp_utc':stamp,'visit':spec['visit'],'persona':spec['persona'],'action':name,'status':status,'latency_ms':round(elapsed,4),
                                   'menu':destination.get('menu','top'),'topic':destination.get('topic'),'render_id':(marker or {}).get('render'),'reads':reads,
                                   'http_window':{k:counters[k]-old_http.get(k,0) for k in counters},
                                   'ws_window':{k:ws_counts[k]-old_ws.get(k,0) for k in ws_counts}}
                            events.append(event);output.write(json.dumps(event,ensure_ascii=False)+'\n');output.flush()
                    async def home(_previous):await page.goto(adapter.url(args.base_url),wait_until='domcontentloaded')
                    await action('home',home,target)
                    if 'menu' in spec['actions']:
                        target={'menu':spec['menu']}
                        await action('menu',lambda _p:adapter.menu(page,spec['menu']),target)
                        target={'menu':spec['menu'],'topic':spec['topic'],'label':spec['label']}
                        await action('detail_full',lambda _p:adapter.detail(page,spec['topic']),target)
                        await action('sources',lambda _p:adapter.sources(page),target,fresh=False)
                        await action('graph',lambda previous:adapter.graph(page,target,previous['render']),target)
                        target={'menu':spec['menu']}
                        await action('back',lambda _p:adapter.menu(page,spec['menu']),target)
                    await asyncio.sleep(spec['dwell_seconds'])
                    row['status']='ok'
                    if args.variant=='react':
                        data=await page.evaluate('() => window.__progconsMetricsSnapshot?.() || []')
                        write_json(args.output/f'browser-metrics-{spec["visit"]}.json',{'samples':data})
                except Exception as exc:row['status']=type(exc).__name__
                finally:
                    if context:
                        try:await context.close()
                        except Exception as exc:cleanup_errors.append(type(exc).__name__)
                    active-=1;visits.append(row)
            try:await asyncio.wait_for(asyncio.gather(*(visit(s) for s in plan['visits'])),timeout=args.max_duration)
            except TimeoutError:cleanup_errors.append('max-duration')
            finally:
                try:await browser.close()
                except Exception as exc:cleanup_errors.append(type(exc).__name__)
    ended=datetime.now(UTC)
    post_error=None
    try:after_version,after_hashes=resources(args.api_url,plan)
    except Exception as exc:after_version,after_hashes=None,{};post_error=type(exc).__name__
    age=(ended-datetime.fromisoformat(proof['checked_at_utc'])).total_seconds()
    summary={'runner_version':VERSION,'variant':args.variant,'run_label':args.run_label,'started_at_utc':started.isoformat(),'ended_at_utc':ended.isoformat(),
      'elapsed_seconds':time.perf_counter()-began,'plan_sha256':plan['plan_sha256'],'backend_version':before_version,'browser_version':browser_version,'browser_settings':settings,
      'resources':before_hashes,'responses_stable':before_version==after_version and before_hashes==after_hashes,'postflight_error':post_error,
      'server_evidence_valid':not reasons,'cache_generation_sha256':proof.get('generation_sha256'),'cache_window_valid':age<proof['minimum_ttl_seconds'],
      'react_build':build,'completed':len(visits)==len(plan['visits']) and not cleanup_errors,'visit_failures':sum(v['status'] not in {'ok','skipped-capacity'} for v in visits),
      'skipped_capacity':sum(v['status']=='skipped-capacity' for v in visits),'peak_contexts':peak,'cleanup_errors':cleanup_errors,
      'expected_actions':[[s['visit'],a] for s in plan['visits'] for a in s['actions']]}
    write_json(args.output/'summary.json',summary);write_json(args.output/'visits.json',visits);write_json(args.output/'server-proof.json',proof)
    write_json(args.output/'plan.json',plan)
    return summary


def main():
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='command',required=True)
    p=sub.add_parser('plan');p.add_argument('--api-url',required=True);p.add_argument('--date',required=True,type=date.fromisoformat);p.add_argument('--output',required=True,type=Path)
    p.add_argument('--visits',type=int,default=12);p.add_argument('--users',type=int,default=5);p.add_argument('--timeline',type=float,default=180);p.add_argument('--seed',type=int,default=42);p.add_argument('--dwell',type=float)
    r=sub.add_parser('run');r.add_argument('--variant',choices=['streamlit','react'],required=True);r.add_argument('--base-url',required=True);r.add_argument('--api-url',required=True)
    r.add_argument('--plan',type=Path,required=True);r.add_argument('--server-evidence-url',required=True);r.add_argument('--run-label',required=True);r.add_argument('--output',type=Path,required=True)
    r.add_argument('--headed',action='store_true');r.add_argument('--timeout',type=float,default=30);r.add_argument('--max-duration',type=float,default=600)
    c=sub.add_parser('compare');c.add_argument('--runs',nargs='+',type=Path,required=True);c.add_argument('--server-reads',type=Path,required=True);c.add_argument('--server-screens',type=Path,required=True);c.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    try:
        if args.command=='plan':
            v,h,p=capture(args.api_url,args.date.isoformat());result=make_plan(h,p,day=args.date.isoformat(),backend_version=v,visits=args.visits,timeline=args.timeline,users=args.users,seed=args.seed,dwell=args.dwell);write_json(args.output,result)
            print(json.dumps({'saved':str(args.output),'plan_sha256':result['plan_sha256'],'visits':len(result['visits'])}));return 0
        if args.command=='compare':
            result=compare_runs(args.runs,server_reads=args.server_reads,server_screens=args.server_screens);write_json(args.output,result)
            with args.output.with_suffix('.md').open('x',encoding='utf-8') as handle:handle.write(markdown_report(result))
            print(json.dumps(result,ensure_ascii=False,indent=2));return 0 if result['eligible_for_comparison'] else 2
        for url in (args.base_url,args.api_url,args.server_evidence_url):validate_base_url(url)
        if not re.fullmatch(r'[A-Za-z0-9._-]{1,64}',args.run_label):raise ValueError('invalid run label')
        result=asyncio.run(run(args));print(json.dumps(result,ensure_ascii=False,indent=2))
        return 0 if result['completed'] and not result['visit_failures'] and not result['skipped_capacity'] and result['responses_stable'] else 2
    except PreflightError as exc:
        parser.exit(2,f'Frontend A/B stopped: {exc}. No valid improvement result produced.\n')
    except Exception as exc:
        # Avoid printing response bodies, proxy credentials or arbitrary remote text.
        parser.exit(2,f'Frontend A/B stopped ({type(exc).__name__}). Check local settings, plan and evidence; no valid improvement result produced.\n')

if __name__=='__main__':raise SystemExit(main())
