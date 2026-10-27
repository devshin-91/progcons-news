#!/usr/bin/env python3
"""Render the real dashboard and built reader with clearly fictional, offline fixtures."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path


def build(root, output):
    from progcons.admin import PAGE
    output.mkdir(parents=True, exist_ok=True)
    labels = [('politics','정치'), ('international','국제'), ('society','사회'), ('economy','경제'),
              ('culture','문화'), ('sports','스포츠'), ('tech_science','IT·과학')]
    stamp = '2026-10-22T00:20:00+09:00'
    agents = []
    for index, (category, label) in enumerate(labels):
        state = 'ready' if index < 2 else 'waiting_batch'
        agents.append({'category':category, 'label':label, 'status':'completed', 'phase':'done',
            'updated_at':stamp, 'report':{}, 'pipeline':{'status':'completed' if state=='ready' else state,
                'counts':{state:1}, 'jobs':[{'topic_id':100+index, 'label':f'검증용 가상 이슈 {index+1}',
                    'status':state, 'request_key':'demo-key',
                    'llm':{'schema':'VerificationOutput','status':'completed' if state=='ready' else 'submitted'},
                    'llm_stages':{'ArticleAnalysisOutput':{'completed':5},'TopicAnalysisOutput':{'completed':1},
                        'VerificationOutput':{'completed':1} if state=='ready' else {'submitted':1}}}]}})
    payload = {'llm':{'state':'available','observed_at':stamp,'requests':{'completed':327,'failed':2,'submitted':18},
        'stages':{'ArticleAnalysisOutput':{'completed':100}},'batches':[
            {'batch_id':'batch_demo_verification_'+str(i),'status':'in_progress','topic_ids':[102+i],
             'stages':{'VerificationOutput':1},'elapsed_seconds':2400+i*300,
             'progress':{'status':'in_progress','total':1,'completed':0,'failed':0,'polled_at':stamp}}
            for i in range(3)],'events':[], 'failed_requests':[]},
        'cycles':[{'cycle_id':2,'window_key':'2026-10-21T21:00:00+09:00', 'status':'completed',
            'phase':'done','started_at':'2026-10-21T21:00:00+09:00','finished_at':stamp,
            'main_visible_at':'2026-10-22T00:00:00+09:00','report':{},'agents':agents,
            'publication':{'state':'published','scheduled_at':'2026-10-22T00:00:00+09:00',
                           'selected_count':2,'partial':True}}]}
    mock = '<script>window.fetch=async()=>({ok:true,json:async()=>'+json.dumps(payload,ensure_ascii=False)+'});</script>'
    page = PAGE.replace('<script>', mock+'<script>',1).replace('운영 대시보드</h1>', '운영 대시보드 · 검증용 가상 상태</h1>')
    (output/'admin-preview.html').write_text(page, encoding='utf-8')
    assets = root/'frontend/dist-runtime'
    page = (assets/'index.html').read_text()
    page = re.sub(r'<link rel="stylesheet"[^>]*href="([^"]+)"[^>]*>',
                  lambda m:'<style>'+(assets/m[1].lstrip('/')).read_text()+'</style>', page)
    page = re.sub(r'<script type="module"[^>]*src="([^"]+)"[^>]*></script>',
                  lambda m:'<script type="module">'+(assets/m[1].lstrip('/')).read_text()+'</script>', page)
    home = json.loads((root/'frontend/public/fixtures/home.json').read_text())
    home['feed_date'] = '2026-10-21'
    mock = '<script>window.fetch=async()=>new Response(JSON.stringify('+json.dumps(home,ensure_ascii=False)+'),{status:200,headers:{"content-type":"application/json"}});</script>'
    page = page.replace('<head>', '<head>'+mock, 1).replace('<body>', '<body><p style="position:fixed;bottom:8px;left:8px;z-index:999;background:#fef3c7;padding:8px;font-size:12px">화면 검증용 가상 데이터</p>', 1)
    (output/'reader-preview.html').write_text(page, encoding='utf-8')
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    print(build(Path(__file__).resolve().parents[2], args.output))
