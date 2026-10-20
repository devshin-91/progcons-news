#!/usr/bin/env python3
"""Read-only browser functional QA. Fault/empty responses are injected per browser only."""
import argparse
from datetime import date,timedelta
import json
from pathlib import Path
from urllib.parse import urlencode,urlsplit
from urllib.request import ProxyHandler,build_opener

CATEGORIES=('politics','international','society','economy','culture','sports','tech_science')


def get(url):
    with build_opener(ProxyHandler({})).open(url,timeout=15) as response:return json.load(response)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url',required=True);parser.add_argument('--date',type=date.fromisoformat,required=True)
    parser.add_argument('--other-date',type=date.fromisoformat);parser.add_argument('--headed',action='store_true')
    parser.add_argument('--output',type=Path,default=Path('reports/react-runtime-check.json'))
    args=parser.parse_args();base=args.base_url.rstrip('/')
    parsed=urlsplit(base)
    if parsed.scheme not in ('http','https') or not parsed.hostname or parsed.username or parsed.password:parser.error('Use a plain HTTP(S) base URL without embedded credentials.')
    day=args.date.isoformat();other=(args.other_date or args.date-timedelta(days=1)).isoformat()
    checks=[];stage='runtime/API contract';browser=None
    result={'passed':False,'date':day,'other_date':other,'checks':checks,
            'note':'Functional checks only. Injected HTTP errors/empty responses are browser-local; no server data changes.'}
    try:
        if get(base+'/_app/mode').get('mode')!='react':raise ValueError('React runtime is not the active default UI')
        if get(base+'/build-info.json').get('build_kind')!='frontend-runtime':raise ValueError('runtime build required')
        if get(base+'/api/health').get('status')!='ok':raise ValueError('API health failed')
        home=get(base+'/api/home?'+urlencode({'briefing_date':day,'top_limit':5,'category_limit':100,'ready_only':'true'}))
        checks.append({'check':stage,'passed':True})
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser=p.chromium.launch(headless=not args.headed)
            page=browser.new_page(viewport={'width':1365,'height':900},locale='ko-KR',timezone_id='Asia/Seoul')
            page.set_default_timeout(30000)
            def ready(menu='top',topic='',selected_day=day,theme=None):
                page.wait_for_function('''arg => {
                    const n=document.querySelector('#progcons-completion');
                    return n && n.getAttribute('data-progcons-menu')===arg.menu &&
                      n.getAttribute('data-progcons-topic')===arg.topic &&
                      n.getAttribute('data-progcons-date')===arg.day &&
                      (!arg.theme || n.getAttribute('data-progcons-theme')===arg.theme) &&
                      n.getAttribute('data-progcons-outcome')==='ok' &&
                      document.querySelector('main')?.getAttribute('aria-busy')==='false';
                }''',arg={'menu':menu,'topic':str(topic),'day':selected_day,'theme':theme})
            def success():checks.append({'check':stage,'passed':True})
            stage='home and seven categories'
            page.goto(base+'/?'+urlencode({'menu':'top','date':day,'theme':'light'}));ready()
            for category in CATEGORIES:
                page.locator(f'button[data-progcons-menu-target="{category}"]').click();ready(category)
                page.get_by_test_id('feed-list').wait_for(state='visible')
            success()
            stage='date change and restoration'
            page.get_by_test_id('feed-date').fill(other);ready(CATEGORIES[-1],selected_day=other)
            page.get_by_test_id('feed-date').fill(day);ready(CATEGORIES[-1]);success()
            stage='detail and direct-link reload'
            candidates=list(dict.fromkeys(row['topic_id'] for rows in home.get('all_categories',home.get('categories',{})).values() for row in rows[:3]))
            selected=None
            for topic in candidates[:20]:
                payload=get(base+f'/api/topics/{topic}/page')
                if payload.get('opinion',{} ) and payload['opinion'].get('keyword_impacts'):
                    selected=payload;break
            if selected is None:raise ValueError('Choose a published date with at least one stored keyword detail')
            topic=selected['topic']['topic_id'];menu=selected['topic']['category']
            page.goto(base+'/?'+urlencode({'menu':menu,'topic':topic,'date':day,'theme':'light'}));ready(menu,topic)
            page.get_by_test_id('issue-title').wait_for(state='visible')
            page.locator('[data-progcons-visual-mode="cloud"]').wait_for(state='visible')
            page.reload();ready(menu,topic);success()
            stage='sources and graph'
            sources=page.locator('details[data-testid="sources"]');sources.locator('summary').click()
            if not sources.evaluate('node=>node.open'):raise ValueError('sources did not expand')
            page.get_by_role('button',name='관계 그래프',exact=True).click()
            page.locator('[data-progcons-visual-mode="graph"]').wait_for(state='visible');success()
            stage='theme, history back/forward and list return'
            page.get_by_role('button',name='테마 전환',exact=True).click();ready(menu,topic,theme='dark')
            page.go_back();ready(menu,topic,theme='light')
            page.go_forward();ready(menu,topic,theme='dark')
            page.get_by_role('button',name='← 목록으로',exact=True).click();ready(menu,theme='dark');success()
            stage='operator diagnostics hidden'
            if page.locator('details.measurement').count():raise ValueError('measurement tools are visible in runtime build')
            success()
            stage='injected API error and retry'
            page.route('**/api/home?*',lambda route:route.fulfill(status=503,content_type='application/json',body='{"detail":"functional-test"}'))
            page.goto(base+'/?'+urlencode({'menu':'top','date':day,'theme':'light'}))
            page.get_by_role('alert').wait_for(state='visible')
            page.unroute('**/api/home?*');page.get_by_role('button',name='다시 시도',exact=True).click();ready();success()
            stage='injected empty feed'
            empty={**home,'top_issues':[],'all_categories':{k:[] for k in CATEGORIES},'categories':{k:[] for k in CATEGORIES},'briefings':{}}
            page.route('**/api/home?*',lambda route:route.fulfill(status=200,content_type='application/json',body=json.dumps(empty)))
            page.reload();ready();page.get_by_test_id('empty').wait_for(state='visible');success()
            page.unroute('**/api/home?*');browser.close();browser=None
        result['passed']=True
    except Exception as exc:
        checks.append({'check':stage,'passed':False,'error_type':type(exc).__name__})
        result['error']=str(exc)
    finally:
        if browser:
            try:browser.close()
            except Exception:pass
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0 if result['passed'] else 2


if __name__=='__main__':raise SystemExit(main())
