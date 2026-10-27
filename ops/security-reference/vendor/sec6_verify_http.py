#!/usr/bin/env python3
"""GET-only SEC-06 check; no credentials, redirects, writes, scans or LLM calls."""
import argparse
from datetime import date
import http.client
import json
import os
from pathlib import Path
import time
from urllib.parse import urlsplit

RAW_DETAIL='원본 분석 레코드 조회 API는 제공하지 않습니다.'


def request(base,path):
    url=urlsplit(base)
    if url.scheme not in ('http','https') or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError('base-url must be HTTP(S) without credentials/query/fragment')
    connection=(http.client.HTTPSConnection if url.scheme=='https' else http.client.HTTPConnection)(url.hostname,url.port or (443 if url.scheme=='https' else 80),timeout=30)
    try:
        connection.request('GET',url.path.rstrip('/')+path,headers={'Connection':'close'})
        response=connection.getresponse();data=response.read(4*1024*1024+1)
        if len(data)>4*1024*1024:raise ValueError('response larger than evidence limit')
        return response.status,json.loads(data)
    finally:connection.close()


def topic_id(home):
    rows=list(home.get('top_issues') or [])
    for group in (home.get('all_categories') or home.get('categories') or {}).values():rows.extend(group)
    return next((row['topic_id'] for row in rows if isinstance(row,dict)
                 and type(row.get('topic_id')) is int and row['topic_id']>0),None)


def verify(base,briefing_date):
    rows=[];home=None
    checks=[('/health',200,'health'),('/ready',200,'ready'),
            ('/home?briefing_date='+briefing_date+'&top_limit=5&category_limit=100&ready_only=true',200,'published-home'),
            ('/home?ready_only=false',403,'unpublished-home-denied'),
            ('/topics?ready_only=false',403,'unpublished-topics-denied'),
            ('/topics/0/analysis',404,'raw-topic-denied'),('/articles/0/analysis',404,'raw-article-denied')]
    for path,expected,label in checks:
        try:
            status,payload=request(base,path);passed=status==expected and isinstance(payload,dict)
            if label=='health':passed=passed and payload.get('status')=='ok'
            elif label=='ready':passed=passed and payload.get('status')=='ready' and payload.get('database')=='ok'
            elif label=='published-home':
                passed=passed and str(payload.get('feed_date'))==briefing_date and topic_id(payload) is not None
                if passed:home=payload
            elif label.startswith('raw-'):
                # An arbitrary missing ID's generic 404 would not prove the policy was installed.
                passed=passed and payload.get('detail')==RAW_DETAIL
            else:passed=passed and payload.get('detail')=='공개 조회 API에서는 게시된 데이터만 조회할 수 있습니다.'
            row=dict(path=path,status=status,expected=expected,outcome=label,passed=passed)
        except (OSError,ValueError,TypeError,AttributeError,http.client.HTTPException) as exc:
            row=dict(path=path,status=None,expected=expected,outcome=label,passed=False,error=type(exc).__name__)
        rows.append(row);print(json.dumps(row),flush=True);time.sleep(float(os.environ.get('SECPIPE_INTERVAL', '1.1')))
    selected=topic_id(home) if home else None
    if selected:
        path='/topics/'+str(selected)+'/page'
        try:
            status,payload=request(base,path)
            passed=status==200 and isinstance(payload,dict) and payload.get('topic',{}).get('topic_id')==selected
            row=dict(path=path,status=status,expected=200,outcome='published-page',passed=passed)
        except (OSError,ValueError,TypeError,AttributeError,http.client.HTTPException) as exc:
            row=dict(path=path,status=None,expected=200,outcome='published-page',passed=False,error=type(exc).__name__)
    else:row=dict(path=None,status=None,expected=200,outcome='published-page',passed=False,error='NoPublishedTopicInRequestedDate')
    rows.append(row);print(json.dumps(row),flush=True)
    return {'base_url':base,'briefing_date':briefing_date,'requests':rows,'passed':all(x['passed'] for x in rows)}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--base-url',required=True)
    p.add_argument('--briefing-date',required=True);p.add_argument('--output',required=True,type=Path)
    args=p.parse_args();date.fromisoformat(args.briefing_date);report=verify(args.base_url,args.briefing_date)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with args.output.open('w') as out:
        os.chmod(args.output,0o600);json.dump(report,out,indent=2);out.write('\n')
    print('PASS' if report['passed'] else 'FAIL');raise SystemExit(0 if report['passed'] else 1)


if __name__=='__main__':main()
